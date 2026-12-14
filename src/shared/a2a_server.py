"""Lightweight A2A JSON-RPC 2.0 over HTTP + SSE server implementation."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import queue
import threading
from typing import Any, Callable, Protocol

from src.shared.a2a_models import (
    AgentCard,
    Message,
    Task,
    TaskState,
    TaskStatus,
    jsonrpc_error,
    jsonrpc_result,
    new_id,
)

EmitFn = Callable[[dict[str, Any]], None]


class AgentHandler(Protocol):
    """Protocol implemented by every ephemeral A2A role agent."""

    def handle_message(self, task: Task, message: Message, emit: EmitFn) -> Task:
        """Process an incoming A2A Message for a Task and return the updated Task."""
        ...


class A2AServer:
    """Threaded HTTP A2A server exposing AgentCard discovery and JSON-RPC + SSE endpoints."""

    def __init__(
        self,
        agent_card: AgentCard,
        handler: AgentHandler,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        self.agent_card = agent_card
        self.handler = handler
        self.host = host
        self.port = port
        self._tasks: dict[str, Task] = {}
        self._lock = threading.RLock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> str:
        """Start the HTTP server in a background daemon thread and return its A2A URL."""
        if self._httpd is not None:
            return self.agent_card.url

        server_ref = self

        class _RequestHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/.well-known/agent-card.json":
                    self._send_json(200, server_ref.agent_card.to_dict())
                    return
                if self.path == "/health":
                    self._send_json(200, {"status": "ok", "agent": server_ref.agent_card.human_readable_id})
                    return
                self._send_json(404, {"error": "Not found"})

            def do_POST(self) -> None:  # noqa: N802
                if self.path not in ("/a2a", "/"):
                    self._send_json(404, {"error": "Not found"})
                    return

                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length)
                try:
                    rpc_req = json.loads(raw_body.decode("utf-8"))
                except json.JSONDecodeError as exc:
                    self._send_json(400, jsonrpc_error(None, -32700, f"Parse error: {exc}"))
                    return

                req_id = rpc_req.get("id")
                method = rpc_req.get("method")
                params = rpc_req.get("params") or {}

                if method == "message/send":
                    try:
                        task = server_ref._dispatch_message(params, emit=lambda _: None)
                        self._send_json(200, jsonrpc_result(req_id, task.to_dict()))
                    except KeyError as exc:
                        self._send_json(200, jsonrpc_error(req_id, -32602, f"Missing parameter: {exc}"))
                    except ValueError as exc:
                        self._send_json(200, jsonrpc_error(req_id, -32602, str(exc)))
                    except Exception as exc:  # pragma: no cover - defensive boundary
                        self._send_json(200, jsonrpc_error(req_id, -32603, f"Internal error: {exc}"))
                    return

                if method == "message/stream":
                    self._handle_stream(req_id, params)
                    return

                if method == "tasks/get":
                    task_id = params.get("id") or params.get("taskId")
                    task = server_ref.get_task(str(task_id)) if task_id else None
                    if task is None:
                        self._send_json(200, jsonrpc_error(req_id, -32001, f"Task not found: {task_id}"))
                    else:
                        self._send_json(200, jsonrpc_result(req_id, task.to_dict()))
                    return

                if method == "tasks/cancel":
                    task_id = params.get("id") or params.get("taskId")
                    task = server_ref.cancel_task(str(task_id)) if task_id else None
                    if task is None:
                        self._send_json(200, jsonrpc_error(req_id, -32001, f"Task not found: {task_id}"))
                    else:
                        self._send_json(200, jsonrpc_result(req_id, task.to_dict()))
                    return

                self._send_json(200, jsonrpc_error(req_id, -32601, f"Method not found: {method}"))

            def _handle_stream(self, req_id: Any, params: dict[str, Any]) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()

                events: queue.Queue[dict[str, Any] | None] = queue.Queue()

                def emit(event_payload: dict[str, Any]) -> None:
                    events.put(event_payload)

                def worker() -> None:
                    try:
                        task = server_ref._dispatch_message(params, emit=emit)
                        events.put({"type": "task", "final": True, "task": task.to_dict()})
                    except Exception as exc:
                        events.put({"type": "error", "final": True, "error": str(exc)})
                    finally:
                        events.put(None)

                t = threading.Thread(target=worker, daemon=True)
                t.start()

                while True:
                    item = events.get()
                    if item is None:
                        break
                    envelope = jsonrpc_result(req_id, item)
                    chunk = f"data: {json.dumps(envelope)}\n\n".encode("utf-8")
                    self.wfile.write(chunk)
                    self.wfile.flush()

                self.close_connection = True

        self._httpd = ThreadingHTTPServer((self.host, self.port), _RequestHandler)
        self.port = self._httpd.server_address[1]
        self.agent_card.url = f"{self.base_url}/a2a"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self.agent_card.url

    def stop(self) -> None:
        """Shut down the HTTP server cleanly."""
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def get_task(self, task_id: str) -> Task | None:
        with self._lock:
            return self._tasks.get(task_id)

    def cancel_task(self, task_id: str) -> Task | None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            if not task.status.state.is_terminal:
                task.status = TaskStatus(state=TaskState.CANCELED)
            return task

    def _dispatch_message(self, params: dict[str, Any], emit: EmitFn) -> Task:
        if "message" not in params:
            raise KeyError("message")

        msg = Message.from_dict(params["message"])
        task_id = params.get("taskId") or msg.task_id
        context_id = params.get("contextId") or msg.context_id

        with self._lock:
            if task_id and task_id in self._tasks:
                task = self._tasks[task_id]
                if task.status.state.is_terminal:
                    raise ValueError(f"Cannot send message to terminal task {task_id} ({task.status.state.value})")
            else:
                task = Task(
                    id=task_id or new_id("task"),
                    context_id=context_id or new_id("ctx"),
                    status=TaskStatus(state=TaskState.WORKING),
                    metadata=dict(params.get("metadata", {})),
                )
                self._tasks[task.id] = task

            msg.task_id = task.id
            msg.context_id = task.context_id
            task.history.append(msg)
            task.status = TaskStatus(state=TaskState.WORKING)

        emit({"type": "status", "taskId": task.id, "contextId": task.context_id, "state": TaskState.WORKING.value})
        updated = self.handler.handle_message(task, msg, emit)

        with self._lock:
            self._tasks[updated.id] = updated
        return updated
