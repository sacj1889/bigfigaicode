"""Deterministic ContextGuard decision engine for when to compact vs. preserve context."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from src.shared.context_models import TokenBudget


class CompactionAction(str, Enum):
    """Actions returned by ContextGuard."""

    NONE = "none"
    REF_IFY_OUTPUT = "ref_ify_output"
    DEFER = "defer"
    CHECKPOINT_AND_RESPAWN = "checkpoint_and_respawn"
    PHASE_COMPACT_AND_SHUTDOWN = "phase_compact_and_shutdown"


@dataclass(frozen=True)
class CompactionPolicy:
    """Configurable thresholds matching `docs/01-constraints.md`."""

    soft_budget_ratio: float = 0.65
    hard_budget_ratio: float = 0.80
    max_uncompacted_review_rounds: int = 2
    max_uncompacted_tdd_retries: int = 3
    max_inline_bytes: int = 8192
    max_inline_lines: int = 120


@dataclass
class ContextSignals:
    """Runtime telemetry evaluated by ContextGuard on every turn/tool boundary."""

    token_budget: TokenBudget
    is_phase_boundary: bool = False
    review_round: int = 0
    tdd_retry_count: int = 0
    in_active_tdd_loop: bool = False
    has_uncommitted_edit: bool = False
    awaiting_human_gate: bool = False
    pending_output_bytes: int = 0
    pending_output_lines: int = 0


@dataclass(frozen=True)
class CompactionDecision:
    """Explicit decision with machine-actionable enum and human-readable rationale."""

    action: CompactionAction
    reason: str
    utilization: float


class ContextGuard:
    """Control-plane policy engine deciding *when* to compact and *when not* to compact."""

    def __init__(self, policy: CompactionPolicy | None = None) -> None:
        self.policy = policy or CompactionPolicy()

    def evaluate(self, signals: ContextSignals) -> CompactionDecision:
        """Evaluate live agent telemetry and return a deterministic CompactionDecision."""
        util = signals.token_budget.utilization

        # Oversized single tool output is always ref-ified before prompt insertion,
        # even during active TDD loops or pending gates, to prevent immediate overflow.
        if (
            signals.pending_output_bytes > self.policy.max_inline_bytes
            or signals.pending_output_lines > self.policy.max_inline_lines
        ):
            return CompactionDecision(
                action=CompactionAction.REF_IFY_OUTPUT,
                reason=(
                    f"Tool output ({signals.pending_output_bytes}B / {signals.pending_output_lines}L) "
                    "exceeds inline limits; archive and pass FilePart URI."
                ),
                utilization=util,
            )

        # Defer compaction mid-patch or while awaiting a human gate response unless
        # we have hit the hard safety ceiling without uncommitted edits.
        if signals.has_uncommitted_edit:
            return CompactionDecision(
                action=CompactionAction.DEFER,
                reason="Deferring compaction while agent holds uncommitted partial edits.",
                utilization=util,
            )

        if signals.awaiting_human_gate and util < self.policy.hard_budget_ratio:
            return CompactionDecision(
                action=CompactionAction.DEFER,
                reason="Deferring compaction while Task is paused at input-required/auth-required gate.",
                utilization=util,
            )

        if signals.is_phase_boundary:
            return CompactionDecision(
                action=CompactionAction.PHASE_COMPACT_AND_SHUTDOWN,
                reason="Phase boundary reached; archive transcript, update STATE.md/ADRs, and shut down workers.",
                utilization=util,
            )

        if util >= self.policy.hard_budget_ratio:
            return CompactionDecision(
                action=CompactionAction.CHECKPOINT_AND_RESPAWN,
                reason=f"Token budget at {util:.0%} (>= hard ceiling {self.policy.hard_budget_ratio:.0%}).",
                utilization=util,
            )

        if util >= self.policy.soft_budget_ratio:
            return CompactionDecision(
                action=CompactionAction.CHECKPOINT_AND_RESPAWN,
                reason=f"Token budget at {util:.0%} (>= soft threshold {self.policy.soft_budget_ratio:.0%}).",
                utilization=util,
            )

        if signals.review_round >= self.policy.max_uncompacted_review_rounds:
            return CompactionDecision(
                action=CompactionAction.CHECKPOINT_AND_RESPAWN,
                reason=f"Review round {signals.review_round} reached compaction threshold.",
                utilization=util,
            )

        if signals.tdd_retry_count >= self.policy.max_uncompacted_tdd_retries:
            return CompactionDecision(
                action=CompactionAction.CHECKPOINT_AND_RESPAWN,
                reason=f"TDD retry count ({signals.tdd_retry_count}) reached compaction threshold.",
                utilization=util,
            )

        if signals.in_active_tdd_loop:
            return CompactionDecision(
                action=CompactionAction.NONE,
                reason="Active same-module TDD loop below thresholds; keep raw stack trace and diffs verbatim.",
                utilization=util,
            )

        return CompactionDecision(
            action=CompactionAction.NONE,
            reason="Context usage within safe bounds.",
            utilization=util,
        )
