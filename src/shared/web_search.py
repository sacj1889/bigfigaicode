"""SerpAPI internet search integration piped through MCPOutputInterceptor."""

from __future__ import annotations

import json
import os
from typing import Any, Callable
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from src.shared.mcp_interceptor import InterceptedOutput, MCPOutputInterceptor

HttpGetJsonFn = Callable[[str], dict[str, Any]]


def _default_get_json(url: str) -> dict[str, Any]:
    req = Request(url, headers={"User-Agent": "bigfigaicode-serpapi/1.0"})
    with urlopen(req, timeout=15.0) as resp:  # pragma: no cover - live network path
        return json.loads(resp.read().decode("utf-8"))


class SerpApiClient:
    """Runs web searches via SerpAPI and protects agent context via MCPOutputInterceptor."""

    BASE_URL = "https://serpapi.com/search.json"

    def __init__(
        self,
        interceptor: MCPOutputInterceptor,
        api_key: str | None = None,
        engine: str = "google",
        http_getter: HttpGetJsonFn | None = None,
    ) -> None:
        self.interceptor = interceptor
        self._explicit_api_key = api_key
        self.engine = engine
        self._http_getter = http_getter or _default_get_json

    @property
    def is_configured(self) -> bool:
        return bool(self._resolve_api_key())

    def _resolve_api_key(self) -> str:
        return self._explicit_api_key or os.environ.get("SERPAPI_API_KEY", "")

    def search(self, query: str, num_results: int = 5) -> InterceptedOutput:
        """Query SerpAPI and return an intercepted (inline or archived FilePart) summary."""
        api_key = self._resolve_api_key()
        if not api_key:
            raise RuntimeError(
                "SERPAPI_API_KEY is not set. Provide it via environment or credentials gate."
            )

        params = urlencode(
            {
                "engine": self.engine,
                "q": query,
                "num": num_results,
                "api_key": api_key,
            }
        )
        raw = self._http_getter(f"{self.BASE_URL}?{params}")
        formatted = self._format_results(query, raw, num_results)
        return self.interceptor.intercept(f"serpapi:{query}", formatted)

    @staticmethod
    def _format_results(query: str, raw: dict[str, Any], num_results: int) -> str:
        lines: list[str] = [f"SerpAPI Search Results for: {query}"]
        answer_box = raw.get("answer_box")
        if isinstance(answer_box, dict):
            snippet = answer_box.get("answer") or answer_box.get("snippet")
            if snippet:
                lines.append(f"[AnswerBox] {snippet}")

        organic = raw.get("organic_results", [])[:num_results]
        for idx, item in enumerate(organic, start=1):
            title = item.get("title", "")
            link = item.get("link", "")
            snippet = item.get("snippet", "")
            lines.append(f"{idx}. {title}\n   URL: {link}\n   Snippet: {snippet}")

        if len(lines) == 1:
            lines.append("No organic results returned.")
        return "\n".join(lines)
