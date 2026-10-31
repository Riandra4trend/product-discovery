"""Hard constraints filter, soft wishes rank, relaxation explains near misses."""

from decimal import Decimal

from paperlane.catalog import Catalog
from paperlane.domain.product import ColourMode
from paperlane.domain.units import parse_size
from paperlane.pricing import PriceLimit
from paperlane.search import Constraints, Quantity, SearchCriteria, search

LETTER_FLYERS_1_SIDE = Constraints(
    category="printing", size=parse_size("letter"), sides=1, colour_mode=ColourMode.FULL_COLOUR
)


def test_price_limit_is_applied_at_the_requested_quantity(catalog: Catalog) -> None:
    result = search(
        catalog.products,
        SearchCriteria(
            required=LETTER_FLYERS_1_SIDE,
            quantity=Quantity(amount=20, unit="pack"),
            max_unit_price=PriceLimit(amount=Decimal(250)),
        ),
    )
    skus = [match.product.sku for match in result.matches]
    assert skus[0] == "PL-PR-LTR-MT-100-40"  # cheapest at 20 packs: 198.00
    assert "PL-PR-LTR-MT-170-40" in skus  # list 279.00, but 245.52 at 20 packs fits
    assert "PL-PR-LTR-GL-170-40" not in skus  # sale 259.00 has no volume price


def test_soft_preferences_rank_but_never_exclude(catalog: Catalog) -> None:
    criteria = SearchCriteria(
        required=LETTER_FLYERS_1_SIDE,
        preferred=Constraints(finish="gloss"),
        quantity=Quantity(amount=20, unit="pack"),
    )
    result = search(catalog.products, criteria)
    assert result.matches[0].product.finish == "gloss"
    assert any(match.product.finish == "matte" for match in result.matches)


def test_out_of_stock_exact_match_is_reported_but_never_matched(catalog: Catalog) -> None:
    criteria = SearchCriteria(
        required=Constraints(
            category="printing", size=parse_size("A4"), weight_gsm=170, finish="gloss", sides=2
        ),
        quantity=Quantity(amount=10, unit="pack"),
    )
    result = search(catalog.products, criteria)
    assert result.matches == ()
    assert [c.product.sku for c in result.unavailable] == ["PL-PR-A4-GL-170-44"]
    relaxed = [tuple(c.differences) for c in result.alternatives]
    assert len(set(relaxed)) == len(relaxed)  # each alternative relaxes something different
    assert all(c.product.is_available for c in result.alternatives)


def test_category_is_never_relaxed(catalog: Catalog) -> None:
    result = search(catalog.products, SearchCriteria(required=Constraints(category="envelopes")))
    assert (result.matches, result.alternatives) == ((), ())


def test_sheet_quantities_round_up_to_whole_packs(catalog: Catalog) -> None:
    criteria = SearchCriteria(
        required=Constraints(sku="PL-PR-LTR-MT-100-10"),
        quantity=Quantity(amount=1250, unit="sheet"),
    )
    match = search(catalog.products, criteria).matches[0]
    assert (match.packs, match.line_total) == (13, Decimal("1527.50"))
