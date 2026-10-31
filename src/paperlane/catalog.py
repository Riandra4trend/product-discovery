"""The live catalog snapshot held in memory, and comparison between snapshots."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel

from paperlane.domain.money import format_thb
from paperlane.domain.product import Product


@dataclass(frozen=True, slots=True)
class Snapshot:
    run_id: int
    site_url: str
    completed_at: datetime


class Vocabulary(BaseModel):
    """Distinct typed values in the catalog. Safe to show a model: no free text."""

    categories: dict[str, str]
    sizes: list[str]
    weights_gsm: list[int]
    finishes: list[str]
    paper_colours: list[str]
    brands: list[str]


class Catalog:
    def __init__(self, products: Iterable[Product], snapshot: Snapshot) -> None:
        self.snapshot = snapshot
        self._by_sku = {product.sku: product for product in sorted(products, key=_sku)}

    @property
    def products(self) -> tuple[Product, ...]:
        return tuple(self._by_sku.values())

    def get(self, sku: str) -> Product | None:
        return self._by_sku.get(sku.strip().upper())

    def categories(self) -> dict[str, str]:
        return {product.category: product.category_name for product in self.products}

    def vocabulary(self) -> Vocabulary:
        products = self.products
        return Vocabulary(
            categories=self.categories(),
            sizes=sorted({p.size.name for p in products if p.size}),
            weights_gsm=sorted({p.weight_gsm for p in products if p.weight_gsm}),
            finishes=sorted({p.finish for p in products if p.finish}),
            paper_colours=sorted({p.paper_colour for p in products if p.paper_colour}),
            brands=sorted({p.brand for p in products if p.brand}),
        )


@dataclass(frozen=True, slots=True)
class CatalogDiff:
    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed: tuple[str, ...]

    @property
    def is_empty(self) -> bool:
        return not (self.added or self.removed or self.changed)


def diff_catalogs(before: Iterable[Product], after: Iterable[Product]) -> CatalogDiff:
    old = {product.sku: product for product in before}
    new = {product.sku: product for product in after}
    changed = [
        f"{sku}: {'; '.join(changes)}"
        for sku in sorted(old.keys() & new.keys())
        if (changes := _changes(old[sku], new[sku]))
    ]
    return CatalogDiff(
        added=tuple(sorted(new.keys() - old.keys())),
        removed=tuple(sorted(old.keys() - new.keys())),
        changed=tuple(changed),
    )


def _changes(old: Product, new: Product) -> list[str]:
    changes = []
    if old.list_price != new.list_price:
        changes.append(f"list price {format_thb(old.list_price)} → {format_thb(new.list_price)}")
    if old.sale_price != new.sale_price:
        changes.append(f"sale price {_price(old.sale_price)} → {_price(new.sale_price)}")
    if old.tiers != new.tiers:
        changes.append("volume pricing changed")
    if old.stock != new.stock:
        changes.append(f"stock {old.stock.value} → {new.stock.value}")
    if old.pack_size != new.pack_size:
        changes.append(f"pack {old.pack_size} → {new.pack_size} sheets")
    return changes


def _price(amount: Decimal | None) -> str:
    return format_thb(amount) if amount is not None else "none"


def _sku(product: Product) -> str:
    return product.sku
