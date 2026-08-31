"""Deterministic eight-stratum, 96-slot paired population schedule."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Iterable, Literal

from .canonical import canonical_bytes
from .seeds import paired_stream_digest, proposal_seed


Arm = Literal["native_evidence_only", "generic_task_shapes", "automatic_intent"]
ARMS: tuple[Arm, ...] = (
    "native_evidence_only",
    "generic_task_shapes",
    "automatic_intent",
)


def _contract_hash(value: str) -> str:
    if not isinstance(value, str) or len(value) != 64:
        raise ValueError("contract_source_sha256 must be a 64-character hexadecimal digest")
    try:
        int(value, 16)
    except ValueError as error:
        raise ValueError("contract_source_sha256 must be hexadecimal") from error
    return value.lower()


def _digest(parts: list[object]) -> bytes:
    return hashlib.sha256(canonical_bytes(parts)).digest()


@dataclass(frozen=True)
class AppStratum:
    ordinal: int
    stratum_id: str
    apps: tuple[str, ...]


@dataclass(frozen=True)
class CandidateSlot:
    candidate_id: str
    stratum_id: str
    slot_id: str
    arm: Arm
    paired_stream_sha256: str
    proposal_seed31: int
    proposal_seed_parts: tuple[str, str, str, str]


@dataclass(frozen=True)
class PairedBlock:
    block_index: int
    stratum_id: str
    slot_id: str
    paired_slot_key: tuple[tuple[str, str], ...]
    arm_order: tuple[Arm, Arm, Arm]
    candidates: tuple[CandidateSlot, CandidateSlot, CandidateSlot]

    def paired_slot_key_data(self) -> dict[str, str]:
        return dict(self.paired_slot_key)


@dataclass(frozen=True)
class PopulationSchedule:
    contract_source_sha256: str
    strata: tuple[AppStratum, ...]
    blocks: tuple[PairedBlock, ...]

    @property
    def candidates(self) -> tuple[CandidateSlot, ...]:
        return tuple(candidate for block in self.blocks for candidate in block.candidates)

    def candidate(self, candidate_id: str) -> CandidateSlot:
        matches = [candidate for candidate in self.candidates if candidate.candidate_id == candidate_id]
        if len(matches) != 1:
            raise KeyError(candidate_id)
        return matches[0]


def build_app_strata(app_names: Iterable[str]) -> tuple[AppStratum, ...]:
    names = list(app_names)
    if any(not isinstance(name, str) or not name for name in names):
        raise ValueError("ordinary app names must be nonempty strings")
    if len(set(names)) != len(names):
        raise ValueError("ordinary app names must be unique")
    assigned: list[list[str]] = [[] for _ in range(8)]
    for index, name in enumerate(sorted(names, key=lambda item: item.encode("utf-8"))):
        assigned[index % 8].append(name)
    return tuple(
        AppStratum(index, f"stratum-{index}", tuple(apps))
        for index, apps in enumerate(assigned)
    )


def _balanced_orders(
    contract_source_sha256: str,
    block_keys: list[tuple[str, str]],
) -> dict[tuple[str, str], tuple[Arm, Arm, Arm]]:
    ranked = sorted(
        block_keys,
        key=lambda key: (
            _digest([contract_source_sha256, "arm-order-rank", key[0], key[1]]),
            key,
        ),
    )
    result: dict[tuple[str, str], tuple[Arm, Arm, Arm]] = {}
    for group_start in range(0, len(ranked), 3):
        group = ranked[group_start : group_start + 3]
        group_digest = _digest(
            [contract_source_sha256, "arm-order-group", [[item[0], item[1]] for item in group]]
        )
        base = tuple(
            sorted(
                ARMS,
                key=lambda arm: (_digest([group_digest.hex(), arm]), arm.encode("utf-8")),
            )
        )
        for offset, key in enumerate(group):
            rotated = base[offset:] + base[:offset]
            result[key] = rotated  # type: ignore[assignment]
    return result


def build_population_schedule(
    contract_source_sha256: str,
    app_names: Iterable[str],
) -> PopulationSchedule:
    contract_hash = _contract_hash(contract_source_sha256)
    strata = build_app_strata(app_names)
    block_keys = [(stratum.stratum_id, f"slot-{slot}") for stratum in strata for slot in range(4)]
    orders = _balanced_orders(contract_hash, block_keys)
    blocks = []
    for block_index, (stratum_id, slot_id) in enumerate(block_keys):
        paired_hash = paired_stream_digest(contract_hash, stratum_id, slot_id).hex()
        seed = proposal_seed(contract_hash, stratum_id, slot_id)
        candidates_by_arm = {
            arm: CandidateSlot(
                candidate_id=hashlib.sha256(
                    canonical_bytes([contract_hash, "candidate", stratum_id, slot_id, arm])
                ).hexdigest(),
                stratum_id=stratum_id,
                slot_id=slot_id,
                arm=arm,
                paired_stream_sha256=paired_hash,
                proposal_seed31=seed,
                proposal_seed_parts=(contract_hash, "proposal", stratum_id, slot_id),
            )
            for arm in ARMS
        }
        order = orders[(stratum_id, slot_id)]
        blocks.append(
            PairedBlock(
                block_index,
                stratum_id,
                slot_id,
                (("slot_id", slot_id), ("stratum_id", stratum_id)),
                order,
                tuple(candidates_by_arm[arm] for arm in order),  # type: ignore[arg-type]
            )
        )
    schedule = PopulationSchedule(contract_hash, strata, tuple(blocks))
    if len(schedule.blocks) != 32 or len(schedule.candidates) != 96:
        raise AssertionError("frozen population cardinality violated")
    for arm in ARMS:
        if sum(candidate.arm == arm for candidate in schedule.candidates) != 32:
            raise AssertionError("frozen per-arm cardinality violated")
    return schedule
