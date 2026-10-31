"""Replay a saved copy of the site from disk through httpx, exactly as ``http.server`` serves it.

Evaluation and tests run against a pinned snapshot (the brief's v1 site) rather than whatever a
live site says today, and an unzipped site can be ingested without starting a web server. The
crawl itself is unchanged: same link discovery, same script-data loading, same validation.
"""

import mimetypes
from pathlib import Path

import httpx

from paperlane.ingest.http import PoliteClient
from paperlane.ingest.pipeline import IngestReport, ingest_site
from paperlane.store import CatalogStore

_LOCAL_HOST = "http://saved-copy.local"


def local_site_transport(root: Path) -> httpx.MockTransport:
    base = root.resolve()

    def handle(request: httpx.Request) -> httpx.Response:
        path = (base / request.url.path.lstrip("/")).resolve()
        if path != base and base not in path.parents:
            return httpx.Response(404)
        if path.is_dir():
            path = path / "index.html"
        if not path.is_file():
            return httpx.Response(404, text="Not Found")
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type == "application/json":
            content_type += "; charset=utf-8"
        return httpx.Response(
            200, content=path.read_bytes(), headers={"content-type": content_type}
        )

    return httpx.MockTransport(handle)


def ingest_saved_copy(
    site_dir: Path, store: CatalogStore, *, user_agent: str, pricing_path_template: str
) -> IngestReport:
    """Ingest an unzipped site folder (the one holding ``index.html``, e.g. ``…/paperlane``)."""
    site_dir = site_dir.resolve()
    if not (site_dir / "index.html").is_file():
        raise FileNotFoundError(f"{site_dir} has no index.html; point at the site's root folder")
    with httpx.Client(transport=local_site_transport(site_dir.parent)) as http:
        client = PoliteClient(
            http, user_agent=user_agent, max_requests_per_second=None, honour_crawl_delay=False
        )
        root = f"{_LOCAL_HOST}/{site_dir.name}/"
        return ingest_site(root, store, client, pricing_path_template=pricing_path_template)
