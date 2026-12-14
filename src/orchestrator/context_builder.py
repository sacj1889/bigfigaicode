"""4-Layer ContextBuilder assembling minimal, contract-anchored ContextManifests."""

from __future__ import annotations

import ast
from pathlib import Path

from src.orchestrator.state_machine import SDLCPhase
from src.shared.attachments import AttachmentVault
from src.shared.context_models import ContextManifest, ContextRef


class ContextBuilder:
    """Selects pinned docs, contracts, 1-hop AST dependencies, and attachment cards."""

    def __init__(self, workspace_root: Path, attachment_vault: AttachmentVault) -> None:
        self.workspace_root = workspace_root
        self.attachment_vault = attachment_vault

    def build_for_work_unit(
        self,
        phase: SDLCPhase,
        context_id: str,
        role: str,
        target_files: list[str] | None = None,
        supported_modalities: set[str] | None = None,
        archive_ref: str | None = None,
    ) -> ContextManifest:
        """Assemble a schema-validated ContextManifest across all 4 layers."""
        # Layer 1: Pinned Truth
        state_path = self.workspace_root / "docs" / "STATE.md"
        constraints_path = self.workspace_root / "docs" / "01-constraints.md"
        state_ref = ContextRef(
            uri=state_path.resolve().as_uri(),
            kind="state",
            summary="Compacted live system truth",
        )
        pinned_refs = [
            ContextRef(
                uri=constraints_path.resolve().as_uri(),
                kind="constraints",
                summary="Technical constraints and compaction SLOs",
            )
        ]
        north_star = self.workspace_root / "docs" / "00-north-star.md"
        if north_star.exists():
            pinned_refs.append(
                ContextRef(
                    uri=north_star.resolve().as_uri(),
                    kind="doc",
                    summary="Project North Star & non-goals",
                )
            )

        # Layer 2: Locked Contracts
        task_refs: list[ContextRef] = []
        contracts_dir = self.workspace_root / "contracts" / "schemas"
        if contracts_dir.exists():
            for schema_file in sorted(contracts_dir.glob("*.json")):
                task_refs.append(
                    ContextRef(
                        uri=schema_file.resolve().as_uri(),
                        kind="contract",
                        summary=f"Locked contract schema: {schema_file.name}",
                    )
                )

        # Layer 3: Target Files + 1-Hop Python AST Imports
        seen_paths: set[Path] = set()
        for rel in target_files or []:
            candidate = (self.workspace_root / rel).resolve()
            if not candidate.exists():
                continue
            seen_paths.add(candidate)
            task_refs.append(
                ContextRef(
                    uri=candidate.as_uri(),
                    kind="test" if "tests" in candidate.parts else "source",
                    summary=f"Primary target file: {rel}",
                )
            )
            for dep in self._discover_one_hop_imports(candidate):
                if dep not in seen_paths:
                    seen_paths.add(dep)
                    task_refs.append(
                        ContextRef(
                            uri=dep.as_uri(),
                            kind="source",
                            line_range="1-60",
                            summary=f"1-hop import interface slice for {dep.name}",
                        )
                    )

        # Layer 4: Durable Attachments (Cards + Modality-Filtered URIs)
        cards, _native_parts = self.attachment_vault.hydrate_for_role(
            context_id=context_id,
            role=role,
            supported_modalities=supported_modalities,
        )

        return ContextManifest(
            phase=int(phase),
            state_ref=state_ref,
            pinned_refs=pinned_refs,
            task_refs=task_refs,
            attachment_refs=[c.to_dict() for c in cards],
            archive_ref=archive_ref,
        )

    def _discover_one_hop_imports(self, source_file: Path) -> list[Path]:
        """Parse Python imports to locate direct local dependency modules."""
        if source_file.suffix != ".py":
            return []
        try:
            tree = ast.parse(source_file.read_text(encoding="utf-8"))
        except (SyntaxError, OSError):
            return []

        deps: list[Path] = []
        for node in ast.walk(tree):
            module_name: str | None = None
            if isinstance(node, ast.ImportFrom) and node.module:
                module_name = node.module
            elif isinstance(node, ast.Import) and node.names:
                module_name = node.names[0].name
            if not module_name:
                continue

            rel_path = Path(*module_name.split(".")).with_suffix(".py")
            candidate = (self.workspace_root / rel_path).resolve()
            if candidate.exists() and candidate.is_file():
                deps.append(candidate)
        return deps
