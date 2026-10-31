"""The deterministic core of the assistant: an interpretation in, decisions and a quote out.

For each requested item exactly one outcome is chosen: quote it, ask about it, offer the closest
alternatives, or say PaperLane does not carry it. Given the same catalog and interpretation the
result is always identical, which is what makes it testable to the satang.
"""

from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

from paperlane.assistant.criteria import ItemCriteria, build_criteria, price_limit
from paperlane.assistant.interpretation import Interpretation
from paperlane.catalog import Catalog
from paperlane.domain.money import format_thb
from paperlane.domain.product import (
    ColourMode,
    FrozenModel,
    Product,
    ProductKind,
    StockStatus,
    sides_label,
)
from paperlane.domain.units import is_white
from paperlane.pricing import (
    BudgetCheck,
    Quote,
    TierHint,
    UnitPrice,
    build_quote,
    cheaper_tier_hint,
    check_budget,
)
from paperlane.search import Candidate, Constraints, SearchCriteria, search

_MAX_OTHER_MATCHES = 3


class Outcome(StrEnum):
    MATCHED = "matched"  # ready to quote
    NEEDS_DETAILS = "needs_details"  # a clarifying question; options may be shown
    NO_MATCH = "no_match"  # nothing fits; closest alternatives offered
    NOT_CARRIED = "not_carried"  # the product type is outside the catalog


class Offer(FrozenModel):
    """One product as shown to a customer: typed facts, the price at their quantity, and why."""

    sku: str
    name: str
    category: str
    size: str | None
    weight_gsm: int | None
    finish: str | None
    paper_colour: str | None
    sides: int | None
    colour_mode: ColourMode | None
    pack_unit: str
    pack_description: str
    stock: StockStatus
    restock_date: date | None
    packs: int | None
    unit_price: UnitPrice
    list_price: Decimal
    volume_tiers: tuple[tuple[int, Decimal], ...]
    line_total: Decimal | None
    reasons: tuple[str, ...]
    differences: tuple[str, ...]
    source_url: str

    @classmethod
    def from_candidate(cls, candidate: Candidate) -> "Offer":
        product = candidate.product
        return cls(
            sku=product.sku,
            name=product.name,
            category=product.category_name,
            size=product.size.name if product.size else None,
            weight_gsm=product.weight_gsm,
            finish=product.finish,
            paper_colour=product.paper_colour,
            sides=product.sides,
            colour_mode=product.colour_mode,
            pack_unit=product.pack_unit,
            pack_description=product.pack_description,
            stock=product.stock,
            restock_date=product.restock_date,
            packs=candidate.packs,
            unit_price=candidate.unit_price,
            list_price=product.list_price,
            volume_tiers=tuple((tier.min_qty, tier.unit_price) for tier in product.tiers),
            line_total=candidate.line_total,
            reasons=tuple(candidate.reasons),
            differences=tuple(candidate.differences),
            source_url=product.provenance.source_url,
        )


class ItemResult(FrozenModel):
    request: str  # what the customer asked for, in words
    outcome: Outcome
    recommended: Offer | None = None
    other_matches: tuple[Offer, ...] = ()
    alternatives: tuple[Offer, ...] = ()
    unavailable: tuple[Offer, ...] = ()
    questions: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ()
    not_carried: str | None = None


class Resolution(FrozenModel):
    items: tuple[ItemResult, ...]
    quote: Quote | None
    budget: BudgetCheck | None
    tier_hints: tuple[TierHint, ...]
    assumptions: tuple[str, ...]


def resolve(interpretation: Interpretation, catalog: Catalog) -> Resolution:
    items = tuple(
        resolve_item(build_criteria(item, catalog), catalog) for item in interpretation.items
    )
    order: list[tuple[Product, int]] = []
    for item in items:
        if item.outcome is Outcome.MATCHED and item.recommended and item.recommended.packs:
            product = catalog.get(item.recommended.sku)
            if product is not None:
                order.append((product, item.recommended.packs))
    quote = build_quote(order) if order else None

    assumptions: list[str] = []
    budget_check = None
    budget = price_limit(interpretation.budget) if interpretation.budget else None
    if budget is not None and quote is not None:
        budget_check = check_budget(quote, budget)
        if not budget.vat_stated:
            assumptions.append(f"your budget of {format_thb(budget.amount)} excludes VAT")
    hints = tuple(hint for product, packs in order if (hint := cheaper_tier_hint(product, packs)))
    return Resolution(
        items=items,
        quote=quote,
        budget=budget_check,
        tier_hints=hints,
        assumptions=tuple(assumptions),
    )


def resolve_item(spec: ItemCriteria, catalog: Catalog) -> ItemResult:
    criteria = spec.criteria
    request = describe_request(criteria, catalog.categories())
    if spec.not_carried:
        return ItemResult(
            request=spec.not_carried, outcome=Outcome.NOT_CARRIED, not_carried=spec.not_carried
        )
    if spec.unclear:
        questions = tuple(f"Could you tell me more about {unclear}?" for unclear in spec.unclear)
        return ItemResult(
            request=request,
            outcome=Outcome.NEEDS_DETAILS,
            questions=questions,
            assumptions=spec.assumptions,
        )

    result = search(catalog.products, criteria)
    assumptions = list(spec.assumptions)
    if _should_assume_white(criteria, result.matches):
        criteria = criteria.model_copy(
            update={"required": criteria.required.model_copy(update={"paper_colour": "white"})}
        )
        result = search(catalog.products, criteria)
        assumptions.append("white paper, as no colour was mentioned")
        request = describe_request(criteria, catalog.categories())

    unavailable = tuple(Offer.from_candidate(c) for c in result.unavailable)
    if not result.matches:
        return ItemResult(
            request=request,
            outcome=Outcome.NO_MATCH,
            alternatives=tuple(Offer.from_candidate(c) for c in result.alternatives),
            unavailable=unavailable,
            assumptions=tuple(assumptions),
        )

    questions = _clarifying_questions(criteria, result.matches)
    if questions:
        if criteria.quantity is None:
            questions += (_quantity_question(result.matches),)
        return ItemResult(
            request=request,
            outcome=Outcome.NEEDS_DETAILS,
            questions=questions,
            assumptions=tuple(assumptions),
        )

    best, *others = (Offer.from_candidate(c) for c in result.matches[: _MAX_OTHER_MATCHES + 1])
    if criteria.quantity is None:
        return ItemResult(
            request=request,
            outcome=Outcome.NEEDS_DETAILS,
            recommended=best,
            other_matches=tuple(others),
            questions=(_quantity_question(result.matches),),
            assumptions=tuple(assumptions),
        )

    quantity = criteria.quantity
    pack_size = result.matches[0].product.pack_size
    if quantity.unit == "sheet" and best.packs and best.packs * pack_size != quantity.amount:
        assumptions.append(
            f"{quantity.amount:,} sheets rounds up to {best.packs} {best.pack_unit}s of "
            f"{pack_size} ({best.packs * pack_size:,} sheets)"
        )
    return ItemResult(
        request=request,
        outcome=Outcome.MATCHED,
        recommended=best,
        other_matches=tuple(others),
        unavailable=unavailable,
        assumptions=tuple(assumptions),
    )


def describe_request(criteria: SearchCriteria, categories: dict[str, str]) -> str:
    """'flyer printing, US Letter, single-sided, full colour, 20 packs, max ฿250.00 per pack'."""
    wanted: Constraints = criteria.required
    category = categories.get(wanted.category, wanted.category) if wanted.category else None
    terms = [term for term in wanted.terms if not category or term not in category.lower()]
    parts = [
        category.lower() if category else ("paper" if wanted.kind is ProductKind.PAPER else None),
        wanted.sku,
        wanted.size.name if wanted.size else None,
        f"{wanted.weight_gsm} gsm" if wanted.weight_gsm else None,
        f"at least {wanted.min_weight_gsm} gsm" if wanted.min_weight_gsm else None,
        f"up to {wanted.max_weight_gsm} gsm" if wanted.max_weight_gsm else None,
        f"{wanted.finish} finish" if wanted.finish else None,
        wanted.paper_colour,
        sides_label(wanted.sides) if wanted.sides else None,
        wanted.colour_mode.label if wanted.colour_mode else None,
        wanted.brand,
        ", ".join(terms) or None,
        _quantity_text(criteria),
        f"max {format_thb(criteria.max_unit_price.amount)} per pack"
        if criteria.max_unit_price
        else None,
    ]
    return ", ".join(part for part in parts if part) or "your request"


def _quantity_question(matches: Sequence[Candidate]) -> str:
    packs = {(m.product.pack_unit, m.product.pack_description) for m in matches}
    if len(packs) == 1:
        unit, description = packs.pop()
        return f"How many {unit}s ({description}) do you need?"
    return "How many packs do you need?"


def _quantity_text(criteria: SearchCriteria) -> str | None:
    quantity = criteria.quantity
    if quantity is None:
        return None
    unit = "pack" if quantity.unit == "pack" else "sheet"
    return f"{quantity.amount:,} {unit}{'s' if quantity.amount != 1 else ''}"


def _should_assume_white(criteria: SearchCriteria, matches: Sequence[Candidate]) -> bool:
    """Office paper defaults to white when the customer names no colour, as a salesperson would."""
    if criteria.required.paper_colour or criteria.preferred.paper_colour or criteria.required.sku:
        return False
    if not matches or any(m.product.kind is not ProductKind.PAPER for m in matches):
        return False
    whites = sum(is_white(m.product.paper_colour) for m in matches)
    return 0 < whites < len(matches)


@dataclass(frozen=True, slots=True)
class _Facet:
    name: str
    value: Callable[[Product], Hashable | None]
    label: Callable[[Product], str]
    question: str


_KIND_FACET = _Facet(
    "kind",
    lambda p: p.kind,
    lambda p: "printed flyers" if p.kind is ProductKind.PRINTING else "plain paper",
    "Do you need {options}?",
)
_DETAIL_FACETS = (
    _Facet(
        "size",
        lambda p: p.size.code if p.size else None,
        lambda p: p.size.name if p.size else "",
        "Which size: {options}?",
    ),
    _Facet(
        "paper_colour",
        lambda p: p.paper_colour,
        lambda p: p.paper_colour or "",
        "Which colour: {options}?",
    ),
    _Facet("sides", lambda p: p.sides, lambda p: sides_label(p.sides or 1), "{options}?"),
    _Facet(
        "colour_mode",
        lambda p: p.colour_mode,
        lambda p: p.colour_mode.label if p.colour_mode else "",
        "{options}?",
    ),
)


def _clarifying_questions(
    criteria: SearchCriteria, matches: Sequence[Candidate]
) -> tuple[str, ...]:
    """Ask only about facets that split the matches into materially different products."""
    if criteria.required.sku:
        return ()
    if len({_KIND_FACET.value(m.product) for m in matches}) > 1:
        return (_question(_KIND_FACET, matches),)
    constrained = {name for name, value in criteria.required if value not in (None, ())}
    return tuple(
        _question(facet, matches)
        for facet in _DETAIL_FACETS
        if facet.name not in constrained
        and len({v for m in matches if (v := facet.value(m.product)) is not None}) > 1
    )


def _question(facet: _Facet, matches: Sequence[Candidate]) -> str:
    """List each option with its lowest price at the customer's quantity."""
    cheapest: dict[Hashable, Candidate] = {}
    for candidate in matches:  # already ranked cheapest first
        value = facet.value(candidate.product)
        if value is not None:
            cheapest.setdefault(value, candidate)
    options = [
        f"{facet.label(c.product)} (from {format_thb(c.unit_price.amount)} "
        f"per {c.product.pack_unit})"
        for c in cheapest.values()
    ]
    joined = options[0] if len(options) == 1 else f"{', '.join(options[:-1])} or {options[-1]}"
    question = facet.question.format(options=joined)
    return question[0].upper() + question[1:]
