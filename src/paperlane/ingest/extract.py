"""Turn fetched HTML into raw, unnormalised records.

PaperLane renders single products in three layouts (spec table, definition list, prose) and
print products as a variant table. Instead of one parser per layout we gather every
label/value pair a page exposes and map the labels onto canonical fields; normalisation then
interprets the values. Anything unrecognised becomes a warning, never a silent guess.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from paperlane.domain.units import fold, parse_pack, parse_prices
from paperlane.ingest.http import Response

FIELD_LABELS: dict[str, tuple[str, ...]] = {
    "sku": ("item code", "sku", "product code", "code"),
    "brand": ("brand", "manufacturer", "make"),
    "size": ("size", "paper size", "format", "sheet size"),
    "dimensions": ("dimensions",),
    "weight": ("weight", "basis weight", "paper weight", "grammage"),
    "colour": ("colour", "color", "shade", "paper colour", "paper color"),
    "finish": ("finish", "surface", "coating"),
    "pack": ("sheets per pack", "pack contents", "pack size", "pack", "sheets"),
    "sides": ("printing", "sides", "print sides"),
    "availability": ("availability", "stock", "stock status"),
    "volume": ("volume pricing", "volume prices"),
}

# Sentences the catalog uses in prose-only product descriptions.
_PROSE_PATTERNS: dict[str, re.Pattern[str]] = {
    "brand": re.compile(r"\bfrom ([A-Z][\w&' .-]*?) is supplied as\b"),
    "pack": re.compile(r"\bsupplied as an? ([^.]*?sheets)\b"),
    "size": re.compile(r"\bEach sheet is ([^.]*?) and weighs\b"),
    "weight": re.compile(r"\bweighs (\d+(?:\.\d+)? ?[^\s.]+)"),
    "colour": re.compile(r"\bThe ([a-z][a-z -]*?) sheets have\b"),
    "finish": re.compile(
        r"\bhave an? ([a-z][a-z -]*?) surface\b|\bwith an? ([a-z][a-z -]*?) finish\b"
    ),
}
_LABEL_LINE = re.compile(r"^([A-Za-z][A-Za-z ]{1,30}):\s*(\S.*)$")
_USER_CONTENT_CLASS = re.compile(r"note|review|comment|testimonial", re.IGNORECASE)
_USER_CONTENT_HEADING = re.compile(r"customer notes|reviews|comments|testimonials", re.IGNORECASE)
_STOCK_CLASS = re.compile(r"stock|availability", re.IGNORECASE)
_STOCK_PHRASE = re.compile(
    r"\b(?:in stock|out of stock[^.<]*|discontinued[^.<]*|sold out[^.<]*)", re.IGNORECASE
)


@dataclass(frozen=True, slots=True)
class RawOffer:
    """One orderable item exactly as published."""

    fields: dict[str, str]
    list_price: Decimal | None
    sale_price: Decimal | None
    stock_text: str | None
    price_context: str  # text around the price, e.g. "per ream of 500 sheets"
    volume_sku: str | None  # SKU whose volume pricing the page loads by script
    volume_suppressed: bool  # the page withholds volume pricing (sale item)


@dataclass(frozen=True, slots=True)
class RawProductPage:
    url: str
    fetched_at: datetime
    title: str
    category_slug: str | None
    category_name: str | None
    description: str
    untrusted_notes: tuple[str, ...]
    page_fields: dict[str, str]  # apply to every offer on the page; offer fields win
    offers: tuple[RawOffer, ...]
    script_root: str  # base URL the page's scripts resolve API paths against
    warnings: tuple[str, ...] = field(default=())


@dataclass(frozen=True, slots=True)
class ListingCard:
    product_url: str
    title: str
    category_slug: str
    category_name: str
    price_text: str
    summary: str


def canonical_field(label: str) -> str | None:
    folded = fold(label).rstrip(":").strip()
    if folded.startswith("price"):
        return "price"
    for name, labels in FIELD_LABELS.items():
        if folded in labels:
            return name
    return None


def canonical_url(url: str) -> str:
    """Drop fragments and queries, and treat ``…/index.html`` as its directory."""
    parts = urlsplit(url)
    path = parts.path[: -len("index.html")] if parts.path.endswith("/index.html") else parts.path
    return f"{parts.scheme}://{parts.netloc}{path}"


def extract_links(response: Response) -> list[str]:
    soup = BeautifulSoup(response.text, "html.parser")
    return [
        urljoin(response.url, href) for a in soup.select("a[href]") if (href := _attr(a, "href"))
    ]


def extract_listing_cards(response: Response) -> list[ListingCard]:
    category_slug = _category_slug(response.url)
    if category_slug is None:
        return []
    main = _main(BeautifulSoup(response.text, "html.parser"))
    heading = main.select_one("h1")
    category_name = _text(heading) if heading else category_slug
    cards = []
    for link in main.select("a[href]"):
        url = urljoin(response.url, _attr(link, "href") or "")
        if "/product/" not in urlsplit(url).path:
            continue
        card = link.find_parent(class_="card") or link.parent
        if not isinstance(card, Tag):
            continue
        cards.append(
            ListingCard(
                product_url=canonical_url(url),
                title=_text(link),
                category_slug=category_slug,
                category_name=category_name,
                price_text=_text(card.select_one(".price")),
                summary=_text(card.select_one(".muted")),
            )
        )
    return cards


def extract_product_page(response: Response) -> RawProductPage | None:
    """Return the page's offers, or ``None`` when the page sells nothing."""
    soup = BeautifulSoup(response.text, "html.parser")
    main = _main(soup)
    heading = main.select_one("h1")
    if heading is None:
        return None
    notes = _quarantine_user_content(main)
    warnings: list[str] = []
    page_fields = _spec_fields(main, warnings)
    offers = _variant_offers(main, warnings)
    if not offers:
        single = _single_offer(main, page_fields)
        offers = [single] if single else []
    if not offers:
        return None
    description = _description(main)
    category_slug, category_name = _breadcrumb(main, response.url)
    body = soup.body
    data_root = (_attr(body, "data-root") or "") if body else ""
    return RawProductPage(
        url=canonical_url(response.url),
        fetched_at=response.fetched_at,
        title=_text(heading),
        category_slug=category_slug,
        category_name=category_name,
        description=description,
        untrusted_notes=notes,
        page_fields=_prose_fields(description) | page_fields,
        offers=tuple(offers),
        script_root=urljoin(response.url, data_root),
        warnings=tuple(warnings) + _unresolved_placeholders(main),
    )


# --- layout readers ---------------------------------------------------------------------------


def _spec_fields(main: Tag, warnings: list[str]) -> dict[str, str]:
    """Label/value pairs from spec tables, definition lists and 'Label: value' lines."""
    pairs: list[tuple[str, str]] = []
    for row in main.select("table tr"):
        header, data = row.select("th"), row.select("td")
        if len(header) == 1 and len(data) == 1:
            pairs.append((_text(header[0]), _text(data[0])))
    for term in main.select("dl dt"):
        definition = term.find_next_sibling("dd")
        if isinstance(definition, Tag):
            pairs.append((_text(term), _text(definition)))
    fields: dict[str, str] = {}
    for label, value in pairs:
        name = canonical_field(label)
        if name is None:
            warnings.append(f"unrecognised specification {label!r}")
        elif value:
            fields.setdefault(name, value)
    for paragraph in main.select("p"):
        if paragraph.find_parent(class_="pricebox"):
            continue
        match = _LABEL_LINE.match(_text(paragraph))
        if match and canonical_field(match.group(1)) in {"sku", "brand", "size", "weight"}:
            fields.setdefault(str(canonical_field(match.group(1))), match.group(2))
    return fields


def _variant_offers(main: Tag, warnings: list[str]) -> list[RawOffer]:
    offers: list[RawOffer] = []
    for table in main.select("table"):
        rows = table.select("tr")
        if not rows or rows[0].select("td"):
            continue
        headers = [_text(cell) for cell in rows[0].select("th")]
        columns = [canonical_field(header) for header in headers]
        if len(headers) < 3 or "sku" not in columns:
            continue
        for header, column in zip(headers, columns, strict=True):
            if column is None:
                warnings.append(f"unrecognised option column {header!r}")
        pack_hint = next((h for h, c in zip(headers, columns, strict=True) if c == "price"), "")
        for row in rows[1:]:
            cells = row.select("td")
            if len(cells) != len(headers):
                warnings.append(f"skipped malformed option row: {_text(row)!r}")
                continue
            offers.append(_variant_row(columns, cells, row, pack_hint))
    return offers


def _variant_row(columns: list[str | None], cells: list[Tag], row: Tag, pack_hint: str) -> RawOffer:
    fields: dict[str, str] = {}
    price_cell: Tag | None = None
    stock_cell: Tag | None = None
    for column, cell in zip(columns, cells, strict=True):
        if column == "price":
            price_cell = cell
        elif column == "availability":
            stock_cell = cell
        elif column is not None and column != "volume":
            fields[column] = _text(cell)
    if parse_pack(pack_hint):
        fields.setdefault("pack", pack_hint)
    list_price, sale_price = _prices(price_cell) if price_cell else (None, None)
    volume_sku, suppressed = _volume_reference(row)
    return RawOffer(
        fields=fields,
        list_price=list_price,
        sale_price=sale_price,
        stock_text=_text(stock_cell) if stock_cell else None,
        price_context=pack_hint,
        volume_sku=volume_sku,
        volume_suppressed=suppressed,
    )


def _single_offer(main: Tag, page_fields: dict[str, str]) -> RawOffer | None:
    container = main.select_one(".pricebox") or main
    volume_sku, suppressed = _volume_reference(container)
    if "sku" not in page_fields and volume_sku is None:
        return None
    price_tag = container.select_one(".big, .price") or container
    list_price, sale_price = _prices(price_tag)
    return RawOffer(
        fields={},
        list_price=list_price,
        sale_price=sale_price,
        stock_text=_stock_text(container),
        price_context=_text(container),
        volume_sku=volume_sku,
        volume_suppressed=suppressed,
    )


def _prices(container: Tag) -> tuple[Decimal | None, Decimal | None]:
    """(list price, sale price). A struck-through amount is the list price of a sale."""
    struck = [
        amount for tag in container.select("del, s, strike") for amount in parse_prices(_text(tag))
    ]
    current = parse_prices(
        " ".join(
            text
            for text in container.find_all(string=True)
            if not any(parent.name in {"del", "s", "strike"} for parent in text.parents)
        )
    )
    if struck and current:
        return struck[0], current[0]
    return (current[0] if current else None), None


def _volume_reference(scope: Tag) -> tuple[str | None, bool]:
    marker = scope.select_one("[data-sku]")
    if marker is None:
        return None, False
    return _attr(marker, "data-sku"), _attr(marker, "data-sale") == "1"


def _stock_text(container: Tag) -> str | None:
    marker = container.find(class_=_STOCK_CLASS)
    if isinstance(marker, Tag):
        return _text(marker)
    match = _STOCK_PHRASE.search(_text(container))
    return match.group(0) if match else None


def _description(main: Tag) -> str:
    parts = []
    for paragraph in main.select("p"):
        if paragraph.find_parent(class_="pricebox") or paragraph.select_one("a[href], button"):
            continue
        text = _text(paragraph)
        label = _LABEL_LINE.match(text)
        if text and not (label and canonical_field(label.group(1)) == "sku"):
            parts.append(text)
    return " ".join(parts)


def _prose_fields(description: str) -> dict[str, str]:
    fields = {}
    for name, pattern in _PROSE_PATTERNS.items():
        if match := pattern.search(description):
            fields[name] = next(group for group in match.groups() if group)
    return fields


def _quarantine_user_content(main: Tag) -> tuple[str, ...]:
    """Remove customer notes/reviews from the tree so their text cannot leak into any field."""
    containers = list(main.find_all(class_=_USER_CONTENT_CLASS))
    for heading in main.find_all(["b", "strong", "h2", "h3", "h4"], string=_USER_CONTENT_HEADING):
        if isinstance(heading.parent, Tag):
            containers.append(heading.parent)
    notes: list[str] = []
    for container in containers:
        if container.decomposed:
            continue
        paragraphs = container.select("p") or [container]
        notes.extend(text for paragraph in paragraphs if (text := _text(paragraph)))
        container.decompose()
    return tuple(notes)


def _unresolved_placeholders(main: Tag) -> tuple[str, ...]:
    """Script-filled elements we do not know how to resolve (anything but volume pricing)."""
    return tuple(
        f"unresolved script-loaded content: {_text(text.parent)!r}"
        for text in main.find_all(string=re.compile(r"Loading", re.IGNORECASE))
        if isinstance(text.parent, Tag) and not text.parent.has_attr("data-sku")
    )


def _breadcrumb(main: Tag, page_url: str) -> tuple[str | None, str | None]:
    for link in main.select("a[href]"):
        slug = _category_slug(urljoin(page_url, _attr(link, "href") or ""))
        if slug:
            return slug, _text(link)
    return None, None


def _category_slug(url: str) -> str | None:
    match = re.search(r"/category/([^/]+)/", urlsplit(url).path)
    return match.group(1) if match else None


def _main(soup: BeautifulSoup) -> Tag:
    return soup.select_one("main") or soup.body or soup


def _attr(tag: Tag, name: str) -> str | None:
    value = tag.get(name)
    return value if isinstance(value, str) else None


def _text(tag: Tag | None) -> str:
    return re.sub(r"\s+", " ", tag.get_text(" ", strip=True)).strip() if tag else ""
