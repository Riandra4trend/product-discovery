"""A deliberately polite HTTP client: robots.txt, a request-rate ceiling and bounded retries."""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


class FetchError(RuntimeError):
    """A resource could not be fetched. A partial catalog must never be published."""


@dataclass(frozen=True, slots=True)
class Response:
    url: str
    status: int
    text: str
    content_type: str
    fetched_at: datetime

    @property
    def ok(self) -> bool:
        return self.status == 200

    @property
    def is_html(self) -> bool:
        return "html" in self.content_type


class PoliteClient:
    """Sequential GETs spaced by ``max(1 / max_requests_per_second, robots crawl-delay)``."""

    def __init__(
        self,
        http: httpx.Client,
        *,
        user_agent: str,
        max_requests_per_second: float | None,
        honour_crawl_delay: bool = True,
        retries: int = 2,
        backoff_seconds: float = 0.5,
        on_request: Callable[[str], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``honour_crawl_delay=False`` is only for replaying a saved copy of the site from disk."""
        self._http = http
        self._user_agent = user_agent
        self._min_interval = 1.0 / max_requests_per_second if max_requests_per_second else 0.0
        self._honour_crawl_delay = honour_crawl_delay
        self._retries = retries
        self._backoff_seconds = backoff_seconds
        self._on_request = on_request
        self._sleep = sleep
        self._clock = clock
        self._last_request_at: float | None = None
        self._robots: RobotFileParser | None = None
        self.requests_made = 0

    @property
    def min_interval_seconds(self) -> float:
        return self._min_interval

    def load_robots(self, site_root: str) -> None:
        """Honour robots.txt at the host root or at the site root, whichever exists."""
        for robots_url in _robots_locations(site_root):
            response = self.get(robots_url, check_robots=False)
            if not response.ok:
                continue
            parser = RobotFileParser(robots_url)
            parser.parse(response.text.splitlines())
            self._robots = parser
            delay = parser.crawl_delay(self._user_agent)
            if delay and self._honour_crawl_delay:
                self._min_interval = max(self._min_interval, float(delay))
            logger.info("robots.txt loaded", extra={"url": robots_url, "crawl_delay": delay})
            return

    def get(self, url: str, *, check_robots: bool = True) -> Response:
        if check_robots and self._robots and not self._robots.can_fetch(self._user_agent, url):
            raise FetchError(f"robots.txt disallows {url}")
        failure = ""
        for attempt in range(self._retries + 1):
            self._throttle()
            if self._on_request:
                self._on_request(url)
            try:
                raw = self._http.get(url, headers={"User-Agent": self._user_agent})
            except httpx.TransportError as error:
                failure = f"{type(error).__name__}: {error}"
            else:
                if raw.status_code not in _RETRYABLE_STATUS:
                    return Response(
                        url=str(raw.url),
                        status=raw.status_code,
                        text=raw.text,
                        content_type=raw.headers.get("content-type", ""),
                        fetched_at=datetime.now(UTC),
                    )
                failure = f"HTTP {raw.status_code}"
            if attempt < self._retries:
                self._sleep(self._backoff_seconds * 2**attempt)
        raise FetchError(f"GET {url} failed after {self._retries + 1} attempts: {failure}")

    def _throttle(self) -> None:
        if self._last_request_at is not None:
            wait = self._last_request_at + self._min_interval - self._clock()
            if wait > 0:
                self._sleep(wait)
        self._last_request_at = self._clock()
        self.requests_made += 1


def _robots_locations(site_root: str) -> list[str]:
    parts = urlsplit(site_root)
    host_root = f"{parts.scheme}://{parts.netloc}/robots.txt"
    site_robots = urljoin(site_root, "robots.txt")
    return [host_root] if site_robots == host_root else [host_root, site_robots]
