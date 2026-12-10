"""CLI capability document decoding, ported from internal/protocol/doctor.go."""

from __future__ import annotations

from obey._core import _json as j
from obey._core.errors import failure
from obey._types import Capabilities, ProtocolSupport, frozen_mapping

_CODE = "unsupported_protocol"


def decode_capabilities(data: bytes) -> Capabilities:
    """Decode ``obey doctor --json --capabilities-only`` output.

    Every failure is ``unsupported_protocol``: a CLI that cannot produce a valid
    capability document cannot be used for any machine protocol. A valid
    document with a failing health status is still valid.
    """
    o = j.document(j.loads(data, _CODE), "doctor document", _CODE)
    schema = j.string(o, "schema", _CODE)
    version = j.number(o, "version", code=_CODE)
    status = j.string(o, "status", _CODE)
    raw_caps = o.get("capabilities")
    if raw_caps is not None and not isinstance(raw_caps, dict):
        raise failure(_CODE, "capabilities is not an object")
    protocols: dict[str, ProtocolSupport] = {}
    for key, value in (raw_caps or {}).items():
        support = j.document(value, "capability", _CODE)
        protocol = j.string(support, "protocol", _CODE)
        versions: list[int] = []
        for item in j.array(support, "versions", _CODE):
            parsed = j.exact_number(item, j.INT64)
            if parsed is None:
                raise failure(_CODE, "capability version is not an integer")
            versions.append(parsed)
        protocols[key] = ProtocolSupport(protocol, tuple(versions))
    if schema != "obey.doctor" or version < 1 or raw_caps is None:
        raise failure(_CODE, "missing doctor schema/capabilities")
    for entry in protocols.values():
        if entry.protocol == "" or not entry.versions:
            raise failure(_CODE, "malformed capability")
        if any(v < 1 for v in entry.versions):
            raise failure(_CODE, "invalid capability version")
    return Capabilities(
        schema=schema,
        report_version=version,
        protocols=frozen_mapping(protocols),
        health_status=status,
        raw=bytes(data),
    )
