"""Claude reviews models (slicer thumbnails and names) and suggests where they belong.

One request covers a batch of models. The request starts with your library: the folder tree
with example model names (and, optionally, a couple of pictures per folder) and the list of
models you already have. That part is the same for every batch, so it's cached and later
batches cost a fraction. Claude answers in a fixed JSON shape (structured outputs).
Spending is estimated from the token counts and capped by a monthly limit you set.
"""

from __future__ import annotations

import base64
import json
import logging
import time
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from ..models import Category, StoredFile
from .settings import CLAUDE_MODELS, DEFAULT_MODEL

if TYPE_CHECKING:
    from ..context import AppContext
    from .organize import ModelProfile, Proposal

log = logging.getLogger(__name__)

BATCH_SIZE = 12
MAX_LIBRARY_MODELS = 400
MAX_EXAMPLE_IMAGES = 24
EXAMPLES_PER_FOLDER = 6
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
MAX_IMAGE_BYTES = 1_500_000

SYSTEM_PROMPT = """You help organise a self-hosted 3D-printing library. Each model is something the owner printed or plans to print: a name, the file names it came in, the names of the objects inside it, the G-code names it was printed as, its tags and, when there is one, the slicer's thumbnail.

For each model in the request, decide which existing folder it belongs in, using the folder names, the models already filed in each folder, and the example pictures. Prefer the most specific folder that fits. If no folder fits well, leave folder_id null and, if new folders are allowed, propose a short folder name (and its parent folder id, or null for the top level); give the same new name to models in this request that belong together. If new folders aren't allowed and nothing fits, leave both empty and say so in the reason. Some models are already filed ("Currently in folder …"), usually because a new subfolder was just added: give the folder that fits best, which is their current folder if it still does.

confidence is your honest probability (0 to 1) that the owner would agree with the folder. reason is one short sentence the owner will read. tags: up to three short lowercase tags, preferring tags already in use; an empty list when tags aren't wanted. same_as lists ids of library models that are very likely the same design (renamed, re-sliced or re-downloaded), which the owner may merge; similar_to lists ids of library models that are the same kind of thing. Only use ids that appear in the request."""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "model_id": {"type": "integer"},
                    "folder_id": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                    "new_folder": {"anyOf": [
                        {"type": "object",
                         "properties": {"name": {"type": "string"},
                                        "parent_id": {"anyOf": [{"type": "integer"}, {"type": "null"}]}},
                         "required": ["name", "parent_id"], "additionalProperties": False},
                        {"type": "null"}]},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "confidence": {"type": "number"},
                    "reason": {"type": "string"},
                    "same_as": {"type": "array", "items": {"type": "integer"}},
                    "similar_to": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["model_id", "folder_id", "new_folder", "tags", "confidence", "reason", "same_as",
                             "similar_to"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["items"],
    "additionalProperties": False,
}


class ClaudeError(Exception):
    pass


def _month() -> str:
    return time.strftime("%Y-%m", time.gmtime())


class ClaudeCategorizer:
    def __init__(self, ctx: "AppContext") -> None:
        self.ctx = ctx

    # -- configuration, spending ----------------------------------------------------------------

    def usage_this_month(self) -> dict[str, Any]:
        usage = self.ctx.db.kv_get(f"claude.usage.{_month()}") or {}
        return {"month": _month(), "requests": usage.get("requests", 0), "models": usage.get("models", 0),
                "input_tokens": usage.get("input_tokens", 0), "output_tokens": usage.get("output_tokens", 0),
                "cost_usd": round(usage.get("cost_usd", 0.0), 4)}

    def _record(self, model: str, usage: Any, models: int) -> float:
        prices = CLAUDE_MODELS.get(model) or CLAUDE_MODELS[DEFAULT_MODEL]
        tokens = {
            "input_tokens": getattr(usage, "input_tokens", 0) or 0,
            "output_tokens": getattr(usage, "output_tokens", 0) or 0,
            "cache_write": getattr(usage, "cache_creation_input_tokens", 0) or 0,
            "cache_read": getattr(usage, "cache_read_input_tokens", 0) or 0,
        }
        cost = (tokens["input_tokens"] * prices[1] + tokens["output_tokens"] * prices[2]
                + tokens["cache_read"] * prices[3] + tokens["cache_write"] * prices[4]) / 1e6
        key = f"claude.usage.{_month()}"
        current = self.ctx.db.kv_get(key) or {}
        current["requests"] = current.get("requests", 0) + 1
        current["models"] = current.get("models", 0) + models
        current["cost_usd"] = current.get("cost_usd", 0.0) + cost
        for name in ("input_tokens", "output_tokens"):
            current[name] = current.get(name, 0) + tokens[name] + (
                tokens["cache_write"] + tokens["cache_read"] if name == "input_tokens" else 0)
        self.ctx.db.kv_set(key, current)
        return cost

    def ready(self) -> tuple[bool, str | None]:
        cl = self.ctx.settings_store.get("claude")
        if not cl["enabled"]:
            return False, "Claude is switched off."
        if not self.ctx.settings_store.claude_key()[0]:
            return False, "No Anthropic API key is set."
        limit = float(cl.get("monthly_limit_usd") or 0)
        if limit and self.usage_this_month()["cost_usd"] >= limit:
            return False, f"This month's Claude limit (${limit:.2f}) has been reached."
        return True, None

    def _client(self):
        import anthropic

        key, _source = self.ctx.settings_store.claude_key()
        if not key:
            raise ClaudeError("No Anthropic API key is set.")
        return anthropic.Anthropic(api_key=key, timeout=180.0, max_retries=2)

    @staticmethod
    def _explain(exc: Exception) -> ClaudeError:
        import anthropic

        if isinstance(exc, anthropic.AuthenticationError):
            return ClaudeError("Anthropic rejected the API key.")
        if isinstance(exc, anthropic.PermissionDeniedError):
            return ClaudeError("This API key isn't allowed to use that model.")
        if isinstance(exc, anthropic.NotFoundError):
            return ClaudeError("That model isn't available to this API key.")
        if isinstance(exc, anthropic.RateLimitError):
            return ClaudeError("Anthropic's rate limit was hit; try again in a minute.")
        if isinstance(exc, anthropic.APIConnectionError):
            return ClaudeError("Couldn't reach Anthropic's API (check the server's internet access).")
        if isinstance(exc, anthropic.APIStatusError):
            return ClaudeError(f"Anthropic's API returned an error ({exc.status_code}): {exc.message}")
        return ClaudeError(str(exc))

    def test(self) -> dict[str, Any]:
        """Check the key and model without spending tokens (a model lookup is free)."""
        import anthropic

        model = self.ctx.settings_store.get("claude")["model"]
        try:
            info = self._client().models.retrieve(model)
        except ClaudeError as exc:
            return {"ok": False, "error": str(exc)}
        except anthropic.AnthropicError as exc:
            return {"ok": False, "error": str(self._explain(exc))}
        return {"ok": True, "model": getattr(info, "display_name", None) or model}

    # -- building the request -------------------------------------------------------------------

    def _image(self, file_id: int | None) -> dict[str, Any] | None:
        if not file_id:
            return None
        with self.ctx.db.session() as s:
            blob = s.get(StoredFile, file_id)
            if blob is None or blob.mime not in IMAGE_TYPES or blob.size > MAX_IMAGE_BYTES:
                return None
            data = self.ctx.store.read_bytes(blob)
        return {"type": "image", "source": {"type": "base64", "media_type": blob.mime,
                                            "data": base64.standard_b64encode(data).decode("ascii")}}

    def _library(self, profiles: dict[int, "ModelProfile"], cl: dict) -> tuple[list[dict], dict[int, str]]:
        """The cached part of the request: folders with examples, the model list, tags."""
        with self.ctx.db.session() as s:
            cats = {c.id: c for c in s.execute(select(Category)).scalars()}

        def path(cid: int) -> str:
            names, seen = [], set()
            while cid in cats and cid not in seen:
                seen.add(cid)
                names.append(cats[cid].name)
                cid = cats[cid].parent_id
            return " › ".join(reversed(names))

        paths = {cid: path(cid) for cid in cats}
        members: dict[int, list["ModelProfile"]] = defaultdict(list)
        for p in sorted(profiles.values(), key=lambda p: -p.created_at):
            if p.category_id in cats:
                members[p.category_id].append(p)
        lines = ["Folders (id: path — example models already in it):"]
        for cid in sorted(cats, key=lambda c: paths[c].lower()):
            examples = ", ".join(f"“{p.name}”" for p in members[cid][:EXAMPLES_PER_FOLDER]) or "empty"
            lines.append(f"- {cid}: {paths[cid]} — {examples}")
        if not cats:
            lines.append("- (no folders yet)")
        tag_counts: dict[str, int] = defaultdict(int)
        for p in profiles.values():
            for t in p.tags:
                tag_counts[t] += 1
        lines.append("")
        lines.append("Tags in use: " + (", ".join(t for t, _ in sorted(tag_counts.items(), key=lambda kv: -kv[1])[:60])
                                       or "none"))
        lines.append("")
        lines.append("Library models (id: name [folder]):")
        for p in sorted(profiles.values(), key=lambda p: -p.created_at)[:MAX_LIBRARY_MODELS]:
            lines.append(f"- {p.project_id}: {p.name} [{paths.get(p.category_id, 'uncategorized')}]")
        blocks: list[dict[str, Any]] = [{"type": "text", "text": "\n".join(lines)}]
        if cl.get("folder_examples") and cl.get("use_images"):
            budget = MAX_EXAMPLE_IMAGES
            for cid in sorted(cats, key=lambda c: paths[c].lower()):
                shown = 0
                for p in members[cid]:
                    if budget <= 0 or shown >= 2:
                        break
                    image = self._image(p.thumbnail_file_id)
                    if image:
                        blocks.append({"type": "text", "text": f"Example from folder {cid} ({paths[cid]}): “{p.name}”"})
                        blocks.append(image)
                        shown += 1
                        budget -= 1
        blocks[-1]["cache_control"] = {"type": "ephemeral"}
        return blocks, paths

    def _items(self, chunk: list["ModelProfile"], cl: dict, paths: dict[int, str]) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = [{"type": "text", "text": "Models to organise:"}]
        for p in chunk:
            details = [f"Model {p.project_id}: “{p.name}”"]
            if p.category_id in paths:
                details.append(f"Currently in folder {p.category_id} ({paths[p.category_id]})")
            if p.files:
                details.append("Files: " + ", ".join(p.files[:10]))
            if p.objects:
                details.append("Objects: " + ", ".join(p.objects[:20]))
            if p.prints:
                details.append("Printed as: " + ", ".join(p.prints[:8]))
            if p.tags:
                details.append("Tags: " + ", ".join(p.tags))
            blocks.append({"type": "text", "text": "\n".join(details)})
            image = self._image(p.thumbnail_file_id) if cl.get("use_images") else None
            if image:
                blocks.append(image)
        rules = [f"Return one entry for each of these model ids: {', '.join(str(p.project_id) for p in chunk)}."]
        rules.append("New folders are allowed." if cl.get("new_folders") else "Don't propose new folders.")
        rules.append("Suggest tags." if cl.get("suggest_tags") else "Leave tags empty.")
        blocks.append({"type": "text", "text": " ".join(rules)})
        return blocks

    # -- asking ---------------------------------------------------------------------------------

    def categorize(self, items: list["ModelProfile"], profiles: dict[int, "ModelProfile"],
                   cl: dict) -> dict[int, "Proposal | None"]:
        library, paths = self._library(profiles, cl)
        results: dict[int, Proposal | None] = {}
        for start in range(0, len(items), BATCH_SIZE):
            chunk = items[start:start + BATCH_SIZE]
            try:
                ok, why = self.ready()
                if not ok:
                    raise ClaudeError(why or "Claude isn't available.")
                answer = self._ask(library, self._items(chunk, cl, paths), cl,
                                   effort="low" if len(chunk) <= 2 else "medium", models=len(chunk))
            except ClaudeError as exc:
                exc.partial = results  # batches already answered (and paid for) are kept
                raise
            results.update(self._read(answer, chunk, profiles, paths, cl))
        return results

    def _ask(self, library: list[dict], items: list[dict], cl: dict, effort: str, models: int) -> dict[str, Any]:
        import anthropic

        model = cl.get("model") if cl.get("model") in CLAUDE_MODELS else DEFAULT_MODEL
        try:
            response = self._client().beta.messages.create(
                model=model,
                max_tokens=16000,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": library + items}],
                output_config={"effort": effort, "format": {"type": "json_schema", "schema": SCHEMA}},
                # if a safety check declines the request, the API retries on its default fallback model
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.AnthropicError as exc:
            raise self._explain(exc) from exc
        cost = self._record(response.model or model, response.usage, models)
        log.info("Claude organised %d model(s) for ~$%.4f", models, cost)
        if response.stop_reason == "refusal":
            raise ClaudeError("Claude declined this request.")
        if response.stop_reason == "max_tokens":
            raise ClaudeError("Claude's answer was cut off; try fewer models at once.")
        text = next((b.text for b in response.content if b.type == "text"), "")
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ClaudeError("Claude's answer wasn't valid JSON.") from exc
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ClaudeError("Claude's answer had an unexpected shape.")
        return data

    @staticmethod
    def _read(data: dict[str, Any], chunk: list["ModelProfile"], profiles: dict[int, "ModelProfile"],
              paths: dict[int, str], cl: dict) -> dict[int, "Proposal | None"]:
        from .organize import Proposal

        wanted = {p.project_id for p in chunk}
        out: dict[int, Proposal | None] = {}
        for item in data["items"]:
            if not isinstance(item, dict) or item.get("model_id") not in wanted:
                continue
            pid = item["model_id"]
            folder = item.get("folder_id") if item.get("folder_id") in paths else None
            new_folder = None
            raw = item.get("new_folder")
            if folder is None and cl.get("new_folders") and isinstance(raw, dict) and str(raw.get("name") or "").strip():
                parent = raw.get("parent_id") if raw.get("parent_id") in paths else None
                new_folder = {"name": str(raw["name"]).strip()[:60], "parent_id": parent}
            tags: list[str] = []
            if cl.get("suggest_tags"):
                for tag in item.get("tags") or []:
                    tag = str(tag).strip().lstrip("#").lower()[:30]
                    if tag and tag not in tags:
                        tags.append(tag)
                tags = tags[:3]
            similar: list[dict[str, Any]] = []
            for key, same in (("same_as", True), ("similar_to", False)):
                for other in item.get(key) or []:
                    if other in profiles and other != pid and all(s["project_id"] != other for s in similar):
                        similar.append({"project_id": other, "name": profiles[other].name, "same": same})
            similar = similar[:5]
            try:
                confidence = min(1.0, max(0.0, float(item.get("confidence") or 0)))
            except (TypeError, ValueError):
                confidence = 0.0
            if folder is None and new_folder is None and not tags and not any(s["same"] for s in similar):
                out[pid] = None
                continue
            out[pid] = Proposal("claude", round(confidence, 3), str(item.get("reason") or "")[:300],
                                category_id=folder, new_folder=new_folder, tags=tags, similar=similar)
        return out


