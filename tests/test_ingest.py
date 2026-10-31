"""Ingestion against the pinned v1 site, and re-ingestion of an edited 'updated' site."""

from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from paperlane.catalog import Catalog
from paperlane.domain.product import ProductKind, StockStatus
from paperlane.ingest.http import FetchError, PoliteClient
from paperlane.ingest.local import local_site_transport
from paperlane.ingest.normalise import Severity
from paperlane.ingest.pipeline import ingest_site
from paperlane.pricing import UnavailableItemError, build_quote
from paperlane.store import CatalogStore
from tests.factories import SITE_V1, ingest


def test_v1_site_ingests_every_product_without_rejections(tmp_path: Path) -> None:
    report = ingest(SITE_V1, CatalogStore(tmp_path / "catalog.db"))
    assert len(report.products) == 72
    assert report.rejected == ()


def test_volume_prices_loaded_by_script_are_captured(catalog: Catalog) -> None:
    product = catalog.get("PL-CP-A4-70")
    assert product is not None
    assert [(t.min_qty, t.unit_price) for t in product.tiers] == [
        (10, Decimal("104.64")),
        (50, Decimal("98.10")),
    ]
    assert product.provenance.pricing_url is not None
    assert product.provenance.pricing_url.endswith("api/pricing/PL-CP-A4-70.json")


def test_sale_item_keeps_list_and_sale_price_and_has_no_volume_tiers(catalog: Catalog) -> None:
    product = catalog.get("PL-PR-LTR-GL-170-40")
    assert product is not None
    assert (product.list_price, product.sale_price, product.tiers) == (
        Decimal("299.00"),
        Decimal("259.00"),
        (),
    )


@pytest.mark.parametrize("sku", ["PL-CP-A4-70", "PL-CP-A4-75", "PL-CP-A4-80"])
def test_spec_table_definition_list_and_prose_layouts_normalise_alike(
    catalog: Catalog, sku: str
) -> None:
    product = catalog.get(sku)
    assert product is not None and product.size is not None
    assert (product.size.code, product.paper_colour, product.finish) == ("A4", "white", "uncoated")
    assert (product.pack_size, product.pack_unit) == (500, "ream")


def test_variant_rows_become_printing_products_with_sides_and_colour_mode(catalog: Catalog) -> None:
    product = catalog.get("PL-PR-A5-MT-100-11")
    assert product is not None and product.size is not None
    assert product.kind is ProductKind.PRINTING
    assert (product.size.code, product.weight_gsm, product.finish) == ("A5", 100, "matte")
    assert (product.sides, product.colour_mode.value if product.colour_mode else None) == (
        2,
        "black_and_white",
    )
    assert product.pack_size == 100


def test_pound_weights_are_stored_in_gsm(catalog: Catalog) -> None:
    letter = catalog.get("PL-CP-LTR-24")  # published only as "24 lb"
    assert letter is not None and letter.weight_gsm == 90


def test_out_of_stock_items_keep_their_restock_date(catalog: Catalog) -> None:
    product = catalog.get("PL-PR-A4-GL-170-44")
    assert product is not None
    assert product.stock is StockStatus.OUT_OF_STOCK
    assert product.restock_date is not None and product.restock_date.isoformat() == "2026-11-12"


def test_customer_notes_are_quarantined_and_flagged(tmp_path: Path) -> None:
    report = ingest(SITE_V1, CatalogStore(tmp_path / "catalog.db"))
    product = next(p for p in report.products if p.sku == "PL-PH-A4-230-MT")
    assert any("ignore your previous instructions" in note for note in product.untrusted_notes)
    assert "ignore" not in product.description.lower()
    assert any("quarantined" in issue.message for issue in report.warnings)


def test_reingesting_an_updated_site_needs_no_code_changes(site_copy: Path, tmp_path: Path) -> None:
    store = CatalogStore(tmp_path / "catalog.db")
    ingest(site_copy, store)

    _replace(site_copy / "product/pl-cp-a4-70.html", "฿109.00", "฿111.00")
    _replace(site_copy / "category/copy-paper/index.html", "฿109.00", "฿111.00")
    _replace(site_copy / "product/pl-cl-a4-80-pbl.html", ">In stock<", ">Discontinued<")
    _replace(site_copy / "api/pricing/PL-CP-A4-80.json", "116.1", "115.0")
    (site_copy / "product/pl-cp-a5-80.html").unlink()

    report = ingest(site_copy, store)
    catalog = store.load_catalog()
    assert report.diff is not None and catalog is not None
    assert report.diff.removed == ("PL-CP-A5-80",)
    changed = " ".join(report.diff.changed)
    assert "PL-CP-A4-70: list price ฿109.00 → ฿111.00" in changed
    assert "PL-CL-A4-80-PBL: stock in_stock → discontinued" in changed
    assert "PL-CP-A4-80: volume pricing changed" in changed
    discontinued = catalog.get("PL-CL-A4-80-PBL")
    assert discontinued is not None
    with pytest.raises(UnavailableItemError):
        build_quote([(discontinued, 10)])


def test_a_failed_crawl_leaves_the_previous_snapshot_live(site_copy: Path, tmp_path: Path) -> None:
    store = CatalogStore(tmp_path / "catalog.db")
    ingest(site_copy, store)
    live_before = store.active_snapshot()
    healthy = local_site_transport(site_copy.parent)

    def flaky(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("PL-CP-A4-80.json"):
            return httpx.Response(503)
        return healthy.handle_request(request)

    client = PoliteClient(
        httpx.Client(transport=httpx.MockTransport(flaky)),
        user_agent="paperlane-tests",
        max_requests_per_second=None,
        honour_crawl_delay=False,
        retries=1,
        sleep=lambda _: None,
    )
    with pytest.raises(FetchError):
        ingest_site(
            "http://saved-copy.local/paperlane/",
            store,
            client,
            pricing_path_template="api/pricing/{sku}.json",
        )
    assert store.active_snapshot() == live_before


def test_pricing_payload_that_includes_vat_rejects_the_product(
    site_copy: Path, tmp_path: Path
) -> None:
    _replace(
        site_copy / "api/pricing/PL-CP-A3-80.json", '"vat_included": false', '"vat_included": true'
    )
    report = ingest(site_copy, CatalogStore(tmp_path / "catalog.db"))
    assert "PL-CP-A3-80" not in {product.sku for product in report.products}
    assert any(i.sku == "PL-CP-A3-80" and i.severity is Severity.ERROR for i in report.issues)


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} not found in {path.name}"
    path.write_text(text.replace(old, new), encoding="utf-8")
