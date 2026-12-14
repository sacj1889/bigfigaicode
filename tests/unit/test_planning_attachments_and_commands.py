"""Unit tests for AttachmentVault, ChangeRouter, ContextBuilder, FailureLedger, and Commands."""

from pathlib import Path

from demo.run_demo import _make_minimal_png
from src.orchestrator.commands import BrowserTool, OrchestratorCommandRouter
from src.orchestrator.failure_ledger import FailureSeverity
from src.orchestrator.orchestrator import SDLCOrchestrator
from src.orchestrator.planning import ChangeTrack
from src.orchestrator.state_machine import SDLCPhase


def test_attachment_vault_multimodal_and_role_filtering(tmp_path: Path) -> None:
    orch = SDLCOrchestrator(tmp_path)
    ctx = "ctx-att-1"

    md = tmp_path / "spec.md"
    md.write_text("# Spec\n## Auth\nUse OIDC\n", encoding="utf-8")
    png = tmp_path / "ui.png"
    png.write_bytes(_make_minimal_png(120, 80))

    c_md = orch.attachment_vault.ingest_file(ctx, md)
    c_json = orch.attachment_vault.ingest_json(ctx, "payload", {"id": 1, "items": ["a", "b"]})
    c_img = orch.attachment_vault.ingest_file(ctx, png, relevance_roles=["Coder-frontend"])
    c_txt = orch.attachment_vault.ingest_text_blob(ctx, "blob.txt", "line\n" * 150)

    assert c_md.modality == "doc"
    assert "L1: # Spec" in c_md.structural_index["headings"]
    assert c_json.modality == "json"
    assert c_json.structural_index["keys"] == ["id", "items"]
    assert c_img.modality == "image"
    assert c_img.structural_index["dimensions"] == "120x80"
    assert c_txt.modality == "text"

    # Vision-capable frontend receives image FilePart; backend does not receive raw image FilePart.
    fe_cards, fe_parts = orch.attachment_vault.hydrate_for_role(
        ctx, "Coder-frontend", supported_modalities={"doc", "text", "json", "image"}
    )
    be_cards, be_parts = orch.attachment_vault.hydrate_for_role(
        ctx, "Coder-backend", supported_modalities={"doc", "text", "json"}
    )
    assert len(fe_cards) == 4 and len(be_cards) == 4
    assert any(p.mime_type == "image/png" for p in fe_parts)
    assert not any(p.mime_type == "image/png" for p in be_parts)


def test_change_router_buy_vs_build_compat_and_aliases(tmp_path: Path) -> None:
    orch = SDLCOrchestrator(tmp_path)
    plan = orch.plan_work(
        request_text="Integrate Stripe payment checkout UI button and webhook backend",
        context_id="ctx-stripe",
        agent_aliases={"Coder-frontend": "maya-fe", "Coder-backend": "alex-be"},
    )
    assert plan.track == ChangeTrack.D_INTEGRATION
    assert plan.buy_vs_build[0].decision == "buy_integrate"
    assert "STRIPE_API_KEY" in plan.buy_vs_build[0].required_secret_keys
    assert plan.user_testing.effort == "high_live_vendor_uat"
    assert plan.agent_roster["maya-fe"] == "Coder-frontend"
    assert plan.agent_roster["alex-be"] == "Coder-backend"

    breaking_plan = orch.plan_work(
        request_text="Breaking change: remove endpoint /v1/legacy and drop column user_token",
        context_id="ctx-break",
    )
    assert breaking_plan.backward_compat.status == "hard_breaking"
    assert breaking_plan.backward_compat.requires_p0_gate is True


def test_context_builder_discovers_one_hop_ast_imports(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "STATE.md").write_text("# State\n", encoding="utf-8")
    (tmp_path / "docs" / "01-constraints.md").write_text("# Constraints\n", encoding="utf-8")
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "helper.py").write_text("def clean(x: str) -> str:\n    return x.strip()\n", encoding="utf-8")
    (tmp_path / "app" / "service.py").write_text("from app.helper import clean\n", encoding="utf-8")

    orch = SDLCOrchestrator(tmp_path)
    manifest = orch.context_builder.build_for_work_unit(
        phase=SDLCPhase.PARALLEL_TDD_AND_PEER_REVIEW,
        context_id="ctx-ast",
        role="Coder-backend",
        target_files=["app/service.py"],
    )
    uris = [r.uri for r in manifest.task_refs]
    assert any(u.endswith("/app/service.py") for u in uris)
    assert any(u.endswith("/app/helper.py") for u in uris)


def test_failure_ledger_and_commands(tmp_path: Path) -> None:
    orch = SDLCOrchestrator(tmp_path)
    orch.commands = OrchestratorCommandRouter(
        orch,
        browser_tool=BrowserTool(orch.mcp_interceptor, fetcher=lambda _u: "doc line\n" * 160),
    )

    p1 = orch.failure_ledger.record(FailureSeverity.P1_RECOVERABLE, "stage-6-qa", "qa", "Flaky timeout")
    orch.failure_ledger.resolve(p1.failure_id, "Retried cleanly")
    orch.failure_ledger.record(FailureSeverity.P2_NON_BLOCKING, "stage-6-qa", "da", "Rename variable")
    digest = orch.failure_ledger.stage_digest("stage-6-qa")
    assert len(digest["p1_auto_resolved"]) == 1
    assert len(digest["p2_non_blocking"]) == 1

    know = orch.commands.execute("/know")
    assert know["failure_counts"]["P1_resolved"] == 1
    sched = orch.commands.execute("/schedule 0 8 * * * | qa-sweep | Morning QA")
    assert sched["total_jobs"] == 1
    browser = orch.commands.execute("/browser https://example.com/docs")
    assert browser["ref_ified"] is True
    grill = orch.commands.execute("/grill-me Add Stripe Checkout")
    assert grill["state"] == "input-required"
    assert len(grill["questions"]) == 4
