"""Catalog search.

Hard constraints filter, soft preferences rank, and when nothing fits, relaxation returns the
closest orderable items with an exact account of how each differs. Every check produces the
sentence used to explain a match, so the explanation can never drift from the logic.
"""

import math
from collections.abc import Callable, Iterable
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import PositiveInt

from paperlane.domain.money import format_thb
from paperlane.domain.product import (
    ColourMode,
    FrozenModel,
    PaperSize,
    Product,
    ProductKind,
    sides_label,
)
from paperlane.domain.units import colour_matches, fold
from paperlane.pricing import VAT_RATE, PriceLimit, UnitPrice, unit_price, within_limit

NEVER_RELAX = math.inf
MAX_ALTERNATIVE_PENALTY = 10.0
_IMPLIED_FACETS = frozenset({"category", "kind", "sku"})


class RankBy(StrEnum):
    CHEAPEST = "cheapest"
    HEAVIEST = "heaviest"


class Constraints(FrozenModel):
    sku: str | None = None
    category: str | None = None
    kind: ProductKind | None = None
    size: PaperSize | None = None
    weight_gsm: PositiveInt | None = None
    min_weight_gsm: PositiveInt | None = None
    max_weight_gsm: PositiveInt | None = None
    finish: str | None = None
    paper_colour: str | None = None
    sides: Literal[1, 2] | None = None
    colour_mode: ColourMode | None = None
    brand: str | None = None
    terms: tuple[str, ...] = ()


class Quantity(FrozenModel):
    amount: PositiveInt
    unit: Literal["pack", "sheet"]

    def packs_for(self, product: Product) -> int:
        """Whole packs; a sheet count rounds up to the next full pack."""
        if self.unit == "pack":
            return self.amount
        return -(-self.amount // product.pack_size)


class SearchCriteria(FrozenModel):
    required: Constraints = Constraints()
    preferred: Constraints = Constraints()
    quantity: Quantity | None = None
    max_unit_price: PriceLimit | None = None
    rank_by: RankBy = RankBy.CHEAPEST


class Check(FrozenModel):
    facet: str
    satisfied: bool
    note: str  # why it matches, or how it differs
    penalty: float = 0.0  # relaxation cost when not satisfied


class Candidate(FrozenModel):
    product: Product
    packs: int | None  # the requested quantity in this product's packs
    unit_price: UnitPrice  # at the requested quantity (PR2/PR3), or for one pack
    line_total: Decimal | None
    checks: tuple[Check, ...]
    preferences_met: tuple[str, ...]

    @property
    def satisfied(self) -> bool:
        return all(check.satisfied for check in self.checks)

    @property
    def penalty(self) -> float:
        return sum(check.penalty for check in self.checks if not check.satisfied)

    @property
    def reasons(self) -> list[str]:
        """Why it fits, leaving out what the customer already knows (category, item code)."""
        stated = [c.note for c in self.checks if c.satisfied and c.facet not in _IMPLIED_FACETS]
        return stated + list(self.preferences_met)

    @property
    def differences(self) -> list[str]:
        return [check.note for check in self.checks if not check.satisfied]


class SearchResult(FrozenModel):
    matches: tuple[Candidate, ...]  # every hard constraint met and orderable, best first
    unavailable: tuple[Candidate, ...]  # every hard constraint met but not orderable (PR8)
    alternatives: tuple[Candidate, ...]  # closest orderable items, only when nothing matches


def search(
    products: Iterable[Product], criteria: SearchCriteria, *, max_alternatives: int = 3
) -> SearchResult:
    ranked = sorted(
        (_evaluate(product, criteria) for product in products),
        key=lambda candidate: _rank_key(candidate, criteria.rank_by),
    )
    matches = tuple(c for c in ranked if c.satisfied and c.product.is_available)
    unavailable = tuple(c for c in ranked if c.satisfied and not c.product.is_available)
    alternatives: tuple[Candidate, ...] = ()
    if not matches:
        alternatives = _closest_alternatives(ranked, max_alternatives)
    return SearchResult(matches=matches, unavailable=unavailable, alternatives=alternatives)


def _closest_alternatives(ranked: list[Candidate], limit: int) -> tuple[Candidate, ...]:
    """Cheapest relaxation first, one item per set of relaxed facets, so options differ in kind:
    'same spec but over budget' and 'within budget but black and white' rather than two of one."""
    near = sorted(
        (
            c
            for c in ranked
            if not c.satisfied and c.product.is_available and c.penalty <= MAX_ALTERNATIVE_PENALTY
        ),
        key=lambda candidate: candidate.penalty,
    )
    chosen: dict[frozenset[str], Candidate] = {}
    for candidate in near:
        relaxed = frozenset(check.facet for check in candidate.checks if not check.satisfied)
        chosen.setdefault(relaxed, candidate)
        if len(chosen) == limit:
            break
    return tuple(chosen.values())


def _evaluate(product: Product, criteria: SearchCriteria) -> Candidate:
    packs = criteria.quantity.packs_for(product) if criteria.quantity else None
    price = unit_price(product, packs or 1)
    checks = [check for facet in _FACETS if (check := facet(product, criteria.required))]
    if criteria.max_unit_price is not None:
        checks.append(_price_check(price, packs, criteria.max_unit_price))
    preferences = tuple(
        f"{check.note} (preferred)"
        for facet in _FACETS
        if (check := facet(product, criteria.preferred)) and check.satisfied
    )
    return Candidate(
        product=product,
        packs=packs,
        unit_price=price,
        line_total=price.amount * packs if packs else None,
        checks=tuple(checks),
        preferences_met=preferences,
    )


def _rank_key(candidate: Candidate, rank_by: RankBy) -> tuple[int, int, Decimal, str]:
    product = candidate.product
    # Without a quantity, compare price per sheet: pack sizes differ (50 to 500 sheets).
    cost = candidate.line_total or candidate.unit_price.amount / product.pack_size
    heaviness = -(product.weight_gsm or 0) if rank_by is RankBy.HEAVIEST else 0
    return (-len(candidate.preferences_met), heaviness, cost, product.sku)


# --- facets -------------------------------------------------------------------------------------

Facet = Callable[[Product, Constraints], Check | None]


def _sku(product: Product, wanted: Constraints) -> Check | None:
    if wanted.sku is None:
        return None
    if product.sku == wanted.sku:
        return Check(facet="sku", satisfied=True, note=f"item {product.sku}")
    return Check(facet="sku", satisfied=False, note=f"a substitute for {wanted.sku}", penalty=1.0)


def _category(product: Product, wanted: Constraints) -> Check | None:
    if wanted.category is None:
        return None
    satisfied = product.category == wanted.category
    return Check(
        facet="category", satisfied=satisfied, note=product.category_name, penalty=NEVER_RELAX
    )


def _kind(product: Product, wanted: Constraints) -> Check | None:
    if wanted.kind is None:
        return None
    note = "printing service" if product.kind is ProductKind.PRINTING else "plain paper"
    return Check(
        facet="kind", satisfied=product.kind is wanted.kind, note=note, penalty=NEVER_RELAX
    )


def _size(product: Product, wanted: Constraints) -> Check | None:
    if wanted.size is None:
        return None
    have = product.size
    if have is not None and have.code == wanted.size.code:
        return Check(facet="size", satisfied=True, note=have.name)
    distance = float(have.distance_mm(wanted.size)) if have else 500.0
    return Check(
        facet="size",
        satisfied=False,
        note=f"{have.name if have else 'size not published'} instead of {wanted.size.name}",
        penalty=5.0 + distance / 100,
    )


def _weight(product: Product, wanted: Constraints) -> Check | None:
    exact, low, high = wanted.weight_gsm, wanted.min_weight_gsm, wanted.max_weight_gsm
    if exact is None and low is None and high is None:
        return None
    have = product.weight_gsm
    if have is None:
        return Check(facet="weight", satisfied=False, note="weight not published", penalty=3.0)
    if exact is not None:
        gap = abs(have - exact)
        note = f"{have} gsm" if gap == 0 else f"{have} gsm instead of {exact} gsm"
    else:
        gap = max(0, (low or 0) - have) + max(0, have - (high or have))
        bounds = " to ".join(f"{limit} gsm" for limit in (low, high) if limit is not None)
        note = f"{have} gsm" if gap == 0 else f"{have} gsm, outside {bounds}"
    return Check(facet="weight", satisfied=gap == 0, note=note, penalty=gap / 20)


def _finish(product: Product, wanted: Constraints) -> Check | None:
    if wanted.finish is None:
        return None
    if product.finish == wanted.finish:
        return Check(facet="finish", satisfied=True, note=f"{product.finish} finish")
    have = product.finish or "unstated"
    return Check(
        facet="finish",
        satisfied=False,
        note=f"{have} finish instead of {wanted.finish}",
        penalty=2.0,
    )


def _paper_colour(product: Product, wanted: Constraints) -> Check | None:
    if wanted.paper_colour is None:
        return None
    have = product.paper_colour
    if have is not None and colour_matches(wanted.paper_colour, have):
        return Check(facet="paper_colour", satisfied=True, note=have)
    return Check(
        facet="paper_colour",
        satisfied=False,
        note=f"{have or 'colour not stated'}, not {wanted.paper_colour}",
        penalty=3.0,
    )


def _sides(product: Product, wanted: Constraints) -> Check | None:
    if wanted.sides is None:
        return None
    if product.sides == wanted.sides:
        return Check(facet="sides", satisfied=True, note=sides_label(product.sides))
    have = sides_label(product.sides) if product.sides else "not a printing service"
    return Check(
        facet="sides",
        satisfied=False,
        note=f"{have} instead of {sides_label(wanted.sides)}",
        penalty=3.0,
    )


def _colour_mode(product: Product, wanted: Constraints) -> Check | None:
    if wanted.colour_mode is None:
        return None
    if product.colour_mode is wanted.colour_mode:
        return Check(facet="colour_mode", satisfied=True, note=wanted.colour_mode.label)
    have = product.colour_mode.label if product.colour_mode else "not a printing service"
    return Check(
        facet="colour_mode",
        satisfied=False,
        note=f"{have} instead of {wanted.colour_mode.label}",
        penalty=3.0,
    )


def _brand(product: Product, wanted: Constraints) -> Check | None:
    if wanted.brand is None:
        return None
    if product.brand and fold(wanted.brand) in fold(product.brand):
        return Check(facet="brand", satisfied=True, note=product.brand)
    return Check(
        facet="brand",
        satisfied=False,
        note=f"{product.brand or 'unbranded'}, not {wanted.brand}",
        penalty=1.0,
    )


def _terms(product: Product, wanted: Constraints) -> Check | None:
    if not wanted.terms:
        return None
    # The product's own words only: the category name ("Card and photo paper") would make every
    # product in it match both "card" and "photo".
    text = fold(" ".join((product.name, product.brand or "", product.description)))
    missing = [term for term in wanted.terms if fold(term) not in text]
    if not missing:
        return Check(facet="terms", satisfied=True, note=", ".join(wanted.terms))
    return Check(
        facet="terms", satisfied=False, note=f"not {', '.join(missing)}", penalty=2.0 * len(missing)
    )


def _price_check(price: UnitPrice, packs: int | None, limit: PriceLimit) -> Check:
    """PR6: the limit applies to the unit price paid at the requested quantity, before VAT."""
    at = f" at {packs} packs" if packs else ""
    vat = " incl. VAT" if limit.includes_vat else ""
    paid = f"{format_thb(price.amount)}/pack{at}"
    if within_limit(price.amount, limit):
        return Check(
            facet="price",
            satisfied=True,
            note=f"{paid} is within your {format_thb(limit.amount)}{vat} limit",
        )
    comparable = price.amount * (1 + VAT_RATE) if limit.includes_vat else price.amount
    overshoot = comparable - limit.amount
    return Check(
        facet="price",
        satisfied=False,
        note=f"{paid} is {format_thb(overshoot)} over your {format_thb(limit.amount)}{vat} limit",
        penalty=10 * float(overshoot / limit.amount),
    )


_FACETS: tuple[Facet, ...] = (
    _sku,
    _category,
    _kind,
    _size,
    _weight,
    _finish,
    _paper_colour,
    _sides,
    _colour_mode,
    _brand,
    _terms,
)
