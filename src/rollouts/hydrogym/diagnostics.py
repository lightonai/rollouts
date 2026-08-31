"""Numerical and action-boundary diagnostics used in HydroGym runs.

The full learners and experiment runners are intentionally absent. These
functions are the portable checks that localized numerical failures and
rejected invalid actions in the recorded CPU experiments.
"""

from __future__ import annotations

import hashlib
import math
from typing import Any

import numpy as np


def jsonable(value: Any) -> Any:
    """Convert numerical values while preserving non-finite diagnostics."""

    if isinstance(value, np.ndarray):
        array = np.asarray(value)
        if np.iscomplexobj(array):
            return {"real": jsonable(array.real.tolist()), "imag": jsonable(array.imag.tolist())}
        return jsonable(array.tolist())
    if isinstance(value, (np.integer, np.floating, np.bool_)):
        return jsonable(value.item())
    if isinstance(value, complex):
        return {"real": jsonable(value.real), "imag": jsonable(value.imag)}
    if isinstance(value, float) and not math.isfinite(value):
        marker = "nan" if math.isnan(value) else ("+inf" if value > 0 else "-inf")
        return {"__nonfinite_float__": marker}
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value


def restore_nonfinite(value: Any) -> Any:
    """Restore the explicit markers emitted by :func:`jsonable`."""

    if isinstance(value, dict):
        if set(value) == {"__nonfinite_float__"}:
            marker = value["__nonfinite_float__"]
            if marker == "nan":
                return float("nan")
            if marker == "+inf":
                return float("inf")
            if marker == "-inf":
                return -float("inf")
            raise ValueError(f"unknown nonfinite marker: {marker}")
        return {key: restore_nonfinite(item) for key, item in value.items()}
    if isinstance(value, list):
        return [restore_nonfinite(item) for item in value]
    return value


def numeric_summary(array: np.ndarray) -> dict[str, Any]:
    """Return compact finite-value diagnostics for one array."""

    values = np.asarray(array)
    magnitudes = np.abs(values)
    return {
        "shape": list(values.shape),
        "dtype": values.dtype.str,
        "finite": bool(np.isfinite(values).all()),
        "min_abs": float(magnitudes.min(initial=0.0)),
        "max_abs": float(magnitudes.max(initial=0.0)),
        "mean_abs": float(magnitudes.mean()) if magnitudes.size else 0.0,
    }


def dns_accounting(
    dt: float,
    action_time: float = 10.0,
    save_time: float = 1.0,
) -> dict[str, int | float]:
    """Reproduce the simulator's nested step-count accounting."""

    save_block = int(save_time // dt)
    configured = int(action_time // dt)
    outer = int(configured // save_block)
    advanced = outer * save_block
    return {
        "dt": dt,
        "action_time": action_time,
        "save_time": save_time,
        "configured_floor_steps": configured,
        "save_block_steps": save_block,
        "trajectory_snapshots": outer,
        "state_advancing_dns_steps": advanced,
        "rk_substages": advanced * 5,
        "source_inner_scan_evaluations_before_compiler_cse": advanced * 2,
    }


def validate_action(action: Any) -> np.ndarray:
    """Validate HydroGym's native four-dimensional action boundary."""

    value = np.asarray(action, dtype=np.float64)
    if value.shape != (4,):
        raise ValueError(f"action shape must be (4,), received {value.shape}")
    if not np.isfinite(value).all():
        raise ValueError("action must contain only finite values")
    if (value < -0.5).any() or (value > 0.5).any():
        raise ValueError("action must be inside the native [-0.5, 0.5] bounds")
    return value


def array_diagnostics(value: Any) -> dict[str, Any]:
    """Hash an array and report finite counts and magnitudes."""

    array = np.asarray(value)
    finite = np.isfinite(array)
    magnitudes = np.abs(array[finite])
    return {
        "shape": list(array.shape),
        "dtype": str(array.dtype),
        "finite_count": int(finite.sum()),
        "size": int(array.size),
        "all_finite": bool(finite.all()),
        "maximum_absolute": float(magnitudes.max(initial=0.0)),
        "rms": float(np.sqrt(np.mean(np.square(magnitudes)))) if magnitudes.size else None,
        "sha256": hashlib.sha256(np.ascontiguousarray(array).tobytes()).hexdigest(),
    }


def first_nonfinite(value: Any) -> dict[str, Any] | None:
    """Locate the first non-finite value in row-major order."""

    array = np.asarray(value)
    mask = ~np.isfinite(array)
    if not mask.any():
        return None
    index = tuple(int(item) for item in np.argwhere(mask)[0])
    scalar = array[index]
    return {
        "index": list(index),
        "value": jsonable(scalar),
        "diagnostics": array_diagnostics(array),
    }
