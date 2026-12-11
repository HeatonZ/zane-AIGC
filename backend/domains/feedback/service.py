"""Service layer for system feedback (user/admin) and run quality critiques."""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.core.errors import ApiError
from backend.core.security import Principal

from .repo import FeedbackRepository, StoredCritique, StoredFeedback


class CreateFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    feedbackId: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=200)
    category: Literal["bug", "suggestion", "other"] = "bug"
    description: str = Field(default="", max_length=8000)
    runId: str | None = Field(default=None, max_length=128)


class UpdateFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    status: Literal["pending", "processing", "resolved", "rejected"] | None = None
    reply: str | None = Field(default=None, max_length=8000)


class CreateCritiqueRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    critiqueId: str = Field(min_length=1, max_length=128)
    scope: Literal["spec", "content", "delivery"] = "content"
    verdict: Literal["pass", "warn", "fail"] = "warn"
    severity: Literal["info", "minor", "major", "critical"] = "minor"
    summary: str = Field(min_length=1, max_length=4000)
    findings: list[dict[str, Any]] = Field(default_factory=list)
    source: Literal["manual", "agent"] = "manual"


class UpdateCritiqueRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    status: Literal["open", "accepted", "dismissed", "fixed"]
    note: str = Field(default="", max_length=2000)


class FeedbackService:
    """Manages user system feedback and admin run critiques."""

    def __init__(self, repo: FeedbackRepository, *, auth_service: Any | None = None) -> None:
        self._repo = repo
        self._auth = auth_service

    def _project_feedback(self, row: StoredFeedback) -> dict[str, Any]:
        p = row.payload
        return {
            "id": row.feedback_id,
            "revision": row.revision,
            "userId": str(p.get("userId") or row.owner_user_id or ""),
            "submitterName": str(p.get("submitterName") or ""),
            "title": str(p.get("title") or ""),
            "category": str(p.get("category") or "other"),
            "description": str(p.get("description") or ""),
            **({"runId": str(p["runId"])} if p.get("runId") else {}),
            "status": str(p.get("status") or "pending"),
            "reply": str(p.get("reply") or ""),
            **({"handledBy": str(p["handledBy"])} if p.get("handledBy") else {}),
            "createdAt": str(p.get("createdAt") or row.created_at),
            "updatedAt": str(p.get("updatedAt") or row.created_at),
        }

    async def list_feedback(self, *, owner_user_id: str | None, status: str | None, limit: int = 30, cursor: str | None = None) -> dict[str, Any]:
        rows = await self._repo.list_feedback(owner_user_id=owner_user_id, status=status)
        offset = int(cursor) if cursor and cursor.isdigit() else 0
        page = rows[offset : offset + limit]
        items = []
        for r in page:
            full = self._project_feedback(r)
            full.pop("description", None)
            full.pop("reply", None)
            full["descriptionOmitted"] = True
            full["replyOmitted"] = True
            items.append(full)
        has_more = offset + len(page) < len(rows)
        next_cur = str(offset + len(page)) if has_more else None
        return {
            "revision": str(sum(r.revision for r in rows)),
            "total": len(rows),
            "items": items,
            "hasMore": has_more,
            **({"nextCursor": next_cur} if next_cur is not None else {}),
            "nextAction": "get_system_feedback" if owner_user_id is None else "get_own_system_feedback",
        }

    async def get_feedback(self, feedback_id: str, *, owner_scope: str | None) -> dict[str, Any]:
        row = await self._repo.get_feedback(feedback_id)
        if row is None:
            raise ApiError(404, "FEEDBACK_NOT_FOUND", "反馈记录不存在")
        if owner_scope is not None and row.owner_user_id != owner_scope:
            raise ApiError(404, "FEEDBACK_NOT_FOUND", "反馈记录不存在")
        return {
            "feedback": self._project_feedback(row),
            "nextAction": "handle_system_feedback" if owner_scope is None else "get_own_system_feedback",
        }

    async def create_feedback(self, principal: Principal, req: CreateFeedbackRequest, *, is_admin: bool) -> dict[str, Any]:
        submitter_name = principal.username
        if self._auth is not None:
            try:
                u = await self._auth.get_user_projection(principal.user_id)
                submitter_name = u.displayName
            except Exception:
                pass
        payload = {
            "userId": principal.user_id,
            "submitterName": submitter_name,
            "title": req.title.strip(),
            "category": req.category,
            "description": req.description,
            **({"runId": req.runId.strip()} if req.runId and req.runId.strip() else {}),
            "status": "pending",
            "reply": "",
        }
        stored = await self._repo.create_feedback(req.feedbackId.strip(), principal.user_id, payload)
        return {
            "feedback": self._project_feedback(stored),
            "nextAction": "get_system_feedback" if is_admin else "get_own_system_feedback",
        }

    async def update_feedback(self, feedback_id: str, actor_id: str | None, req: UpdateFeedbackRequest) -> dict[str, Any]:
        patch: dict[str, Any] = {}
        if req.status is not None:
            patch["status"] = req.status
        if req.reply is not None:
            patch["reply"] = req.reply
        if actor_id:
            patch["handledBy"] = actor_id
        stored = await self._repo.update_feedback(feedback_id, req.revision, patch)
        return {"feedback": self._project_feedback(stored), "nextAction": "get_system_feedback"}

    def _project_critique(self, row: StoredCritique) -> dict[str, Any]:
        p = row.payload
        return {
            "id": row.critique_id,
            "runId": row.run_id,
            "revision": row.revision,
            "authorUserId": row.author_user_id,
            "scope": str(p.get("scope") or "content"),
            "verdict": str(p.get("verdict") or "warn"),
            "severity": str(p.get("severity") or "minor"),
            "status": str(p.get("status") or "open"),
            "source": str(p.get("source") or "manual"),
            "summary": str(p.get("summary") or ""),
            "findings": deepcopy(p.get("findings") if isinstance(p.get("findings"), list) else []),
            "note": str(p.get("note") or ""),
            "createdAt": str(p.get("createdAt") or row.created_at),
            "updatedAt": str(p.get("updatedAt") or row.created_at),
        }

    async def list_critiques(self, run_id: str) -> dict[str, Any]:
        rows = await self._repo.list_critiques(run_id)
        return {"runId": run_id, "items": [self._project_critique(r) for r in rows], "total": len(rows)}

    async def create_critique(self, run_id: str, actor_id: str | None, req: CreateCritiqueRequest) -> dict[str, Any]:
        payload = {
            "scope": req.scope,
            "verdict": req.verdict,
            "severity": req.severity,
            "status": "open",
            "source": req.source,
            "summary": req.summary.strip(),
            "findings": deepcopy(req.findings),
            "note": "",
        }
        stored = await self._repo.create_critique(req.critiqueId.strip(), run_id, actor_id, payload)
        return {"critique": self._project_critique(stored)}

    async def get_critique(self, critique_id: str) -> dict[str, Any]:
        row = await self._repo.get_critique(critique_id)
        if row is None:
            raise ApiError(404, "RUN_CRITIQUE_NOT_FOUND", "质检意见不存在")
        return {"critique": self._project_critique(row)}

    async def update_critique(self, critique_id: str, req: UpdateCritiqueRequest) -> dict[str, Any]:
        stored = await self._repo.update_critique(
            critique_id,
            req.revision,
            {"status": req.status, "note": req.note},
        )
        return {"critique": self._project_critique(stored)}
