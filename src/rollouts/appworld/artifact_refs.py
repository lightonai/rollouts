"""Typed, confined artifact reference auditing.

Reference fields are explicit. Suffix matching is intentionally absent
because semantic fields such as ``value_ref`` need not name files.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from .ownership import OwnershipError, resolved_descendant


class ArtifactReferenceError(ValueError):
    """Raised for a malformed, escaping, or missing artifact reference."""


def resolve_artifact_reference(root: Path, reference: str, *, must_exist: bool = True) -> Path:
    """Resolve a portable relative artifact reference beneath ``root``."""

    if not reference or "\\" in reference:
        raise ArtifactReferenceError("artifact reference must be nonempty POSIX syntax")
    pure = PurePosixPath(reference)
    if (
        pure.is_absolute()
        or str(pure) != reference
        or any(part in {"", ".", ".."} for part in pure.parts)
    ):
        raise ArtifactReferenceError("artifact reference is not a normalized relative path")
    try:
        resolved = resolved_descendant(root.joinpath(*pure.parts), root, must_exist=must_exist)
    except (OwnershipError, FileNotFoundError) as error:
        raise ArtifactReferenceError(f"invalid artifact reference: {reference}") from error
    if must_exist and not resolved.is_file():
        raise ArtifactReferenceError(f"artifact reference is not a file: {reference}")
    return resolved


def typed_references(
    value: Any,
    *,
    scalar_fields: frozenset[str],
    list_fields: frozenset[str],
) -> tuple[str, ...]:
    """Collect only explicitly typed reference fields from nested JSON values."""

    output: list[str] = []

    def visit(item: Any) -> None:
        if isinstance(item, Mapping):
            for key, child in item.items():
                if key in scalar_fields:
                    if not isinstance(child, str):
                        raise ArtifactReferenceError(f"{key} must be a string")
                    output.append(child)
                elif key in list_fields:
                    if not isinstance(child, list) or not all(
                        isinstance(reference, str) for reference in child
                    ):
                        raise ArtifactReferenceError(f"{key} must be a list of strings")
                    output.extend(child)
                else:
                    visit(child)
        elif isinstance(item, list):
            for child in item:
                visit(child)

    visit(value)
    return tuple(output)


def audit_typed_references(
    root: Path,
    records: Iterable[Any],
    *,
    scalar_fields: frozenset[str],
    list_fields: frozenset[str] = frozenset(),
    required_references: Iterable[str] = (),
) -> dict[str, Any]:
    """Audit explicit references and required evidence with no suffix guessing."""

    references: list[str] = []
    failures: list[dict[str, str]] = []
    try:
        for record in records:
            references.extend(
                typed_references(
                    record, scalar_fields=scalar_fields, list_fields=list_fields
                )
            )
    except ArtifactReferenceError as error:
        failures.append({"reason": "wrong_reference_type", "detail": str(error)})

    resolved: set[str] = set()
    for reference in sorted(set(references)):
        try:
            resolve_artifact_reference(root, reference)
        except ArtifactReferenceError as error:
            failures.append(
                {"reason": "invalid_or_missing_reference", "reference": reference, "detail": str(error)}
            )
        else:
            resolved.add(reference)

    required_valid: set[str] = set()
    for required in sorted(set(required_references)):
        try:
            resolve_artifact_reference(root, required)
        except ArtifactReferenceError as error:
            failures.append(
                {
                    "reason": "invalid_required_evidence",
                    "reference": required,
                    "detail": str(error),
                }
            )
        else:
            required_valid.add(required)
    for required in sorted(required_valid - resolved):
        failures.append({"reason": "unreferenced_required_evidence", "reference": required})

    return {
        "passed": not failures,
        "references": sorted(resolved),
        "reference_count": len(resolved),
        "failures": failures,
    }
