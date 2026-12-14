"""Persistent FailureLedger classifying P0 stop-the-line, P1 auto-fix, and P2 batched notes."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import json
from pathlib import Path
from typing import Any

from src.shared.a2a_models import new_id, utc_now_iso


class FailureSeverity(str, Enum):
    """Severity classification controlling pause vs. auto-heal vs. stage-end batching."""

    P0_STOP_THE_LINE = "P0"
    P1_RECOVERABLE = "P1"
    P2_NON_BLOCKING = "P2"


@dataclass
class FailureRecord:
    """Single tracked failure, warning, or review finding."""

    failure_id: str
    severity: FailureSeverity
    stage_id: str
    source_handle: str
    summary: str
    log_uri: str | None = None
    resolved: bool = False
    resolution_note: str | None = None
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "failure_id": self.failure_id,
            "severity": self.severity.value,
            "stage_id": self.stage_id,
            "source_handle": self.source_handle,
            "summary": self.summary,
            "log_uri": self.log_uri,
            "resolved": self.resolved,
            "resolution_note": self.resolution_note,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> FailureRecord:
        return cls(
            failure_id=str(raw["failure_id"]),
            severity=FailureSeverity(raw["severity"]),
            stage_id=str(raw["stage_id"]),
            source_handle=str(raw["source_handle"]),
            summary=str(raw["summary"]),
            log_uri=raw.get("log_uri"),
            resolved=bool(raw.get("resolved", False)),
            resolution_note=raw.get("resolution_note"),
            created_at=str(raw.get("created_at", utc_now_iso())),
        )


class FailureLedger:
    """Tracks failures across stages in `.sdlc/failures.json`."""

    def __init__(self, workspace_root: Path) -> None:
        self.ledger_path = workspace_root / ".sdlc" / "failures.json"
        self._records: list[FailureRecord] = self._load()

    def _load(self) -> list[FailureRecord]:
        if not self.ledger_path.exists():
            return []
        raw = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        return [FailureRecord.from_dict(item) for item in raw]

    def _save(self) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        self.ledger_path.write_text(
            json.dumps([r.to_dict() for r in self._records], indent=2),
            encoding="utf-8",
        )

    def record(
        self,
        severity: FailureSeverity,
        stage_id: str,
        source_handle: str,
        summary: str,
        log_uri: str | None = None,
    ) -> FailureRecord:
        rec = FailureRecord(
            failure_id=new_id("fail"),
            severity=severity,
            stage_id=stage_id,
            source_handle=source_handle.lstrip("@"),
            summary=summary,
            log_uri=log_uri,
        )
        self._records.append(rec)
        self._save()
        return rec

    def resolve(self, failure_id: str, resolution_note: str) -> FailureRecord:
        for rec in self._records:
            if rec.failure_id == failure_id:
                rec.resolved = True
                rec.resolution_note = resolution_note
                self._save()
                return rec
        raise KeyError(f"Unknown failure_id: {failure_id}")

    def counts(self) -> dict[str, int]:
        return {
            "P0_open": sum(1 for r in self._records if r.severity == FailureSeverity.P0_STOP_THE_LINE and not r.resolved),
            "P1_open": sum(1 for r in self._records if r.severity == FailureSeverity.P1_RECOVERABLE and not r.resolved),
            "P1_resolved": sum(1 for r in self._records if r.severity == FailureSeverity.P1_RECOVERABLE and r.resolved),
            "P2_batched": sum(1 for r in self._records if r.severity == FailureSeverity.P2_NON_BLOCKING),
        }

    def stage_digest(self, stage_id: str) -> dict[str, list[dict[str, Any]]]:
        """Group stage findings into P0 blockers, auto-resolved P1s, and batched P2s."""
        stage_items = [r for r in self._records if r.stage_id == stage_id]
        return {
            "p0_blockers": [r.to_dict() for r in stage_items if r.severity == FailureSeverity.P0_STOP_THE_LINE and not r.resolved],
            "p1_auto_resolved": [r.to_dict() for r in stage_items if r.severity == FailureSeverity.P1_RECOVERABLE and r.resolved],
            "p2_non_blocking": [r.to_dict() for r in stage_items if r.severity == FailureSeverity.P2_NON_BLOCKING],
        }
