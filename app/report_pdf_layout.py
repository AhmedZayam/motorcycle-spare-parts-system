"""Shared A4 page sizing and full-width record pagination for PDF reports."""
from __future__ import annotations

from typing import Iterable, Sequence

MAX_REPORT_ROWS_PER_PAGE = 20


def fit_a4_columns(width_specs, *, left_margin, right_margin, mm):
    """Choose A4 portrait/landscape and make column widths fill the usable width.

    width_specs contains (minimum, maximum, preferred) widths in points.
    The orientation is selected from preferred content widths. Returned column
    widths always sum to the page's full printable width. When there is spare
    room, columns with greater allowed flexibility receive more of it; compact
    date, quantity and money columns therefore remain proportionally smaller.
    """
    from reportlab.lib.pagesizes import A4, landscape

    specs = []
    for low, high, preferred in width_specs:
        low = max(0.0, float(low))
        high = max(low, float(high))
        preferred = min(high, max(low, float(preferred)))
        specs.append((low, high, preferred))

    portrait_usable = A4[0] - left_margin - right_margin
    portrait_target = portrait_usable * 0.92
    preferred_total = sum(spec[2] for spec in specs)
    page = landscape(A4) if preferred_total > portrait_target else A4
    usable = page[0] - left_margin - right_margin

    if not specs:
        return page, [], usable

    minimums = [spec[0] for spec in specs]
    maximums = [spec[1] for spec in specs]
    preferred = [spec[2] for spec in specs]
    minimum_total = sum(minimums)
    preferred_total = sum(preferred)

    if preferred_total >= usable:
        if minimum_total >= usable:
            # Extremely wide tables: scale minimums proportionally so the
            # complete table still remains inside the A4 printable area.
            factor = usable / minimum_total if minimum_total else 1.0 / len(specs)
            widths = [width * factor for width in minimums]
        else:
            # Reduce preferred widths toward their minimums only as much as
            # required to fit the selected A4 orientation.
            factor = (usable - minimum_total) / (preferred_total - minimum_total)
            widths = [
                low + (want - low) * factor
                for low, want in zip(minimums, preferred)
            ]
    else:
        # First expand each column toward its content-aware maximum.
        widths = list(preferred)
        remaining = usable - sum(widths)
        capacities = [max(0.0, high - width) for high, width in zip(maximums, widths)]
        capacity_total = sum(capacities)
        if capacity_total:
            allocation = min(remaining, capacity_total)
            widths = [
                width + allocation * capacity / capacity_total
                for width, capacity in zip(widths, capacities)
            ]
            remaining -= allocation

        # If the page is still not filled after all preferred maxima are
        # reached, give extra space mostly to flexible descriptive columns.
        # The squared flexibility weight favours description/name columns and
        # keeps dates and numeric columns comparatively compact.
        if remaining > 0.0001:
            weights = [
                max((high - low) ** 2, 1.0)
                for low, high in zip(minimums, maximums)
            ]
            weight_total = sum(weights)
            widths = [
                width + remaining * weight / weight_total
                for width, weight in zip(widths, weights)
            ]

    # Correct floating-point rounding on the most flexible column so the
    # rendered table edge lands exactly on the right content margin.
    residual = usable - sum(widths)
    stretch_index = max(
        range(len(specs)),
        key=lambda index: (maximums[index] - minimums[index], widths[index])
    )
    widths[stretch_index] += residual

    return page, widths, usable


def iter_row_chunks(rows, max_rows=MAX_REPORT_ROWS_PER_PAGE):
    """Yield report data in groups of at most max_rows; an empty report yields []."""
    if max_rows < 1:
        raise ValueError('max_rows must be at least 1')
    values = list(rows)
    if not values:
        yield []
        return
    for start in range(0, len(values), max_rows):
        yield values[start:start + max_rows]
