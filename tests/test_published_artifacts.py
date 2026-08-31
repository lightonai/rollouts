from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
TRAJECTORY_ROOT = PROJECT_ROOT / "trajectories" / "appworld-causal-frontier-reset-correction"


def records(path: Path) -> list[object]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_every_json_artifact_parses() -> None:
    paths = sorted(PROJECT_ROOT.glob("attempts/**/*.json")) + sorted(
        PROJECT_ROOT.glob("trajectories/**/*.json")
    )
    assert paths
    for path in paths:
        json.loads(path.read_text(encoding="utf-8"))


def test_every_jsonl_artifact_parses() -> None:
    paths = sorted(PROJECT_ROOT.glob("attempts/**/*.jsonl")) + sorted(
        PROJECT_ROOT.glob("trajectories/**/*.jsonl")
    )
    assert paths
    for path in paths:
        records(path)


def test_causal_artifact_manifest_is_complete() -> None:
    manifest = json.loads((TRAJECTORY_ROOT / "manifest.json").read_text(encoding="utf-8"))
    declared = manifest["files"]
    actual = {
        path.relative_to(TRAJECTORY_ROOT).as_posix()
        for path in TRAJECTORY_ROOT.rglob("*")
        if path.is_file() and path.name != "manifest.json"
    }
    assert manifest["file_count"] == 45
    assert set(declared) == actual
    assert manifest["declared_bytes"] == sum(item["bytes"] for item in declared.values())
    for relative, expected in declared.items():
        payload = (TRAJECTORY_ROOT / relative).read_bytes()
        assert len(payload) == expected["bytes"]
        assert hashlib.sha256(payload).hexdigest() == expected["sha256"]


def test_all_matched_arms_have_complete_recorded_traces() -> None:
    metrics = json.loads((TRAJECTORY_ROOT / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["decision"] == "causal_capability_advanced"
    assert metrics["by_arm"]["causal"]["passing_seed_count"] == 3
    assert metrics["by_arm"]["baseline"]["passing_seed_count"] == 0
    for seed in (149, 151, 157):
        causal = TRAJECTORY_ROOT / "seeds" / str(seed) / "causal"
        baseline = TRAJECTORY_ROOT / "seeds" / str(seed) / "baseline"
        assert len(records(causal / "trace.jsonl")) == 5
        assert len(records(causal / "chain-replay.jsonl")) == 4
        edge_checks = records(causal / "edge-checks.jsonl")
        assert len(edge_checks) == 3
        assert all(check["passed"] for check in edge_checks)
        assert len(records(baseline / "trace.jsonl")) == 24
        assert records(baseline / "chain-replay.jsonl") == []
        assert records(baseline / "edge-checks.jsonl") == []


def test_accepted_task_public_trajectories_are_complete_and_redacted() -> None:
    root = PROJECT_ROOT / "trajectories" / "appworld-accepted-task"
    source = records(root / "source-trajectory.jsonl")
    validation = records(root / "validation-trajectories.jsonl")
    solver = records(root / "solver-trajectories.jsonl")
    assert len(source) == 1
    assert len(validation) == 12
    assert len(solver) == 8
    assert all(row["complete"] is True for row in source + validation + solver)
    assert all(row["events"] for row in source + validation + solver)
    assert all(row["initial_state"]["database_sha256"] for row in source + validation + solver)
    assert all(row["final_state"]["database_sha256"] for row in source + validation + solver)
    assert all(row["solved"] is True for row in solver)
    published = "\n".join(path.read_text(encoding="utf-8") for path in root.iterdir())
    assert "securepass123" not in published
    assert '"eyJ' not in published
    assert re.search(r"/Users/[^/\s]+", published) is None
