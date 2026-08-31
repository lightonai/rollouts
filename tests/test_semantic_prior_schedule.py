from __future__ import annotations

import dataclasses

import pytest

from rollouts.semantic_prior.schedule import ARMS, build_app_strata, build_population_schedule


CONTRACT_HASH = "1" * 64


def test_exact_bytewise_strata_and_slot_cardinality() -> None:
    apps = ["eclair", "zeta", "alpha", "beta", "omega", "delta", "gamma", "eta", "theta"]
    strata = build_app_strata(apps)
    ordered = sorted(apps, key=lambda item: item.encode("utf-8"))
    assert len(strata) == 8
    assert [stratum.apps for stratum in strata] == [tuple(ordered[index::8]) for index in range(8)]

    schedule = build_population_schedule(CONTRACT_HASH, apps)
    assert len(schedule.blocks) == 32
    assert len(schedule.candidates) == 96
    assert len({candidate.candidate_id for candidate in schedule.candidates}) == 96
    for arm in ARMS:
        assert sum(candidate.arm == arm for candidate in schedule.candidates) == 32


def test_paired_seeds_and_balanced_precommitted_order() -> None:
    schedule = build_population_schedule(CONTRACT_HASH, [f"app-{index}" for index in range(24)])
    position_counts = [{arm: 0 for arm in ARMS} for _ in range(3)]
    for block in schedule.blocks:
        assert block.paired_slot_key_data() == {
            "stratum_id": block.stratum_id,
            "slot_id": block.slot_id,
        }
        assert tuple(candidate.arm for candidate in block.candidates) == block.arm_order
        assert len({candidate.paired_stream_sha256 for candidate in block.candidates}) == 1
        assert len({candidate.proposal_seed31 for candidate in block.candidates}) == 1
        for position, arm in enumerate(block.arm_order):
            position_counts[position][arm] += 1
    for counts in position_counts:
        assert max(counts.values()) - min(counts.values()) <= 1
    assert schedule == build_population_schedule(
        CONTRACT_HASH.upper(), [f"app-{index}" for index in range(24)]
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        schedule.blocks[0].slot_id = "replacement"


def test_app_names_and_contract_hash_fail_closed() -> None:
    with pytest.raises(ValueError):
        build_app_strata(["mail", "mail"])
    with pytest.raises(ValueError):
        build_app_strata(["mail", ""])
    with pytest.raises(ValueError):
        build_population_schedule("not-a-digest", ["mail"])
