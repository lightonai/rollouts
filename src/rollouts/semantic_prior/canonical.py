"""RFC 8785 JSON canonicalization used by the paired schedule.

Python and ECMAScript use the same shortest-round-trip binary64 conversion,
but choose different fixed/scientific notation around ``1e-6`` and ``1e21``.
The small formatter below applies the ECMAScript/JCS notation thresholds to
Python's shortest representation.  Protocol-authored numbers remain bounded
integers; float support exists because public schema/evidence envelopes are
arbitrary JSON.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from typing import Any


MAX_SAFE_INTEGER = (1 << 53) - 1


class CanonicalizationError(ValueError):
    """Raised when a value is outside the protocol's JCS-safe subset."""


def _validate_string(value: str) -> None:
    for character in value:
        codepoint = ord(character)
        if 0xD800 <= codepoint <= 0xDFFF:
            raise CanonicalizationError("lone UTF-16 surrogate is not valid Unicode")


def _utf16_sort_key(value: str) -> bytes:
    _validate_string(value)
    return value.encode("utf-16-be")


def _float_json(value: float) -> str:
    if not math.isfinite(value):
        raise CanonicalizationError("non-finite numbers are not valid JSON")
    if value == 0:
        return "0"
    text = repr(value).lower()
    if "e" not in text:
        return text
    mantissa, exponent_text = text.split("e")
    exponent = int(exponent_text)
    negative = mantissa.startswith("-")
    unsigned = mantissa[1:] if negative else mantissa
    digits = unsigned.replace(".", "")
    decimal_position = 1 + exponent
    sign = "-" if negative else ""
    magnitude = abs(value)
    if 1e-6 <= magnitude < 1e21:
        if decimal_position <= 0:
            return sign + "0." + "0" * (-decimal_position) + digits
        if decimal_position >= len(digits):
            return sign + digits + "0" * (decimal_position - len(digits))
        return sign + digits[:decimal_position] + "." + digits[decimal_position:]
    coefficient = digits[0]
    if len(digits) > 1:
        coefficient += "." + digits[1:]
    exponent_sign = "+" if exponent >= 0 else "-"
    return sign + coefficient + "e" + exponent_sign + str(abs(exponent))


def canonical_json(value: Any) -> str:
    """Return compact canonical JSON for the supported protocol subset."""

    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        if abs(value) > MAX_SAFE_INTEGER:
            raise CanonicalizationError("integer exceeds the interoperable JCS range")
        return str(value)
    if isinstance(value, float):
        return _float_json(value)
    if isinstance(value, str):
        _validate_string(value)
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, Mapping):
        for key in value:
            if not isinstance(key, str):
                raise CanonicalizationError("JSON object keys must be strings")
        fields = []
        for key in sorted(value, key=_utf16_sort_key):
            fields.append(f"{canonical_json(key)}:{canonical_json(value[key])}")
        return "{" + ",".join(fields) + "}"
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return "[" + ",".join(canonical_json(item) for item in value) + "]"
    raise CanonicalizationError(f"unsupported JSON value: {type(value).__name__}")


def canonical_bytes(value: Any) -> bytes:
    return canonical_json(value).encode("utf-8")


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def strict_json_loads(text: str) -> Any:
    """Parse one JSON value, rejecting duplicate names and non-JSON constants."""

    def object_from_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise CanonicalizationError(f"duplicate JSON object name {key!r}")
            result[key] = value
        return result

    def invalid_constant(value: str) -> None:
        raise CanonicalizationError(f"non-JSON numeric constant {value!r}")

    value = json.loads(
        text,
        object_pairs_hook=object_from_pairs,
        parse_constant=invalid_constant,
    )
    # Reject lone surrogates anywhere, even when the caller need not canonicalize
    # the original byte layout (for example, solver assistant turns).
    canonical_json(value)
    return value
