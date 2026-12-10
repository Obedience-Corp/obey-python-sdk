"""Limits and timeouts must be finite, bounded numbers, or construction fails with
``invalid_options`` before any process starts."""

from __future__ import annotations

import math
import sys
import threading
from typing import Any

import pytest

from obey import AsyncClient, Client, Limits, ObeyError
from obey._ops import deadline_from

TOO_LONG = threading.TIMEOUT_MAX * 2


@pytest.mark.parametrize("grace", [math.nan, math.inf, -math.inf, TOO_LONG, -1.0, True, "1"])
def test_shutdown_grace_must_be_finite_and_bounded(grace: Any) -> None:
    with pytest.raises(ValueError, match="shutdown_grace"):
        Limits(shutdown_grace=grace).normalized()
    for factory in (Client, AsyncClient):
        with pytest.raises(ObeyError) as caught:
            factory(sys.executable, limits=Limits(shutdown_grace=grace))
        assert caught.value.code == "invalid_options"


@pytest.mark.parametrize(
    "field",
    [
        "max_record_bytes",
        "max_result_bytes",
        "max_shutdown_bytes",
        "stderr_tail_bytes",
        "event_queue_size",
    ],
)
@pytest.mark.parametrize("value", [1.5, math.nan, math.inf, True, "8", -1])
def test_size_limits_must_be_non_negative_integers(field: str, value: Any) -> None:
    with pytest.raises(ObeyError) as caught:
        Client(sys.executable, limits=Limits(**{field: value}))
    assert caught.value.code == "invalid_options"


def test_finite_limits_normalize() -> None:
    limits = Limits(shutdown_grace=0.25, event_queue_size=3).normalized()
    assert (limits.shutdown_grace, limits.event_queue_size) == (0.25, 3)
    assert Limits(shutdown_grace=3600).normalized().shutdown_grace == 3600


@pytest.mark.parametrize("timeout", [math.nan, -math.inf, -1.0, TOO_LONG, 1e300, True, "5"])
def test_timeouts_must_be_finite_and_bounded(timeout: Any) -> None:
    with pytest.raises(ObeyError) as caught:
        deadline_from(timeout, "run")
    assert caught.value.code == "invalid_options"


def test_infinite_timeout_means_no_deadline() -> None:
    assert deadline_from(math.inf, "run") is None
    assert deadline_from(None, "run") is None
    assert deadline_from(0, "run") is not None
