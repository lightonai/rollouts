"""Fail-closed path and AppWorld cache ownership helpers.

No AppWorld dependency is imported here. A privileged runtime supplies the
exact cache mapping and entry closer.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Mapping, MutableMapping
from pathlib import Path
from typing import Any, TypeVar


class OwnershipError(RuntimeError):
    """Raised when a destructive or privileged target is not exactly owned."""


T = TypeVar("T")


def resolved_descendant(path: Path, owner: Path, *, must_exist: bool = False) -> Path:
    """Return a resolved strict descendant or raise.

    Equality with ``owner`` is deliberately rejected.  Existing symlinks are
    resolved before containment is checked.
    """

    resolved_owner = owner.resolve(strict=True)
    resolved_path = path.resolve(strict=must_exist)
    if resolved_path == resolved_owner:
        raise OwnershipError("target is the owner root, not a descendant")
    try:
        resolved_path.relative_to(resolved_owner)
    except ValueError as error:
        raise OwnershipError("target escapes its owner root") from error
    return resolved_path


def remove_owned_tree(path: Path, owner: Path) -> Path:
    """Remove one existing owned directory and prove it is absent."""

    if path.is_symlink():
        raise OwnershipError("refusing to recursively remove a symlink")
    resolved_path = resolved_descendant(path, owner, must_exist=True)
    if not resolved_path.is_dir():
        raise OwnershipError("owned removal target is not a directory")
    shutil.rmtree(resolved_path)
    if resolved_path.exists() or resolved_path.is_symlink():
        raise OwnershipError("owned runtime remains after removal")
    return resolved_path


def owned_cache_keys(cache_keys: Mapping[str, Any] | list[str] | tuple[str, ...], runtime: Path) -> tuple[str, ...]:
    """Enumerate absolute cache paths that are strict descendants of runtime."""

    runtime_resolved = runtime.resolve(strict=False)
    runtime_lexical = runtime.absolute()
    keys = cache_keys.keys() if isinstance(cache_keys, Mapping) else cache_keys
    owned: list[str] = []
    for key in keys:
        key_path = Path(key)
        if not key_path.is_absolute():
            raise OwnershipError("cache keys must be absolute paths")
        try:
            key_path.absolute().relative_to(runtime_lexical)
            lexically_owned = True
        except ValueError:
            lexically_owned = False
        resolved_key = key_path.resolve(strict=False)
        if resolved_key == runtime_resolved:
            raise OwnershipError("cache key unexpectedly names the runtime root")
        try:
            resolved_key.relative_to(runtime_resolved)
        except ValueError:
            if lexically_owned:
                raise OwnershipError("cache key lexically owned by runtime escapes through a symlink")
            continue
        owned.append(key)
    return tuple(sorted(owned))


def reset_owned_cache_entries(
    cache: MutableMapping[str, T],
    runtime: Path,
    close_entry: Callable[[str, T], None],
) -> tuple[str, ...]:
    """Close and remove exactly the entries beneath ``runtime``.

    An entry is removed only after its closer returns successfully.  A closer
    failure is propagated and leaves that key visible for fail-closed audit.
    """

    selected = owned_cache_keys(cache, runtime)
    for key in selected:
        entry = cache[key]
        close_entry(key, entry)
        del cache[key]
    remaining = owned_cache_keys(cache, runtime)
    if remaining:
        raise OwnershipError(f"owned cache entries remain: {remaining}")
    return selected


def assert_no_owned_cache_keys(cache: Mapping[str, Any], runtime: Path) -> None:
    remaining = owned_cache_keys(cache, runtime)
    if remaining:
        raise OwnershipError(f"owned cache entries remain: {remaining}")
