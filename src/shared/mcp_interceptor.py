"""MCP tool output interceptor that ref-ifies oversized logs before prompt injection."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import uuid

from src.shared.a2a_models import FilePart, Part, TextPart


@dataclass
class InterceptedOutput:
    """Result of passing an MCP tool output through MCPOutputInterceptor."""

    parts: list[Part]
    ref_ified: bool
    original_bytes: int
    original_lines: int
    archive_path: Path | None = None


class MCPOutputInterceptor:
    """Prevents oversized tool outputs from bloating agent context windows."""

    def __init__(
        self,
        archive_dir: Path,
        max_bytes: int = 8192,
        max_lines: int = 120,
        preview_lines: int = 20,
    ) -> None:
        self.archive_dir = archive_dir
        self.max_bytes = max_bytes
        self.max_lines = max_lines
        self.preview_lines = preview_lines

    def intercept(self, tool_name: str, raw_output: str) -> InterceptedOutput:
        """Return inline TextPart if small; otherwise archive to disk and return excerpt + FilePart."""
        encoded = raw_output.encode("utf-8")
        lines = raw_output.splitlines()
        original_bytes = len(encoded)
        original_lines = len(lines)

        if original_bytes <= self.max_bytes and original_lines <= self.max_lines:
            return InterceptedOutput(
                parts=[TextPart(text=raw_output)],
                ref_ified=False,
                original_bytes=original_bytes,
                original_lines=original_lines,
            )

        self.archive_dir.mkdir(parents=True, exist_ok=True)
        safe_tool = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in tool_name)
        filename = f"{safe_tool}-{uuid.uuid4().hex[:10]}.log"
        archive_path = self.archive_dir / filename
        archive_path.write_text(raw_output, encoding="utf-8")

        head = lines[: min(10, self.preview_lines)]
        tail = lines[-min(self.preview_lines, max(1, len(lines) - len(head))) :]
        excerpt = (
            f"[MCPOutputInterceptor] Output from '{tool_name}' exceeded inline limit "
            f"({original_bytes} bytes, {original_lines} lines). Archived to {archive_path}.\n"
            f"--- HEAD ---\n"
            + "\n".join(head)
            + "\n--- TAIL ---\n"
            + "\n".join(tail)
        )

        file_part = FilePart(
            uri=archive_path.resolve().as_uri(),
            name=filename,
            mime_type="text/plain",
            metadata={
                "tool": tool_name,
                "original_bytes": original_bytes,
                "original_lines": original_lines,
            },
        )
        return InterceptedOutput(
            parts=[TextPart(text=excerpt), file_part],
            ref_ified=True,
            original_bytes=original_bytes,
            original_lines=original_lines,
            archive_path=archive_path,
        )
