from __future__ import annotations

from datetime import UTC, datetime

import pytest

from newsletter.config import load_settings

NOW = datetime(2026, 12, 3, 14, 0, tzinfo=UTC)  # a Thursday


@pytest.fixture
def settings():
    return load_settings()
