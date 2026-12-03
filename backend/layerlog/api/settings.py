"""Settings for auto-organize and Claude."""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..context import AppContext
from ..services.settings import CLAUDE_MODELS
from .deps import get_ctx

router = APIRouter(tags=["settings"])


class Rule(BaseModel):
    id: str | None = Field(None, max_length=20)
    keywords: list[str] = Field(default_factory=list, max_length=100)
    category_id: int | None = None
    tags: list[str] = Field(default_factory=list, max_length=20)
    enabled: bool = True


class OrganizePatch(BaseModel):
    mode: Literal["suggest", "auto"] | None = None
    auto_threshold: float | None = Field(None, ge=0.5, le=1.0)
    rules_enabled: bool | None = None
    rules: list[Rule] | None = Field(None, max_length=500)
    learning_enabled: bool | None = None
    learning_min_examples: int | None = Field(None, ge=1, le=50)


class ClaudePatch(BaseModel):
    enabled: bool | None = None
    api_key: str | None = Field(None, max_length=500)  # "" removes it
    model: str | None = None
    when: Literal["unsure", "always"] | None = None
    use_images: bool | None = None
    folder_examples: bool | None = None
    new_folders: bool | None = None
    suggest_tags: bool | None = None
    monthly_limit_usd: float | None = Field(None, ge=0, le=10000)


def _clean_rules(rules: list[Rule]) -> list[dict]:
    out = []
    for rule in rules:
        keywords = [k.strip()[:100] for k in rule.keywords if k.strip()]
        tags = sorted({t.strip().lstrip("#").lower()[:30] for t in rule.tags if t.strip().lstrip("#")})
        out.append({**rule.model_dump(), "keywords": keywords, "tags": tags})
    return out


@router.get("/settings")
def get_settings(ctx: AppContext = Depends(get_ctx)):
    data = ctx.settings_store.public()
    data["claude"]["usage"] = ctx.organizer.claude.usage_this_month()
    return data


@router.patch("/settings/organize")
def patch_organize(body: OrganizePatch, ctx: AppContext = Depends(get_ctx)):
    patch = body.model_dump(exclude_unset=True)
    if body.rules is not None:
        patch["rules"] = _clean_rules(body.rules)
    ctx.settings_store.update("organize", patch)
    return get_settings(ctx)


@router.patch("/settings/claude")
def patch_claude(body: ClaudePatch, ctx: AppContext = Depends(get_ctx)):
    patch = body.model_dump(exclude_unset=True)
    if "model" in patch and patch["model"] not in CLAUDE_MODELS:
        raise HTTPException(400, f"model must be one of {', '.join(CLAUDE_MODELS)}")
    if "api_key" in patch:
        patch["api_key"] = (patch["api_key"] or "").strip() or None
    ctx.settings_store.update("claude", patch)
    return get_settings(ctx)


@router.post("/settings/claude/test")
async def test_claude(ctx: AppContext = Depends(get_ctx)):
    """Check the API key and model (a free model lookup; no tokens are used)."""
    return await asyncio.to_thread(ctx.organizer.claude.test)
