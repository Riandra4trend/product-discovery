"""Map raw page values onto typed ``Product`` records and report every doubt as an issue."""

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from urllib.parse import urlsplit

from pydantic import ValidationError

from paperlane.domain.product import (
    PriceTier,
    Product,
    ProductKind,
    Provenance,
    StockStatus,
)
from paperlane.domain.safety import looks_like_instructions
from paperlane.domain.units import (
    Pack,
    fold,
    normalise_colour,
    parse_colour_mode,
    parse_finish,
    parse_pack,
    parse_prices,
    parse_sides,
    parse_size,
    parse_stock,
    parse_weight,
)
from paperlane.ingest.extract import ListingCard, RawOffer, RawProductPage

_UNIT_SUFFIX = re.compile(r"/\s*(ream|pack|box)\b", re.IGNORECASE)


class Severity(StrEnum):
    WARNING = "warning"
    ERROR = "error"  # the record was rejected


@dataclass(frozen=True, slots=True)
class Issue:
    severity: Severity
    message: str
    url: str | None = None
    sku: str | None = None


@dataclass(frozen=True, slots=True)
class VolumePricing:
    """A validated volume-pricing payload, as the site's script would load it."""

    url: str
    fetched_at: datetime
    tiers: tuple[PriceTier, ...]
    updated: date | None


class InvalidPayloadError(ValueError):
    pass


def parse_volume_pricing(text: str, *, sku: str, url: str, fetched_at: datetime) -> VolumePricing:
    """Validate the JSON contract of ``api/pricing/{sku}.json``. Prices must exclude VAT (PR1)."""
    try:
        payload = json.loads(text, parse_float=Decimal)
        if payload.get("sku") != sku:
            raise InvalidPayloadError(f"payload is for {payload.get('sku')!r}")
        if payload.get("currency", "THB") != "THB":
            raise InvalidPayloadError(f"unexpected currency {payload.get('currency')!r}")
        if payload.get("vat_included", False) is not False:
            raise InvalidPayloadError("prices include VAT, contrary to PR1")
        tiers = tuple(
            PriceTier(min_qty=tier["min_qty"], unit_price=Decimal(tier["unit_price"]))
            for tier in sorted(payload.get("tiers") or [], key=lambda tier: tier["min_qty"])
        )
        updated = date.fromisoformat(payload["updated"]) if payload.get("updated") else None
    except (ValueError, TypeError, KeyError, AttributeError, ValidationError) as error:
        raise InvalidPayloadError(f"invalid volume pricing for {sku}: {error}") from error
    return VolumePricing(url=url, fetched_at=fetched_at, tiers=tiers, updated=updated)


def build_products(
    page: RawProductPage,
    volume: Mapping[str, VolumePricing],
    volume_failures: Mapping[str, str],
    card: ListingCard | None,
) -> tuple[list[Product], list[Issue]]:
    issues = [Issue(Severity.WARNING, warning, page.url) for warning in page.warnings]
    issues += [
        Issue(Severity.WARNING, "instruction-like text in customer notes; quarantined", page.url)
        for note in page.untrusted_notes
        if looks_like_instructions(note)
    ]
    if looks_like_instructions(f"{page.title} {page.description}"):
        issues.append(Issue(Severity.WARNING, "instruction-like text in product copy", page.url))
    products: list[Product] = []
    for offer in page.offers:
        sku = _sku(page, offer)
        try:
            product, offer_issues = _build_product(page, offer, sku, volume, volume_failures, card)
        except (ValueError, ValidationError) as error:
            issues.append(Issue(Severity.ERROR, f"rejected: {_reason(error)}", page.url, sku))
            continue
        products.append(product)
        issues += offer_issues
    if card is not None and products:
        issues += _cross_check_listing(card, products)
    return products, issues


def _build_product(
    page: RawProductPage,
    offer: RawOffer,
    sku: str,
    volume: Mapping[str, VolumePricing],
    volume_failures: Mapping[str, str],
    card: ListingCard | None,
) -> tuple[Product, list[Issue]]:
    issues: list[Issue] = []

    def warn(message: str) -> None:
        issues.append(Issue(Severity.WARNING, message, page.url, sku))

    if not sku:
        raise ValueError("no item code on the page")
    fields = page.page_fields | offer.fields
    if offer.list_price is None:
        raise ValueError("no price")

    colour_text = fields.get("colour")
    colour_mode = parse_colour_mode(colour_text) if colour_text else None
    paper_colour, colour_detail = (
        normalise_colour(colour_text) if colour_text and not colour_mode else (None, None)
    )
    sides = parse_sides(fields["sides"]) if "sides" in fields else None
    kind = ProductKind.PRINTING if sides or colour_mode else ProductKind.PAPER

    size = _first(
        parse_size, fields.get("size"), fields.get("dimensions"), page.title, page.description
    )
    weight_text = fields.get("weight")
    weight = _first(parse_weight, weight_text, page.title, page.description)
    finish_text = fields.get("finish")
    finish = (
        (parse_finish(finish_text) or fold(finish_text))
        if finish_text
        else _first(parse_finish, page.title, page.description)
    )
    pack_size, pack_unit = _pack(fields.get("pack"), offer.price_context, page.description, warn)
    for name, value in (("size", size), ("weight", weight), ("finish", finish)):
        if value is None:
            warn(f"{name} not found")
    if kind is ProductKind.PAPER and paper_colour is None:
        warn("paper colour not found")

    stock, restock_date = parse_stock(offer.stock_text or "")
    if stock is StockStatus.UNKNOWN:
        warn(f"stock status not recognised: {offer.stock_text!r}; item will not be quoted")

    pricing = _volume_pricing(offer, sku, volume, volume_failures, warn)
    if offer.sale_price is not None and offer.sale_price >= offer.list_price:
        warn(f"sale price {offer.sale_price} is not below list price {offer.list_price}")
    effective_price = offer.sale_price or offer.list_price
    if pricing and any(tier.unit_price >= effective_price for tier in pricing.tiers):
        warn("a volume tier is not cheaper than the pack price")

    product = Product(
        sku=sku,
        name=_display_name(page, offer),
        family=urlsplit(page.url).path.rsplit("/", 1)[-1].removesuffix(".html"),
        category=page.category_slug or (card.category_slug if card else ""),
        category_name=page.category_name or (card.category_name if card else ""),
        kind=kind,
        brand=fields.get("brand"),
        size=size,
        weight_gsm=weight.gsm if weight else None,
        weight_label=weight_text,
        paper_colour=paper_colour,
        colour_detail=colour_detail,
        finish=finish,
        sides=sides,
        colour_mode=colour_mode,
        pack_size=pack_size,
        pack_unit=pack_unit,
        list_price=offer.list_price,
        sale_price=offer.sale_price,
        tiers=pricing.tiers if pricing else (),
        stock=stock,
        restock_date=restock_date,
        description=page.description,
        untrusted_notes=page.untrusted_notes,
        provenance=Provenance(
            source_url=page.url,
            fetched_at=page.fetched_at,
            pricing_url=pricing.url if pricing else None,
            pricing_fetched_at=pricing.fetched_at if pricing else None,
            pricing_updated=pricing.updated if pricing else None,
        ),
    )
    if not product.category:
        raise ValueError("no category")
    return product, issues


def _volume_pricing(
    offer: RawOffer,
    sku: str,
    volume: Mapping[str, VolumePricing],
    volume_failures: Mapping[str, str],
    warn: Callable[[str], None],
) -> VolumePricing | None:
    if offer.volume_sku is None or offer.volume_suppressed or offer.sale_price is not None:
        return None  # PR3: a sale price replaces volume pricing
    if offer.volume_sku in volume_failures:
        raise ValueError(volume_failures[offer.volume_sku])
    if offer.volume_sku != sku:
        warn(f"volume pricing is loaded for {offer.volume_sku}, not {sku}")
    return volume.get(offer.volume_sku)


def _pack(
    field_text: str | None, price_context: str, description: str, warn: Callable[[str], None]
) -> tuple[int, str]:
    packs = [
        pack
        for text in (field_text, price_context, description)
        if text and (pack := parse_pack(text))
    ]
    if field_text and field_text.strip().isdigit():
        packs.insert(0, Pack(size=int(field_text), unit=None))
    if not packs:
        raise ValueError("pack size not found")
    if len({pack.size for pack in packs}) > 1:
        warn(
            f"conflicting pack sizes {sorted({pack.size for pack in packs})}; using {packs[0].size}"
        )
    unit = next((pack.unit for pack in packs if pack.unit), None)
    if unit is None and (suffix := _UNIT_SUFFIX.search(price_context)):
        unit = suffix.group(1).lower()
    return packs[0].size, unit or "pack"


def _display_name(page: RawProductPage, offer: RawOffer) -> str:
    if len(page.offers) == 1:
        return page.title
    options = [offer.fields[name] for name in ("weight", "sides", "colour") if name in offer.fields]
    return " · ".join([page.title, *options])


def _cross_check_listing(card: ListingCard, products: list[Product]) -> list[Issue]:
    issues = []
    listed = parse_prices(card.price_text)
    lowest = min(product.sale_price or product.list_price for product in products)
    if listed and listed[0] != lowest:
        issues.append(
            Issue(
                Severity.WARNING,
                f"category page shows {card.price_text}, product page {lowest}",
                card.product_url,
            )
        )
    listed_out = "out of stock" in fold(card.summary)
    if len(products) == 1 and listed_out != (products[0].stock is StockStatus.OUT_OF_STOCK):
        issues.append(
            Issue(
                Severity.WARNING,
                "stock differs between category and product page",
                card.product_url,
                products[0].sku,
            )
        )
    return issues


def _sku(page: RawProductPage, offer: RawOffer) -> str:
    fields = page.page_fields | offer.fields
    return (fields.get("sku") or offer.volume_sku or "").strip().upper()


def _first[T](parser: Callable[[str], T | None], *texts: str | None) -> T | None:
    for text in texts:
        if text and (value := parser(text)) is not None:
            return value
    return None


def _reason(error: Exception) -> str:
    if isinstance(error, ValidationError):
        return "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())
    return str(error)
