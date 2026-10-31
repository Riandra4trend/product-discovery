"""End-to-end ingestion: crawl → extract → load script data → normalise → validate → publish."""

import logging
import time
from dataclasses import dataclass
from urllib.parse import quote, urljoin

from paperlane.catalog import CatalogDiff, diff_catalogs
from paperlane.domain.product import Product
from paperlane.ingest.crawler import CrawlResult, crawl_site, site_root
from paperlane.ingest.extract import (
    RawProductPage,
    extract_listing_cards,
    extract_product_page,
)
from paperlane.ingest.http import FetchError, PoliteClient
from paperlane.ingest.normalise import (
    InvalidPayloadError,
    Issue,
    Severity,
    VolumePricing,
    build_products,
    parse_volume_pricing,
)
from paperlane.store import CatalogStore

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class IngestReport:
    run_id: int
    site_url: str
    pages_fetched: int
    requests_made: int
    products: tuple[Product, ...]
    issues: tuple[Issue, ...]
    diff: CatalogDiff | None  # None for the first snapshot: nothing to compare with
    duration_seconds: float

    @property
    def rejected(self) -> tuple[Issue, ...]:
        return tuple(issue for issue in self.issues if issue.severity is Severity.ERROR)

    @property
    def warnings(self) -> tuple[Issue, ...]:
        return tuple(issue for issue in self.issues if issue.severity is Severity.WARNING)


def ingest_site(
    site_url: str, store: CatalogStore, client: PoliteClient, *, pricing_path_template: str
) -> IngestReport:
    """Crawl ``site_url`` into a new snapshot. If a fetch fails, the last snapshot stays live."""
    started = time.monotonic()
    root = site_root(site_url)
    run_id = store.start_run(root)
    try:
        client.load_robots(root)
        crawl = crawl_site(client, root)
        products, issues = _build_catalog(client, crawl, pricing_path_template)
    except FetchError as error:
        store.fail_run(run_id, str(error))
        raise
    previous = store.load_catalog()
    store.complete_run(
        run_id, products, issues, pages_fetched=len(crawl.pages), requests_made=client.requests_made
    )
    report = IngestReport(
        run_id=run_id,
        site_url=root,
        pages_fetched=len(crawl.pages),
        requests_made=client.requests_made,
        products=tuple(products),
        issues=tuple(issues),
        diff=diff_catalogs(previous.products, products) if previous else None,
        duration_seconds=time.monotonic() - started,
    )
    logger.info(
        "ingest completed",
        extra={
            "run_id": run_id,
            "products": len(products),
            "rejected": len(report.rejected),
            "warnings": len(report.warnings),
            "requests": client.requests_made,
        },
    )
    return report


def _build_catalog(
    client: PoliteClient, crawl: CrawlResult, pricing_path_template: str
) -> tuple[list[Product], list[Issue]]:
    issues = [Issue(Severity.WARNING, "broken link (HTTP 404)", url) for url in crawl.broken_links]
    cards = {card.product_url: card for page in crawl.pages for card in extract_listing_cards(page)}
    raw_pages = [raw for page in crawl.pages if (raw := extract_product_page(page)) is not None]

    volume, volume_failures = _load_volume_pricing(client, raw_pages, pricing_path_template)
    products: dict[str, Product] = {}
    for raw in raw_pages:
        built, page_issues = build_products(raw, volume, volume_failures, cards.get(raw.url))
        issues += page_issues
        for product in built:
            if product.sku in products:
                issues.append(
                    Issue(
                        Severity.ERROR,
                        "duplicate item code; kept the first page",
                        raw.url,
                        product.sku,
                    )
                )
            else:
                products[product.sku] = product
    parsed_urls = {raw.url for raw in raw_pages}
    issues += [
        Issue(Severity.WARNING, "listed on a category page but no product was read", url)
        for url in sorted(cards.keys() - parsed_urls)
    ]
    return list(products.values()), issues


def _load_volume_pricing(
    client: PoliteClient, raw_pages: list[RawProductPage], template: str
) -> tuple[dict[str, VolumePricing], dict[str, str]]:
    """Fetch the JSON ``assets/tiers.js`` loads; a 404 means no volume pricing, as on the site."""
    volume: dict[str, VolumePricing] = {}
    failures: dict[str, str] = {}
    for raw in raw_pages:
        for offer in raw.offers:
            sku = offer.volume_sku
            if sku is None or offer.volume_suppressed or sku in volume or sku in failures:
                continue
            url = urljoin(raw.script_root, template.format(sku=quote(sku)))
            response = client.get(url)
            if response.status == 404:
                volume[sku] = VolumePricing(
                    url=url, fetched_at=response.fetched_at, tiers=(), updated=None
                )
            elif not response.ok:
                raise FetchError(f"GET {url} returned HTTP {response.status}")
            else:
                try:
                    volume[sku] = parse_volume_pricing(
                        response.text, sku=sku, url=url, fetched_at=response.fetched_at
                    )
                except InvalidPayloadError as error:
                    failures[sku] = str(error)
    return volume, failures
