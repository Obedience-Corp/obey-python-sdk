import contextlib

import pytest

from obey import ObeyCanceledError, ObeyError, ObeyTimeoutError, SessionRef
from obey.errors import error_for


def test_timeout_is_a_timeout_error_with_sdk_fields() -> None:
    err = error_for("timeout", "deadline", operation="run", session=SessionRef("c", "s"))
    assert isinstance(err, ObeyTimeoutError)
    assert isinstance(err, TimeoutError)
    assert isinstance(err, ObeyError)
    assert err.code == "timeout"
    assert err.session == SessionRef("c", "s")
    assert str(err) == "run: timeout: deadline"
    with pytest.raises(TimeoutError):
        raise err


def test_canceled_and_unknown_codes() -> None:
    assert type(error_for("canceled")) is ObeyCanceledError
    future = error_for("future_code", details={"opaque": 2**53 + 1})
    assert type(future) is ObeyError
    assert future.details == {"opaque": 2**53 + 1}


def test_empty_optional_strings_become_none() -> None:
    err = ObeyError("protocol_error", turn_id="", idempotency_key="k", call_id="")
    assert err.turn_id is None
    assert err.call_id is None
    assert err.idempotency_key == "k"


def test_errors_work_with_context_managers_that_set_tracebacks() -> None:
    with contextlib.suppress(ObeyTimeoutError):
        raise ObeyTimeoutError("timeout")
    with pytest.raises(ObeyError) as caught, contextlib.ExitStack():
        raise ObeyCanceledError("canceled", operation="run")
    assert caught.value.__traceback__ is not None


def test_empty_session_ref_becomes_none() -> None:
    assert ObeyError("protocol_error", session=SessionRef("", "")).session is None
    assert ObeyError("protocol_error", session=SessionRef("c", "")).session == SessionRef("c", "")
