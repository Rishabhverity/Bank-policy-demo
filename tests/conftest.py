"""Shared pytest setup.

Pin BP_FIXED_NOW so business-clock-dependent seed data and rules stay
deterministic. Local/UI .env leaves FIXED_NOW empty for a live clock.
"""

from __future__ import annotations

import os

# Must run before app.config.get_settings is first resolved by test imports.
os.environ["BP_FIXED_NOW"] = "2026-10-01T09:00:00+05:30"

from app.config import get_settings  # noqa: E402

get_settings.cache_clear()
