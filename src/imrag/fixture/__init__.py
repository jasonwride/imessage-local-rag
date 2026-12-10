"""Synthetic chat.db fixture: lets the pipeline be built and tested without real messages."""

from imrag.fixture.build import FixtureResult, build_fixture

__all__ = ["FixtureResult", "build_fixture"]
