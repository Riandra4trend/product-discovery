"""A deterministic interpreter for common phrasings.

It is the offline baseline (no API key needed) and the fallback when the language model is
unavailable. It reads one or more items per message, follow-ups such as "make it 30 packs" or
"the second one", budgets and per-pack limits. It is deliberately simple: the evaluation report
shows where it falls short of the model, which is the point of keeping it.
"""

import re
from dataclasses import dataclass
from typing import Literal

from paperlane.assistant.criteria import PLAIN_PAPER, is_unknown_product, resolve_category
from paperlane.assistant.interpretation import (
    Amount,
    Attributes,
    Interpretation,
    InterpreterContext,
    PresentedOption,
    Quantity,
    RequestedItem,
)
from paperlane.catalog import Vocabulary
from paperlane.domain.units import fold, parse_colour_mode, parse_finish, parse_sides, parse_size

_NUMBER = r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)"
# A count stands alone: '3k', '4th' or 'a4' are not quantities (misreading '3k' as 3 quotes wrong).
_COUNT = rf"(?<![\w.,]){_NUMBER}(?![a-wyz])"
_FILLER = r"(?:[a-z0-9./-]+\s+){0,3}?"  # "1,250 letter flyers", "20 packs of"
_QUANTITIES: tuple[tuple[re.Pattern[str], Literal["pack", "sheet"]], ...] = (
    (re.compile(rf"{_COUNT}\s*(?:x\s*)?{_FILLER}(?:packs?|reams?|pkts?)\b"), "pack"),
    (
        re.compile(
            rf"{_COUNT}\s*(?:x\s*)?{_FILLER}"
            r"(?:sheets?|flyers?|fliers?|leaflets?|copies|pcs|pieces|prints?)\b"
        ),
        "sheet",
    ),
    (re.compile(rf"(?:\bx|\bqty:?|\bquantity:?)\s*{_NUMBER}\b"), "pack"),
)
_UNSUPPORTED_UNIT = re.compile(rf"{_COUNT}\s*(boxe?s?|cartons?|cases?|pallets?)\b")
_CURRENCY = r"(?:฿|thb|baht)?"
_PER_PACK = re.compile(
    rf"(?:under|below|less than|max(?:imum)?|no more than|up to|at most|<=?)\s*{_CURRENCY}\s*"
    rf"{_NUMBER}\s*{_CURRENCY}\s*(?:/|per|a|an|each)\s*(?:pack|ream|pkt)\b"
)
_BUDGET = re.compile(
    rf"\b(?:budget(?:\s+(?:is|of))?|spend(?:\s+(?:up to|at most))?|total\s+(?:under|below|of at "
    rf"most|max(?:imum)?|within))\s*:?\s*(?:about\s+)?{_CURRENCY}\s*{_NUMBER}"
)
_VAT_INCLUDED = re.compile(r"\b(?:incl(?:uding|\.)?|inc\.?|with)\s*vat\b|\bvat\s*incl")
_VAT_EXCLUDED = re.compile(r"\b(?:excl(?:uding|\.)?|ex\.?|before|plus|without)\s*vat\b|\+\s*vat\b")
_WEIGHT = r"\d{2,3}\s*(?:gsm|g/m2|gm2|grams?|g|lbs?|pounds?|#)(?![a-z0-9])"
_MIN_WEIGHT = re.compile(
    rf"(?:at least|min(?:imum)?|over|above|heavier than|thicker than)\s*({_WEIGHT})"
    rf"|({_WEIGHT})\s*(?:or more|or heavier|or thicker|\+|and up)"
)
_MAX_WEIGHT = re.compile(
    rf"(?:at most|max(?:imum)?|up to|under|below|lighter than)\s*({_WEIGHT})|({_WEIGHT})\s*or less"
)
_ANY_WEIGHT = re.compile(rf"(?<![\d.]){_WEIGHT}")
_ITEM_CODE = re.compile(r"\b[a-z]{2}(?:-[a-z0-9]+){2,}\b")
_PRINT_CODE = re.compile(r"(?<![\d/])[14]/[014](?![\d/])")
_DIMENSIONS = re.compile(r"\d+(?:\.\d+)?\s*(?:mm|cm|in|\")?\s*x\s*\d+(?:\.\d+)?\s*(?:mm|cm|in|\")?")
_SPLIT = re.compile(r"\s*(?:;|\n|\bplus\b(?!\s*vat)|\balso\b|,?\s+and\s+(?=\d))\s*")
_ADD_WORDS = re.compile(r"^(?:add|also|plus|and|another)\b")
_CHANGE_WORDS = re.compile(r"\b(?:instead|change|make it|switch|actually|rather)\b")
_HEAVIER_WORDS = re.compile(r"\b(?:thick|thicker|heavy|heavier|premium|sturdy)\b")
_PICK_WORDS = re.compile(r"\b(?:one|option|number|no\.?|take|go with|choose|pick)\b")
_ORDINALS = {
    "first": 1,
    "1st": 1,
    "second": 2,
    "2nd": 2,
    "third": 3,
    "3rd": 3,
    "fourth": 4,
    "4th": 4,
    "last": -1,
}
_OPTION_NUMBER = re.compile(r"(?:\boption|\bnumber|\bno\.?|#)\s*(\d)\b")

# Everyday product words → phrases that the catalog's category names resolve.
_CATEGORY_CUES: tuple[tuple[str, str], ...] = (
    (r"\b(?:flyers?|fliers?|leaflets?|handbills?|printing|printed|prints?)\b", "flyer printing"),
    (r"\b(?:colou?red|colou?r)\s+paper\b|\bpastels?\b|\bbrights\b", "coloured paper"),
    (r"\b(?:copy|copier|printer|office)\s+paper\b", "copy paper"),
    (r"\bphoto(?:graphic)?\b", "photo paper"),
    (r"\bcard(?:stock)?\b|\bcard stock\b", "card"),
)
_OTHER_PRODUCTS = re.compile(
    r"\b(?:envelopes?|notebooks?|pens?|pencils?|ink|toner|staplers?|folders?|labels?|stickers?"
    r"|business cards?|name cards?|banners?|posters?|brochures?|booklets?|binders?)\b"
)
_TERMS = {r"\b(?:recycled|eco(?:-friendly)?|sustainable)\b": "recycled"}
_BASE_COLOURS = (
    "white",
    "cream",
    "ivory",
    "black",
    "red",
    "blue",
    "pink",
    "yellow",
    "green",
    "orange",
    "purple",
    "grey",
    "gray",
    "brown",
    "assorted",
    "pastel",
    "mixed",
)
_COLOUR_MODE_PHRASES = re.compile(
    r"\bblack\s*(?:and|&|n)\s*white\b|\bb\s*[&/]\s*w\b|\bfull[\s-]?colou?r\b|\bcmyk\b"
)


@dataclass(frozen=True, slots=True)
class _Choice:
    item_index: int
    sku: str


class RuleInterpreter:
    name = "rules"

    def interpret(self, message: str, context: InterpreterContext) -> Interpretation:
        text = fold(message)
        vat = _vat_statement(text)
        previous = context.previous
        previous_items = list(previous.items) if previous else []
        budget = _budget(text, vat) or (previous.budget if previous else None)

        choice = _chosen_option(text, context.presented)
        if choice is not None and 0 <= choice.item_index < len(previous_items):
            chosen = previous_items[choice.item_index]
            previous_items[choice.item_index] = chosen.model_copy(
                update={
                    "sku": choice.sku,
                    "quantity": _quantity(text) or chosen.quantity,
                }
            )
            return Interpretation(intent="shopping", items=previous_items, budget=budget)

        vocabulary = context.vocabulary
        parsed = [item for part in _SPLIT.split(text) if (item := _item(part, vocabulary, vat))]
        clarification = _unsupported_unit(text)
        if not parsed:
            intent = "shopping" if previous_items or clarification else "other"
            return Interpretation(
                intent=intent, items=previous_items, budget=budget, clarification=clarification
            )
        if previous_items and _ADD_WORDS.search(text):
            items = previous_items + parsed
        elif previous_items and len(parsed) == 1 and _is_follow_up(text, parsed[0]):
            items = [*previous_items[:-1], _merge(previous_items[-1], parsed[0])]
        else:
            items = parsed
        return Interpretation(
            intent="shopping", items=items, budget=budget, clarification=clarification
        )


def _item(text: str, vocabulary: Vocabulary, vat: bool | None) -> RequestedItem | None:
    """Read one item from a fragment of the message, or ``None`` if it names nothing to buy."""
    code = _ITEM_CODE.search(text)
    text = _ITEM_CODE.sub(" ", text)  # an item code's 'A4' or '80' is not a stated attribute
    categories = vocabulary.categories
    printing = resolve_category("flyer printing", categories)
    category = _category(text, categories)
    sides = parse_sides(text)
    if category is None and (sides or _PRINT_CODE.search(text)):
        category = printing
    is_printing = category is not None and category == printing

    min_weight = _bounded_weight(_MIN_WEIGHT, text)
    max_weight = _bounded_weight(_MAX_WEIGHT, text)
    exact = _ANY_WEIGHT.search(text) if not (min_weight or max_weight) else None
    size = parse_size(text)
    required = Attributes(
        size=size.name if size else None,
        weight=exact.group(0) if exact else None,
        min_weight=min_weight,
        max_weight=max_weight,
        finish=parse_finish(text),
        paper_colour=None if is_printing else _paper_colour(text, vocabulary),
        sides=("single" if sides == 1 else "double") if is_printing and sides else None,
        colour_mode=_print_colour(text) if is_printing else None,
        brand=next((brand for brand in vocabulary.brands if fold(brand) in text), None),
        terms=_terms(text, category, categories),
    )
    limit = _PER_PACK.search(text)
    item = RequestedItem(
        category=category,
        sku=code.group(0).upper() if code else None,
        required=required,
        quantity=_quantity(text),
        max_price_per_pack=Amount(thb=_amount(limit), includes_vat=vat) if limit else None,
        prefer_heavier=bool(_HEAVIER_WORDS.search(text)),
    )
    return item if item != RequestedItem() else None


def _category(text: str, categories: dict[str, str]) -> str | None:
    if match := _OTHER_PRODUCTS.search(text):
        noun = match.group(0)
        if is_unknown_product(noun, categories):
            return noun  # the customer's words, so the reply can say we don't carry it
        return resolve_category(noun, categories)
    for pattern, phrase in _CATEGORY_CUES:
        if re.search(pattern, text):
            return resolve_category(phrase, categories)
    return PLAIN_PAPER if re.search(r"\bpaper\b", text) else None


def _print_colour(text: str) -> Literal["full_colour", "black_and_white"] | None:
    mode = parse_colour_mode(re.sub(r"\bcolou?red\b|\bcolou?r paper\b", " ", text))
    if mode is None:
        return None
    return "full_colour" if mode.value == "full_colour" else "black_and_white"


def _paper_colour(text: str, vocabulary: Vocabulary) -> str | None:
    text = _COLOUR_MODE_PHRASES.sub(" ", text)
    for colour in sorted({*vocabulary.paper_colours, *_BASE_COLOURS}, key=len, reverse=True):
        if re.search(rf"\b{re.escape(colour)}\b", text):
            return colour
    return None


def _terms(text: str, category: str | None, categories: dict[str, str]) -> list[str]:
    terms = [term for pattern, term in _TERMS.items() if re.search(pattern, text)]
    if category is not None and category == resolve_category("photo paper", categories):
        if re.search(r"\bphoto", text):
            terms.append("photo")
        elif re.search(r"\bcard", text):
            terms.append("card")
    return terms


def _quantity(text: str) -> Quantity | None:
    """The quantity, after removing numbers that are prices, weights, sizes or item codes."""
    cleaned = _PER_PACK.sub(" ", _BUDGET.sub(" ", text))
    for pattern in (_ITEM_CODE, _ANY_WEIGHT, _DIMENSIONS, _PRINT_CODE):
        cleaned = pattern.sub(" ", cleaned)
    for pattern, unit in _QUANTITIES:
        if match := pattern.search(cleaned):
            return Quantity(amount=int(_amount(match)), unit=unit)
    return None


def _budget(text: str, vat: bool | None) -> Amount | None:
    match = _BUDGET.search(text)
    return Amount(thb=_amount(match), includes_vat=vat) if match else None


def _amount(match: re.Match[str]) -> float:
    return float(match.group(1).replace(",", ""))


def _vat_statement(text: str) -> bool | None:
    if _VAT_INCLUDED.search(text):
        return True
    if _VAT_EXCLUDED.search(text):
        return False
    return None


def _bounded_weight(pattern: re.Pattern[str], text: str) -> str | None:
    match = pattern.search(text)
    return next((group for group in match.groups() if group), None) if match else None


def _unsupported_unit(text: str) -> str | None:
    if match := _UNSUPPORTED_UNIT.search(text):
        unit = "box" if match.group(2).startswith("box") else match.group(2).rstrip("s")
        return (
            f"We sell by the pack or ream, not by the {unit}. "
            "How many packs or reams would you like?"
        )
    return None


def _chosen_option(text: str, presented: tuple[PresentedOption, ...]) -> _Choice | None:
    """'PL-CP-A4-80', 'option 2', 'the second one', 'I'll take the last one'."""
    for option in presented:
        if fold(option.sku) in text:
            return _Choice(option.item_index, option.sku)
    if not presented or not _PICK_WORDS.search(text):
        return None
    if match := _OPTION_NUMBER.search(text):
        position = int(match.group(1))
    else:
        position = next((n for word, n in _ORDINALS.items() if re.search(rf"\b{word}\b", text)), 0)
    index = len(presented) - 1 if position == -1 else position - 1
    if 0 <= index < len(presented):
        return _Choice(presented[index].item_index, presented[index].sku)
    return None


def _is_follow_up(text: str, item: RequestedItem) -> bool:
    """'Make it 30 packs', 'gloss instead', '25 packs' change the last item; a product is new."""
    return bool(_CHANGE_WORDS.search(text)) or not (item.category or item.sku)


def _merge(base: RequestedItem, change: RequestedItem) -> RequestedItem:
    changed = change.required.model_dump(exclude_defaults=True)
    return RequestedItem(
        category=change.category
        if change.category not in (None, PLAIN_PAPER)
        else (base.category or change.category),
        sku=change.sku or (None if changed else base.sku),
        required=base.required.model_copy(update=changed),
        preferred=base.preferred,
        quantity=change.quantity or base.quantity,
        max_price_per_pack=change.max_price_per_pack or base.max_price_per_pack,
        prefer_heavier=change.prefer_heavier or base.prefer_heavier,
    )
