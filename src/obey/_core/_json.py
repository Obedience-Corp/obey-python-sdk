"""Strict JSON reading with Go encoding/json field semantics.

Each accessor reads one field the way the Go SDK's struct field of the same
type would: an absent key or JSON null gives the zero value, a value of the
wrong JSON type is an error. Integer rules are per field type:

- ``number``: a plain Go integer field. JSON number literal only, exact, in range.
- ``integer``: Go ``protocol.Integer``. JSON number or protojson decimal string,
  signed 64-bit. JSON null is an error, as in Go.
- ``unsigned``: Go ``protocol.Unsigned``. JSON number or unsigned decimal string.
- ``quoted_unsigned``: a Go ``uint64`` field tagged ``,string``. Decimal string only.

Float and exponent forms are always an error; nothing is rounded.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, NoReturn

from obey._core.errors import CoreError

INT32 = (-(1 << 31), (1 << 31) - 1)
INT64 = (-(1 << 63), (1 << 63) - 1)
UINT32 = (0, (1 << 32) - 1)
UINT64 = (0, (1 << 64) - 1)

_SIGNED_DECIMAL = re.compile(r"[+-]?[0-9]+")
_UNSIGNED_DECIMAL = re.compile(r"[0-9]+")

Object = Mapping[str, Any]


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(f"non-standard JSON constant {name}")


def loads(data: bytes | str, code: str = "protocol_error") -> Any:
    """Parse one JSON document. NaN and Infinity are rejected, as in Go."""
    text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise CoreError(code, f"invalid JSON: {exc}") from exc


def is_valid(data: bytes | str) -> bool:
    try:
        loads(data)
    except CoreError:
        return False
    return True


def document(value: Any, what: str, code: str = "protocol_error") -> Object:
    """A top-level struct decode target: null is the zero struct."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise CoreError(code, f"{what} is not a JSON object")
    return value


def _fail(key: str, expected: str, code: str) -> NoReturn:
    raise CoreError(code, f"field {key!r} is not {expected}")


def string(o: Object, key: str, code: str = "protocol_error") -> str:
    value = o.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        _fail(key, "a string", code)
    return value


def opt_string(o: Object, key: str, code: str = "protocol_error") -> str | None:
    value = o.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        _fail(key, "a string", code)
    return value


def boolean(o: Object, key: str, code: str = "protocol_error") -> bool:
    value = o.get(key)
    if value is None:
        return False
    if not isinstance(value, bool):
        _fail(key, "a boolean", code)
    return value


def opt_boolean(o: Object, key: str, code: str = "protocol_error") -> bool | None:
    value = o.get(key)
    if value is None:
        return None
    if not isinstance(value, bool):
        _fail(key, "a boolean", code)
    return value


def exact_number(value: Any, bounds: tuple[int, int]) -> int | None:
    """A JSON number literal that is an exact integer in range, else None."""
    if type(value) is not int:
        return None
    if not bounds[0] <= value <= bounds[1]:
        return None
    return value


def number(
    o: Object, key: str, bounds: tuple[int, int] = INT64, code: str = "protocol_error"
) -> int:
    value = o.get(key)
    if value is None:
        return 0
    parsed = exact_number(value, bounds)
    if parsed is None:
        _fail(key, "an exact integer number in range", code)
    return parsed


def opt_number(
    o: Object, key: str, bounds: tuple[int, int] = INT64, code: str = "protocol_error"
) -> int | None:
    if o.get(key) is None:
        return None
    return number(o, key, bounds, code)


def integer_value(value: Any, bounds: tuple[int, int] = INT64) -> int | None:
    """Go protocol.Integer / protocol.Unsigned: number literal or decimal string."""
    if isinstance(value, str):
        pattern = _SIGNED_DECIMAL if bounds[0] < 0 else _UNSIGNED_DECIMAL
        if not pattern.fullmatch(value):
            return None
        parsed = int(value, 10)
        if not bounds[0] <= parsed <= bounds[1]:
            return None
        return parsed
    return exact_number(value, bounds)


def integer(o: Object, key: str, code: str = "protocol_error") -> int:
    if key not in o:
        return 0
    parsed = integer_value(o[key], INT64)
    if parsed is None:
        _fail(key, "an exact signed 64-bit integer", code)
    return parsed


def opt_integer(o: Object, key: str, code: str = "protocol_error") -> int | None:
    if o.get(key) is None:
        return None
    return integer(o, key, code)


def unsigned(o: Object, key: str, code: str = "protocol_error") -> int:
    if key not in o:
        return 0
    parsed = integer_value(o[key], UINT64)
    if parsed is None:
        _fail(key, "an exact unsigned 64-bit integer", code)
    return parsed


def quoted_unsigned(o: Object, key: str, code: str = "protocol_error") -> int | None:
    value = o.get(key)
    if value is None or value == "null":
        return None
    if not isinstance(value, str) or not _UNSIGNED_DECIMAL.fullmatch(value):
        _fail(key, "an unsigned decimal string", code)
    parsed = int(value, 10)
    if parsed > UINT64[1]:
        _fail(key, "an unsigned 64-bit decimal string", code)
    return parsed


def obj(o: Object, key: str, code: str = "protocol_error") -> Object:
    """A nested struct value: absent or null gives an empty object."""
    value = o.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        _fail(key, "an object", code)
    return value


def opt_obj(o: Object, key: str, code: str = "protocol_error") -> Object | None:
    """A nested struct pointer: absent or null gives None."""
    value = o.get(key)
    if value is None:
        return None
    if not isinstance(value, dict):
        _fail(key, "an object", code)
    return value


def array(o: Object, key: str, code: str = "protocol_error") -> list[Any]:
    value = o.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        _fail(key, "an array", code)
    return value


def present(value: Any) -> bool:
    """Go ``present(json.RawMessage)``: the key exists and is not null."""
    return value is not None


def enum_text(value: Any) -> str:
    """Go ``enumText``: a JSON string's value, otherwise the compact JSON text."""
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)
