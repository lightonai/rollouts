"""SHA-256/JCS seed namespaces for paired experiment streams."""

from __future__ import annotations

import hashlib
from typing import Any

from .canonical import canonical_bytes


def _contract_digest(value: str) -> str:
    if len(value) != 64:
        raise ValueError("contract_source_sha256 must contain 64 hexadecimal characters")
    try:
        int(value, 16)
    except ValueError as error:
        raise ValueError("contract_source_sha256 is not hexadecimal") from error
    return value.lower()


def seed31(parts: list[Any]) -> int:
    digest = hashlib.sha256(canonical_bytes(parts)).digest()
    return int.from_bytes(digest[:8], "big") % (1 << 31)


def paired_stream_digest(contract_source_sha256: str, stratum_id: str, slot_id: str) -> bytes:
    payload = [_contract_digest(contract_source_sha256), stratum_id, slot_id]
    return hashlib.sha256(canonical_bytes(payload)).digest()


def prior_seed(contract_source_sha256: str, stratum_id: str) -> int:
    return seed31([_contract_digest(contract_source_sha256), "prior", stratum_id])


def proposal_seed(contract_source_sha256: str, stratum_id: str, slot_id: str) -> int:
    return seed31([_contract_digest(contract_source_sha256), "proposal", stratum_id, slot_id])


def solver_seed(contract_source_sha256: str, exact_task_key: str, attempt_index: int) -> int:
    if not 0 <= attempt_index < 8:
        raise ValueError("solver attempt_index must be in 0..7")
    return seed31([_contract_digest(contract_source_sha256), "solver", exact_task_key, attempt_index])
