import pytest

from obey._core.doctor import decode_capabilities
from obey._core.errors import CoreError


@pytest.mark.parametrize(
    "document",
    [
        b"{}",
        b'{"schema":"future","version":3,"capabilities":{}}',
        b'{"schema":"obey.doctor","version":3,"capabilities":{"x":{"protocol":"p","versions":[1.5]}}}',
        b'{"schema":"obey.doctor","version":3,"capabilities":{"x":{"protocol":"p","versions":["1"]}}}',
        b'{"schema":"obey.doctor","version":0,"capabilities":{}}',
        b'{"schema":"obey.doctor","version":1,"capabilities":null}',
        b'{"schema":"obey.doctor","version":1,"capabilities":{"x":{"protocol":"p","versions":[]}}}',
        b'{"schema":"obey.doctor","version":1,"capabilities":{"x":{"protocol":"p","versions":[0]}}}',
        b"not json",
    ],
)
def test_malformed_capability_documents_are_unsupported_protocol(document: bytes) -> None:
    with pytest.raises(CoreError) as caught:
        decode_capabilities(document)
    assert caught.value.code == "unsupported_protocol"


def test_failing_health_and_unknown_protocols_are_kept() -> None:
    data = (
        b'{"schema":"obey.doctor","version":9,"status":"fail",'
        b'"capabilities":{"x":{"protocol":"unknown.future","versions":[7]}}}'
    )
    caps = decode_capabilities(data)
    assert caps.health_status == "fail"
    assert caps.supports("x", "unknown.future", 7)
    assert not caps.supports("x", "unknown.future", 1)
    assert not caps.supports("x", "other", 7)
    assert caps.raw == data
    with pytest.raises(TypeError):
        caps.protocols["y"] = caps.protocols["x"]  # type: ignore[index]
