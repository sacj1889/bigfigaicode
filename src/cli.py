"""CLI entrypoint for initializing, planning, running, and querying bigfigaicode."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import signal
import sys
import time

from src.orchestrator.commands import ProgressPresenter
from src.orchestrator.orchestrator import SDLCOrchestrator
from src.shared.a2a_models import AgentCard, AgentCapabilities, AgentSkill, new_id


def init_workspace(workspace: Path) -> None:
    """Initialize docs/, contracts/, and .sdlc/ in a target workspace directory."""
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "docs" / "ADRs").mkdir(parents=True, exist_ok=True)
    (workspace / "contracts" / "schemas").mkdir(parents=True, exist_ok=True)

    north_star = workspace / "docs" / "00-north-star.md"
    if not north_star.exists():
        north_star.write_text(
            "# Project North Star\n\n"
            "- Build modular, contract-first software with bounded context and automated verification.\n"
            "- **Buy-First Policy:** Integrate managed SDKs for P0 commodities (payments, auth/SSO, KMS).\n"
            "- **Non-Goals:** Never store raw credentials in prompts/Git or couple core logic to one IDE.\n",
            encoding="utf-8",
        )

    constraints = workspace / "docs" / "01-constraints.md"
    if not constraints.exists():
        constraints.write_text(
            "# System Design Constraints & Monitoring SLOs\n\n"
            "- Language / Runtime: Python 3.10+\n"
            "- A2A Transport Binding: JSON-RPC 2.0 over HTTP(S) + SSE (`message/stream`)\n"
            "- Max Devil's Advocate Review Rounds: `3`\n"
            "- Context Compaction Threshold: Phase boundary or `65%` soft / `80%` hard budget\n",
            encoding="utf-8",
        )

    repo_schemas = Path(__file__).resolve().parents[1] / "contracts" / "schemas"
    if repo_schemas.exists() and repo_schemas.resolve() != (workspace / "contracts" / "schemas").resolve():
        for schema in repo_schemas.glob("*.json"):
            dest = workspace / "contracts" / "schemas" / schema.name
            if not dest.exists():
                shutil.copy2(schema, dest)

    orch = SDLCOrchestrator(workspace)
    orch.state_machine.save()


def _parse_aliases(raw_aliases: list[str] | None) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for item in raw_aliases or []:
        if "=" not in item:
            continue
        role, handle = item.split("=", maxsplit=1)
        aliases[role.strip()] = handle.strip().lstrip("@")
    return aliases


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bigfigaicode", description="A2A SDLC Coding Assistant CLI")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_init = sub.add_parser("init", help="Initialize an SDLC workspace")
    p_init.add_argument("--workspace", type=Path, default=Path("."))

    p_attach = sub.add_parser("attach", help="Ingest a file attachment into AttachmentVault")
    p_attach.add_argument("--workspace", type=Path, default=Path("."))
    p_attach.add_argument("--context", required=True)
    p_attach.add_argument("--file", type=Path, required=True)

    p_plan = sub.add_parser("plan", help="Triage a request and generate an ExecutionPlan")
    p_plan.add_argument("--workspace", type=Path, default=Path("."))
    p_plan.add_argument("--request", required=True)
    p_plan.add_argument("--context", default=None)
    p_plan.add_argument("--alias", action="append", help="Role=handle override (e.g., Coder-frontend=maya-fe)")

    p_run = sub.add_parser("run", help="Plan and execute an SDLC flow end-to-end")
    p_run.add_argument("--workspace", type=Path, default=Path("."))
    p_run.add_argument("--request", required=True)
    p_run.add_argument("--context", default=None)
    p_run.add_argument("--alias", action="append")

    p_cmd = sub.add_parser("cmd", help="Run an Orchestrator command (/know, /compact, /schedule, /grill-me, etc.)")
    p_cmd.add_argument("--workspace", type=Path, default=Path("."))
    p_cmd.add_argument("--context", default=None)
    p_cmd.add_argument("command_text")

    p_serve = sub.add_parser("serve", help="Start the Orchestrator A2A HTTP+SSE control-plane server")
    p_serve.add_argument("--workspace", type=Path, default=Path("."))
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8100)

    args = parser.parse_args(argv)

    if args.subcommand == "init":
        init_workspace(args.workspace.resolve())
        print(f"Initialized bigfigaicode workspace at {args.workspace.resolve()}")
        return 0

    ws = args.workspace.resolve()
    orch = SDLCOrchestrator(ws)

    if args.subcommand == "attach":
        card = orch.attachment_vault.ingest_file(args.context, args.file.resolve())
        print(json.dumps(card.to_dict(), indent=2))
        return 0

    if args.subcommand == "plan":
        plan = orch.plan_work(
            request_text=args.request,
            context_id=args.context,
            agent_aliases=_parse_aliases(args.alias),
        )
        print(json.dumps(plan.to_dict(), indent=2))
        return 0

    if args.subcommand == "run":
        ctx = args.context or new_id("ctx")
        plan = orch.plan_work(
            request_text=args.request,
            context_id=ctx,
            agent_aliases=_parse_aliases(args.alias),
        )
        presenter = ProgressPresenter(on_event=lambda ev: print(f"[{ev['type']}] {ev['message']}"))
        result = orch.execute_plan(
            plan,
            presenter=presenter,
            secret_ref_provider=lambda keys: {k: f"vault://sdlc/{k.lower()}" for k in keys},
        )
        print(json.dumps({"completed": result.completed, "stages": result.completed_stages}, indent=2))
        return 0 if result.completed else 1

    if args.subcommand == "cmd":
        out = orch.commands.execute(args.command_text, context_id=args.context)
        print(json.dumps(out, indent=2))
        return 0

    if args.subcommand == "serve":
        from src.shared.a2a_server import A2AServer

        card = AgentCard(
            human_readable_id="sdlc/orchestrator",
            name="SDLC Orchestrator Control Plane",
            description="Autonomous SDLC A2A Orchestrator",
            url=f"http://{args.host}:{args.port}/a2a",
            capabilities=AgentCapabilities(streaming=True),
            skills=[AgentSkill(id="plan-and-run", name="Plan & Execute SDLC", description="Runs SDLC plans and /commands")],
        )
        server = A2AServer(card, orch.as_a2a_handler(), host=args.host, port=args.port)
        url = server.start()
        print(f"SDLC Orchestrator A2A server listening at {url} (AgentCard: http://{args.host}:{args.port}/.well-known/agent-card.json)")
        stop_flag = False

        def _stop(_sig: int, _frame: object) -> None:
            nonlocal stop_flag
            stop_flag = True

        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)
        while not stop_flag:
            time.sleep(0.25)
        server.stop()
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
