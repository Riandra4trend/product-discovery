"""Validate an interpreted item and normalise it into search criteria.

Units are normalised here, in code, with the same parsers that read the catalog: '24 lb' becomes
90 gsm by the customer's conversion table, not by the model's arithmetic.
"""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal

from paperlane.assistant.interpretation import Amount, Attributes, RequestedItem
from paperlane.catalog import Catalog
from paperlane.domain.money import format_thb
from paperlane.domain.product import ColourMode, Product, ProductKind
from paperlane.domain.units import fold, normalise_colour, parse_finish, parse_size, parse_weight
from paperlane.pricing import PriceLimit
from paperlane.search import Constraints, Quantity, RankBy, SearchCriteria

# Everyday words mapped onto words that appear in category *names*, not ids, so resolution keeps
# working when the site adds or renames a category.
_CATEGORY_WORDS = {
    "flier": "flyer",
    "leaflet": "flyer",
    "handbill": "flyer",
    "cardstock": "card",
    "copier": "copy",
    "printer": "copy",
    "office": "copy",
    "colored": "coloured",
    "color": "coloured",
    "colour": "coloured",
    "photographic": "photo",
}
_GENERIC_WORDS = frozenset({"paper", "and", "the", "of", "a", "sheet", "stock", "product"})
_TERM_SYNONYMS = {"eco": "recycled", "eco-friendly": "recycled", "sustainable": "recycled"}
_SIDES: dict[str, Literal[1, 2]] = {"single": 1, "double": 2}
# A category value meaning "plain paper of any kind" (as opposed to a print service).
PLAIN_PAPER = "paper"
_PLAIN_PAPER_PHRASES = frozenset({PLAIN_PAPER, "plain paper", "blank paper"})


@dataclass(frozen=True, slots=True)
class ItemCriteria:
    criteria: SearchCriteria
    reference: Product | None = None  # the item the customer named by code
    not_carried: str | None = None  # a product type the catalog does not have
    unclear: tuple[str, ...] = ()  # wording that could not be normalised: ask, never guess
    assumptions: tuple[str, ...] = ()


def resolve_category(text: str, categories: dict[str, str]) -> str | None:
    """The one category whose id, name or distinctive words match ('flyers' → printing)."""
    folded = fold(text)
    for slug, name in categories.items():
        if folded in (slug, fold(name)):
            return slug
    scores = _category_scores(folded, categories)
    best = max(scores.values(), default=0)
    winners = [slug for slug, score in scores.items() if score == best]
    return winners[0] if best and len(winners) == 1 else None


def is_unknown_product(text: str, categories: dict[str, str]) -> bool:
    """True for a product type that shares no distinctive word with any category ('envelopes')."""
    folded = fold(text)
    return bool(_category_words(folded)) and not any(_category_scores(folded, categories).values())


def build_criteria(item: RequestedItem, catalog: Catalog) -> ItemCriteria:
    unclear: list[str] = []
    assumptions: list[str] = []
    required = _constraints(item.required, unclear, assumptions)
    preferred = _constraints(item.preferred, [], [])

    not_carried = None
    if item.category:
        categories = catalog.categories()
        category = resolve_category(item.category, categories)
        if fold(item.category) in _PLAIN_PAPER_PHRASES:
            required = required.model_copy(update={"kind": ProductKind.PAPER})
        elif category:
            required = required.model_copy(update={"category": category})
        elif is_unknown_product(item.category, categories):
            not_carried = item.category

    reference = None
    if item.sku:
        reference = catalog.get(item.sku)
        if reference is None:
            unclear.append(f"the item code {item.sku.upper()}, which is not in today's catalog")
        else:
            explicit = {name: value for name, value in required if value not in (None, ())}
            required = _reference_constraints(reference).model_copy(update=explicit)
            not_carried = None

    quantity = None
    if item.quantity is not None:
        if item.quantity.amount >= 1:
            quantity = Quantity(amount=item.quantity.amount, unit=item.quantity.unit)
        else:
            unclear.append("the quantity")

    max_unit_price = None
    if item.max_price_per_pack is not None:
        max_unit_price = price_limit(item.max_price_per_pack)
        if max_unit_price is None:
            unclear.append("your price limit per pack")
        elif not max_unit_price.vat_stated:
            assumptions.append(
                f"your {format_thb(max_unit_price.amount)} per-pack limit is compared with the "
                "price before VAT at your quantity"
            )

    criteria = SearchCriteria(
        required=required,
        preferred=preferred,
        quantity=quantity,
        max_unit_price=max_unit_price,
        rank_by=RankBy.HEAVIEST if item.prefer_heavier else RankBy.CHEAPEST,
    )
    return ItemCriteria(
        criteria=criteria,
        reference=reference,
        not_carried=not_carried,
        unclear=tuple(unclear),
        assumptions=tuple(assumptions),
    )


def price_limit(amount: Amount) -> PriceLimit | None:
    try:
        value = Decimal(str(amount.thb))
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0:
        return None
    return PriceLimit(
        amount=value,
        includes_vat=bool(amount.includes_vat),
        vat_stated=amount.includes_vat is not None,
    )


def _constraints(attributes: Attributes, unclear: list[str], assumptions: list[str]) -> Constraints:
    size = parse_size(attributes.size) if attributes.size else None
    if attributes.size and size is None:
        unclear.append(f"the size '{attributes.size}'")
    colour = normalise_colour(attributes.paper_colour)[0] if attributes.paper_colour else ""
    finish = attributes.finish
    return Constraints(
        size=size,
        weight_gsm=_gsm(attributes.weight, unclear, assumptions),
        min_weight_gsm=_gsm(attributes.min_weight, unclear, assumptions),
        max_weight_gsm=_gsm(attributes.max_weight, unclear, assumptions),
        finish=(parse_finish(finish) or fold(finish)) if finish else None,
        paper_colour=colour or None,
        sides=_SIDES.get(attributes.sides) if attributes.sides else None,
        colour_mode=ColourMode(attributes.colour_mode) if attributes.colour_mode else None,
        brand=attributes.brand or None,
        terms=tuple(
            _TERM_SYNONYMS.get(fold(term), fold(term)) for term in attributes.terms if term.strip()
        ),
    )


def _gsm(text: str | None, unclear: list[str], assumptions: list[str]) -> int | None:
    if not text:
        return None
    weight = parse_weight(text)
    if weight is None:
        unclear.append(f"the paper weight '{text}'")
        return None
    if weight.converted:
        assumptions.append(f"{weight.pounds} lb paper is {weight.gsm} gsm (PaperLane's table)")
    return weight.gsm


def _reference_constraints(product: Product) -> Constraints:
    return Constraints(
        sku=product.sku,
        category=product.category,
        size=product.size,
        weight_gsm=product.weight_gsm,
        finish=product.finish,
        paper_colour=product.paper_colour,
        sides=product.sides,
        colour_mode=product.colour_mode,
    )


def _category_scores(folded: str, categories: dict[str, str]) -> dict[str, int]:
    wanted = _category_words(folded)
    return {
        slug: len(wanted & _category_words(f"{slug.replace('-', ' ')} {fold(name)}"))
        for slug, name in categories.items()
    }


def _category_words(text: str) -> set[str]:
    words = (_singular(word) for word in re.findall(r"[a-z]+", text))
    return {_CATEGORY_WORDS.get(word, word) for word in words} - _GENERIC_WORDS


def _singular(word: str) -> str:
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word
