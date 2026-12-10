import pytest

from obey._core.errors import CoreError
from obey._core.records import RecordSplitter


def split(chunks: list[bytes], limit: int = 64) -> list[bytes]:
    splitter = RecordSplitter(limit)
    out: list[bytes] = []
    for chunk in chunks:
        out += splitter.feed(chunk)
    return out + splitter.finish()


def test_fragmented_writes_reassemble_records() -> None:
    data = b'{"a":1}\n{"b":2}\n'
    for size in (1, 2, 3, 5, len(data)):
        chunks = [data[i : i + size] for i in range(0, len(data), size)]
        assert split(chunks) == [b'{"a":1}', b'{"b":2}']


def test_final_record_without_trailing_newline_is_returned_at_finish() -> None:
    splitter = RecordSplitter(64)
    assert splitter.feed(b'{"a":1}\n{"b"') == [b'{"a":1}']
    assert splitter.feed(b":2}") == []
    assert splitter.finish() == [b'{"b":2}']


def test_empty_lines_are_records_and_crlf_is_kept() -> None:
    assert split([b"\n{}\r\n"]) == [b"", b"{}\r"]


def test_limit_counts_the_newline() -> None:
    assert split([b"x" * 7 + b"\n"], limit=8) == [b"x" * 7]
    assert split([b"x" * 8], limit=8) == [b"x" * 8]
    with pytest.raises(CoreError) as caught:
        split([b"x" * 8 + b"\n"], limit=8)
    assert caught.value.code == "output_limit"


def test_limit_across_fragments_without_newline() -> None:
    splitter = RecordSplitter(8)
    splitter.feed(b"xxxx")
    with pytest.raises(CoreError):
        splitter.feed(b"xxxxx")


def test_records_before_an_oversized_one_are_kept_then_the_limit_is_raised() -> None:
    splitter = RecordSplitter(8)
    assert not splitter.failed
    assert splitter.feed(b"ok\n" + b"x" * 20) == [b"ok"]
    assert splitter.failed
    with pytest.raises(CoreError):
        splitter.feed(b"\n")
    with pytest.raises(CoreError):
        splitter.finish()
