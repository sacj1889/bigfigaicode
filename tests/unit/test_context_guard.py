"""Unit tests for deterministic ContextGuard compaction policy."""

from src.orchestrator.context_guard import (
    CompactionAction,
    ContextGuard,
    ContextSignals,
)
from src.shared.context_models import TokenBudget


def test_phase_boundary_triggers_phase_compact_and_shutdown() -> None:
    guard = ContextGuard()
    decision = guard.evaluate(
        ContextSignals(
            token_budget=TokenBudget(used_tokens=10_000, context_limit=128_000),
            is_phase_boundary=True,
        )
    )
    assert decision.action == CompactionAction.PHASE_COMPACT_AND_SHUTDOWN


def test_soft_and_hard_budget_thresholds_trigger_checkpoint_and_respawn() -> None:
    guard = ContextGuard()

    soft = guard.evaluate(
        ContextSignals(token_budget=TokenBudget(used_tokens=65_000, context_limit=100_000))
    )
    assert soft.action == CompactionAction.CHECKPOINT_AND_RESPAWN

    hard = guard.evaluate(
        ContextSignals(token_budget=TokenBudget(used_tokens=85_000, context_limit=100_000))
    )
    assert hard.action == CompactionAction.CHECKPOINT_AND_RESPAWN


def test_active_tdd_loop_below_threshold_does_not_compact() -> None:
    guard = ContextGuard()
    decision = guard.evaluate(
        ContextSignals(
            token_budget=TokenBudget(used_tokens=30_000, context_limit=100_000),
            in_active_tdd_loop=True,
            tdd_retry_count=2,
        )
    )
    assert decision.action == CompactionAction.NONE


def test_excessive_tdd_retries_and_review_rounds_trigger_checkpoint() -> None:
    guard = ContextGuard()

    tdd = guard.evaluate(
        ContextSignals(
            token_budget=TokenBudget(used_tokens=30_000, context_limit=100_000),
            in_active_tdd_loop=True,
            tdd_retry_count=3,
        )
    )
    assert tdd.action == CompactionAction.CHECKPOINT_AND_RESPAWN

    review = guard.evaluate(
        ContextSignals(
            token_budget=TokenBudget(used_tokens=20_000, context_limit=100_000),
            review_round=2,
        )
    )
    assert review.action == CompactionAction.CHECKPOINT_AND_RESPAWN


def test_uncommitted_edit_and_human_gate_defer_compaction() -> None:
    guard = ContextGuard()

    mid_edit = guard.evaluate(
        ContextSignals(
            token_budget=TokenBudget(used_tokens=75_000, context_limit=100_000),
            has_uncommitted_edit=True,
        )
    )
    assert mid_edit.action == CompactionAction.DEFER

    awaiting_gate = guard.evaluate(
        ContextSignals(
            token_budget=TokenBudget(used_tokens=70_000, context_limit=100_000),
            awaiting_human_gate=True,
        )
    )
    assert awaiting_gate.action == CompactionAction.DEFER


def test_oversized_mcp_output_is_ref_ified_immediately() -> None:
    guard = ContextGuard()
    decision = guard.evaluate(
        ContextSignals(
            token_budget=TokenBudget(used_tokens=10_000, context_limit=100_000),
            in_active_tdd_loop=True,
            pending_output_lines=250,
            pending_output_bytes=16_000,
        )
    )
    assert decision.action == CompactionAction.REF_IFY_OUTPUT
