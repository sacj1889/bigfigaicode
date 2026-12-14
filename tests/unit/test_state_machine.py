"""Unit tests for SDLCStateMachine gate enforcement and STATE.md rendering."""

from pathlib import Path
import pytest

from src.orchestrator.state_machine import (
    GateName,
    GateViolationError,
    SDLCPhase,
    SDLCStateMachine,
)


def test_gate_enforcement_blocks_unapproved_phase_transition(tmp_path: Path) -> None:
    sm = SDLCStateMachine(tmp_path)
    with pytest.raises(GateViolationError):
        sm.advance_phase(SDLCPhase.HLD_AND_REVIEW)

    sm.approve_gate(GateName.SCOPE_SIGN_OFF, ["docs/00-scope.md"])
    sm.advance_phase(SDLCPhase.HLD_AND_REVIEW)
    assert sm.state.phase == SDLCPhase.HLD_AND_REVIEW

    rendered = (tmp_path / "docs" / "STATE.md").read_text(encoding="utf-8")
    assert "2 - HLD + Review" in rendered
    assert "[x] Scope & constraints sign-off" in rendered
    assert "[ ] HLD approval" in rendered
