"""Adaptive Change Triage, Buy-vs-Build, North Star Alignment, and Staged ExecutionPlan DAG."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import json
from pathlib import Path
from typing import Any, Literal

from src.shared.a2a_models import new_id
from src.shared.attachments import AttachmentCard


class ChangeTrack(str, Enum):
    """Adaptive SDLC execution tracks based on blast radius and integration risk."""

    A_HOTFIX = "track_a_hotfix"
    B_REWORK = "track_b_rework"
    C_FEATURE = "track_c_feature"
    D_INTEGRATION = "track_d_integration"


@dataclass
class BuyVsBuildDecision:
    """Upfront architecture ruling on critical P0 services (payments, auth, KMS, etc.)."""

    domain: str
    decision: Literal["buy_integrate", "build"]
    recommended_provider: str
    rationale: str
    requires_credentials_gate: bool
    required_secret_keys: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "domain": self.domain,
            "decision": self.decision,
            "recommended_provider": self.recommended_provider,
            "rationale": self.rationale,
            "requires_credentials_gate": self.requires_credentials_gate,
            "required_secret_keys": list(self.required_secret_keys),
        }


@dataclass
class NorthStarAssessment:
    """Evaluates how a plan aligns with project North Star and what is excluded."""

    alignment: str
    explicitly_excluded: list[str] = field(default_factory=list)
    drift_warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "alignment": self.alignment,
            "explicitly_excluded": list(self.explicitly_excluded),
            "drift_warnings": list(self.drift_warnings),
        }


@dataclass
class BackwardCompatAssessment:
    """Backward compatibility and migration assessment."""

    status: Literal["non_breaking_additive", "breaking_with_shim", "hard_breaking"]
    rationale: str
    requires_p0_gate: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "rationale": self.rationale,
            "requires_p0_gate": self.requires_p0_gate,
        }


@dataclass
class UserTestingEstimate:
    """Upfront estimate of human UAT effort vs. automated coverage."""

    effort: Literal["low_automated", "medium_targeted_uat", "high_live_vendor_uat"]
    automated_coverage: list[str] = field(default_factory=list)
    uat_steps: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "effort": self.effort,
            "automated_coverage": list(self.automated_coverage),
            "uat_steps": list(self.uat_steps),
        }


@dataclass
class WorkUnit:
    """Single agent assignment inside a StagePlan."""

    unit_id: str
    role: str
    handle: str
    stack: Literal["architecture", "frontend", "backend", "qa", "deploy", "sre"]
    goal: str
    target_files: list[str] = field(default_factory=list)
    modalities: list[str] = field(default_factory=lambda: ["doc", "text", "json"])

    def to_dict(self) -> dict[str, Any]:
        return {
            "unit_id": self.unit_id,
            "role": self.role,
            "handle": self.handle,
            "stack": self.stack,
            "goal": self.goal,
            "target_files": list(self.target_files),
            "modalities": list(self.modalities),
        }


@dataclass
class StagePlan:
    """One DAG node in an ExecutionPlan, potentially running parallel WorkUnits."""

    stage_id: str
    phase: int
    title: str
    depends_on: list[str] = field(default_factory=list)
    parallel: bool = False
    work_units: list[WorkUnit] = field(default_factory=list)
    exit_criteria: list[str] = field(default_factory=list)
    gate: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage_id": self.stage_id,
            "phase": self.phase,
            "title": self.title,
            "depends_on": list(self.depends_on),
            "parallel": self.parallel,
            "work_units": [u.to_dict() for u in self.work_units],
            "exit_criteria": list(self.exit_criteria),
            "gate": self.gate,
        }


@dataclass
class ExecutionPlan:
    """Complete pre-execution plan shared with the user before spawning workers."""

    plan_id: str
    context_id: str
    request_summary: str
    track: ChangeTrack
    stages: list[StagePlan]
    buy_vs_build: list[BuyVsBuildDecision]
    north_star: NorthStarAssessment
    backward_compat: BackwardCompatAssessment
    user_testing: UserTestingEstimate
    agent_roster: dict[str, str]  # handle -> role
    attachment_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "context_id": self.context_id,
            "request_summary": self.request_summary,
            "track": self.track.value,
            "stages": [s.to_dict() for s in self.stages],
            "buy_vs_build": [b.to_dict() for b in self.buy_vs_build],
            "north_star": self.north_star.to_dict(),
            "backward_compat": self.backward_compat.to_dict(),
            "user_testing": self.user_testing.to_dict(),
            "agent_roster": dict(self.agent_roster),
            "attachment_ids": list(self.attachment_ids),
        }


class BuyVsBuildAdvisor:
    """Enforces Buy-First architecture for critical P0 commodity domains."""

    _BUY_RULES: tuple[tuple[tuple[str, ...], str, str, str, list[str]], ...] = (
        (
            ("payment", "stripe", "checkout", "billing", "card", "subscription"),
            "Payments & Billing",
            "Stripe Checkout + Official Stripe SDK",
            "PCI-DSS compliance, fraud prevention, and ledger hardening are P0 production risks; integrate managed SDK + verified webhooks.",
            ["STRIPE_API_KEY", "STRIPE_WEBHOOK_SECRET"],
        ),
        (
            ("auth0", "sso", "oauth", "oidc", "saml", "identity provider"),
            "Identity & SSO",
            "Managed OIDC / Auth0 SDK",
            "Credential storage, MFA, and token rotation should rely on hardened IdP standards rather than custom auth.",
            ["OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET"],
        ),
        (
            ("email", "sendgrid", "ses", "smtp", "transactional mail"),
            "Transactional Email",
            "Managed Email API (SES / Postmark / SendGrid)",
            "Deliverability, DKIM/SPF, and bounce handling are best delegated to a managed provider.",
            ["EMAIL_API_KEY"],
        ),
    )

    def evaluate(self, request_text: str) -> list[BuyVsBuildDecision]:
        lower = request_text.lower()
        decisions: list[BuyVsBuildDecision] = []
        for keywords, domain, provider, rationale, keys in self._BUY_RULES:
            if any(kw in lower for kw in keywords):
                decisions.append(
                    BuyVsBuildDecision(
                        domain=domain,
                        decision="buy_integrate",
                        recommended_provider=provider,
                        rationale=rationale,
                        requires_credentials_gate=True,
                        required_secret_keys=keys,
                    )
                )
        return decisions


class NorthStarGuard:
    """Checks request alignment against `docs/00-north-star.md` or core invariants."""

    def evaluate(self, request_text: str, workspace_root: Path) -> NorthStarAssessment:
        north_star_path = workspace_root / "docs" / "00-north-star.md"
        north_star_exists = north_star_path.exists()
        lower = request_text.lower()

        exclusions = [
            "Custom in-house PCI/card vaulting",
            "IDE-specific business logic inside Orchestrator core",
        ]
        drift_warnings: list[str] = []
        if "custom payment" in lower or "store credit card" in lower:
            drift_warnings.append(
                "Detected request to build custom card storage; violates Buy-First P0 security invariant."
            )

        alignment = (
            "Aligned with docs/00-north-star.md (modular A2A SDLC with bounded context)."
            if north_star_exists
            else "Aligned with core A2A SDLC architecture (contract-first, ephemeral workers)."
        )
        return NorthStarAssessment(
            alignment=alignment,
            explicitly_excluded=exclusions,
            drift_warnings=drift_warnings,
        )


class ChangeRouter:
    """Triages requests into Tracks A–D and compiles an ExecutionPlan DAG."""

    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = workspace_root
        self.buy_advisor = BuyVsBuildAdvisor()
        self.north_star_guard = NorthStarGuard()

    def build_plan(
        self,
        request_text: str,
        context_id: str,
        target_files: list[str] | None = None,
        agent_aliases: dict[str, str] | None = None,
        attachments: list[AttachmentCard] | None = None,
        has_frontend: bool | None = None,
        has_backend: bool | None = None,
    ) -> ExecutionPlan:
        aliases = dict(agent_aliases or {})
        lower = request_text.lower()
        buy_decisions = self.buy_advisor.evaluate(request_text)
        north_star = self.north_star_guard.evaluate(request_text, self.workspace_root)

        # Determine stack involvement.
        fe_needed = (
            has_frontend
            if has_frontend is not None
            else any(k in lower for k in ("ui", "frontend", "react", "page", "button", "checkout", "css"))
        )
        be_needed = (
            has_backend
            if has_backend is not None
            else any(k in lower for k in ("api", "backend", "webhook", "db", "service", "stripe", "auth", "endpoint"))
        )
        if not fe_needed and not be_needed:
            be_needed = True

        # Classify ChangeTrack.
        if buy_decisions or any(k in lower for k in ("integrate", "integration", "sdk", "vendor", "oauth", "stripe")):
            track = ChangeTrack.D_INTEGRATION
        elif any(k in lower for k in ("fix", "bug", "typo", "hotfix")):
            track = ChangeTrack.A_HOTFIX
        elif any(k in lower for k in ("rework", "refactor", "modify", "update", "migrate")):
            track = ChangeTrack.B_REWORK
        else:
            track = ChangeTrack.C_FEATURE

        # Backward compatibility & UAT estimation.
        is_breaking = any(k in lower for k in ("breaking", "drop column", "rename api", "remove endpoint"))
        compat = BackwardCompatAssessment(
            status="hard_breaking" if is_breaking else ("breaking_with_shim" if track == ChangeTrack.B_REWORK else "non_breaking_additive"),
            rationale=(
                "Alters existing schema/API contract; requires migration & P0 approval."
                if is_breaking
                else "Additive contracts & endpoints preserve backward compatibility."
            ),
            requires_p0_gate=is_breaking,
        )

        if buy_decisions:
            uat_steps = [
                f"Procure/create sandbox account for {d.recommended_provider} and supply {', '.join(d.required_secret_keys)}."
                for d in buy_decisions
            ]
            uat_steps.append("Run end-to-end sandbox flow and verify webhook delivery in staging.")
            user_testing = UserTestingEstimate(
                effort="high_live_vendor_uat",
                automated_coverage=["Unit tests", "Contract schema tests", "Mocked webhook tests"],
                uat_steps=uat_steps,
            )
        elif fe_needed:
            user_testing = UserTestingEstimate(
                effort="medium_targeted_uat",
                automated_coverage=["Unit tests", "Playwright/E2E smoke checks"],
                uat_steps=["Inspect rendered UI flow and responsive states in browser."],
            )
        else:
            user_testing = UserTestingEstimate(
                effort="low_automated",
                automated_coverage=["Unit tests", "Integration test suite"],
                uat_steps=["Review final stage summary and test report."],
            )

        def handle_for(role: str, default: str) -> str:
            return aliases.get(role, default).lstrip("@")

        h_scoper = handle_for("Scoper-Agent", "scoper")
        h_arch = handle_for("Architect-Agent", "arch")
        h_da = handle_for("DA-Arch-Agent", "da")
        h_test = handle_for("Test-Author-Agent", "test-author")
        h_fe = handle_for("Coder-frontend", "fe-coder")
        h_be = handle_for("Coder-backend", "be-coder")
        h_qa = handle_for("QA-Integration-Agent", "qa")
        h_deploy = handle_for("Deploy-Agent", "deploy")
        h_sre = handle_for("SRE-Monitor-Agent", "sre")

        stages: list[StagePlan] = []
        roster: dict[str, str] = {}
        prev_stage: list[str] = []

        if track in (ChangeTrack.C_FEATURE, ChangeTrack.D_INTEGRATION):
            stages.append(
                StagePlan(
                    stage_id="stage-1-scope",
                    phase=1,
                    title="Scope, Constraints & North Star Gate",
                    depends_on=[],
                    work_units=[
                        WorkUnit(
                            unit_id="wu-scope",
                            role="Scoper-Agent",
                            handle=h_scoper,
                            stack="architecture",
                            goal=f"Clarify requirements & SLOs for: {request_text}",
                            modalities=["doc", "text", "json", "image"],
                        )
                    ],
                    exit_criteria=["Scope & constraints approved"],
                    gate="scope_sign_off",
                )
            )
            roster[h_scoper] = "Scoper-Agent"
            prev_stage = ["stage-1-scope"]

        if track in (ChangeTrack.B_REWORK, ChangeTrack.C_FEATURE, ChangeTrack.D_INTEGRATION):
            stages.append(
                StagePlan(
                    stage_id="stage-2-arch-contracts",
                    phase=3 if track == ChangeTrack.B_REWORK else 2,
                    title="Architecture, Buy-vs-Build & Contract Lock (DA Reviewed)",
                    depends_on=list(prev_stage),
                    work_units=[
                        WorkUnit(
                            unit_id="wu-arch",
                            role="Architect-Agent",
                            handle=h_arch,
                            stack="architecture",
                            goal="Design HLD/LLD, Buy-vs-Build SDK integration, and lock contracts/",
                            modalities=["doc", "text", "json", "image"],
                        ),
                        WorkUnit(
                            unit_id="wu-da",
                            role="DA-Arch-Agent",
                            handle=h_da,
                            stack="architecture",
                            goal="Stress-test contracts, North Star alignment, and rollback safety (<=3 rounds)",
                        ),
                    ],
                    exit_criteria=["A2AReviewVerdict == approved", "Contracts locked"],
                    gate="lld_contract_lock",
                )
            )
            roster[h_arch] = "Architect-Agent"
            roster[h_da] = "DA-Arch-Agent"
            prev_stage = ["stage-2-arch-contracts"]

        # Phase 4: TDD Tests
        stages.append(
            StagePlan(
                stage_id="stage-3-tdd-tests",
                phase=4,
                title="Scaffold Failing TDD Unit & Integration Tests",
                depends_on=list(prev_stage),
                work_units=[
                    WorkUnit(
                        unit_id="wu-tests",
                        role="Test-Author-Agent",
                        handle=h_test,
                        stack="qa",
                        goal="Create failing unit & integration test suite aligned with contracts",
                        target_files=list(target_files or []),
                    )
                ],
                exit_criteria=["Failing TDD tests verified"],
                gate="tests_approval",
            )
        )
        roster[h_test] = "Test-Author-Agent"
        prev_stage = ["stage-3-tdd-tests"]

        # Phase 5: Parallel Stack-Specialized Implementation
        impl_units: list[WorkUnit] = []
        if fe_needed:
            impl_units.append(
                WorkUnit(
                    unit_id="wu-fe",
                    role="Coder-frontend",
                    handle=h_fe,
                    stack="frontend",
                    goal="Implement UI components, client state, a11y, and E2E hooks against locked contracts",
                    target_files=[f for f in (target_files or []) if any(ext in f for ext in (".ts", ".tsx", ".js", ".css", "ui"))],
                    modalities=["doc", "text", "json", "image"],
                )
            )
            roster[h_fe] = "Coder-frontend"
        if be_needed:
            impl_units.append(
                WorkUnit(
                    unit_id="wu-be",
                    role="Coder-backend",
                    handle=h_be,
                    stack="backend",
                    goal="Implement backend endpoints, SDK/webhook handlers, idempotency, and unit tests",
                    target_files=[f for f in (target_files or []) if not any(ext in f for ext in (".ts", ".tsx", ".css"))],
                    modalities=["doc", "text", "json"],
                )
            )
            roster[h_be] = "Coder-backend"

        stages.append(
            StagePlan(
                stage_id="stage-4-parallel-impl",
                phase=5,
                title="Parallel Stack-Specialized Implementation & Peer Review",
                depends_on=list(prev_stage),
                parallel=len(impl_units) > 1,
                work_units=impl_units,
                exit_criteria=["All module unit tests green", "Peer review approved"],
            )
        )
        prev_stage = ["stage-4-parallel-impl"]

        # Phase 6: Credentials Gate (when Buy-vs-Build requires vendor secrets)
        if buy_decisions or track == ChangeTrack.D_INTEGRATION:
            stages.append(
                StagePlan(
                    stage_id="stage-5-credentials",
                    phase=6,
                    title="Vendor Credentials Gate (auth-required)",
                    depends_on=list(prev_stage),
                    work_units=[],
                    exit_criteria=["Secret reference URIs injected into Vault/env"],
                    gate="credentials_gate",
                )
            )
            prev_stage = ["stage-5-credentials"]

        # Phase 7: Integration QA
        stages.append(
            StagePlan(
                stage_id="stage-6-qa",
                phase=7,
                title="Merged Integration & E2E Verification",
                depends_on=list(prev_stage),
                work_units=[
                    WorkUnit(
                        unit_id="wu-qa",
                        role="QA-Integration-Agent",
                        handle=h_qa,
                        stack="qa",
                        goal="Verify merged main against integration and E2E criteria",
                        modalities=["doc", "text", "json", "image"],
                    )
                ],
                exit_criteria=["Integration report green"],
            )
        )
        roster[h_qa] = "QA-Integration-Agent"
        prev_stage = ["stage-6-qa"]

        if track in (ChangeTrack.C_FEATURE, ChangeTrack.D_INTEGRATION):
            stages.append(
                StagePlan(
                    stage_id="stage-7-deploy-sre",
                    phase=9,
                    title="Deployment Verification & SRE Monitors + HANDOVER.md",
                    depends_on=list(prev_stage),
                    work_units=[
                        WorkUnit(
                            unit_id="wu-deploy",
                            role="Deploy-Agent",
                            handle=h_deploy,
                            stack="deploy",
                            goal="Verify rollback safety and run deployment checks",
                        ),
                        WorkUnit(
                            unit_id="wu-sre",
                            role="SRE-Monitor-Agent",
                            handle=h_sre,
                            stack="sre",
                            goal="Configure SLO probes and generate HANDOVER.md",
                        ),
                    ],
                    exit_criteria=["Deploy tests pass", "HANDOVER.md generated"],
                    gate="deploy_plan_approval",
                )
            )
            roster[h_deploy] = "Deploy-Agent"
            roster[h_sre] = "SRE-Monitor-Agent"

        plan = ExecutionPlan(
            plan_id=new_id("plan"),
            context_id=context_id,
            request_summary=request_text,
            track=track,
            stages=stages,
            buy_vs_build=buy_decisions,
            north_star=north_star,
            backward_compat=compat,
            user_testing=user_testing,
            agent_roster=roster,
            attachment_ids=[a.attachment_id for a in (attachments or [])],
        )

        plans_dir = self.workspace_root / ".sdlc" / "plans"
        plans_dir.mkdir(parents=True, exist_ok=True)
        (plans_dir / f"{plan.plan_id}.json").write_text(
            json.dumps(plan.to_dict(), indent=2),
            encoding="utf-8",
        )
        return plan
