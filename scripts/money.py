"""Exact PKR money helpers.

All persisted monetary amounts are integer paisa. Quantities remain Decimal-compatible.
Rounding policy: ROUND_HALF_UP to the nearest paisa for each calculated line/batch.
"""
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable, Sequence, TypeVar

T = TypeVar("T")
_PAISE = Decimal("1")
_RUPEE = Decimal("100")


def to_paisa(value) -> int:
    """Convert a PKR rupee amount to integer paisa without binary-float arithmetic."""
    amount = Decimal(str(value))
    if not amount.is_finite():
        raise ValueError("Money amount must be finite.")
    paisa = (amount * _RUPEE).quantize(_PAISE, rounding=ROUND_HALF_UP)
    return int(paisa)


def from_paisa(value: int) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("Persisted money must be an integer number of paisa.")
    return (Decimal(value) / _RUPEE).quantize(Decimal("0.01"))


def format_pkr(value_paisa: int) -> str:
    amount = from_paisa(value_paisa)
    return f"Rs. {amount:,.2f}"


def line_total_paisa(quantity, unit_price_paisa: int) -> int:
    if isinstance(unit_price_paisa, bool) or not isinstance(unit_price_paisa, int):
        raise TypeError("Unit price must be integer paisa.")
    qty = Decimal(str(quantity))
    if not qty.is_finite() or qty < 0:
        raise ValueError("Quantity must be finite and non-negative.")
    return int((qty * Decimal(unit_price_paisa)).quantize(_PAISE, rounding=ROUND_HALF_UP))


def calculate_tax_paisa(taxable_amount_paisa: int, tax_percentage) -> int:
    if isinstance(taxable_amount_paisa, bool) or not isinstance(taxable_amount_paisa, int):
        raise TypeError("Taxable amount must be integer paisa.")
    rate = Decimal(str(tax_percentage))
    if taxable_amount_paisa < 0 or not rate.is_finite() or rate < 0:
        raise ValueError("Taxable amount and tax rate must be non-negative.")
    return int(
        (Decimal(taxable_amount_paisa) * rate / Decimal("100"))
        .quantize(_PAISE, rounding=ROUND_HALF_UP)
    )


def weighted_unit_cost_paisa(total_cost_paisa: int, total_quantity) -> int:
    qty = Decimal(str(total_quantity))
    if not isinstance(total_cost_paisa, int) or total_cost_paisa < 0 or qty <= 0:
        raise ValueError("A non-negative integer cost and positive quantity are required.")
    return int((Decimal(total_cost_paisa) / qty).quantize(_PAISE, rounding=ROUND_HALF_UP))


def allocate_proportionally_paisa(total_paisa: int, weighted_items: Sequence[tuple[T, object]]) -> list[tuple[T, int]]:
    """Allocate integer paisa by largest remainder; output always sums exactly to total."""
    if isinstance(total_paisa, bool) or not isinstance(total_paisa, int) or total_paisa < 0:
        raise ValueError("Total must be a non-negative integer number of paisa.")
    weights = [(key, Decimal(str(weight))) for key, weight in weighted_items]
    if any(not weight.is_finite() or weight < 0 for _, weight in weights):
        raise ValueError("Allocation weights must be finite and non-negative.")
    total_weight = sum((weight for _, weight in weights), Decimal("0"))
    if total_paisa == 0:
        return [(key, 0) for key, _ in weights]
    if total_weight <= 0:
        raise ValueError("At least one positive allocation weight is required.")

    exact = [(key, Decimal(total_paisa) * weight / total_weight) for key, weight in weights]
    floors = [(key, int(value // 1), value - int(value // 1)) for key, value in exact]
    remaining = total_paisa - sum(value for _, value, _ in floors)
    order = sorted(range(len(floors)), key=lambda i: (-floors[i][2], i))
    additions = {i: 0 for i in range(len(floors))}
    for i in order[:remaining]:
        additions[i] = 1
    return [(key, value + additions[i]) for i, (key, value, _) in enumerate(floors)]
