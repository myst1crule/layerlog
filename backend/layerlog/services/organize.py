"""Auto-organize: suggest (or file) a library folder and tags for models.

Three sources, cheapest first:

1. **Keyword rules** you write ("voron, stealthburner -> Printer parts"). A match is certain.
2. **Learning from your filing**: a small naive-Bayes text classifier over the words in the
   names of models, their files, objects and prints, trained on the models you've filed
   yourself (or whose suggestion you accepted). Runs in milliseconds, nothing leaves the box.
3. **Claude** (optional, your API key): reviews thumbnails and names, can propose new
   folders and spot duplicates. Used when the first two aren't confident, or always.

New uncategorized models are handled in the background; you can also ask for suggestions
for a whole folder at once. In "suggest" mode nothing moves until you accept; in "auto"
mode suggestions at or above the confidence threshold are filed straight away.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..models import Category, Job, Project, Suggestion
from ..util import display_stem, now
from .parts import part_key

if TYPE_CHECKING:
    from ..context import AppContext

log = logging.getLogger(__name__)

SETTLE_SECONDS = 15  # let a new model collect its first print's details before judging it
POLL_SECONDS = 20
MIN_PASS_SECONDS = 5  # at most one pass this often, however many events arrive
RESORT_MIN_CONFIDENCE = 0.6  # a filed model only gets a "move it" suggestion at this confidence or more
TWIN_CONFIDENCE = 0.9  # an exact copy of a filed model goes in the same folder
WAKE_EVENTS = {"projects_changed", "job_updated", "jobs_synced"}

STOPWORDS = {
    "stl", "3mf", "obj", "step", "stp", "gcode", "bgcode", "pla", "petg", "abs", "asa", "tpu", "pa", "pc", "cf",
    "nylon", "silk", "plate", "copy", "id", "ver", "version", "final", "new", "fixed", "fix", "print", "part",
    "parts", "model", "the", "and", "for", "with", "of", "to", "in", "on", "by", "rev", "remix", "edit",
    "edited", "test", "untitled", "object", "body", "mm", "hr", "min", "orca", "bambu", "prusa", "cura",
}
_CAMEL = (re.compile(r"([A-Z]+)([A-Z][a-z])"), re.compile(r"([a-z])([A-Z])"))


def split_camel(text: str) -> str:
    for pattern in _CAMEL:
        text = pattern.sub(r"\1 \2", text)
    return text


def normalize_words(text: str) -> str:
    """"Voron_StealthBurner [a]_main.stl" -> "voron stealth burner a main stl"."""
    return " ".join(re.findall(r"[a-z0-9]+", split_camel(text).lower()))


def tokenize(text: str) -> list[str]:
    out = []
    for word in re.findall(r"[a-z]+", split_camel(text).lower()):
        if len(word) < 2 or word in STOPWORDS:
            continue
        if len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]  # clips -> clip
        out.append(word)
    return out


@dataclass
class ModelProfile:
    """Everything known about a model that hints at where it belongs."""

    project_id: int
    name: str
    category_id: int | None
    tags: list[str]
    created_at: float
    files: list[str] = field(default_factory=list)
    objects: list[str] = field(default_factory=list)
    prints: list[str] = field(default_factory=list)
    thumbnail_file_id: int | None = None

    @property
    def text(self) -> str:
        return " ".join([self.name, *self.files, *self.objects, *self.prints])

    def tokens(self) -> list[str]:
        return tokenize(self.text) + [f"tag:{t}" for t in self.tags]


def load_profiles(s: Session, project_ids: list[int] | None = None) -> dict[int, ModelProfile]:
    query = select(Project).options(selectinload(Project.files))
    if project_ids is not None:
        query = query.where(Project.id.in_(project_ids))
    profiles: dict[int, ModelProfile] = {}
    for p in s.execute(query).scalars():
        prof = ModelProfile(p.id, p.name, p.category_id, list(p.tags or []), p.created_at)
        for f in p.files:
            prof.files.append(display_stem(f.name))
            prof.objects += [display_stem(o) for o in (f.info or {}).get("objects") or []]
        prof.thumbnail_file_id = next((f.thumbnail_file_id for f in reversed(p.files) if f.thumbnail_file_id), None)
        profiles[p.id] = prof
    jobs = select(Job.project_id, Job.filename, Job.objects, Job.thumbnail_file_id).where(Job.project_id.is_not(None))
    if project_ids is not None:
        jobs = jobs.where(Job.project_id.in_(project_ids))
    for project_id, filename, objects, thumb in s.execute(jobs.order_by(Job.start_time)).all():
        prof = profiles.get(project_id)
        if prof is None:
            continue
        if len(prof.prints) < 20:
            prof.prints.append(display_stem(filename))
        for o in objects or []:
            key = part_key(o)
            if key and key not in prof.objects and len(prof.objects) < 40:
                prof.objects.append(key)
        if thumb and not prof.thumbnail_file_id:
            prof.thumbnail_file_id = thumb
    return profiles


# -- suggestions ---------------------------------------------------------------------------------


@dataclass
class Proposal:
    source: str  # rule | learned | claude
    confidence: float
    reason: str
    category_id: int | None = None
    new_folder: dict[str, Any] | None = None
    tags: list[str] = field(default_factory=list)
    similar: list[dict[str, Any]] = field(default_factory=list)


def match_rules(profile: ModelProfile, rules: list[dict[str, Any]], categories: set[int]) -> Proposal | None:
    haystack = f" {normalize_words(profile.text)} "
    folder: int | None = None
    hit: str | None = None
    tags: set[str] = set()
    for rule in rules:
        if not rule.get("enabled", True):
            continue
        for keyword in rule.get("keywords") or []:
            prefix = keyword.strip().endswith("*")
            words = normalize_words(keyword)
            if words and f" {words}{'' if prefix else ' '}" in haystack:
                if folder is None and rule.get("category_id") in categories:
                    folder, hit = rule["category_id"], keyword.strip()
                tags.update(rule.get("tags") or [])
                hit = hit or keyword.strip()
                break
    if folder is None and not tags:
        return None
    return Proposal("rule", 1.0, f"Matched your keyword “{hit}”.", category_id=folder, tags=sorted(tags))


class Learner:
    """Naive Bayes over which words appear in a model, per folder."""

    def __init__(self, examples: list[tuple[int, list[str]]], min_examples: int) -> None:
        self.min_examples = min_examples
        self.docs: dict[int, int] = defaultdict(int)
        self.freq: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for category_id, tokens in examples:
            self.docs[category_id] += 1
            for token in set(tokens):
                self.freq[category_id][token] += 1

    def predict(self, tokens: list[str], exclude: tuple[int, list[str]] | None = None
                ) -> tuple[int, float, list[str]] | None:
        """Best folder for these words. ``exclude`` takes one training example back out (a
        filed model being re-checked mustn't vote for the folder it's already in)."""
        out_cat, out_tokens = exclude if exclude else (None, [])
        out_tokens = set(out_tokens)

        def n_docs(c: int) -> int:
            return self.docs[c] - (1 if c == out_cat else 0)

        def df(c: int, t: str) -> int:
            return self.freq[c].get(t, 0) - (1 if c == out_cat and t in out_tokens else 0)

        cats = [c for c in self.docs if n_docs(c) >= self.min_examples]
        words = {t for t in set(tokens) if any(df(c, t) > 0 for c in cats)}
        if not words or not cats:
            return None
        total = sum(n_docs(c) for c in cats)
        scores = {}
        for c in cats:
            n = n_docs(c)
            score = math.log(n / total)
            for t in words:
                score += math.log((df(c, t) + 1) / (n + 2))
            scores[c] = score
        top = max(scores.values())
        norm = sum(math.exp(v - top) for v in scores.values())
        best = max(scores, key=scores.get)
        posterior = 1.0 / norm
        known = [t for t in words if df(best, t) > 0]
        if not known:
            return None
        confidence = posterior * min(1.0, len(known) / 2)  # one shared word is weak evidence
        known.sort(key=lambda t: -df(best, t) / n_docs(best))
        return best, round(confidence, 3), [t.removeprefix("tag:") for t in known[:3]]


class Organizer:
    def __init__(self, ctx: "AppContext") -> None:
        from .claude import ClaudeCategorizer

        self.ctx = ctx
        self.claude = ClaudeCategorizer(ctx)
        self._lock = threading.Lock()
        self._wake: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._resort: set[int] = set()  # folders whose models should be re-checked
        self._resort_lock = threading.Lock()
        self._backlog_paused_until = 0.0
        self.state: dict[str, Any] = {"running": False, "message": None, "last_error": None, "last_run": None}

    # -- background -------------------------------------------------------------------------------

    def wake(self) -> None:
        if self._loop is not None and self._wake is not None:
            self._loop.call_soon_threadsafe(self._wake.set)

    async def run(self) -> None:
        """Look at new models when prints or models change (and every POLL_SECONDS anyway)."""
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        async with self.ctx.bus.subscribe() as events:
            async def watch() -> None:
                while True:
                    name, _data = await events.get()
                    if name in WAKE_EVENTS:
                        self._wake.set()

            watcher = asyncio.create_task(watch())
            last_pass = 0.0
            try:
                while True:
                    try:
                        await asyncio.wait_for(self._wake.wait(), POLL_SECONDS)
                    except asyncio.TimeoutError:
                        pass
                    # a history import fires events constantly: collapse them into one pass at a time
                    pause = MIN_PASS_SECONDS - (time.monotonic() - last_pass)
                    if pause > 0:
                        await asyncio.sleep(pause)
                    self._wake.clear()
                    last_pass = time.monotonic()
                    for step in (self.process_new, self.process_resort, self.process_backlog):
                        try:
                            await asyncio.to_thread(step)
                        except Exception:
                            log.exception("auto-organize failed")
            finally:
                watcher.cancel()

    def process_new(self) -> int:
        """Suggest folders for new uncategorized models that haven't been looked at yet."""
        with self.ctx.db.session() as s:
            seen = select(Suggestion.project_id)
            ids = list(s.execute(select(Project.id).where(
                Project.category_id.is_(None), Project.id.not_in(seen),
                Project.created_at < now() - SETTLE_SECONDS)).scalars())
        if not ids:
            return 0
        return self.suggest(ids, claude="auto")

    def request_resort(self, folder_id: int) -> None:
        """A subfolder was added to this folder: re-check the models in it (in the background)."""
        with self._resort_lock:
            self._resort.add(folder_id)
        self.wake()

    def process_resort(self) -> int:
        with self._resort_lock:
            folders, self._resort = self._resort, set()
        done = 0
        for folder_id in folders:
            with self.ctx.db.session() as s:
                ids = list(s.execute(select(Project.id).where(Project.category_id == folder_id)).scalars())
            if ids:
                done += self.suggest(ids, claude="auto")
        return done

    def process_backlog(self) -> int:
        """With Claude on, work through Uncategorized models it hasn't seen yet, a batch per pass
        (passes are POLL_SECONDS apart), within the monthly limit."""
        if now() < self._backlog_paused_until or not self.claude.ready()[0]:
            return 0
        from .claude import BATCH_SIZE

        org = self.ctx.settings_store.get("organize")
        always = self.ctx.settings_store.get("claude")["when"] == "always"
        threshold = float(org["auto_threshold"])
        with self.ctx.db.session() as s:
            rows = s.execute(
                select(Suggestion.project_id, Suggestion.source, Suggestion.confidence)
                .join(Project, Project.id == Suggestion.project_id)
                .where(Project.category_id.is_(None), Suggestion.claude_at.is_(None),
                       Suggestion.status.in_(("none", "pending")), Suggestion.source != "rule")
                .order_by(Project.created_at.desc())).all()
        ids = [pid for pid, source, conf in rows if always or source == "none" or conf < threshold][:BATCH_SIZE]
        if not ids:
            return 0
        self.suggest(ids, claude="yes")
        if self.state.get("last_error"):
            self._backlog_paused_until = now() + 600  # don't hammer a failing API; try again later
        return len(ids)

    # -- suggesting -------------------------------------------------------------------------------

    def suggest(self, project_ids: list[int], claude: str = "auto") -> int:
        """Work out suggestions for these models. claude: "auto"/"yes" (when rules and learning
        aren't sure, if Claude is on) or "no". Filed models only ever get a suggested move."""
        org = self.ctx.settings_store.get("organize")
        cl = self.ctx.settings_store.get("claude")
        with self._lock:
            self.state.update(running=True, message=f"Looking at {len(project_ids)} model(s)…", last_error=None)
            self._publish()
            try:
                return self._suggest(project_ids, claude, org, cl)
            finally:
                self.state.update(running=False, message=None, last_run=now())
                self._publish()

    def _suggest(self, project_ids: list[int], claude: str, org: dict, cl: dict) -> int:
        with self.ctx.db.session() as s:
            profiles = load_profiles(s)
            categories = {c.id for c in s.execute(select(Category)).scalars()}
            auto_filed = {sg.project_id: sg.applied_category_id for sg in s.execute(
                select(Suggestion).where(Suggestion.status == "applied")).scalars()}
        targets = [profiles[i] for i in project_ids if i in profiles]
        learner = None
        if org["learning_enabled"]:
            # learn only from your own filing: not from models auto-filed that you haven't touched since
            examples = [(p.category_id, p.tokens()) for p in profiles.values()
                        if p.category_id in categories and auto_filed.get(p.project_id) != p.category_id]
            learner = Learner(examples, int(org["learning_min_examples"]))
        threshold = float(org["auto_threshold"])
        twins = self._twins()
        results: dict[int, Proposal | None] = {}
        ask_claude: list[ModelProfile] = []
        claude_ok, _why = self.claude.ready()
        for p in targets:
            filed = p.category_id in categories
            proposal = match_rules(p, org["rules"], categories) if org["rules_enabled"] else None
            if proposal is None and learner is not None:
                guess = learner.predict(p.tokens(), exclude=(p.category_id, p.tokens()) if filed else None)
                if guess:
                    cat, conf, words = guess
                    proposal = Proposal("learned", conf, "Like other models you filed there: " + ", ".join(words) + ".",
                                        category_id=cat)
            filed_twin = next((profiles[t] for t in twins.get(p.project_id, [])
                               if t in profiles and profiles[t].category_id in categories), None)
            if not filed and filed_twin and (proposal is None or (proposal.source != "rule" and proposal.confidence < TWIN_CONFIDENCE)):
                # you already have this exact model filed somewhere: put the copy next to it
                proposal = Proposal("learned", TWIN_CONFIDENCE, f"The same model as “{filed_twin.name}”, which is in that folder.",
                                    category_id=filed_twin.category_id, tags=proposal.tags if proposal else [])
            results[p.project_id] = proposal
            unsure = proposal is None or (proposal.source != "rule" and proposal.confidence < threshold)
            # a filed model is being re-checked because a subfolder was added: only Claude (or a
            # rule) can know about a folder that's still empty, so ask it unless a rule decided
            wanted = unsure or (cl["when"] == "always" and proposal.source != "rule") or \
                (filed and (proposal is None or proposal.source != "rule"))
            if claude_ok and claude != "no" and wanted:
                ask_claude.append(p)
        asked: set[int] = set()
        if ask_claude:
            self.state["message"] = f"Asking Claude about {len(ask_claude)} model(s)…"
            self._publish()
            try:
                answers = self.claude.categorize(ask_claude, profiles, cl)
            except Exception as exc:  # ClaudeError and anything unexpected: keep the other suggestions
                log.warning("Claude suggestions failed: %s", exc)
                self.state["last_error"] = str(exc)
                answers = getattr(exc, "partial", {})
            asked = set(answers)
            for pid, proposal in answers.items():
                current = results.get(pid)
                if proposal is None:
                    continue
                if current is not None and current.confidence > proposal.confidence:
                    # learning was surer about the folder: keep it, but take Claude's extras
                    current.tags = current.tags or proposal.tags
                    current.similar = proposal.similar
                else:
                    results[pid] = proposal
        for pid, proposal in results.items():  # offer merging with exact copies found locally
            if proposal is None:
                continue
            listed = {s["project_id"] for s in proposal.similar}
            extra = [{"project_id": t, "name": profiles[t].name, "same": True}
                     for t in twins.get(pid, []) if t in profiles and t not in listed]
            proposal.similar = (extra + proposal.similar)[:5]
        return self._store(results, org, asked)

    def _twins(self) -> dict[int, list[int]]:
        """Exact copies of each model from the duplicate finder's last scan (no AI involved).
        Never waits for a scan; a fresh one is started in the background if needed."""
        pairs = self.ctx.duplicates.cached_pairs() or []
        self.ctx.duplicates.refresh_soon()
        out: dict[int, list[int]] = defaultdict(list)
        for pair in pairs:
            if pair.kind == "same":
                out[pair.a].append(pair.b)
                out[pair.b].append(pair.a)
        return out

    def _store(self, results: dict[int, Proposal | None], org: dict, asked: set[int] = frozenset()) -> int:
        applied = 0
        with self.ctx.db.session() as s:
            for pid, proposal in results.items():
                project = s.get(Project, pid)
                if project is None:
                    continue
                row = s.execute(select(Suggestion).where(Suggestion.project_id == pid)).scalar_one_or_none()
                if pid in asked:
                    if row is None:
                        row = Suggestion(project_id=pid, source="none", status="none")
                        s.add(row)
                    row.claude_at = now()
                if project.category_id is not None:
                    # already filed: only a confident suggestion to move elsewhere is worth showing,
                    # and it always waits for you (folders you chose are never changed automatically)
                    target = proposal.category_id if proposal else None
                    moving = proposal is not None and (proposal.new_folder or (
                        target is not None and target != project.category_id))
                    if not moving or proposal.confidence < RESORT_MIN_CONFIDENCE:
                        if row is not None and row.status == "pending":
                            row.status = "none"
                        continue
                    if row is None:
                        row = Suggestion(project_id=pid, source="none")
                        s.add(row)
                    row.source, row.confidence, row.reason = proposal.source, proposal.confidence, proposal.reason
                    row.category_id, row.new_folder = proposal.category_id, proposal.new_folder
                    row.tags, row.similar = proposal.tags, proposal.similar
                    row.status, row.created_at, row.decided_at, row.applied_category_id = "pending", now(), None, None
                    continue
                if row is None:
                    row = Suggestion(project_id=pid, source="none")
                    s.add(row)
                if proposal is None:
                    row.source, row.status, row.confidence, row.reason = "none", "none", 0.0, None
                    row.category_id, row.new_folder, row.tags, row.similar = None, None, [], []
                    continue
                row.source, row.confidence, row.reason = proposal.source, proposal.confidence, proposal.reason
                row.category_id, row.new_folder = proposal.category_id, proposal.new_folder
                row.tags, row.similar = proposal.tags, proposal.similar
                row.status, row.created_at, row.decided_at, row.applied_category_id = "pending", now(), None, None
                has_target = proposal.category_id is not None or proposal.new_folder is not None
                if org["mode"] == "auto" and has_target and proposal.confidence >= float(org["auto_threshold"]):
                    s.flush()
                    self._apply(s, row, status="applied")
                    applied += 1
            s.commit()
        self.ctx.bus.publish("library_changed", {"reason": "suggestions"})
        return applied

    # -- decisions --------------------------------------------------------------------------------

    def _folder_for(self, s: Session, row: Suggestion) -> int | None:
        if row.category_id is not None and s.get(Category, row.category_id) is not None:
            return row.category_id
        if not row.new_folder or not str(row.new_folder.get("name") or "").strip():
            return None
        name = str(row.new_folder["name"]).strip()[:100]
        parent = row.new_folder.get("parent_id")
        if parent is not None and s.get(Category, parent) is None:
            parent = None
        existing = s.execute(select(Category).where(Category.parent_id.is_(parent) if parent is None
                                                    else Category.parent_id == parent)).scalars()
        for cat in existing:
            if cat.name.strip().lower() == name.lower():
                return cat.id
        cat = Category(name=name, parent_id=parent)
        s.add(cat)
        s.flush()
        return cat.id

    def _apply(self, s: Session, row: Suggestion, status: str) -> None:
        project = s.get(Project, row.project_id)
        if project is None:
            return
        folder = self._folder_for(s, row)
        if folder is not None:
            project.category_id = folder
            row.category_id = folder
        if row.tags:
            project.tags = sorted(set(project.tags or []) | {t.lower() for t in row.tags})
        row.status, row.decided_at = status, now()
        row.applied_category_id = folder if status == "applied" else None

    def accept(self, suggestion_id: int, category_id: int | None = None) -> bool:
        with self.ctx.db.session() as s:
            row = s.get(Suggestion, suggestion_id)
            if row is None or row.status not in ("pending", "applied"):
                return False
            if category_id is not None:
                row.category_id, row.new_folder = category_id, None
            self._apply(s, row, status="accepted")
            s.commit()
        self.ctx.bus.publish("library_changed", {"reason": "suggestions"})
        self.ctx.bus.publish("projects_changed", {})
        return True

    def dismiss(self, suggestion_id: int) -> bool:
        with self.ctx.db.session() as s:
            row = s.get(Suggestion, suggestion_id)
            if row is None:
                return False
            row.status, row.decided_at = "dismissed", now()
            s.commit()
        self.ctx.bus.publish("library_changed", {"reason": "suggestions"})
        return True

    def _publish(self) -> None:
        self.ctx.bus.publish("organize_status", dict(self.state))
