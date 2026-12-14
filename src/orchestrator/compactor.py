"""Two-stage Compactor: deterministic archival + semantic distillation via Compactor-Agent."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
import uuid

from src.orchestrator.state_machine import SDLCPhase, SDLCStateMachine
from src.shared.a2a_client import A2AClient
from src.shared.a2a_models import DataPart, Message, TextPart, utc_now_iso
from src.shared.context_models import ContextManifest, ContextRef, DeadEnd, HandoverBrief


class Compactor:
    """Executes Stage 1 archival and Stage 2 handover/phase distillation."""

    def __init__(self, workspace_root: Path, state_machine: SDLCStateMachine) -> None:
        self.workspace_root = workspace_root
        self.state_machine = state_machine
        self.archive_root = workspace_root / ".sdlc" / "archive"

    def archive_transcript(
        self,
        label: str,
        messages: list[Message],
        metadata: dict[str, Any] | None = None,
    ) -> Path:
        """Stage 1: Persist raw A2A messages and metadata to `.sdlc/archive/` as JSONL."""
        self.archive_root.mkdir(parents=True, exist_ok=True)
        safe_label = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in label)
        archive_path = self.archive_root / f"{safe_label}-{uuid.uuid4().hex[:8]}.jsonl"

        lines = [
            json.dumps(
                {
                    "type": "metadata",
                    "timestamp": utc_now_iso(),
                    "label": label,
                    "metadata": metadata or {},
                }
            )
        ]
        for msg in messages:
            lines.append(json.dumps({"type": "message", "message": msg.to_dict()}))

        archive_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return archive_path

    def build_context_manifest(
        self,
        phase: SDLCPhase,
        task_refs: list[ContextRef] | None = None,
        archive_ref: str | None = None,
    ) -> ContextManifest:
        """Build a schema-validated ContextManifest pinning STATE.md and 01-constraints.md."""
        state_ref = ContextRef(
            uri=(self.workspace_root / "docs" / "STATE.md").resolve().as_uri(),
            kind="state",
            summary="Compacted project state",
        )
        pinned = [
            ContextRef(
                uri=(self.workspace_root / "docs" / "01-constraints.md").resolve().as_uri(),
                kind="constraints",
                summary="Technical constraints and compaction thresholds",
            )
        ]
        return ContextManifest(
            phase=int(phase),
            state_ref=state_ref,
            pinned_refs=pinned,
            task_refs=list(task_refs or []),
            archive_ref=archive_ref,
        )

    def create_handover_brief(
        self,
        role: str,
        task_id: str,
        context_id: str,
        goal: str,
        history: list[Message],
        completed_subtasks: list[str],
        modified_files: list[str],
        dead_ends: list[DeadEnd],
        handle: str | None = None,
        attachment_refs: list[dict[str, Any]] | None = None,
        worktree_path: str | None = None,
        git_ref: str | None = None,
        current_blocker_uri: str | None = None,
        compactor_agent_url: str | None = None,
    ) -> HandoverBrief:
        """Archive bloated worker history and generate a validated HandoverBrief."""
        archive_path = self.archive_transcript(
            f"handover-{role}-{task_id}",
            history,
            metadata={"role": role, "handle": handle, "task_id": task_id, "context_id": context_id},
        )
        archive_uri = archive_path.resolve().as_uri()

        payload = {
            "action": "create_handover",
            "role": role,
            "handle": handle,
            "task_id": task_id,
            "context_id": context_id,
            "goal": goal,
            "worktree_path": worktree_path,
            "git_ref": git_ref,
            "completed_subtasks": completed_subtasks,
            "modified_files": modified_files,
            "attachment_refs": list(attachment_refs or []),
            "current_blocker_uri": current_blocker_uri,
            "dead_ends_to_avoid": [d.to_dict() for d in dead_ends],
            "archive_uri": archive_uri,
        }

        if compactor_agent_url:
            client = A2AClient(compactor_agent_url)
            task = client.send_message(
                Message(
                    role="user",
                    parts=[
                        TextPart(text="Distill handover brief for Checkpoint-and-Respawn."),
                        DataPart(data=payload),
                    ],
                )
            )
            if task.artifacts:
                data = task.artifacts[-1].parts[0].to_dict().get("data")  # type: ignore[union-attr]
                if isinstance(data, dict):
                    return HandoverBrief(
                        role=str(data["role"]),
                        handle=data.get("handle"),
                        task_id=str(data["task_id"]),
                        context_id=str(data["context_id"]),
                        goal=str(data["goal"]),
                        archive_uri=str(data["archive_uri"]),
                        worktree_path=data.get("worktree_path"),
                        git_ref=data.get("git_ref"),
                        completed_subtasks=list(data.get("completed_subtasks", [])),
                        modified_files=list(data.get("modified_files", [])),
                        attachment_refs=list(data.get("attachment_refs", [])),
                        current_blocker_uri=data.get("current_blocker_uri"),
                        dead_ends_to_avoid=[
                            DeadEnd(approach=d["approach"], failure_reason=d["failure_reason"])
                            for d in data.get("dead_ends_to_avoid", [])
                        ],
                    )

        brief = HandoverBrief(
            role=role,
            handle=handle,
            task_id=task_id,
            context_id=context_id,
            goal=goal,
            archive_uri=archive_uri,
            worktree_path=worktree_path,
            git_ref=git_ref,
            completed_subtasks=completed_subtasks,
            modified_files=modified_files,
            attachment_refs=list(attachment_refs or []),
            current_blocker_uri=current_blocker_uri,
            dead_ends_to_avoid=dead_ends,
        )
        brief.to_dict()  # validates against handover-brief.schema.json
        return brief

    def compact_phase(
        self,
        completed_phase: SDLCPhase,
        next_phase: SDLCPhase,
        messages: list[Message],
        decisions: list[str] | None = None,
        next_task_refs: list[ContextRef] | None = None,
        adr_title: str | None = None,
        adr_body: str | None = None,
    ) -> ContextManifest:
        """Archive phase history, record decisions/ADRs, and emit next phase's ContextManifest."""
        archive_path = self.archive_transcript(
            f"phase-{int(completed_phase)}",
            messages,
            metadata={"completed_phase": completed_phase.label, "next_phase": next_phase.label},
        )

        for decision in decisions or []:
            self.state_machine.record_decision(decision)

        if adr_title and adr_body:
            self._write_adr(adr_title, adr_body)

        self.state_machine.advance_phase(next_phase)
        return self.build_context_manifest(
            phase=next_phase,
            task_refs=next_task_refs,
            archive_ref=archive_path.resolve().as_uri(),
        )

    def _write_adr(self, title: str, body: str) -> Path:
        adr_dir = self.workspace_root / "docs" / "ADRs"
        adr_dir.mkdir(parents=True, exist_ok=True)
        existing = sorted(p for p in adr_dir.glob("ADR-*.md"))
        next_num = len(existing) + 1
        slug = "".join(ch.lower() if ch.isalnum() else "-" for ch in title).strip("-")
        adr_path = adr_dir / f"ADR-{next_num:04d}-{slug[:40]}.md"
        adr_path.write_text(f"# ADR-{next_num:04d}: {title}\n\n{body.strip()}\n", encoding="utf-8")
        return adr_path
