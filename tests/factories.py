"""Builders shared by the tests."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from paperlane.domain.product import PriceTier, Product, ProductKind, Provenance, StockStatus
from paperlane.ingest.local import ingest_saved_copy
from paperlane.ingest.pipeline import IngestReport
from paperlane.store import CatalogStore

SITE_V1 = Path(__file__).resolve().parents[1] / "data" / "site_v1" / "paperlane"


def ingest(site_dir: Path, store: CatalogStore) -> IngestReport:
    return ingest_saved_copy(
        site_dir,
        store,
        user_agent="paperlane-tests",
        pricing_path_template="api/pricing/{sku}.json",
    )


def make_product(**overrides: Any) -> Product:
    """A synthetic paper product; tests override only what they exercise."""
    fields: dict[str, Any] = {
        "sku": "TEST-1",
        "name": "Test paper",
        "family": "test",
        "category": "copy-paper",
        "category_name": "Copy paper",
        "kind": ProductKind.PAPER,
        "brand": None,
        "size": None,
        "weight_gsm": 80,
        "weight_label": "80 gsm",
        "paper_colour": "white",
        "colour_detail": None,
        "finish": "uncoated",
        "sides": None,
        "colour_mode": None,
        "pack_size": 500,
        "pack_unit": "ream",
        "list_price": Decimal("100.00"),
        "sale_price": None,
        "tiers": (),
        "stock": StockStatus.IN_STOCK,
        "restock_date": None,
        "description": "",
        "untrusted_notes": (),
        "provenance": Provenance(source_url="http://test/", fetched_at=datetime.now(UTC)),
    }
    return Product(**(fields | overrides))


def tiers(*pairs: tuple[int, str]) -> tuple[PriceTier, ...]:
    return tuple(PriceTier(min_qty=qty, unit_price=Decimal(price)) for qty, price in pairs)
