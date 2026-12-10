"""Invalid UTF-8 and unpaired surrogate escapes, against Go encoding/json.

Expected values were produced by json.Unmarshal into map[string]any with Go
1.24 (each %q output transcribed).
"""

from __future__ import annotations

import pytest

from obey._core import _json as j
from obey._core.decoder import Decoder
from obey._core.errors import CoreError

R = "�"


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b'{"s":"a\xffb"}', {"s": f"a{R}b"}),
        (b'{"s":"\xe2\x82A"}', {"s": f"{R}{R}A"}),
        (b'{"s":"\xed\xa0\x80"}', {"s": R * 3}),
        (b'{"s":"\xf4\x90\x80\x80"}', {"s": R * 4}),
        (b'{"s":"\xc0\xaf"}', {"s": R * 2}),
        (b'{"s":"\\ud800x"}', {"s": f"{R}x"}),
        (b'{"s":"\\ud83d\\ude00"}', {"s": "\U0001f600"}),
        (b'{"s":"\\udc00\\ud800"}', {"s": R * 2}),
        (b'{"k\xff":1}', {f"k{R}": 1}),
    ],
)
def test_invalid_text_becomes_replacement_characters(data: bytes, expected: object) -> None:
    assert j.loads(data) == expected


@pytest.mark.parametrize("data", [b'{"s":"ok"}\xff', b'\xef\xbb\xbf{"s":"bom"}'])
def test_invalid_bytes_outside_strings_still_fail(data: bytes) -> None:
    with pytest.raises(CoreError):
        j.loads(data)


def test_record_with_invalid_utf8_keeps_original_bytes() -> None:
    raw = (
        b'{"protocol":"obey.session.run","version":1,"type":"assistant_content",'
        b'"session_id":"s1","content":"bad \xff\xfe text","final":true}'
    )
    decoder = Decoder("obey.session.run", 1)
    decoder.add(
        b'{"protocol":"obey.session.run","version":1,"type":"session_created",'
        b'"session_id":"s1","campaign_id":"c1"}'
    )
    record = decoder.add(raw)
    assert record.content == f"bad {R}{R} text"
    assert record.raw == raw
