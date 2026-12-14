"""End-to-end integration test executing the full multi-stage A2A SDLC flow."""

from pathlib import Path

from demo.run_demo import _make_minimal_png
from src.cli import init_workspace
from src.orchestrator.commands import ProgressPresenter
from src.orchestrator.orchestrator import SDLCOrchestrator
from src.shared.a2a_client import A2AClient
from src.shared.a2a_models import AgentCard, Message, TaskState, TextPart
from src.shared.a2a_server import A2AServer


def test_full_end_to_end_sdlc_execution_with_respawn_and_credentials_gate(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    (tmp_path / "src" / "billing").mkdir(parents=True)
    (tmp_path / "src" / "billing" / "checkout.py").write_text("def start():\n    return {}\n", encoding="utf-8")

    orch = SDLCOrchestrator(tmp_path)
    ctx = "ctx-e2e-1"

    png = tmp_path / "mockup.png"
    png.write_bytes(_make_minimal_png(200, 100))
    orch.attachment_vault.ingest_file(ctx, png, relevance_roles=["Coder-frontend"])
    orch.attachment_vault.ingest_json(ctx, "webhook.json", {"type": "checkout.session.completed"})

    plan = orch.plan_work(
        request_text="Add Stripe Checkout UI button and verified webhook backend",
        context_id=ctx,
        target_files=["src/billing/checkout.py"],
        agent_aliases={"Coder-frontend": "maya-fe", "Coder-backend": "alex-be"},
    )

    # First run without secrets pauses cleanly at Phase 6 credentials gate.
    paused = orch.execute_plan(plan)
    assert paused.completed is False
    assert paused.paused_at_stage == "stage-5-credentials"
    assert "auth-required" in (paused.pause_reason or "")

    # Second run with secret refs completes all stages including parallel FE+BE, respawn, QA, and HANDOVER.md.
    presenter = ProgressPresenter()
    done = orch.execute_plan(
        plan,
        presenter=presenter,
        secret_ref_provider=lambda keys: {k: f"vault://prod/{k.lower()}" for k in keys},
        simulate_respawn_handle="alex-be",
        simulate_p1_qa=True,
    )
    assert done.completed is True
    assert "stage-4-parallel-impl" in done.completed_stages
    assert "stage-7-deploy-sre" in done.completed_stages
    assert (tmp_path / "HANDOVER.md").exists()
    assert len(orch.registry.list_active()) == 0
    assert any("Checkpoint-and-Respawn" in ev["message"] for ev in presenter.events)


def test_orchestrator_a2a_slash_commands_over_http(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    orch = SDLCOrchestrator(tmp_path)
    card = AgentCard(
        human_readable_id="sdlc/orchestrator",
        name="Orchestrator",
        description="Control plane",
        url="http://127.0.0.1:0/a2a",
    )
    server = A2AServer(card, orch.as_a2a_handler(), host="127.0.0.1", port=0)
    url = server.start()
    try:
        client = A2AClient(url)
        res = client.send_message(Message(role="user", parts=[TextPart(text="/know")]))
        assert res.status.state == TaskState.COMPLETED
        data = res.artifacts[-1].parts[0].to_dict()["data"]
        assert data["command"] == "know"
        assert "phase" in data
    finally:
        server.stop()
