"""SQLite persistence. Each crawl run writes an immutable snapshot; the newest complete run is live.

Publishing is one transaction, so the assistant never sees a half-written catalog, and a failed
crawl leaves the previous snapshot serving.
"""

import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from paperlane.catalog import Catalog, Snapshot
from paperlane.domain.product import (
    ColourMode,
    PaperSize,
    PriceTier,
    Product,
    ProductKind,
    Provenance,
    StockStatus,
)
from paperlane.ingest.normalise import Issue, Severity

_SCHEMA = """
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS crawl_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    site_url      TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
    pages_fetched INTEGER,
    requests_made INTEGER,
    error         TEXT
);

CREATE TABLE IF NOT EXISTS products (
    run_id             INTEGER NOT NULL REFERENCES crawl_runs (id) ON DELETE CASCADE,
    sku                TEXT NOT NULL,
    name               TEXT NOT NULL,
    family             TEXT NOT NULL,
    category           TEXT NOT NULL,
    category_name      TEXT NOT NULL,
    kind               TEXT NOT NULL CHECK (kind IN ('paper', 'printing')),
    brand              TEXT,
    size_code          TEXT,
    size_name          TEXT,
    width_mm           TEXT,
    height_mm          TEXT,
    weight_gsm         INTEGER CHECK (weight_gsm > 0),
    weight_label       TEXT,
    paper_colour       TEXT,
    colour_detail      TEXT,
    finish             TEXT,
    sides              INTEGER CHECK (sides IN (1, 2)),
    colour_mode        TEXT CHECK (colour_mode IN ('full_colour', 'black_and_white')),
    pack_size          INTEGER NOT NULL CHECK (pack_size > 0),
    pack_unit          TEXT NOT NULL,
    list_price         TEXT NOT NULL,  -- exact decimal THB per pack, excluding VAT
    sale_price         TEXT,
    stock              TEXT NOT NULL
                       CHECK (stock IN ('in_stock', 'out_of_stock', 'discontinued', 'unknown')),
    restock_date       TEXT,
    description        TEXT NOT NULL,
    untrusted_notes    TEXT NOT NULL,  -- JSON array of quarantined user-generated text
    source_url         TEXT NOT NULL,
    fetched_at         TEXT NOT NULL,
    pricing_url        TEXT,
    pricing_fetched_at TEXT,
    pricing_updated    TEXT,
    PRIMARY KEY (run_id, sku)
);

CREATE TABLE IF NOT EXISTS price_tiers (
    run_id     INTEGER NOT NULL,
    sku        TEXT NOT NULL,
    min_qty    INTEGER NOT NULL CHECK (min_qty > 0),
    unit_price TEXT NOT NULL,
    PRIMARY KEY (run_id, sku, min_qty),
    FOREIGN KEY (run_id, sku) REFERENCES products (run_id, sku) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ingest_issues (
    run_id   INTEGER NOT NULL REFERENCES crawl_runs (id) ON DELETE CASCADE,
    severity TEXT NOT NULL CHECK (severity IN ('warning', 'error')),
    message  TEXT NOT NULL,
    url      TEXT,
    sku      TEXT
);
"""

_PRODUCT_COLUMNS = (
    "run_id",
    "sku",
    "name",
    "family",
    "category",
    "category_name",
    "kind",
    "brand",
    "size_code",
    "size_name",
    "width_mm",
    "height_mm",
    "weight_gsm",
    "weight_label",
    "paper_colour",
    "colour_detail",
    "finish",
    "sides",
    "colour_mode",
    "pack_size",
    "pack_unit",
    "list_price",
    "sale_price",
    "stock",
    "restock_date",
    "description",
    "untrusted_notes",
    "source_url",
    "fetched_at",
    "pricing_url",
    "pricing_fetched_at",
    "pricing_updated",
)


class CatalogStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._path = path
        with self._transaction() as db:
            db.executescript(_SCHEMA)

    def start_run(self, site_url: str) -> int:
        with self._transaction() as db:
            cursor = db.execute(
                "INSERT INTO crawl_runs (site_url, started_at, status) VALUES (?, ?, 'running')",
                (site_url, _now()),
            )
            return int(cursor.lastrowid or 0)

    def complete_run(
        self,
        run_id: int,
        products: Iterable[Product],
        issues: Iterable[Issue],
        *,
        pages_fetched: int,
        requests_made: int,
    ) -> None:
        """Write the snapshot and make it live in a single transaction."""
        products = list(products)
        placeholders = ", ".join("?" for _ in _PRODUCT_COLUMNS)
        with self._transaction() as db:
            db.executemany(
                f"INSERT INTO products ({', '.join(_PRODUCT_COLUMNS)}) VALUES ({placeholders})",
                [_product_row(run_id, product) for product in products],
            )
            db.executemany(
                "INSERT INTO price_tiers (run_id, sku, min_qty, unit_price) VALUES (?, ?, ?, ?)",
                [
                    (run_id, product.sku, tier.min_qty, str(tier.unit_price))
                    for product in products
                    for tier in product.tiers
                ],
            )
            db.executemany(
                "INSERT INTO ingest_issues (run_id, severity, message, url, sku)"
                " VALUES (?, ?, ?, ?, ?)",
                [(run_id, i.severity.value, i.message, i.url, i.sku) for i in issues],
            )
            db.execute(
                "UPDATE crawl_runs SET status = 'completed', finished_at = ?, pages_fetched = ?,"
                " requests_made = ? WHERE id = ?",
                (_now(), pages_fetched, requests_made, run_id),
            )

    def fail_run(self, run_id: int, error: str) -> None:
        with self._transaction() as db:
            db.execute(
                "UPDATE crawl_runs SET status = 'failed', finished_at = ?, error = ? WHERE id = ?",
                (_now(), error, run_id),
            )

    def active_snapshot(self) -> Snapshot | None:
        with self._transaction() as db:
            row = db.execute(
                "SELECT id, site_url, finished_at FROM crawl_runs WHERE status = 'completed'"
                " ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        return Snapshot(
            run_id=row["id"],
            site_url=row["site_url"],
            completed_at=datetime.fromisoformat(row["finished_at"]),
        )

    def load_catalog(self) -> Catalog | None:
        snapshot = self.active_snapshot()
        if snapshot is None:
            return None
        with self._transaction() as db:
            tiers: dict[str, list[PriceTier]] = defaultdict(list)
            for row in db.execute(
                "SELECT sku, min_qty, unit_price FROM price_tiers"
                " WHERE run_id = ? ORDER BY min_qty",
                (snapshot.run_id,),
            ):
                tiers[row["sku"]].append(
                    PriceTier(min_qty=row["min_qty"], unit_price=Decimal(row["unit_price"]))
                )
            rows = db.execute("SELECT * FROM products WHERE run_id = ?", (snapshot.run_id,))
            products = [_product_from_row(row, tiers[row["sku"]]) for row in rows]
        return Catalog(products, snapshot)

    def issues(self, run_id: int) -> list[Issue]:
        with self._transaction() as db:
            rows = db.execute(
                "SELECT severity, message, url, sku FROM ingest_issues WHERE run_id = ?", (run_id,)
            ).fetchall()
        return [Issue(Severity(r["severity"]), r["message"], r["url"], r["sku"]) for r in rows]

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self._path, timeout=30)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            with db:  # commits on success, rolls back on error
                yield db


def _product_row(run_id: int, p: Product) -> tuple[Any, ...]:
    size = p.size
    provenance = p.provenance
    return (
        run_id,
        p.sku,
        p.name,
        p.family,
        p.category,
        p.category_name,
        p.kind.value,
        p.brand,
        size.code if size else None,
        size.name if size else None,
        str(size.width_mm) if size else None,
        str(size.height_mm) if size else None,
        p.weight_gsm,
        p.weight_label,
        p.paper_colour,
        p.colour_detail,
        p.finish,
        p.sides,
        p.colour_mode.value if p.colour_mode else None,
        p.pack_size,
        p.pack_unit,
        str(p.list_price),
        _text(p.sale_price),
        p.stock.value,
        _text(p.restock_date),
        p.description,
        json.dumps(list(p.untrusted_notes), ensure_ascii=False),
        provenance.source_url,
        provenance.fetched_at.isoformat(),
        provenance.pricing_url,
        _text(provenance.pricing_fetched_at),
        _text(provenance.pricing_updated),
    )


def _product_from_row(row: sqlite3.Row, tiers: list[PriceTier]) -> Product:
    size = None
    if row["size_code"]:
        size = PaperSize(
            code=row["size_code"],
            name=row["size_name"],
            width_mm=Decimal(row["width_mm"]),
            height_mm=Decimal(row["height_mm"]),
        )
    return Product(
        sku=row["sku"],
        name=row["name"],
        family=row["family"],
        category=row["category"],
        category_name=row["category_name"],
        kind=ProductKind(row["kind"]),
        brand=row["brand"],
        size=size,
        weight_gsm=row["weight_gsm"],
        weight_label=row["weight_label"],
        paper_colour=row["paper_colour"],
        colour_detail=row["colour_detail"],
        finish=row["finish"],
        sides=row["sides"],
        colour_mode=ColourMode(row["colour_mode"]) if row["colour_mode"] else None,
        pack_size=row["pack_size"],
        pack_unit=row["pack_unit"],
        list_price=Decimal(row["list_price"]),
        sale_price=Decimal(row["sale_price"]) if row["sale_price"] else None,
        tiers=tuple(tiers),
        stock=StockStatus(row["stock"]),
        restock_date=date.fromisoformat(row["restock_date"]) if row["restock_date"] else None,
        description=row["description"],
        untrusted_notes=tuple(json.loads(row["untrusted_notes"])),
        provenance=Provenance(
            source_url=row["source_url"],
            fetched_at=datetime.fromisoformat(row["fetched_at"]),
            pricing_url=row["pricing_url"],
            pricing_fetched_at=_datetime(row["pricing_fetched_at"]),
            pricing_updated=date.fromisoformat(row["pricing_updated"])
            if row["pricing_updated"]
            else None,
        ),
    )


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _text(value: Decimal | date | datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat() if isinstance(value, date) else str(value)


def _datetime(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None
