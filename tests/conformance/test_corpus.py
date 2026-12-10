"""Drive every vendored corpus fixture through the sans-IO core.

Mirrors obey-go-sdk internal/protocol/codec_test.go (TestCorpus) and
pkg/obey/result_test.go (TestResultCorpus). Every fixture is either asserted
here or listed in SKIPPED with the reason; a new fixture fails
``test_every_fixture_is_classified`` until it is placed.

Records are re-encoded from the parsed fixture with ``json.dumps``. Python
integers are exact, so this does not change any value the decoder sees.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from conformance_corpus import CORPUS
from obey import CleanupDisposition, EventKind, SessionRef, TurnRef, TurnStatus
from obey._core import _json as j
from obey._core.decoder import Decoder
from obey._core.doctor import decode_capabilities
from obey._core.envelope import decode_envelope
from obey._core.errors import CoreError
from obey._core.project import legacy_draft, marker_projection, project_activity, project_record
from obey._core.read_error import decode_read_error
from obey._core.records import RecordSplitter
from obey._core.result import Outcome, ResultBuilder
from obey._core.transcript import decode_row, page_from_value
from obey._core.turn import completed_attempt, decode_turn, decode_turn_state, wait_step
from obey._types import DEFAULT_BYTES

Fixture = dict[str, Any]

FIXTURES: dict[str, Fixture] = {
    path.stem: json.loads(path.read_bytes()) for path in sorted((CORPUS / "fixtures").iterdir())
}

SKIPPED = {
    "legacy_read_failure": (
        "Legacy read without --errors-json: empty stdout, exit 1, stderr only. "
        "Its label legacy_command_error is not a Go SDK error code; classifying it "
        "belongs to the read transport (a later slice). Go's TestCorpus only checks "
        "that its zero records are valid JSON."
    ),
}

SUCCESS = {"success", "success_with_cleanup_warning", "accepted"}

RESULT_CORPUS = {
    "v1_success",
    "v1_empty_unknown_usage",
    "v1_cleanup_warning",
    "v2_completed",
    "v2_cleanup_warning",
    "v2_daemon_failure",
    "v1_canceled",
    "v1_timeout",
    "unknown_raw_payload",
    "unknown_enum",
    "missing_terminal",
    "nonzero_completed",
}


def encode(record: Any) -> bytes:
    return json.dumps(record, ensure_ascii=False).encode()


def run_version(f: Fixture) -> int:
    return 2 if f["operation"] == "obey.session.run" and f["schema"] != "run-v1" else 1


def names(schema: str, exclude: frozenset[str] = frozenset()) -> list[str]:
    return [n for n, f in FIXTURES.items() if f["schema"] == schema and n not in exclude]


SPECIAL_RECORDS = frozenset({"record_limit", "malformed_json"})
DECODER = names("record", SPECIAL_RECORDS) + names("run-v1")
DOCTOR = names("doctor")
TURN = names("turn")
READ_ERROR = names("read-error")
RAW = names("raw", frozenset(SKIPPED))


def floats(value: Any) -> list[float]:
    if isinstance(value, float):
        return [value]
    if isinstance(value, dict):
        return [f for item in value.values() for f in floats(item)]
    if isinstance(value, list):
        return [f for item in value for f in floats(item)]
    return []


def test_reencoding_is_lossless_because_no_fixture_has_a_float() -> None:
    assert {name: floats(f) for name, f in FIXTURES.items() if floats(f)} == {}


def test_every_fixture_is_classified() -> None:
    classified = [*DECODER, *SPECIAL_RECORDS, *DOCTOR, *TURN, *READ_ERROR, *RAW, *SKIPPED]
    assert sorted(classified) == sorted(FIXTURES)
    assert len(FIXTURES) == 68
    assert set(DECODER) >= RESULT_CORPUS
    assert set(RAW) == {"attach_legacy_raw", "observe_legacy_raw", "read_transcript_page"}


def decoder_outcome(f: Fixture) -> CoreError | None:
    d = Decoder(f["operation"], run_version(f))
    try:
        for record in f["records"]:
            d.add(encode(record))
        d.finish(f["exit_code"])
    except CoreError as exc:
        return exc
    return None


@pytest.mark.parametrize("name", DECODER)
def test_decoder_expectation(name: str) -> None:
    f = FIXTURES[name]
    got = decoder_outcome(f)
    expected = f["expected"]
    if expected in SUCCESS:
        assert got is None, got
    elif expected in ("detached", "detached_with_drop"):
        assert got is not None
        assert got.code == "canceled"
    else:
        assert got is not None
        assert got.code == expected


@pytest.mark.parametrize("name", sorted(RESULT_CORPUS))
def test_result_expectation(name: str) -> None:
    f = FIXTURES[name]
    builder = ResultBuilder("obey.session.run", 1 if f["schema"] == "run-v1" else 2)
    parse_error: CoreError | None = None
    for record in f["records"]:
        try:
            builder.add(encode(record))
        except CoreError as exc:
            parse_error = exc
            break
    result, error = builder.finish(Outcome(exit_code=f["exit_code"]), parse_error)
    if f["expected"] in ("success", "success_with_cleanup_warning"):
        assert error is None, error
        if f["expected"] == "success_with_cleanup_warning":
            assert result.cleanup == CleanupDisposition.STOP_FAILED
        if name == "v2_completed":
            assert result.usage.cached_tokens == 9007199254740993
            assert result.usage.cost_usd_ticks == 10000000000
        assert result.usage.complete is None
        assert result.text != "" or name == "v1_empty_unknown_usage"
    else:
        assert error is not None
        assert error.code == f["expected"]
        assert error.partial == result


def test_malformed_json_is_a_protocol_error() -> None:
    raw = FIXTURES["malformed_json"]["raw_stdout"].encode()
    with pytest.raises(CoreError) as caught:
        decode_envelope(raw, "obey.session.run", 2)
    assert caught.value.code == "protocol_error"
    splitter = RecordSplitter(DEFAULT_BYTES)
    records = splitter.feed(raw) + splitter.finish()
    assert records
    with pytest.raises(CoreError):
        Decoder("obey.session.run", 2).add(records[0])


def feed_generated(case: dict[str, Any], splitter: RecordSplitter) -> None:
    chunk = case["repeat_byte"].encode() * (1 << 20)
    remaining = case["size"]
    while remaining > 0:
        piece = chunk[: min(len(chunk), remaining)]
        splitter.feed(piece)
        remaining -= len(piece)
    splitter.finish()


def test_record_limit_generated_case_is_output_limit() -> None:
    case = FIXTURES["record_limit"]["generated_case"]
    assert case["size"] == DEFAULT_BYTES + 1
    with pytest.raises(CoreError) as caught:
        feed_generated(case, RecordSplitter(DEFAULT_BYTES))
    assert caught.value.code == FIXTURES["record_limit"]["expected"]


@pytest.mark.parametrize("name", DOCTOR)
def test_doctor_expectation(name: str) -> None:
    f = FIXTURES[name]
    caps = decode_capabilities(encode(f["records"][0]))
    key, protocol = "session_run", "obey.session.run"
    if name == "doctor_reads_supported":
        key, protocol = "machine_read_errors", "obey.machine.error"
    if name == "old_binary_persistent_read":
        assert not caps.supports("machine_read_errors", "obey.machine.error", 1)
    assert caps.supports(key, protocol, 1)
    assert caps.health_status == f["records"][0].get("status", "")


@pytest.mark.parametrize("name", TURN)
def test_turn_expectation(name: str) -> None:
    f = FIXTURES[name]
    data = encode(f["records"][0])
    doc = decode_turn(data)
    assert doc.turn.ordinal == 9007199254740993
    assert doc.turn.id == "t1"
    state = decode_turn_state(data, TurnRef("c1", "s1", "t1"))
    assert state.raw == data
    if f["expected"] == "open_turn":
        wire = f["records"][0]["turn"]["status"]
        assert state.status == TurnStatus(f"TURN_{wire.upper()}")
        return
    assert f["expected"] == "result_unavailable"
    assert wait_step(state) == "retained"
    with pytest.raises(CoreError) as caught:
        completed_attempt(state)
    assert caught.value.code == "result_unavailable"


@pytest.mark.parametrize("name", READ_ERROR)
def test_read_error_expectation(name: str) -> None:
    f = FIXTURES[name]
    r = decode_read_error(encode(f["records"][0]), f["operation"])
    assert r.code == f["expected"]


def test_attach_legacy_raw_projects_each_arm() -> None:
    backfill, marker, live = (r for r in FIXTURES["attach_legacy_raw"]["records"])
    scope = SessionRef("c1", "s1")
    page = page_from_value({"entries": [backfill["backfill"]]}, scope)
    assert page.entries[0].sequence == 9007199254740993
    assert page.entries[0].content == "Done"
    m = marker_projection(marker["marker"], scope)
    assert m.high_water_sequence == 9007199254740993
    assert m.snapshot_version == 2
    assert m.current_turn_status == TurnStatus.COMPLETED
    assert m.pending_approvals[0].call_id == "call1"
    assert m.pending_approvals[0].expires_at is not None
    draft = legacy_draft(scope)
    project_activity(draft, live["live"])
    assert draft.kind == EventKind.MESSAGE_DELTA
    assert draft.delta is not None
    assert draft.delta.text == "Hi"
    assert draft.durable_sequence is None
    assert draft.turn_id == "t2"


def test_observe_legacy_raw_projects_a_drop() -> None:
    record = FIXTURES["observe_legacy_raw"]["records"][0]
    envelope = decode_envelope(
        encode(
            {
                "protocol": "legacy.observe",
                "version": 1,
                "type": "event",
                "payload_type": "local.v1.WatchAllActivityResponse",
                "payload": record,
            }
        ),
        "legacy.observe",
        1,
    )
    event = project_record(envelope)
    assert event.kind == EventKind.DROP
    assert event.dropped_count == 3
    assert event.session.session_id == "s1"


def test_read_transcript_page_numbers_are_exact() -> None:
    # Go only checks this fixture is valid JSON. Its top-level next_cursor/has_more
    # shape is not the session transcript page shape, so only rows are projected.
    record = FIXTURES["read_transcript_page"]["records"][0]
    assert j.is_valid(encode(record))
    row = decode_row(record["entries"][0])
    assert row.sequence == 9007199254740993
    assert row.turn_id == "t1"


def test_skips_name_real_fixtures() -> None:
    for name in SKIPPED:
        assert name in FIXTURES
