"""Deterministic pricing, implementing the customer's rules PR1–PR8. No model computes a number.

All amounts are ``Decimal`` THB excluding VAT unless a name says otherwise.
"""

from collections.abc import Sequence
from decimal import Decimal
from enum import StrEnum

from pydantic import Field

from paperlane.domain.money import round_satang
from paperlane.domain.product import FrozenModel, Product

VAT_RATE = Decimal("0.07")  # PR1, PR5
DELIVERY_FEE = Decimal("150.00")  # PR4, per order
FREE_DELIVERY_THRESHOLD = Decimal("3000.00")  # PR4, on the subtotal before VAT


class PriceBasis(StrEnum):
    LIST = "list"
    VOLUME = "volume"
    SALE = "sale"


class UnitPrice(FrozenModel):
    amount: Decimal
    basis: PriceBasis
    tier_min_qty: int | None = None


class PriceLimit(FrozenModel):
    """A customer's ceiling: a maximum per pack (PR6) or an order budget (PR7)."""

    amount: Decimal = Field(gt=0)
    includes_vat: bool = False
    vat_stated: bool = False  # False: the customer did not say, so PR7 assumes VAT is excluded


class QuoteLine(FrozenModel):
    sku: str
    name: str
    packs: int
    pack_description: str
    unit_price: UnitPrice
    list_price: Decimal
    line_total: Decimal


class Quote(FrozenModel):
    lines: tuple[QuoteLine, ...]
    subtotal: Decimal
    delivery: Decimal
    vat: Decimal
    total: Decimal

    @property
    def total_before_vat(self) -> Decimal:
        return self.subtotal + self.delivery

    @property
    def free_delivery_shortfall(self) -> Decimal | None:
        """How much more would make delivery free, when delivery is charged."""
        return FREE_DELIVERY_THRESHOLD - self.subtotal if self.delivery else None


class BudgetCheck(FrozenModel):
    budget: PriceLimit
    compared_amount: Decimal  # the quote total, with or without VAT to match the budget
    within_budget: bool


class TierHint(FrozenModel):
    """Buying up to the next volume tier costs no more than the requested quantity."""

    sku: str
    packs: int
    unit_price: Decimal
    line_total: Decimal
    current_line_total: Decimal


class UnavailableItemError(ValueError):
    def __init__(self, product: Product) -> None:
        super().__init__(f"{product.sku} is {product.stock.value.replace('_', ' ')}")
        self.product = product


def unit_price(product: Product, packs: int) -> UnitPrice:
    """PR3: a sale price wins outright. PR2: otherwise the highest tier whose minimum is met."""
    if packs < 1:
        raise ValueError("quantity must be at least one pack")
    if product.sale_price is not None:
        return UnitPrice(amount=product.sale_price, basis=PriceBasis.SALE)
    tiers = [tier for tier in product.tiers if tier.min_qty <= packs]
    if not tiers:
        return UnitPrice(amount=product.list_price, basis=PriceBasis.LIST)
    best = max(tiers, key=lambda tier: tier.min_qty)
    return UnitPrice(amount=best.unit_price, basis=PriceBasis.VOLUME, tier_min_qty=best.min_qty)


def within_limit(amount: Decimal, limit: PriceLimit) -> bool:
    """PR6: compare the unit price actually paid at the requested quantity, before VAT."""
    comparable = amount * (1 + VAT_RATE) if limit.includes_vat else amount
    return comparable <= limit.amount


def build_quote(order: Sequence[tuple[Product, int]]) -> Quote:
    """PR4/PR5/PR8. Repeated SKUs are merged so the volume tier sees the full quantity (PR2)."""
    packs_by_sku: dict[str, int] = {}
    products: dict[str, Product] = {}
    for product, packs in order:
        if packs < 1:
            raise ValueError(f"{product.sku}: quantity must be at least one pack")
        if not product.is_available:
            raise UnavailableItemError(product)
        packs_by_sku[product.sku] = packs_by_sku.get(product.sku, 0) + packs
        products[product.sku] = product
    if not packs_by_sku:
        raise ValueError("a quote needs at least one item")
    lines = tuple(_line(products[sku], packs) for sku, packs in packs_by_sku.items())
    subtotal = sum((line.line_total for line in lines), Decimal("0.00"))
    delivery = Decimal("0.00") if subtotal >= FREE_DELIVERY_THRESHOLD else DELIVERY_FEE
    vat = round_satang((subtotal + delivery) * VAT_RATE)
    return Quote(
        lines=lines, subtotal=subtotal, delivery=delivery, vat=vat, total=subtotal + delivery + vat
    )


def check_budget(quote: Quote, budget: PriceLimit) -> BudgetCheck:
    """PR7: a budget excludes VAT unless the customer said otherwise."""
    compared = quote.total if budget.includes_vat else quote.total_before_vat
    return BudgetCheck(
        budget=budget, compared_amount=compared, within_budget=compared <= budget.amount
    )


def cheaper_tier_hint(product: Product, packs: int) -> TierHint | None:
    """Point out when the next volume tier would cost the same or less in total."""
    next_tiers = [tier for tier in product.tiers if tier.min_qty > packs]
    if product.sale_price is not None or not next_tiers:
        return None
    tier = min(next_tiers, key=lambda candidate: candidate.min_qty)
    current = unit_price(product, packs).amount * packs
    upgraded = tier.unit_price * tier.min_qty
    if upgraded > current:
        return None
    return TierHint(
        sku=product.sku,
        packs=tier.min_qty,
        unit_price=tier.unit_price,
        line_total=upgraded,
        current_line_total=current,
    )


def _line(product: Product, packs: int) -> QuoteLine:
    price = unit_price(product, packs)
    return QuoteLine(
        sku=product.sku,
        name=product.name,
        packs=packs,
        pack_description=product.pack_description,
        unit_price=price,
        list_price=product.list_price,
        line_total=price.amount * packs,
    )
