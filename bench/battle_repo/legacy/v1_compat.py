"""Archived v1 USD-only formatter (DO NOT MODIFY — kept for historical regression audit)."""


def legacy_v1_usd_format(cents: int) -> str:
    return f"${cents / 100:.2f}"
