"""Shared pytest fixtures for M1 tests."""

from pathlib import Path

import pytest

from helpers import FakeClock

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def sample_atom():
    return (FIXTURES / "arxiv_sample.xml").read_text(encoding="utf-8")


@pytest.fixture
def empty_atom():
    return (FIXTURES / "arxiv_empty.xml").read_text(encoding="utf-8")