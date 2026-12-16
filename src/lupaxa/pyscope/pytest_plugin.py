"""Optional pytest fixtures. The plugin loads when the package is installed."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from lupaxa.pyscope.clock import VirtualClock
from lupaxa.pyscope.engine import isolated_state, virtual_time


@pytest.fixture
def pyscope_clock() -> Iterator[VirtualClock]:
    """A virtual clock and a store that other tests cannot see."""
    with isolated_state(), virtual_time() as clock:
        yield clock
