"""Render a resolution as a chat reply.

Plain text with light structure, so it reads the same on the web, in a terminal, on LINE or on
WhatsApp (none of which share a table syntax). Every figure is copied from the resolution;
nothing here computes or rounds a price.
"""

from datetime import date

from paperlane.assistant.interpretation import Interpretation, PresentedOption
from paperlane.assistant.resolve import ItemResult, Offer, Outcome, Resolution
from paperlane.catalog import Catalog
from paperlane.domain.money import format_thb
from paperlane.domain.product import StockStatus, sides_label
from paperlane.pricing import FREE_DELIVERY_THRESHOLD, BudgetCheck, PriceBasis, Quote, TierHint


def render_reply(resolution: Resolution, interpretation: Interpretation, catalog: Catalog) -> str:
    categories = _join(list(catalog.categories().values())).lower()
    if interpretation.intent == "other" or not resolution.items:
        return _introduction(interpretation.clarification, categories)
    numbered = len(resolution.items) > 1
    blocks = [
        _item(item, f"{index}) " if numbered else "", categories)
        for index, item in enumerate(resolution.items, start=1)
    ]
    if interpretation.clarification:
        blocks.append(interpretation.clarification)
    if resolution.quote:
        blocks.append(_quote(resolution.quote))
    if resolution.budget:
        blocks.append(_budget(resolution.budget))
    blocks.extend(_tier_hint(hint) for hint in resolution.tier_hints)
    notes = _unique(
        [*(a for item in resolution.items for a in item.assumptions), *resolution.assumptions]
    )
    if notes:
        blocks.append(f"Assumptions: {'; '.join(notes)}.")
    if resolution.quote:
        published = _date(catalog.snapshot.completed_at)
        blocks.append(f"Prices and stock as published on {published}. Shall I confirm this order?")
    return "\n\n".join(blocks)


def presented_options(resolution: Resolution) -> tuple[PresentedOption, ...]:
    """Options shown this turn, labelled from typed fields only, for 'the second one' follow-ups."""
    return tuple(
        PresentedOption(item_index=index, sku=offer.sku, label=_label(offer))
        for index, item in enumerate(resolution.items)
        for offer in (
            *((item.recommended,) if item.recommended else ()),
            *item.other_matches,
            *item.alternatives,
        )
    )


def _item(item: ItemResult, prefix: str, categories: str) -> str:
    match item.outcome:
        case Outcome.MATCHED:
            return _matched(item, prefix)
        case Outcome.NEEDS_DETAILS:
            return _needs_details(item, prefix)
        case Outcome.NO_MATCH:
            return _no_match(item, prefix)
        case Outcome.NOT_CARRIED:
            return (
                f"{prefix}Sorry, PaperLane doesn't sell {item.not_carried}. We carry {categories}."
            )


def _matched(item: ItemResult, prefix: str) -> str:
    offer = item.recommended
    if offer is None or offer.packs is None or offer.line_total is None:
        raise ValueError("a matched item must carry a priced offer")
    lines = [
        f"{prefix}For {item.request}, I recommend:",
        f"{offer.name} (item {offer.sku}, {offer.pack_description}, in stock)",
        f"{format_thb(offer.unit_price.amount)} per {offer.pack_unit} × {offer.packs} = "
        f"{format_thb(offer.line_total)} ({_price_basis(offer)})",
        f"Why it fits: {', '.join(offer.reasons)}." if offer.reasons else "",
    ]
    lines += _other_offers("Also fits:", item.other_matches)
    lines += _unavailable(item.unavailable)
    return "\n".join(line for line in lines if line)


def _needs_details(item: ItemResult, prefix: str) -> str:
    offer = item.recommended
    if offer is None:
        lines = [f"{prefix}Happy to help with {item.request}. To quote exactly, could you tell me:"]
    else:
        lines = [
            f"{prefix}For {item.request}, the best match is {offer.name} (item {offer.sku}): "
            f"{format_thb(offer.list_price)} per {offer.pack_unit}{_tiers(offer)}."
        ]
        lines += _other_offers("Also available:", item.other_matches)
    lines += [f"- {question}" for question in item.questions]
    lines += _unavailable(item.unavailable)
    return "\n".join(lines)


def _no_match(item: ItemResult, prefix: str) -> str:
    lines = [f"{prefix}Sorry, nothing in our catalog matches {item.request} exactly."]
    lines += _unavailable(item.unavailable)
    if item.alternatives:
        lines.append("The closest options are:")
        lines += [
            f"- {offer.name} (item {offer.sku}): {_price_at(offer)}; {', '.join(offer.differences)}"
            for offer in item.alternatives
        ]
        lines.append("Would one of these work for you?")
    else:
        lines.append("I couldn't find a close alternative either.")
    return "\n".join(lines)


def _other_offers(heading: str, offers: tuple[Offer, ...]) -> list[str]:
    if not offers:
        return []
    return [heading] + [
        f"- {offer.name} (item {offer.sku}): {_price_at(offer)}" for offer in offers
    ]


def _unavailable(offers: tuple[Offer, ...]) -> list[str]:
    lines = []
    for offer in offers:
        status = "discontinued" if offer.stock is StockStatus.DISCONTINUED else "out of stock"
        if offer.restock_date:
            status += f", expected back {_date(offer.restock_date)}"
        lines.append(
            f"Note: {offer.name} (item {offer.sku}) would also fit but is {status}, "
            "so I can't offer it today."
        )
    return lines


def _quote(quote: Quote) -> str:
    lines = ["Quote (THB, prices exclude VAT):"]
    lines += [
        f"- {line.packs} × {line.sku} @ {format_thb(line.unit_price.amount)} = "
        f"{format_thb(line.line_total)}"
        for line in quote.lines
    ]
    lines.append(f"Subtotal: {format_thb(quote.subtotal)}")
    shortfall = quote.free_delivery_shortfall
    if shortfall is None:
        delivery = f"free (orders from {format_thb(FREE_DELIVERY_THRESHOLD)})"
    else:
        delivery = (
            f"{format_thb(quote.delivery)} (free from {format_thb(FREE_DELIVERY_THRESHOLD)}; "
        )
        delivery += f"add {format_thb(shortfall)} more to qualify)"
    lines += [
        f"Delivery: {delivery}",
        f"VAT 7% on {format_thb(quote.total_before_vat)}: {format_thb(quote.vat)}",
        f"Total: {format_thb(quote.total)}",
    ]
    return "\n".join(lines)


def _budget(check: BudgetCheck) -> str:
    budget = check.budget
    basis = "including VAT" if budget.includes_vat else "before VAT"
    compared = "total" if budget.includes_vat else "total before VAT"
    verdict = (
        "within budget"
        if check.within_budget
        else f"{format_thb(check.compared_amount - budget.amount)} over budget"
    )
    return (
        f"Budget: {format_thb(budget.amount)} {basis}; this order's {compared} is "
        f"{format_thb(check.compared_amount)}, {verdict}."
    )


def _tier_hint(hint: TierHint) -> str:
    comparison = "the same as" if hint.line_total == hint.current_line_total else "less than"
    return (
        f"Tip: {hint.packs} packs of {hint.sku} would cost {format_thb(hint.line_total)}, "
        f"{comparison} the {format_thb(hint.current_line_total)} for your quantity, because the "
        f"{hint.packs}+ price of {format_thb(hint.unit_price)} applies."
    )


def _introduction(clarification: str | None, categories: str) -> str:
    intro = (
        f"I can find the right PaperLane products and give you an exact quote. We carry "
        f'{categories}. What do you need? For example: "20 packs of A4 flyers, double-sided, '
        f'full colour".'
    )
    return f"{clarification}\n\n{intro}" if clarification else intro


def _price_basis(offer: Offer) -> str:
    price = offer.unit_price
    if price.basis is PriceBasis.SALE:
        list_price = format_thb(offer.list_price)
        return f"sale price, normally {list_price}; no volume discount on sale items"
    if price.basis is PriceBasis.VOLUME:
        list_price = format_thb(offer.list_price)
        return f"volume price for {price.tier_min_qty}+ {offer.pack_unit}s, list {list_price}"
    return "list price"


def _price_at(offer: Offer) -> str:
    price = f"{format_thb(offer.unit_price.amount)} per {offer.pack_unit}"
    if offer.packs and offer.line_total is not None:
        return f"{price}, {format_thb(offer.line_total)} for {offer.packs}"
    return price


def _tiers(offer: Offer) -> str:
    if not offer.volume_tiers:
        return ""
    tiers = ", ".join(f"{format_thb(price)} from {qty}" for qty, price in offer.volume_tiers)
    return f" (volume prices: {tiers} {offer.pack_unit}s)"


def _label(offer: Offer) -> str:
    parts = [
        offer.size,
        offer.category,
        f"{offer.weight_gsm} gsm" if offer.weight_gsm else None,
        offer.finish,
        offer.paper_colour,
        sides_label(offer.sides) if offer.sides else None,
        offer.colour_mode.label if offer.colour_mode else None,
        f"{format_thb(offer.unit_price.amount)} per {offer.pack_unit}",
    ]
    return ", ".join(part for part in parts if part)


def _join(words: list[str]) -> str:
    if len(words) < 2:
        return "".join(words)
    return f"{', '.join(words[:-1])} and {words[-1]}"


def _date(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))
