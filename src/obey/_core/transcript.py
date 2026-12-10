"""Transcript pages and rows: internal/protocol/transcript.go, pkg/obey/history.go."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from obey._core import _json as j
from obey._core.errors import CoreError
from obey._core.timestamps import parse_rfc3339
from obey._types import SessionRef, TranscriptEntry, TranscriptPage


@dataclass(frozen=True, slots=True)
class TranscriptRow:
    id: str
    session_id: str
    camp_id: str
    sequence: int
    timestamp: str
    actor: str
    kind: str
    activity_type: Any
    content: str
    tool_name: str
    tool_call_id: str
    success: bool | None
    error: str
    metadata: str
    turn_id: str
    attempt_id: str


def decode_row(value: Any) -> TranscriptRow:
    o = j.document(value, "transcript entry")
    return TranscriptRow(
        id=j.string(o, "id"),
        session_id=j.string(o, "session_id"),
        camp_id=j.string(o, "campaign_id"),
        sequence=j.unsigned(o, "sequence_number"),
        timestamp=j.string(o, "timestamp"),
        actor=j.string(o, "actor"),
        kind=j.string(o, "kind"),
        activity_type=o.get("activity_type"),
        content=j.string(o, "content"),
        tool_name=j.string(o, "tool_name"),
        tool_call_id=j.string(o, "tool_call_id"),
        success=j.opt_boolean(o, "success"),
        error=j.string(o, "error"),
        metadata=j.string(o, "metadata_json"),
        turn_id=j.string(o, "turn_id"),
        attempt_id=j.string(o, "attempt_id"),
    )


@dataclass(frozen=True, slots=True)
class TranscriptDocument:
    entries: list[Any]
    next_cursor: str
    has_more: bool


def decode_document(value: Any) -> TranscriptDocument:
    o = j.document(value, "transcript page")
    page = j.obj(o, "page")
    return TranscriptDocument(
        entries=j.array(o, "entries"),
        next_cursor=j.string(page, "next_cursor"),
        has_more=j.boolean(page, "has_more"),
    )


def _activity_type(value: Any) -> str:
    if value is None:
        return ""
    return j.enum_text(value)


def _metadata(text: str) -> Any:
    if text == "":
        return None
    try:
        return j.loads(text)
    except CoreError:
        return text


def page_from_value(value: Any, ref: SessionRef, raw: bytes = b"") -> TranscriptPage:
    """Project a transcript page, requiring every entry to be in ``ref``'s scope.

    Raises CoreError ``scope_mismatch`` for a foreign entry and ``protocol_error``
    for a malformed one.
    """
    doc = decode_document(value)
    entries: list[TranscriptEntry] = []
    for item in doc.entries:
        row = decode_row(item)
        if row.session_id != ref.session_id or row.camp_id != ref.camp_id:
            raise CoreError(
                "scope_mismatch", "transcript entry differs from requested camp/session"
            )
        if row.id == "" or row.sequence == 0:
            raise CoreError("protocol_error", "transcript entry lacks durable identity/sequence")
        entries.append(
            TranscriptEntry(
                id=row.id,
                session=ref,
                sequence=row.sequence,
                activity_type=_activity_type(row.activity_type),
                timestamp=parse_rfc3339(row.timestamp, "transcript timestamp")
                if row.timestamp
                else None,
                actor=row.actor,
                kind=row.kind,
                content=row.content,
                tool_name=row.tool_name,
                tool_call_id=row.tool_call_id,
                error=row.error,
                turn_id=row.turn_id,
                attempt_id=row.attempt_id,
                success=row.success,
                metadata=_metadata(row.metadata),
                raw=item,
            )
        )
    return TranscriptPage(
        entries=tuple(entries), next_cursor=doc.next_cursor, has_more=doc.has_more, raw=raw
    )


def decode_transcript_page(data: bytes, ref: SessionRef) -> TranscriptPage:
    return page_from_value(j.loads(data), ref, bytes(data))
