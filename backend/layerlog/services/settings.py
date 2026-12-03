"""User-editable settings, stored in the key-value table (one JSON object per section)."""

from __future__ import annotations

import copy
import os
import threading
import uuid
from typing import TYPE_CHECKING, Any

from ..util import now

if TYPE_CHECKING:
    from ..context import AppContext

# model id: (label, $ per million input tokens, output, cache read, cache write) - for spend estimates
CLAUDE_MODELS: dict[str, tuple[str, float, float, float, float]] = {
    "claude-opus-5-5": ("Claude Opus 5.5", 4.00, 20.00, 0.20, 5.00),
    "claude-sonnet-5-5": ("Claude Sonnet 5.5", 2.00, 10.00, 0.10, 2.50),
    "claude-haiku-5-5": ("Claude Haiku 5.5", 0.10, 0.50, 0.01, 0.125),
}
DEFAULT_MODEL = "claude-sonnet-5-5"  # about half the cost of Opus 5.5 and nearly as good at this

DEFAULTS: dict[str, dict[str, Any]] = {
    "organize": {
        "mode": "suggest",  # suggest | auto: file it when confidence >= auto_threshold
        "auto_threshold": 0.85,
        "rules_enabled": True,
        "rules": [],  # [{"id", "keywords": [...], "category_id", "tags": [...], "enabled"}]
        "learning_enabled": True,
        "learning_min_examples": 3,  # filed models a folder needs before it's suggested
    },
    "claude": {
        "enabled": False,
        "enabled_at": None,  # only models added after this are sent automatically
        "api_key": None,  # write-only; ANTHROPIC_API_KEY in the environment works too
        "model": DEFAULT_MODEL,
        "when": "unsure",  # unsure: only when rules and learning aren't confident | always
        "use_images": True,
        "folder_examples": True,  # show Claude a few pictures from each folder
        "new_folders": True,  # may propose folders that don't exist yet
        "suggest_tags": True,
        "monthly_limit_usd": 5.0,  # 0 = no limit
    },
}


class SettingsService:
    def __init__(self, ctx: "AppContext") -> None:
        self.ctx = ctx
        self._lock = threading.Lock()

    def get(self, section: str) -> dict[str, Any]:
        stored = self.ctx.db.kv_get(f"settings.{section}") or {}
        merged = copy.deepcopy(DEFAULTS[section])
        merged.update({k: v for k, v in stored.items() if k in merged})
        return merged

    def update(self, section: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            current = self.get(section)
            if section == "claude" and patch.get("enabled") and not current["enabled"]:
                current["enabled_at"] = now()
            current.update({k: v for k, v in patch.items() if k in DEFAULTS[section] and k != "enabled_at"})
            if section == "organize":
                for rule in current["rules"]:
                    rule["id"] = rule.get("id") or uuid.uuid4().hex[:8]
            self.ctx.db.kv_set(f"settings.{section}", current)
            return current

    def claude_key(self) -> tuple[str | None, str | None]:
        """(API key, where it came from). The environment wins, so a key set in the compose
        file can't be replaced from the web UI."""
        env = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        if env:
            return env, "environment"
        key = self.get("claude").get("api_key")
        return (key, "settings") if key else (None, None)

    def public(self) -> dict[str, Any]:
        """Everything the web UI may see; the API key never leaves the server."""
        claude = self.get("claude")
        claude.pop("api_key", None)
        _key, source = self.claude_key()
        claude["api_key_set"] = source is not None
        claude["api_key_source"] = source
        return {
            "organize": self.get("organize"),
            "claude": claude,
            "claude_models": [{"id": k, "label": v[0], "input_per_mtok": v[1], "output_per_mtok": v[2]}
                              for k, v in CLAUDE_MODELS.items()],
        }
