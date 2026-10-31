"""Breadth-first discovery of every HTML page under the site root."""

from collections import deque
from dataclasses import dataclass
from urllib.parse import urldefrag, urlsplit

from paperlane.ingest.extract import canonical_url, extract_links
from paperlane.ingest.http import FetchError, PoliteClient, Response

_NON_PAGE_SUFFIXES = (
    ".css",
    ".js",
    ".json",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".ico",
    ".pdf",
    ".zip",
    ".txt",
    ".xml",
    ".woff",
    ".woff2",
)


@dataclass(frozen=True, slots=True)
class CrawlResult:
    pages: tuple[Response, ...]
    broken_links: tuple[str, ...]


def site_root(url: str) -> str:
    """``…/paperlane``, ``…/paperlane/`` and ``…/paperlane/index.html`` all → ``…/paperlane/``."""
    parts = urlsplit(url)
    path = parts.path or "/"
    if not path.endswith("/"):
        last_segment = path.rsplit("/", 1)[-1]
        path = path[: -len(last_segment)] if "." in last_segment else f"{path}/"
    return f"{parts.scheme}://{parts.netloc}{path}"


def crawl_site(client: PoliteClient, root: str, *, max_pages: int = 2000) -> CrawlResult:
    """Fetch every in-scope HTML page reachable from ``root``. 404s are reported, not fatal."""
    queue = deque([root])
    seen = {canonical_url(root)}
    pages: list[Response] = []
    broken: list[str] = []
    while queue:
        url = queue.popleft()
        response = client.get(url)
        if response.status == 404:
            broken.append(url)
            continue
        if not response.ok:
            raise FetchError(f"GET {url} returned HTTP {response.status}")
        if not response.is_html:
            continue
        pages.append(response)
        if len(pages) > max_pages:
            raise FetchError(f"more than {max_pages} pages under {root}; refusing to continue")
        for link in extract_links(response):
            link = urldefrag(link).url
            key = canonical_url(link)
            if key not in seen and _in_scope(key, root):
                seen.add(key)
                queue.append(link)
    return CrawlResult(pages=tuple(pages), broken_links=tuple(broken))


def _in_scope(url: str, root: str) -> bool:
    target, base = urlsplit(url), urlsplit(root)
    return (
        (target.scheme, target.netloc) == (base.scheme, base.netloc)
        and target.path.startswith(base.path)
        and not target.path.lower().endswith(_NON_PAGE_SUFFIXES)
    )
