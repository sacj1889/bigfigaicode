"""SDLC Phase State Machine and durable compacted state persistence."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, IntEnum
import json
from pathlib import Path
from typing import Any


class SDLCPhase(IntEnum):
    """Full 11-phase SDLC pipeline plus initial Project Setup (Phase 0)."""

    PROJECT_SETUP = 0
    SCOPE_AND_CONSTRAINTS = 1
    HLD_AND_REVIEW = 2
    LLD_AND_REVIEW = 3
    STRUCTURE_AND_TDD_TESTS = 4
    PARALLEL_TDD_AND_PEER_REVIEW = 5
    CREDENTIALS_GATE = 6
    INTEGRATION_TESTING = 7
    DEPLOY_PLAN_AND_TESTS = 8
    TARGET_ACCESS_AND_CICD = 9
    PROD_VERIFICATION_AND_MONITORS = 10
    CHANGE_REQUESTS = 11

    @property
    def label(self) -> str:
        labels = {
            0: "0 - Project Setup",
            1: "1 - Scope & Constraints",
            2: "2 - HLD + Review",
            3: "3 - LLD + Review",
            4: "4 - Structure & TDD Tests",
            5: "5 - Parallel TDD & Peer Review",
            6: "6 - Credentials Gate",
            7: "7 - Integration Testing",
            8: "8 - Deploy Plan & Tests",
            9: "9 - Target Access & CI/CD",
            10: "10 - Prod Verification & Monitors",
            11: "11 - Change Requests",
        }
        return labels[int(self)]


class GateName(str, Enum):
    """Human/contract approval gates across the SDLC pipeline."""

    SCOPE_SIGN_OFF = "scope_sign_off"
    HLD_APPROVAL = "hld_approval"
    LLD_CONTRACT_LOCK = "lld_contract_lock"
    TESTS_APPROVAL = "tests_approval"
    CREDENTIALS_GATE = "credentials_gate"
    DEPLOY_PLAN_APPROVAL = "deploy_plan_approval"


GATE_DESCRIPTIONS: dict[GateName, str] = {
    GateName.SCOPE_SIGN_OFF: "Scope & constraints sign-off (`docs/00-scope.md`, `docs/01-constraints.md`)",
    GateName.HLD_APPROVAL: "HLD approval (`docs/02-HLD.md`)",
    GateName.LLD_CONTRACT_LOCK: "LLD & contract lock (`docs/03-LLD.md`, `contracts/`)",
    GateName.TESTS_APPROVAL: "TDD test suite approval (`tests/unit/*`, `tests/integration/*`)",
    GateName.CREDENTIALS_GATE: "Credentials gate cleared (`auth-required`)",
    GateName.DEPLOY_PLAN_APPROVAL: "Deployment plan approval (`docs/04-deployment-plan.md`)",
}

PHASE_REQUIRED_GATES: dict[SDLCPhase, set[GateName]] = {
    SDLCPhase.HLD_AND_REVIEW: {GateName.SCOPE_SIGN_OFF},
    SDLCPhase.LLD_AND_REVIEW: {GateName.SCOPE_SIGN_OFF, GateName.HLD_APPROVAL},
    SDLCPhase.STRUCTURE_AND_TDD_TESTS: {
        GateName.SCOPE_SIGN_OFF,
        GateName.HLD_APPROVAL,
        GateName.LLD_CONTRACT_LOCK,
    },
    SDLCPhase.PARALLEL_TDD_AND_PEER_REVIEW: {
        GateName.SCOPE_SIGN_OFF,
        GateName.HLD_APPROVAL,
        GateName.LLD_CONTRACT_LOCK,
        GateName.TESTS_APPROVAL,
    },
    SDLCPhase.INTEGRATION_TESTING: {GateName.CREDENTIALS_GATE},
    SDLCPhase.TARGET_ACCESS_AND_CICD: {GateName.CREDENTIALS_GATE, GateName.DEPLOY_PLAN_APPROVAL},
}


class GateViolationError(RuntimeError):
    """Raised when attempting to enter an SDLC phase without clearing required gates."""


@dataclass
class SDLCState:
    """Compacted SDLC truth persisted to `.sdlc/state.json` and rendered to `docs/STATE.md`."""

    phase: SDLCPhase = SDLCPhase.PROJECT_SETUP
    active_branch: str = "main"
    approved_artifacts: list[str] = field(default_factory=list)
    approved_gates: list[str] = field(default_factory=list)
    known_decisions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "phase": int(self.phase),
            "active_branch": self.active_branch,
            "approved_artifacts": list(self.approved_artifacts),
            "approved_gates": list(self.approved_gates),
            "known_decisions": list(self.known_decisions),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SDLCState:
        return cls(
            phase=SDLCPhase(int(raw.get("phase", 0))),
            active_branch=str(raw.get("active_branch", "main")),
            approved_artifacts=list(raw.get("approved_artifacts", [])),
            approved_gates=list(raw.get("approved_gates", [])),
            known_decisions=list(raw.get("known_decisions", [])),
        )


class SDLCStateMachine:
    """Deterministic control-plane state machine for phases, gates, and STATE.md sync."""

    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = workspace_root
        self.state_json_path = workspace_root / ".sdlc" / "state.json"
        self.state_md_path = workspace_root / "docs" / "STATE.md"
        self.state = self._load_or_init()

    def _load_or_init(self) -> SDLCState:
        if self.state_json_path.exists():
            raw = json.loads(self.state_json_path.read_text(encoding="utf-8"))
            return SDLCState.from_dict(raw)
        return SDLCState()

    def save(self, sync_markdown: bool = True) -> None:
        """Persist state JSON and optionally render `docs/STATE.md`."""
        self.state_json_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_json_path.write_text(json.dumps(self.state.to_dict(), indent=2), encoding="utf-8")
        if sync_markdown:
            self.state_md_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_md_path.write_text(self.render_state_markdown(), encoding="utf-8")

    def approve_gate(self, gate: GateName, artifact_paths: list[str] | None = None) -> None:
        """Mark a human/contract gate approved and register approved artifacts."""
        if gate.value not in self.state.approved_gates:
            self.state.approved_gates.append(gate.value)
        for path in artifact_paths or []:
            if path not in self.state.approved_artifacts:
                self.state.approved_artifacts.append(path)
        self.save()

    def record_decision(self, decision: str) -> None:
        """Append a compacted ADR or architectural decision summary."""
        if decision not in self.state.known_decisions:
            self.state.known_decisions.append(decision)
        self.save()

    def advance_phase(self, target_phase: SDLCPhase) -> None:
        """Transition to `target_phase` after verifying all required prerequisite gates."""
        required = PHASE_REQUIRED_GATES.get(target_phase, set())
        missing = [g.value for g in required if g.value not in self.state.approved_gates]
        if missing:
            raise GateViolationError(
                f"Cannot enter {target_phase.label}; missing gates: {', '.join(missing)}"
            )
        self.state.phase = target_phase
        self.save()

    def render_state_markdown(self) -> str:
        """Render the compacted `docs/STATE.md` source of truth."""
        approved_list = (
            "\n".join(f"  - `{item}`" for item in self.state.approved_artifacts)
            if self.state.approved_artifacts
            else " None yet"
        )
        artifacts_line = f"\n{approved_list}" if self.state.approved_artifacts else " None yet"

        gate_lines = []
        for gate in GateName:
            mark = "x" if gate.value in self.state.approved_gates else " "
            gate_lines.append(f"  - [{mark}] {GATE_DESCRIPTIONS[gate]}")

        if self.state.known_decisions:
            decisions_block = "\n" + "\n".join(f"  - {d}" for d in self.state.known_decisions)
        else:
            decisions_block = " None yet"

        return (
            "# Project State (Compacted Truth)\n\n"
            "> This file is the single compacted source of truth passed to newly spawned ephemeral A2A agents "
            "alongside phase-specific slices. Update it at every SDLC phase boundary.\n\n"
            f"- **Current Phase:** `{self.state.phase.label}`\n"
            f"- **Active Branch:** `{self.state.active_branch}`\n"
            f"- **Approved Artifacts:**{artifacts_line}\n"
            "- **Pending Gates:**\n"
            + "\n".join(gate_lines)
            + f"\n- **Known Decisions (ADRs):**{decisions_block}\n"
        )
