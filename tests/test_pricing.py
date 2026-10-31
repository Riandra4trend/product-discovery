"""The customer's pricing rules PR1-PR8, at their boundaries."""

from decimal import Decimal

import pytest

from paperlane.domain.product import StockStatus
from paperlane.pricing import (
    PriceBasis,
    PriceLimit,
    UnavailableItemError,
    build_quote,
    cheaper_tier_hint,
    check_budget,
    unit_price,
    within_limit,
)
from tests.factories import make_product, tiers

FLYERS = make_product(
    sku="FLY", list_price=Decimal("205.00"), tiers=tiers((5, "192.70"), (20, "180.40"))
)


@pytest.mark.parametrize(
    ("packs", "price", "basis"),
    [
        (4, "205.00", PriceBasis.LIST),
        (5, "192.70", PriceBasis.VOLUME),
        (19, "192.70", PriceBasis.VOLUME),
        (20, "180.40", PriceBasis.VOLUME),
    ],
)
def test_highest_volume_tier_met_applies_per_item(
    packs: int, price: str, basis: PriceBasis
) -> None:
    result = unit_price(FLYERS, packs)
    assert (result.amount, result.basis) == (Decimal(price), basis)  # PR2


def test_sale_price_replaces_volume_pricing_even_when_a_tier_is_met() -> None:
    on_sale = FLYERS.model_copy(update={"sale_price": Decimal("199.00")})
    assert unit_price(on_sale, 50).amount == Decimal("199.00")  # PR3


@pytest.mark.parametrize(("list_price", "delivery"), [("2999.99", "150.00"), ("3000.00", "0.00")])
def test_delivery_is_free_from_exactly_3000(list_price: str, delivery: str) -> None:
    quote = build_quote([(make_product(list_price=Decimal(list_price)), 1)])
    assert quote.delivery == Decimal(delivery)  # PR4


def test_vat_is_charged_on_subtotal_plus_delivery_and_rounded_half_up() -> None:
    # 13 x 117.50 = 1,527.50; + 150 delivery = 1,677.50; 7% = 117.425 → 117.43 (floats say 117.42)
    quote = build_quote([(make_product(list_price=Decimal("117.50")), 13)])
    assert (quote.subtotal, quote.delivery, quote.vat, quote.total) == (
        Decimal("1527.50"),
        Decimal("150.00"),
        Decimal("117.43"),
        Decimal("1794.93"),
    )  # PR5


def test_repeated_lines_for_one_item_share_the_volume_tier() -> None:
    quote = build_quote([(FLYERS, 10), (FLYERS, 10)])
    assert len(quote.lines) == 1
    assert quote.lines[0].unit_price.amount == Decimal("180.40")  # 20 packs of that item


@pytest.mark.parametrize(
    "stock", [StockStatus.OUT_OF_STOCK, StockStatus.DISCONTINUED, StockStatus.UNKNOWN]
)
def test_items_that_are_not_in_stock_are_never_quoted(stock: StockStatus) -> None:
    with pytest.raises(UnavailableItemError):
        build_quote([(make_product(stock=stock), 1)])  # PR8


def test_per_pack_limit_is_inclusive_and_compared_before_vat_unless_stated() -> None:
    assert within_limit(Decimal("250.00"), PriceLimit(amount=Decimal("250")))  # PR6
    assert within_limit(Decimal("233.64"), PriceLimit(amount=Decimal("250"), includes_vat=True))
    assert not within_limit(Decimal("233.65"), PriceLimit(amount=Decimal("250"), includes_vat=True))


def test_budget_excludes_vat_unless_the_customer_says_otherwise() -> None:
    quote = build_quote([(make_product(list_price=Decimal("120.00")), 10)])  # 1,200 + 150 delivery
    ex_vat = check_budget(quote, PriceLimit(amount=Decimal("1300")))  # PR7: vs 1,350.00
    incl_vat = check_budget(
        quote, PriceLimit(amount=Decimal("1450"), includes_vat=True)
    )  # vs 1,444.50
    assert (ex_vat.compared_amount, ex_vat.within_budget) == (Decimal("1350.00"), False)
    assert (incl_vat.compared_amount, incl_vat.within_budget) == (Decimal("1444.50"), True)


def test_hint_only_when_the_next_tier_costs_no_more_in_total() -> None:
    hint = cheaper_tier_hint(FLYERS, 19)  # 19 x 192.70 = 3,661.30 > 20 x 180.40 = 3,608.00
    assert hint is not None and (hint.packs, hint.line_total) == (20, Decimal("3608.00"))
    assert cheaper_tier_hint(FLYERS, 15) is None  # 2,890.50 < 3,608.00: no point suggesting it
