"""Integer edges for each Go field type the core decodes."""

from typing import Any

import pytest

from obey._core import _json as j
from obey._core.envelope import parse_envelope
from obey._core.errors import CoreError


def read(reader: Any, value: str, *args: Any) -> Any:
    return reader(j.loads('{"v":' + value + "}"), "v", *args)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("9007199254740993", 2**53 + 1),
        ('"9007199254740993"', 2**53 + 1),
        ("9223372036854775807", 2**63 - 1),
        ('"-9223372036854775808"', -(2**63)),
        ('"+5"', 5),
        ('"05"', 5),
        ("-5", -5),
    ],
)
def test_signed_integer_accepts_exact_numbers_and_decimal_strings(
    value: str, expected: int
) -> None:
    assert read(j.integer, value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "1e3",
        "1.0",
        '"1e3"',
        '"1.0"',
        "9223372036854775808",
        '"9223372036854775808"',
        "true",
        "null",
        '" 5"',
        '"5 "',
        '"1_000"',
        '"\\u0661"',
        '""',
        "[]",
    ],
)
def test_signed_integer_rejects_inexact_and_out_of_range(value: str) -> None:
    with pytest.raises(CoreError) as caught:
        read(j.integer, value)
    assert caught.value.code == "protocol_error"


@pytest.mark.parametrize(
    ("value", "expected"),
    [("18446744073709551615", 2**64 - 1), ('"18446744073709551615"', 2**64 - 1), ('"0"', 0)],
)
def test_unsigned_accepts_full_uint64(value: str, expected: int) -> None:
    assert read(j.unsigned, value) == expected


@pytest.mark.parametrize(
    "value", ["-1", '"-1"', '"+1"', "18446744073709551616", '"18446744073709551616"', "1e3", "1.1"]
)
def test_unsigned_rejects_sign_overflow_and_floats(value: str) -> None:
    with pytest.raises(CoreError):
        read(j.unsigned, value)


@pytest.mark.parametrize("value", ['"5"', "1.0", "1e3", "true", "2147483648"])
def test_plain_number_fields_take_json_numbers_only(value: str) -> None:
    with pytest.raises(CoreError):
        read(j.number, value, j.INT32)


def test_plain_number_field_exact_at_int64_edges() -> None:
    assert read(j.number, "9007199254740993") == 2**53 + 1
    assert read(j.number, "-9223372036854775808") == -(2**63)
    with pytest.raises(CoreError):
        read(j.number, "9223372036854775808")


def test_absent_and_null_give_zero_values_where_go_does() -> None:
    assert j.integer({}, "v") == 0
    assert j.unsigned({}, "v") == 0
    assert j.number({"v": None}, "v") == 0
    assert j.opt_integer({"v": None}, "v") is None
    assert j.string({"v": None}, "v") == ""


def test_envelope_high_water_sequence_is_a_decimal_string_field() -> None:
    def parse(value: str) -> int | None:
        return parse_envelope(
            ('{"high_water_sequence":' + value + "}").encode()
        ).high_water_sequence

    assert parse('"18446744073709551615"') == 2**64 - 1
    assert parse("null") is None
    assert parse('"null"') is None
    for bad in ("5", '"+5"', '"1e3"', '"-1"', '"18446744073709551616"'):
        with pytest.raises(CoreError):
            parse(bad)


@pytest.mark.parametrize("text", ["NaN", "Infinity", "-Infinity", '{"v":NaN}'])
def test_non_standard_constants_are_rejected(text: str) -> None:
    with pytest.raises(CoreError):
        j.loads(text)


def test_bool_is_not_an_integer() -> None:
    with pytest.raises(CoreError):
        read(j.number, "true")
    with pytest.raises(CoreError):
        read(j.boolean, '"true"')
