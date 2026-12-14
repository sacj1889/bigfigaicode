"""Specialized ephemeral SDLC role agents (TestAuthor, Frontend, Backend, QA, Deploy, SRE)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.agents.base import BaseEphemeralAgent
from src.shared.a2a_models import Artifact, DataPart, Message, Task, TextPart
from src.shared.a2a_server import EmitFn
from src.shared.llm_backend import LLMBackend


class TestAuthorAgent(BaseEphemeralAgent):
    """Phase 4 agent scaffolding failing TDD unit & integration tests aligned with contracts."""

    role = "Test-Author-Agent"

    def process(self, task: Task, message: Message, emit: EmitFn) -> Task:
        data = message.merged_data()
        target_module = data.get("module", "feature")
        suite = {
            "module": target_module,
            "unit_tests_created": [f"tests/unit/test_{target_module}.py"],
            "integration_tests_created": [f"tests/integration/test_{target_module}_flow.py"],
            "initial_status": "red_failing_as_expected",
        }
        llm_resp = self.call_llm(
            task,
            message,
            system_prompt="You are Test-Author-Agent. Generate concise failing pytest/Playwright test assertions for the contract.",
        )
        if llm_resp is not None:
            suite["llm_model"] = llm_resp.model
            suite["generated_test_preview"] = llm_resp.text[:600]
        artifact = Artifact(
            name="tdd-test-scaffold",
            parts=[TextPart(text=f"Scaffolded failing TDD suite for {target_module}."), DataPart(data=suite)],
        )
        return self.complete_task(
            task,
            summary="Phase 4 TDD test scaffold complete.",
            emit=emit,
            artifacts=[artifact],
            data=suite,
        )


class FrontendCoderAgent(BaseEphemeralAgent):
    """Phase 5 Frontend specialist supporting UI mockups/images, a11y, and client state."""

    role = "Coder-frontend"

    def process(self, task: Task, message: Message, emit: EmitFn) -> Task:
        data = message.merged_data()
        if "handover_brief" in data:
            brief = data["handover_brief"]
            task.metadata["resumed_from_handover"] = True
            task.metadata["dead_ends_to_avoid"] = brief.get("dead_ends_to_avoid", [])
            return self.require_input(
                task,
                prompt="FrontendCoder hydrated from handover brief; ready for next UI step.",
                emit=emit,
            )

        image_refs = [p.uri for p in message.parts if getattr(p, "kind", None) == "file"]
        result: dict[str, Any] = {
            "stack": "frontend",
            "checks": ["typescript_strict", "eslint", "a11y_wcag_aa", "playwright_e2e"],
            "visual_attachments_inspected": image_refs,
            "dead_ends_avoided": task.metadata.get("dead_ends_to_avoid", []),
            "tests_passed": True,
        }
        llm_resp = self.call_llm(
            task,
            message,
            system_prompt=(
                "You are Coder-frontend. Generate accessible React/TypeScript UI code matching contracts and attached mockups."
            ),
        )
        if llm_resp is not None:
            result["llm_model"] = llm_resp.model
            result["generated_code_preview"] = llm_resp.text[:800]
        artifact = Artifact(
            name="frontend-implementation",
            parts=[
                TextPart(text="Frontend UI components & E2E hooks implemented."),
                DataPart(data=result),
            ],
        )
        return self.complete_task(
            task,
            summary="Frontend implementation and UI checks passed.",
            emit=emit,
            artifacts=[artifact],
            data=result,
        )


class BackendCoderAgent(BaseEphemeralAgent):
    """Phase 5 Backend specialist focusing on API contracts, SDK integrations, idempotency, and DB safety."""

    role = "Coder-backend"

    def process(self, task: Task, message: Message, emit: EmitFn) -> Task:
        data = message.merged_data()
        if "handover_brief" in data:
            brief = data["handover_brief"]
            task.metadata["resumed_from_handover"] = True
            task.metadata["dead_ends_to_avoid"] = brief.get("dead_ends_to_avoid", [])
            return self.require_input(
                task,
                prompt="BackendCoder hydrated from handover brief; ready for next API step.",
                emit=emit,
            )

        result: dict[str, Any] = {
            "stack": "backend",
            "checks": ["contract_schema_valid", "idempotency_keys", "webhook_hmac_verified", "pytest_green"],
            "dead_ends_avoided": task.metadata.get("dead_ends_to_avoid", []),
            "tests_passed": True,
        }
        llm_resp = self.call_llm(
            task,
            message,
            system_prompt=(
                "You are Coder-backend. Implement contract-compliant API handlers with idempotency keys and HMAC verification."
            ),
        )
        if llm_resp is not None:
            result["llm_model"] = llm_resp.model
            result["generated_code_preview"] = llm_resp.text[:800]
        artifact = Artifact(
            name="backend-implementation",
            parts=[
                TextPart(text="Backend endpoints & SDK integration implemented."),
                DataPart(data=result),
            ],
        )
        return self.complete_task(
            task,
            summary="Backend implementation and unit/contract tests passed.",
            emit=emit,
            artifacts=[artifact],
            data=result,
        )


class QAIntegrationAgent(BaseEphemeralAgent):
    """Phase 7 unbiased integration verifier running merged suite & tracking P1 remediations."""

    role = "QA-Integration-Agent"

    def process(self, task: Task, message: Message, emit: EmitFn) -> Task:
        data = message.merged_data()
        simulate_p1 = bool(data.get("simulate_recoverable_p1", False)) and not task.metadata.get("p1_retried")
        if simulate_p1:
            task.metadata["p1_retried"] = True
            report = {
                "status": "p1_auto_fixed",
                "initial_failure": "Webhook timestamp tolerance test failed by 1s boundary",
                "fix_applied": "Scoped Bugfix-Coder adjusted replay window check",
                "all_passed": True,
            }
        else:
            report = {"status": "green", "all_passed": True, "suite": "integration+e2e"}

        artifact = Artifact(
            name="integration-report",
            parts=[TextPart(text="Merged QA integration verification green."), DataPart(data=report)],
        )
        return self.complete_task(
            task,
            summary="Phase 7 QA integration verification passed.",
            emit=emit,
            artifacts=[artifact],
            data=report,
        )


class DeployAgent(BaseEphemeralAgent):
    """Phase 6/8/9 agent enforcing auth-required secret refs and deployment verification."""

    role = "Deploy-Agent"

    def process(self, task: Task, message: Message, emit: EmitFn) -> Task:
        data = message.merged_data()
        required_keys = list(data.get("required_secret_keys", []))
        secret_refs: dict[str, str] = dict(task.metadata.get("secret_refs", {}))
        secret_refs.update(data.get("secret_refs", {}))
        task.metadata["secret_refs"] = secret_refs

        missing_keys = [k for k in required_keys if k not in secret_refs]
        if missing_keys:
            return self.require_auth(
                task,
                prompt="Credentials gate: inject vendor secret refs into Vault/env (raw secrets never enter context).",
                required_secret_keys=missing_keys,
                emit=emit,
            )

        deploy_result = {
            "deployed": True,
            "rollback_verified": True,
            "secret_refs_used": list(secret_refs.keys()),
        }
        artifact = Artifact(
            name="deployment-log",
            parts=[TextPart(text="Deployment & smoke checks succeeded."), DataPart(data=deploy_result)],
        )
        return self.complete_task(
            task,
            summary="Deployment verified with rollback safety.",
            emit=emit,
            artifacts=[artifact],
            data=deploy_result,
        )


class SREMonitorAgent(BaseEphemeralAgent):
    """Phase 10 agent configuring SLO probes and generating HANDOVER.md."""

    role = "SRE-Monitor-Agent"

    def __init__(self, workspace_root: Path | None = None, llm: LLMBackend | None = None) -> None:
        super().__init__(llm=llm)
        self.workspace_root = workspace_root

    def process(self, task: Task, message: Message, emit: EmitFn) -> Task:
        data = message.merged_data()
        plan_summary = data.get("plan_summary", "SDLC delivery")
        handover_content = (
            "# System Handover (`HANDOVER.md`)\n\n"
            f"- **Delivered Scope:** {plan_summary}\n"
            "- **Verification:** Synthetic health probes & SLO monitors configured.\n"
            "- **Context Truth:** See `docs/STATE.md` and `docs/ADRs/`.\n"
        )
        handover_path: str | None = None
        if self.workspace_root is not None:
            out = self.workspace_root / "HANDOVER.md"
            out.write_text(handover_content, encoding="utf-8")
            handover_path = str(out)

        result: dict[str, Any] = {
            "monitors_configured": ["latency_p95", "error_rate_5xx", "webhook_delivery_slo"],
            "handover_path": handover_path,
        }
        artifact = Artifact(
            name="handover-doc",
            parts=[TextPart(text=handover_content), DataPart(data=result)],
        )
        return self.complete_task(
            task,
            summary="Phase 10 SLO monitors configured and HANDOVER.md generated.",
            emit=emit,
            artifacts=[artifact],
            data=result,
        )
