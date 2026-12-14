"""HTTP JSON-RPC 2.0 + SSE A2A Client."""

from __future__ import annotations

import http.client
import json
from typing import Any, Iterator
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from src.shared.a2a_models import AgentCard, Message, Task, new_id


class A2AClientError(RuntimeError):
    """Raised when an A2A JSON-RPC call fails or returns an error payload."""


class A2AClient:
    """Client for interacting with any A2A server over HTTP JSON-RPC 2.0 + SSE."""

    def __init__(self, base_or_a2a_url: str, timeout: float = 30.0) -> None:
        parsed = urlparse(base_or_a2a_url)
        self._scheme = parsed.scheme or "http"
        self._netloc = parsed.netloc
        self._base_url = f"{self._scheme}://{self._netloc}"
        self._a2a_path = parsed.path or "/a2a"
        if self._a2a_path == "/":
            self._a2a_path = "/a2a"
        self._timeout = timeout

    def fetch_agent_card(self) -> AgentCard:
        """Fetch and parse GET /.well-known/agent-card.json."""
        req = Request(f"{self._base_url}/.well-known/agent-card.json", method="GET")
        with urlopen(req, timeout=self._timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return AgentCard.from_dict(data)

    def send_message(
        self,
        message: Message,
        task_id: str | None = None,
        context_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Task:
        """Invoke JSON-RPC method `message/send` and return the resulting Task."""
        params: dict[str, Any] = {"message": message.to_dict()}
        if task_id is not None:
            params["taskId"] = task_id
        if context_id is not None:
            params["contextId"] = context_id
        if metadata:
            params["metadata"] = metadata
        result = self._rpc_call("message/send", params)
        return Task.from_dict(result)

    def stream_message(
        self,
        message: Message,
        task_id: str | None = None,
        context_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Invoke `message/stream` and yield parsed SSE event payloads."""
        params: dict[str, Any] = {"message": message.to_dict()}
        if task_id is not None:
            params["taskId"] = task_id
        if context_id is not None:
            params["contextId"] = context_id
        if metadata:
            params["metadata"] = metadata

        payload = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": new_id("rpc"),
                "method": "message/stream",
                "params": params,
            }
        ).encode("utf-8")

        conn_cls = (
            http.client.HTTPSConnection if self._scheme == "https" else http.client.HTTPConnection
        )
        conn = conn_cls(self._netloc, timeout=self._timeout)
        try:
            conn.request(
                "POST",
                self._a2a_path,
                body=payload,
                headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
            )
            resp = conn.getresponse()
            if resp.status != 200:
                raise A2AClientError(f"SSE stream failed with HTTP {resp.status}")

            while True:
                line = resp.readline()
                if not line:
                    break
                decoded = line.decode("utf-8").strip()
                if not decoded.startswith("data:"):
                    continue
                raw_json = decoded[len("data:") :].strip()
                if not raw_json:
                    continue
                rpc_msg = json.loads(raw_json)
                if "error" in rpc_msg:
                    raise A2AClientError(str(rpc_msg["error"]))
                yield rpc_msg.get("result", {})
        finally:
            conn.close()

    def get_task(self, task_id: str) -> Task:
        """Invoke `tasks/get` and return the Task."""
        result = self._rpc_call("tasks/get", {"id": task_id})
        return Task.from_dict(result)

    def cancel_task(self, task_id: str) -> Task:
        """Invoke `tasks/cancel` and return the canceled Task."""
        result = self._rpc_call("tasks/cancel", {"id": task_id})
        return Task.from_dict(result)

    def _rpc_call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": new_id("rpc"),
                "method": method,
                "params": params,
            }
        ).encode("utf-8")
        req = Request(
            f"{self._base_url}{self._a2a_path}",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=self._timeout) as resp:
            rpc_resp = json.loads(resp.read().decode("utf-8"))
        if "error" in rpc_resp:
            err = rpc_resp["error"]
            raise A2AClientError(f"A2A RPC error {err.get('code')}: {err.get('message')}")
        return rpc_resp["result"]
