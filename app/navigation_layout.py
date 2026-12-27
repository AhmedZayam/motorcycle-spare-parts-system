"""Responsive layout rules for the desktop quick-task navigation."""
from __future__ import annotations


def quick_action_columns(width: int) -> int:
    """Return a responsive column count without hiding any quick action."""
    width = max(0, int(width))
    if width < 680:
        return 3
    if width < 980:
        return 4
    return 6


def quick_action_positions(width: int, count: int = 6) -> tuple[tuple[int, int], ...]:
    """Return grid positions for every quick action at the requested width."""
    columns = quick_action_columns(width)
    return tuple((index // columns, index % columns) for index in range(max(0, int(count))))
