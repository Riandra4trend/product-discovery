"""Money handling. Every amount is a ``Decimal`` in THB; binary floats never touch a price."""

from decimal import ROUND_HALF_UP, Decimal

SATANG = Decimal("0.01")


def round_satang(amount: Decimal) -> Decimal:
    """Round half-up to whole satang (2 decimals), as PR5 requires for VAT."""
    return amount.quantize(SATANG, rounding=ROUND_HALF_UP)


def format_thb(amount: Decimal) -> str:
    """Render an amount the way the catalog does, e.g. ``฿3,960.00``."""
    return f"฿{round_satang(amount):,.2f}"
