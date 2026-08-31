"""Canonical JSON and digest helpers used by native evidence.

Native SQLite state uses the same sorted compact JSON projection as the
executed AppWorld experiments. Protocol values use a stricter JCS subset.
The two encodings remain separate because SQLite integers can exceed the
exact I-JSON integer range.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any


class CanonicalizationError(ValueError):
    """Raised when a value is outside the experiment's JCS domain."""


_MAX_SAFE_INTEGER = (1 << 53) - 1


def json_value(value: Any) -> Any:
    """Convert native SQLite/Python values to an explicit JSON value.

    Unknown objects and non-finite numbers are rejected instead of being
    stringified.  Silent stringification would make native evidence depend on
    repr implementations and could hide invalid state.
    """

    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int):
        if abs(value) > _MAX_SAFE_INTEGER:
            raise CanonicalizationError("integer is outside the exact I-JSON range")
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CanonicalizationError("JCS forbids non-finite numbers")
        return value
    if isinstance(value, bytes):
        return {"base64": base64.b64encode(value).decode("ascii")}
    if isinstance(value, Mapping):
        converted: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise CanonicalizationError("JCS object keys must be strings")
            converted[key] = json_value(item)
        return converted
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        encoded = isoformat()
        if not isinstance(encoded, str):
            raise CanonicalizationError("isoformat() did not return a string")
        return encoded
    raise CanonicalizationError(f"unsupported JSON value type: {type(value).__name__}")


def native_json_value(value: Any) -> Any:
    """Match the archived native-state JSON projection exactly.

    Native SQLite evidence is not an I-JSON protocol payload: SQLite INTEGER
    values may use the full signed 64-bit range.  The frozen AppWorld base hash
    was computed with this permissive projection plus sorted compact JSON, so
    it must remain separate from :func:`jcs_dumps`.
    """

    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else {"nonfinite_float": repr(value)}
    if isinstance(value, bytes):
        return {"base64": base64.b64encode(value).decode("ascii")}
    if isinstance(value, Mapping):
        return {str(key): native_json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [native_json_value(item) for item in value]
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        try:
            return isoformat()
        except Exception:
            pass
    return str(value)


def native_canonical_dumps(value: Any) -> str:
    """Archived native-state canonical JSON (not RFC 8785 JCS)."""

    return json.dumps(
        native_json_value(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _validate_unicode(value: str) -> None:
    try:
        value.encode("utf-8", errors="strict")
        value.encode("utf-16-be", errors="strict")
    except UnicodeEncodeError as error:
        raise CanonicalizationError("JCS forbids lone Unicode surrogates") from error


def _utf16_sort_key(value: str) -> bytes:
    _validate_unicode(value)
    return value.encode("utf-16-be")


def _encode_string(value: str) -> str:
    _validate_unicode(value)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _encode_float(value: float) -> str:
    if not math.isfinite(value):
        raise CanonicalizationError("JCS forbids non-finite numbers")
    if value == 0:
        return "0"

    negative = value < 0
    absolute = -value if negative else value
    shortest = repr(absolute)
    decimal = Decimal(shortest)

    # ECMAScript uses fixed notation for [1e-6, 1e21), unlike Python repr.
    if 1e-6 <= absolute < 1e21:
        encoded = format(decimal, "f")
        if "." in encoded:
            encoded = encoded.rstrip("0").rstrip(".")
    else:
        sign, digits_tuple, exponent = decimal.as_tuple()
        del sign
        digits = "".join(str(digit) for digit in digits_tuple).lstrip("0") or "0"
        scientific_exponent = len(digits) + exponent - 1
        coefficient = digits[0]
        if len(digits) > 1:
            coefficient += "." + digits[1:].rstrip("0")
            coefficient = coefficient.rstrip(".")
        exponent_sign = "+" if scientific_exponent >= 0 else "-"
        encoded = f"{coefficient}e{exponent_sign}{abs(scientific_exponent)}"
    return "-" + encoded if negative else encoded


def jcs_dumps(value: Any) -> str:
    """Serialize the supported I-JSON domain in RFC 8785 ordering.

    Float digits start from CPython's shortest round-trippable representation
    and are reformatted to ECMAScript's fixed/exponent thresholds.  The frozen
    runtime pins CPython before this encoder is admitted.
    """

    value = json_value(value)

    def encode(item: Any) -> str:
        if item is None:
            return "null"
        if item is True:
            return "true"
        if item is False:
            return "false"
        if isinstance(item, str):
            return _encode_string(item)
        if isinstance(item, int):
            return str(item)
        if isinstance(item, float):
            return _encode_float(item)
        if isinstance(item, list):
            return "[" + ",".join(encode(child) for child in item) + "]"
        if isinstance(item, dict):
            keys = sorted(item, key=_utf16_sort_key)
            return "{" + ",".join(
                _encode_string(key) + ":" + encode(item[key]) for key in keys
            ) + "}"
        raise AssertionError(f"json_value returned unsupported type: {type(item).__name__}")

    return encode(value)


def jcs_bytes(value: Any) -> bytes:
    return jcs_dumps(value).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def object_sha256(value: Any) -> str:
    return sha256_bytes(jcs_bytes(value))


def native_object_sha256(value: Any) -> str:
    return sha256_bytes(native_canonical_dumps(value).encode("utf-8"))
