"""Durable multimodal AttachmentVault preserving task inputs across phases and respawns."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import mimetypes
from pathlib import Path
import shutil
import struct
from typing import Any

from src.shared.a2a_models import FilePart, new_id


@dataclass
class AttachmentCard:
    """Compact metadata + derived index for any heterogeneous task attachment."""

    attachment_id: str
    context_id: str
    name: str
    uri: str
    mime_type: str
    modality: str  # "doc" | "text" | "json" | "image" | "video" | "binary"
    byte_size: int
    sha256: str
    summary: str
    structural_index: dict[str, Any] = field(default_factory=dict)
    derived_refs: list[str] = field(default_factory=list)
    relevance_roles: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "attachment_id": self.attachment_id,
            "context_id": self.context_id,
            "name": self.name,
            "uri": self.uri,
            "mime_type": self.mime_type,
            "modality": self.modality,
            "byte_size": self.byte_size,
            "sha256": self.sha256,
            "summary": self.summary,
            "structural_index": self.structural_index,
            "derived_refs": list(self.derived_refs),
            "relevance_roles": list(self.relevance_roles),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AttachmentCard:
        return cls(
            attachment_id=str(raw["attachment_id"]),
            context_id=str(raw["context_id"]),
            name=str(raw["name"]),
            uri=str(raw["uri"]),
            mime_type=str(raw["mime_type"]),
            modality=str(raw["modality"]),
            byte_size=int(raw["byte_size"]),
            sha256=str(raw["sha256"]),
            summary=str(raw["summary"]),
            structural_index=dict(raw.get("structural_index", {})),
            derived_refs=list(raw.get("derived_refs", [])),
            relevance_roles=list(raw.get("relevance_roles", [])),
        )

    def to_file_part(self) -> FilePart:
        return FilePart(
            uri=self.uri,
            name=self.name,
            mime_type=self.mime_type,
            metadata={
                "attachment_id": self.attachment_id,
                "modality": self.modality,
                "sha256": self.sha256,
            },
        )


class AttachmentVault:
    """Content-addressed attachment store in `.sdlc/attachments/`."""

    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = workspace_root
        self.vault_root = workspace_root / ".sdlc" / "attachments"
        self.index_path = self.vault_root / "index.json"
        self._cards: list[AttachmentCard] = self._load_index()

    def _load_index(self) -> list[AttachmentCard]:
        if not self.index_path.exists():
            return []
        raw = json.loads(self.index_path.read_text(encoding="utf-8"))
        return [AttachmentCard.from_dict(item) for item in raw]

    def _save_index(self) -> None:
        self.vault_root.mkdir(parents=True, exist_ok=True)
        self.index_path.write_text(
            json.dumps([c.to_dict() for c in self._cards], indent=2),
            encoding="utf-8",
        )

    def ingest_file(
        self,
        context_id: str,
        source_path: Path,
        relevance_roles: list[str] | None = None,
    ) -> AttachmentCard:
        """Ingest any file (.md, .png, .mp4, .json, .txt, etc.) into the vault."""
        raw_bytes = source_path.read_bytes()
        sha = hashlib.sha256(raw_bytes).hexdigest()
        dest_dir = self.vault_root / context_id
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_path = dest_dir / f"{sha[:10]}-{source_path.name}"
        if not dest_path.exists():
            shutil.copy2(source_path, dest_path)

        mime_type, _ = mimetypes.guess_type(source_path.name)
        mime_type = mime_type or "application/octet-stream"
        return self._register_bytes(
            context_id=context_id,
            name=source_path.name,
            dest_path=dest_path,
            raw_bytes=raw_bytes,
            sha=sha,
            mime_type=mime_type,
            relevance_roles=relevance_roles or [],
        )

    def ingest_text_blob(
        self,
        context_id: str,
        name: str,
        content: str,
        mime_type: str = "text/plain",
        relevance_roles: list[str] | None = None,
    ) -> AttachmentCard:
        """Materialize a pasted text or markdown blob to disk and index it."""
        raw_bytes = content.encode("utf-8")
        sha = hashlib.sha256(raw_bytes).hexdigest()
        dest_dir = self.vault_root / context_id
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_path = dest_dir / f"{sha[:10]}-{name}"
        dest_path.write_bytes(raw_bytes)
        return self._register_bytes(
            context_id=context_id,
            name=name,
            dest_path=dest_path,
            raw_bytes=raw_bytes,
            sha=sha,
            mime_type=mime_type,
            relevance_roles=relevance_roles or [],
        )

    def ingest_json(
        self,
        context_id: str,
        name: str,
        payload: Any,
        relevance_roles: list[str] | None = None,
    ) -> AttachmentCard:
        """Validate, serialize, and schema-index a JSON attachment."""
        formatted = json.dumps(payload, indent=2)
        return self.ingest_text_blob(
            context_id=context_id,
            name=name if name.endswith(".json") else f"{name}.json",
            content=formatted,
            mime_type="application/json",
            relevance_roles=relevance_roles,
        )

    def list_for_context(self, context_id: str) -> list[AttachmentCard]:
        return [c for c in self._cards if c.context_id == context_id]

    def hydrate_for_role(
        self,
        context_id: str,
        role: str,
        supported_modalities: set[str] | None = None,
    ) -> tuple[list[AttachmentCard], list[FilePart]]:
        """Return all AttachmentCards plus native FileParts filtered by agent modality."""
        cards = self.list_for_context(context_id)
        modalities = supported_modalities or {"doc", "text", "json"}
        native_parts: list[FilePart] = []
        for card in cards:
            role_match = not card.relevance_roles or role in card.relevance_roles
            if role_match and card.modality in modalities:
                native_parts.append(card.to_file_part())
        return cards, native_parts

    def _register_bytes(
        self,
        context_id: str,
        name: str,
        dest_path: Path,
        raw_bytes: bytes,
        sha: str,
        mime_type: str,
        relevance_roles: list[str],
    ) -> AttachmentCard:
        modality = self._classify_modality(name, mime_type)
        summary, index, derived = self._analyze_attachment(name, dest_path, raw_bytes, modality)

        # Deduplicate same sha within same contextId.
        for existing in self._cards:
            if existing.context_id == context_id and existing.sha256 == sha:
                return existing

        card = AttachmentCard(
            attachment_id=new_id("att"),
            context_id=context_id,
            name=name,
            uri=dest_path.resolve().as_uri(),
            mime_type=mime_type,
            modality=modality,
            byte_size=len(raw_bytes),
            sha256=sha,
            summary=summary,
            structural_index=index,
            derived_refs=derived,
            relevance_roles=relevance_roles,
        )
        self._cards.append(card)
        self._save_index()
        return card

    @staticmethod
    def _classify_modality(name: str, mime_type: str) -> str:
        lower = name.lower()
        if lower.endswith((".md", ".markdown")) or mime_type == "text/markdown":
            return "doc"
        if lower.endswith(".json") or mime_type == "application/json":
            return "json"
        if mime_type.startswith("image/") or lower.endswith((".png", ".jpg", ".jpeg", ".webp", ".svg")):
            return "image"
        if mime_type.startswith("video/") or lower.endswith((".mp4", ".mov", ".webm")):
            return "video"
        if mime_type.startswith("text/") or lower.endswith((".txt", ".log", ".yaml", ".yml", ".csv")):
            return "text"
        return "binary"

    @staticmethod
    def _analyze_attachment(
        name: str,
        dest_path: Path,
        raw_bytes: bytes,
        modality: str,
    ) -> tuple[str, dict[str, Any], list[str]]:
        if modality in ("doc", "text"):
            text = raw_bytes.decode("utf-8", errors="replace")
            lines = text.splitlines()
            headings = [
                f"L{idx}: {line.strip()}"
                for idx, line in enumerate(lines, start=1)
                if line.lstrip().startswith("#")
            ][:15]
            preview = lines[0][:120] if lines else ""
            return (
                f"{modality.upper()} '{name}' ({len(lines)} lines, {len(raw_bytes)}B): {preview}",
                {"line_count": len(lines), "headings": headings},
                [],
            )

        if modality == "json":
            parsed = json.loads(raw_bytes.decode("utf-8"))
            if isinstance(parsed, dict):
                keys = list(parsed.keys())[:25]
                schema_hint = {k: type(parsed[k]).__name__ for k in keys}
                return (
                    f"JSON object '{name}' with keys {keys}",
                    {"root_type": "object", "keys": keys, "types": schema_hint},
                    [],
                )
            if isinstance(parsed, list):
                sample_type = type(parsed[0]).__name__ if parsed else "empty"
                return (
                    f"JSON array '{name}' ({len(parsed)} items of {sample_type})",
                    {"root_type": "array", "length": len(parsed), "item_type": sample_type},
                    [],
                )
            return f"JSON scalar '{name}'", {"root_type": type(parsed).__name__}, []

        if modality == "image":
            dims = _read_png_dimensions(raw_bytes)
            dim_str = f"{dims[0]}x{dims[1]}" if dims else "unknown dimensions"
            return (
                f"Image '{name}' ({dim_str}, {len(raw_bytes)}B); attach FilePart for vision roles.",
                {"dimensions": dim_str},
                [],
            )

        if modality == "video":
            frames_dir = dest_path.parent / f"{dest_path.stem}-frames"
            frames_dir.mkdir(exist_ok=True)
            manifest_note = frames_dir / "timeline.json"
            manifest_note.write_text(
                json.dumps(
                    {
                        "source_video": dest_path.name,
                        "status": "indexed_for_keyframe_extraction",
                        "byte_size": len(raw_bytes),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            return (
                f"Video '{name}' ({len(raw_bytes)}B); keyframe timeline indexed.",
                {"frames_dir": str(frames_dir)},
                [manifest_note.resolve().as_uri()],
            )

        return (f"Binary attachment '{name}' ({len(raw_bytes)}B).", {}, [])


def _read_png_dimensions(raw_bytes: bytes) -> tuple[int, int] | None:
    """Parse width/height from PNG IHDR header without external dependencies."""
    if len(raw_bytes) >= 24 and raw_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        width, height = struct.unpack(">II", raw_bytes[16:24])
        return width, height
    return None
