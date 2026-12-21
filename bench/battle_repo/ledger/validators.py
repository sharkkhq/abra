"""ISO date and reference validation helpers."""

from __future__ import annotations
from datetime import date


def parse_iso_date(text: str) -> date:
    return date.fromisoformat(text.strip())
