"""Look for policy problems that can be seen from declarations and plain values.

Findings are errors, warnings, or unresolved items. This is not a proof of safety.
"""

from __future__ import annotations

from dataclasses import dataclass

from lupaxa.pyscope.discover import Declaration


@dataclass(frozen=True)
class Finding:
    """One analysis result."""

    severity: str
    code: str
    message: str
    line: int = 0
    path: str = ""


def analyse_declarations(declarations: tuple[Declaration, ...]) -> tuple[Finding, ...]:
    """Check a scan result. Dynamic arguments are reported as unresolved, not as failures."""
    findings: list[Finding] = []
    seen: dict[tuple[str, str], Declaration] = {}
    for declaration in declarations:
        identity = next((value for name, value in declaration.parameters if name == "identifier"), "")
        if identity:
            key = (declaration.path, identity)
            if key in seen:
                findings.append(Finding("error", "duplicate-identifier", f"Identifier {identity} is repeated.", declaration.line, declaration.path))
            seen[key] = declaration
        if declaration.unresolved:
            findings.append(Finding("unresolved", "dynamic", f"{declaration.decorator} has arguments that were not literal: {', '.join(declaration.unresolved)}.", declaration.line, declaration.path))
        findings.extend(_static_rules(declaration))
    return tuple(findings)


def _static_rules(declaration: Declaration) -> list[Finding]:
    values = {name: _literal(value) for name, value in declaration.parameters}
    found: list[Finding] = []
    if declaration.decorator == "concurrency":
        limit = values.get("limit")
        units = values.get("units")
        if isinstance(limit, int) and isinstance(units, int) and units > limit:
            found.append(Finding("error", "impossible-capacity", "Concurrency units exceed the pool limit.", declaration.line, declaration.path))
    if declaration.decorator == "retry":
        attempts = values.get("attempts", values.get("retries"))
        if attempts is None and "attempts" not in declaration.unresolved and "retries" not in declaration.unresolved:
            found.append(Finding("warning", "unbounded-retry", "Retry has no literal attempt limit in this declaration.", declaration.line, declaration.path))
    if declaration.decorator == "execution_window" and "timezone" not in values and "timezone" not in declaration.unresolved:
        found.append(Finding("warning", "implicit-timezone", "Execution window has no explicit time zone. The runtime default is UTC.", declaration.line, declaration.path))
    return found


def _literal(value: str) -> object:
    if value in {"True", "False", "None"}:
        return {"True": True, "False": False, "None": None}[value]
    try:
        return int(value)
    except ValueError:
        return value
