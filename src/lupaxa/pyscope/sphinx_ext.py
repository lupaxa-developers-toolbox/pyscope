"""Optional Sphinx directive. Sphinx is not a runtime dependency."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def contract_documentation(path: str) -> str:
    """Render discovered policies as reStructuredText. The path is not imported."""
    from lupaxa.pyscope.discover import scan_tree

    lines = ["Execution policies", ""]
    for declaration in scan_tree(Path(path)):
        lines.append(f"* ``{declaration.qualname}`` — {declaration.decorator} (line {declaration.line})")
    return "\n".join(lines)


def setup(app: Any) -> dict[str, object]:
    """Register the ``pyscope`` directive. docutils is imported here."""
    from docutils import nodes  # type: ignore[import-untyped]
    from docutils.parsers.rst import Directive  # type: ignore[import-untyped]

    from lupaxa.pyscope.version import get_version

    class PyScopeDirective(Directive):
        required_arguments = 1

        def run(self) -> list[Any]:
            text = contract_documentation(self.arguments[0])
            return [nodes.literal_block(text, text)]

    app.add_directive("pyscope", PyScopeDirective)
    return {"version": get_version(), "parallel_read_safe": True}
