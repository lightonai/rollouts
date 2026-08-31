from __future__ import annotations

import math

import numpy as np
import pytest

from rollouts.hydrogym.diagnostics import (
    array_diagnostics,
    dns_accounting,
    first_nonfinite,
    jsonable,
    numeric_summary,
    restore_nonfinite,
    validate_action,
)


def test_native_action_boundary() -> None:
    action = validate_action([-0.5, 0.0, 0.25, 0.5])
    assert action.dtype == np.float64
    for invalid in ([0.0, 0.0, 0.0], [0.0, 0.0, 0.0, float("nan")], [0.0, 0.0, 0.0, 0.5001]):
        with pytest.raises(ValueError):
            validate_action(invalid)


def test_nonfinite_forensics_are_json_safe_and_deterministic() -> None:
    array = np.array([[1.0, float("nan")], [float("inf"), -2.0]])
    first = first_nonfinite(array)
    assert first is not None
    assert first["index"] == [0, 1]
    assert first["value"] == {"__nonfinite_float__": "nan"}
    assert first["diagnostics"]["finite_count"] == 2
    assert not first["diagnostics"]["all_finite"]
    assert first["diagnostics"]["maximum_absolute"] == 2.0
    assert first["diagnostics"] == array_diagnostics(array.copy())
    assert first_nonfinite(np.zeros((2, 2))) is None


def test_nonfinite_markers_round_trip() -> None:
    restored = restore_nonfinite(jsonable([float("nan"), float("inf"), -float("inf")]))
    assert math.isnan(restored[0])
    assert restored[1:] == [float("inf"), -float("inf")]
    with pytest.raises(ValueError):
        restore_nonfinite({"__nonfinite_float__": "unknown"})


def test_numeric_summary_and_dns_accounting() -> None:
    summary = numeric_summary(np.array([-2.0, 0.0, 1.0]))
    assert summary["finite"]
    assert summary["min_abs"] == 0.0
    assert summary["max_abs"] == 2.0
    assert summary["mean_abs"] == 1.0
    accounting = dns_accounting(1 / 256)
    assert accounting["state_advancing_dns_steps"] == 2560
    assert accounting["rk_substages"] == 12800
