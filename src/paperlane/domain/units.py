"""Normalisation of the informal ways people write sizes, weights, print options and stock.

The same parsers read the catalog during ingestion and read customer requests, so
"letter-size", "US Letter, 8½ × 11 inches" and "8.5x11" all resolve to ``LETTER``.
Every parser returns ``None`` when it finds nothing instead of guessing.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from paperlane.domain.product import ColourMode, PaperSize, StockStatus

# Customer specification for US bond weights. Other pound weights use the bond factor.
LB_TO_GSM: dict[int, int] = {20: 75, 24: 90, 28: 105, 32: 120}
_BOND_GSM_PER_LB = Decimal("3.76")
_MM_PER_INCH = Decimal("25.4")
_SIZE_TOLERANCE_MM = Decimal(3)


def fold(text: str) -> str:
    """Lower-case and fold typographic variants (½, ×, dashes, superscripts) to plain text."""
    text = re.sub(r"(\d)\s*½", r"\1.5", text).replace("½", "0.5")
    text = unicodedata.normalize("NFKC", text).lower()
    text = text.translate(str.maketrans("×–—”“", 'x--""'))
    return re.sub(r"\s+", " ", text).strip()


# --- Paper sizes -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _SizeSpec:
    size: PaperSize
    aliases: tuple[str, ...]  # whole-word phrases, already folded


def _spec(code: str, name: str, width_mm: str, height_mm: str, *aliases: str) -> _SizeSpec:
    size = PaperSize(code=code, name=name, width_mm=Decimal(width_mm), height_mm=Decimal(height_mm))
    return _SizeSpec(size, aliases or (code.lower(),))


def _inch_spec(code: str, name: str, width_in: str, height_in: str, *aliases: str) -> _SizeSpec:
    width = Decimal(width_in) * _MM_PER_INCH
    height = Decimal(height_in) * _MM_PER_INCH
    return _spec(code, name, str(width), str(height), *aliases)


_SIZES: tuple[_SizeSpec, ...] = (
    _spec("A3", "A3", "297", "420"),
    _spec("A4", "A4", "210", "297"),
    _spec("A5", "A5", "148", "210"),
    _spec("A6", "A6", "105", "148"),
    _spec("B5", "B5", "176", "250"),
    _spec("DL", "DL", "99", "210"),
    _inch_spec("HALF_LETTER", "Half Letter", "5.5", "8.5", "half letter", "half-letter"),
    _inch_spec("LETTER", "US Letter", "8.5", "11", "letter", "ltr"),
    _inch_spec("LEGAL", "US Legal", "8.5", "14", "legal"),
    _inch_spec("TABLOID", "Tabloid", "11", "17", "tabloid", "ledger"),
)
_SIZES_BY_CODE = {spec.size.code: spec.size for spec in _SIZES}

_DIMENSION_UNIT = r"(mm|cm|in|inch|inches|\")?"
_DIMENSIONS = re.compile(
    rf"(?<![\d.])(\d+(?:\.\d+)?)\s*{_DIMENSION_UNIT}\s*(?:x|by)\s*(\d+(?:\.\d+)?)\s*{_DIMENSION_UNIT}"
)


def size_for_code(code: str) -> PaperSize | None:
    return _SIZES_BY_CODE.get(code.upper())


def parse_size(text: str) -> PaperSize | None:
    """Find a paper size by name ("A4", "letter-size") or by dimensions ("8.5 x 11 in")."""
    folded = fold(text)
    return _named_size(folded) or _size_from_dimensions(folded)


def _named_size(folded: str) -> PaperSize | None:
    best: tuple[int, int, PaperSize] | None = None  # (position, -alias length, size)
    for spec in _SIZES:
        for alias in spec.aliases:
            match = re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", folded)
            if match:
                candidate = (match.start(), -len(alias), spec.size)
                if best is None or candidate[:2] < best[:2]:
                    best = candidate
    return best[2] if best else None


def _size_from_dimensions(folded: str) -> PaperSize | None:
    match = _DIMENSIONS.search(folded)
    if not match:
        return None
    first, first_unit, second, second_unit = match.groups()
    unit = first_unit or second_unit
    values = sorted((Decimal(first), Decimal(second)))
    if unit is None:
        unit = "in" if values[1] <= 20 else "mm"
    factor = {"mm": Decimal(1), "cm": Decimal(10)}.get(unit, _MM_PER_INCH)
    width, height = (value * factor for value in values)
    if width < 50 or height > 2000:  # not a sheet of paper; probably "2 x 500 sheets"
        return None
    measured = PaperSize(code="CUSTOM", name="", width_mm=width, height_mm=height)
    for spec in _SIZES:
        if spec.size.distance_mm(measured) <= _SIZE_TOLERANCE_MM:
            return spec.size
    label = f"{width.normalize():f} × {height.normalize():f} mm"
    return PaperSize(
        code=f"{width.normalize():f}X{height.normalize():f}MM",
        name=label,
        width_mm=width,
        height_mm=height,
    )


# --- Weight ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Weight:
    gsm: int
    pounds: int | None = None
    converted: bool = False  # gsm derived from pounds rather than stated


_GSM = re.compile(r"(?<![\d.])(\d{2,3})\s*(?:gsm|g/m2|g/sqm|gm2|grams?|g)(?![a-z0-9])")
_POUNDS = re.compile(r"(?<![\d.])(\d{2,3})\s*(?:lbs?|pounds?|#)(?![a-z0-9])")


def pounds_to_gsm(pounds: int) -> int:
    if pounds in LB_TO_GSM:
        return LB_TO_GSM[pounds]
    return int((pounds * _BOND_GSM_PER_LB).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def parse_weight(text: str) -> Weight | None:
    """Prefer an explicit gsm figure; otherwise convert US bond pounds."""
    folded = fold(text)
    gsm_match = _GSM.search(folded)
    pounds_match = _POUNDS.search(folded)
    pounds = int(pounds_match.group(1)) if pounds_match else None
    if gsm_match:
        return Weight(gsm=int(gsm_match.group(1)), pounds=pounds)
    if pounds is not None:
        return Weight(gsm=pounds_to_gsm(pounds), pounds=pounds, converted=True)
    return None


# --- Print options ---------------------------------------------------------------------------

_DOUBLE_SIDED = re.compile(
    r"\b(?:double|two|2|both)[\s-]?sided?\b|\b(?:both|two|2) sides\b|\bduplex\b"
    r"|\bfront and back\b|(?<![\d/])[14]/[14](?![\d/])"
)
_SINGLE_SIDED = re.compile(
    r"\b(?:single|one|1)[\s-]?sided?\b|\bsimplex\b|\bfront only\b|(?<![\d/])[14]/0(?![\d/])"
)
_BLACK_AND_WHITE = re.compile(
    r"\bblack\s*(?:and|&|n)\s*white\b|\bb\s*[&/+]\s*w\b|\bbw\b|\bmono(?:chrome)?\b"
    r"|\bgr[ae]yscale\b|(?<![\d/])1/[01](?![\d/])"
)
_FULL_COLOUR = re.compile(
    r"\bfull[\s-]?colou?r\b|\bcmyk\b|\b4[\s-]?colou?r\b|(?<![\d/])4/[04](?![\d/])|\bcolou?r\b"
)


def parse_sides(text: str) -> Literal[1, 2] | None:
    folded = fold(text)
    double = bool(_DOUBLE_SIDED.search(folded))
    single = bool(_SINGLE_SIDED.search(folded))
    if double == single:  # nothing stated, or a contradiction such as "4/0 or 4/4"
        return None
    return 2 if double else 1


def parse_colour_mode(text: str) -> ColourMode | None:
    folded = fold(text)
    mono = bool(_BLACK_AND_WHITE.search(folded))
    full = bool(_FULL_COLOUR.search(folded))
    if mono == full:
        return None
    return ColourMode.BLACK_AND_WHITE if mono else ColourMode.FULL_COLOUR


# Ordered specific-to-generic: "smooth matte finish" is matte.
_FINISHES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("gloss", ("high-gloss", "high gloss", "glossy", "gloss")),
    ("matte", ("matte", "matt")),
    ("silk", ("silk", "satin")),
    ("laid", ("laid",)),
    ("uncoated", ("uncoated",)),
    ("smooth", ("smooth",)),
)


def parse_finish(text: str) -> str | None:
    folded = fold(text)
    for canonical, aliases in _FINISHES:
        if any(re.search(rf"\b{re.escape(alias)}\b", folded) for alias in aliases):
            return canonical
    return None


# --- Colours ---------------------------------------------------------------------------------

_COLOUR_SYNONYMS = {
    "gray": "grey",
    "light": "pastel",
    "mixed": "assorted",
    "multicolour": "assorted",
    "multicolor": "assorted",
    "color": "colour",
    "colored": "coloured",
}


def normalise_colour(text: str) -> tuple[str, str | None]:
    """Split ``'Assorted brights (red, orange)'`` into ``('assorted brights', 'red, orange')``."""
    folded = fold(text)
    detail_match = re.search(r"\(([^)]*)\)", folded)
    detail = detail_match.group(1).strip() if detail_match else None
    words = re.findall(r"[a-z]+", re.sub(r"\([^)]*\)", " ", folded))
    return " ".join(_COLOUR_SYNONYMS.get(word, word) for word in words), detail


def _colour_tokens(colour: str) -> set[str]:
    words = normalise_colour(colour)[0].split()
    return {word[:-1] if len(word) > 4 and word.endswith("s") else word for word in words}


def colour_matches(requested: str, offered: str) -> bool:
    """'blue' matches 'pastel blue'; 'red' does not match 'assorted brights'."""
    wanted = _colour_tokens(requested)
    return bool(wanted) and wanted <= _colour_tokens(offered)


def is_white(colour: str | None) -> bool:
    return colour is not None and "white" in _colour_tokens(colour)


# --- Stock, packs, prices, dates -------------------------------------------------------------

_MONTHS = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)
_NAMED_DATE = re.compile(rf"\b(\d{{1,2}})\s+({'|'.join(_MONTHS)})\s+(\d{{4}})\b")
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")


def parse_date(text: str) -> date | None:
    folded = fold(text)
    if match := _NAMED_DATE.search(folded):
        day, month, year = match.groups()
        return date(int(year), _MONTHS.index(month) + 1, int(day))
    if match := _ISO_DATE.search(folded):
        return date(*(int(part) for part in match.groups()))
    return None


def parse_stock(text: str) -> tuple[StockStatus, date | None]:
    folded = fold(text)
    if any(p in folded for p in ("discontinued", "no longer available", "no longer sold")):
        status = StockStatus.DISCONTINUED
    elif any(
        p in folded
        for p in (
            "out of stock",
            "sold out",
            "unavailable",
            "backorder",
            "back order",
            "pre-order",
            "preorder",
        )
    ):
        status = StockStatus.OUT_OF_STOCK
    elif any(p in folded for p in ("in stock", "available", "low stock", "limited stock")):
        status = StockStatus.IN_STOCK
    else:
        status = StockStatus.UNKNOWN
    return status, parse_date(folded)


@dataclass(frozen=True, slots=True)
class Pack:
    size: int
    unit: str | None  # "ream", "pack", ... or None when only a sheet count is known


_PACK_OF = re.compile(r"\b(ream|pack|box|carton|set)\s+of\s+(\d[\d,]*)")
_SHEET_COUNT = re.compile(r"(?<![\d.])(\d[\d,]*)\s+(?:printed\s+)?(?:sheets|pcs|pieces)\b")


def parse_pack(text: str) -> Pack | None:
    folded = fold(text)
    if match := _PACK_OF.search(folded):
        return Pack(size=int(match.group(2).replace(",", "")), unit=match.group(1))
    if match := _SHEET_COUNT.search(folded):
        return Pack(size=int(match.group(1).replace(",", "")), unit=None)
    return None


_AMOUNT = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_PRICE = re.compile(rf"(?:฿|\bthb|\bbaht)\s*{_AMOUNT}|{_AMOUNT}\s*(?:฿|thb\b|baht\b)")


def parse_prices(text: str) -> list[Decimal]:
    """All currency amounts in reading order: '฿1,234.50', '195.00 THB', 'THB 99'."""
    return [
        Decimal((prefixed or suffixed).replace(",", ""))
        for prefixed, suffixed in _PRICE.findall(fold(text))
    ]
