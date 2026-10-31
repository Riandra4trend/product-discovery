"""Normalised catalog records.

One ``Product`` is one orderable SKU. Variant tables on the site (a flyer page with eight
weight/sides/colour options) become eight products that share a ``family``.
"""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PositiveInt, model_validator

from paperlane.domain.money import round_satang

# Catalog prices are whole satang; a third decimal is a data error, not something to round away.
Money = Annotated[Decimal, Field(gt=0, decimal_places=2), AfterValidator(round_satang)]


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ProductKind(StrEnum):
    PAPER = "paper"
    PRINTING = "printing"  # a print service: sides and colour mode apply


class ColourMode(StrEnum):
    FULL_COLOUR = "full_colour"
    BLACK_AND_WHITE = "black_and_white"

    @property
    def label(self) -> str:
        return "full colour" if self is ColourMode.FULL_COLOUR else "black and white"


def sides_label(sides: int) -> str:
    return "single-sided" if sides == 1 else "double-sided"


class StockStatus(StrEnum):
    IN_STOCK = "in_stock"
    OUT_OF_STOCK = "out_of_stock"
    DISCONTINUED = "discontinued"
    UNKNOWN = "unknown"  # never quoted as available (PR8)


class PaperSize(FrozenModel):
    code: str  # canonical, e.g. "A4", "LETTER"
    name: str  # display, e.g. "US Letter"
    width_mm: Decimal
    height_mm: Decimal

    def distance_mm(self, other: "PaperSize") -> Decimal:
        """Orientation-independent difference in sheet dimensions."""
        mine = sorted((self.width_mm, self.height_mm))
        theirs = sorted((other.width_mm, other.height_mm))
        return abs(mine[0] - theirs[0]) + abs(mine[1] - theirs[1])


class PriceTier(FrozenModel):
    min_qty: PositiveInt
    unit_price: Money


class Provenance(FrozenModel):
    source_url: str
    fetched_at: datetime
    pricing_url: str | None = None
    pricing_fetched_at: datetime | None = None
    pricing_updated: date | None = None


class Product(FrozenModel):
    sku: str = Field(min_length=1)
    name: str = Field(min_length=1)
    family: str
    category: str
    category_name: str
    kind: ProductKind
    brand: str | None
    size: PaperSize | None
    weight_gsm: PositiveInt | None
    weight_label: str | None  # as published, e.g. "24 lb (90 gsm)"
    paper_colour: str | None
    colour_detail: str | None  # e.g. "red, orange, yellow, green, blue" for an assorted pack
    finish: str | None
    sides: Literal[1, 2] | None
    colour_mode: ColourMode | None
    pack_size: PositiveInt  # sheets per pack
    pack_unit: str  # "ream" or "pack"
    list_price: Money
    sale_price: Money | None
    tiers: tuple[PriceTier, ...]
    stock: StockStatus
    restock_date: date | None
    description: str  # scraped prose: used for keyword search only, never sent to the LLM
    untrusted_notes: tuple[str, ...]  # user-generated page text, quarantined
    provenance: Provenance

    @model_validator(mode="after")
    def _check_invariants(self) -> Self:
        min_quantities = [tier.min_qty for tier in self.tiers]
        if min_quantities != sorted(set(min_quantities)):
            raise ValueError("volume tiers must have unique, ascending minimum quantities")
        if self.kind is ProductKind.PAPER and (self.sides or self.colour_mode):
            raise ValueError("print sides and colour mode only apply to printing products")
        return self

    @property
    def is_available(self) -> bool:
        return self.stock is StockStatus.IN_STOCK

    @property
    def pack_description(self) -> str:
        sheets = "printed sheets" if self.kind is ProductKind.PRINTING else "sheets"
        return f"{self.pack_unit} of {self.pack_size} {sheets}"
