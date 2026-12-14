"""Context management schemas, token telemetry, and contract validation helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Literal

import jsonschema

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMAS_DIR = REPO_ROOT / "contracts" / "schemas"


def validate_against_schema(payload: dict[str, Any], schema_filename: str) -> None:
    """Validate a dictionary payload against a JSON Schema in `contracts/schemas/`."""
    schema_path = SCHEMAS_DIR / schema_filename
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.validate(instance=payload, schema=schema)


@dataclass
class TokenBudget:
    """Token and loop telemetry tracked by the Orchestrator per active agent."""

    used_tokens: int
    context_limit: int

    @property
    def utilization(self) -> float:
        if self.context_limit <= 0:
            return 1.0
        return self.used_tokens / self.context_limit

    def add_usage(self, tokens: int) -> None:
        self.used_tokens = max(0, self.used_tokens + tokens)


@dataclass
class ContextRef:
    """Pass-by-reference pointer to a Git artifact, doc, or log slice."""

    uri: str
    kind: Literal["state", "constraints", "contract", "doc", "source", "test", "log", "adr"]
    commit_sha: str | None = None
    line_range: str | None = None
    summary: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "uri": self.uri,
            "kind": self.kind,
            "commit_sha": self.commit_sha,
            "line_range": self.line_range,
            "summary": self.summary,
        }


@dataclass
class ContextManifest:
    """Phase-sliced context manifest passed to freshly spawned ephemeral agents."""

    phase: int
    state_ref: ContextRef
    pinned_refs: list[ContextRef] = field(default_factory=list)
    task_refs: list[ContextRef] = field(default_factory=list)
    attachment_refs: list[dict[str, Any]] = field(default_factory=list)
    archive_ref: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "phase": self.phase,
            "state_ref": self.state_ref.to_dict(),
            "pinned_refs": [r.to_dict() for r in self.pinned_refs],
            "task_refs": [r.to_dict() for r in self.task_refs],
            "attachment_refs": list(self.attachment_refs),
            "archive_ref": self.archive_ref,
        }
        validate_against_schema(payload, "context-manifest.schema.json")
        return payload


@dataclass
class DeadEnd:
    """Negative knowledge preserved across Checkpoint-and-Respawn."""

    approach: str
    failure_reason: str

    def to_dict(self) -> dict[str, str]:
        return {"approach": self.approach, "failure_reason": self.failure_reason}


@dataclass
class HandoverBrief:
    """Structured handover brief emitted during mid-phase Checkpoint-and-Respawn."""

    role: str
    task_id: str
    context_id: str
    goal: str
    archive_uri: str
    handle: str | None = None
    worktree_path: str | None = None
    git_ref: str | None = None
    completed_subtasks: list[str] = field(default_factory=list)
    modified_files: list[str] = field(default_factory=list)
    attachment_refs: list[dict[str, Any]] = field(default_factory=list)
    current_blocker_uri: str | None = None
    dead_ends_to_avoid: list[DeadEnd] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "role": self.role,
            "handle": self.handle,
            "task_id": self.task_id,
            "context_id": self.context_id,
            "goal": self.goal,
            "worktree_path": self.worktree_path,
            "git_ref": self.git_ref,
            "completed_subtasks": list(self.completed_subtasks),
            "modified_files": list(self.modified_files),
            "attachment_refs": list(self.attachment_refs),
            "current_blocker_uri": self.current_blocker_uri,
            "dead_ends_to_avoid": [d.to_dict() for d in self.dead_ends_to_avoid],
            "archive_uri": self.archive_uri,
        }
        validate_against_schema(payload, "handover-brief.schema.json")
        return payload


@dataclass
class ReviewBlocker:
    """Actionable review blocker inside an A2AReviewVerdict."""

    location: str
    category: Literal[
        "correctness",
        "integrability",
        "maintainability",
        "extensibility",
        "scalability",
        "security",
        "test_coverage",
    ]
    issue: str
    suggested_fix: str

    def to_dict(self) -> dict[str, str]:
        return {
            "location": self.location,
            "category": self.category,
            "issue": self.issue,
            "suggested_fix": self.suggested_fix,
        }


@dataclass
class ReviewVerdict:
    """Structured Devil's Advocate verdict validated against review-verdict.schema.json."""

    verdict: Literal["approved", "changes_requested", "escalate_to_human"]
    round: int
    blockers: list[ReviewBlocker] = field(default_factory=list)
    non_blocking: list[str] = field(default_factory=list)
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "verdict": self.verdict,
            "round": self.round,
            "summary": self.summary,
            "blockers": [b.to_dict() for b in self.blockers],
            "non_blocking": list(self.non_blocking),
        }
        validate_against_schema(payload, "review-verdict.schema.json")
        return payload
