"""Fetches web pages as extracted text or raw HTML with retries and caching.

Constants:
    _MAX_RETRIES - Sets the number of retry attempts in _fetch_with_retry.

Objects:
    _fetch_cache - Stores cached page content for _cache_get and _cache_put.
    _cache_lock - Protects _fetch_cache access in _cache_get and _cache_put.

Functions:
    _cache_get - Returns fresh cached content for a URL.
    _cache_put - Stores content and evicts the least recently used entries.
    _fetch_with_retry - Downloads a page and retries failed requests.
    _fetch_raw_html - Returns and caches downloaded HTML without extraction.
    _fetch_page - Extracts and caches readable text from a downloaded page.
    _fetch_pages - Fetches one or more pages concurrently.
    execute_web_fetch - Fetches validated URLs and returns their content.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import trafilatura

from config.logger import logger
from tools.runtime.models import ToolCall, ToolResult

_MAX_RETRIES = 2


_fetch_cache: OrderedDict[str, tuple[float, str]] = OrderedDict()
_cache_lock = threading.Lock()


def _cache_get(url: str) -> str | None:
    """Return fresh cached content for a URL and update its recency."""
    with _cache_lock:
        item = _fetch_cache.get(url)
        if item is None:
            return None

        ts, text = item
        if time.time() - ts > 3600:
            _fetch_cache.pop(url, None)
            return None

        _fetch_cache.move_to_end(url)
        return text


def _cache_put(url: str, text: str) -> None:
    """Store fetched content and evict the least recently used entries."""
    with _cache_lock:
        _fetch_cache[url] = (time.time(), text)
        _fetch_cache.move_to_end(url)
        while len(_fetch_cache) > 100:
            _fetch_cache.popitem(last=False)


def _fetch_with_retry(url: str) -> str | None:
    """Fetch a page with trafilatura and retry failures before the final attempt."""
    for attempt in range(_MAX_RETRIES):
        try:
            return trafilatura.fetch_url(url=url)
        except Exception:
            time.sleep(attempt + 1)

    return trafilatura.fetch_url(url=url)


def _fetch_raw_html(url: str) -> str | None:
    """Fetch raw HTML with trafilatura and cache the downloaded page."""
    cache_key = "raw::" + url
    cached = _cache_get(url=cache_key)
    if cached is not None:
        logger.debug(f"web_fetch raw cache hit | url={url!r}")
        return cached

    try:
        downloaded = _fetch_with_retry(url=url)
    except Exception as e:
        logger.warning(f"web_fetch raw fetch failed | url={url!r} error={e}")
        return f"[raw fetch error: {e}]"

    if downloaded:
        _cache_put(url=cache_key, text=downloaded)

    return downloaded


def _fetch_page(url: str) -> str | None:
    """Fetch and extract readable text from a page, using the text cache."""
    cached = _cache_get(url=url)
    if cached is not None:
        logger.debug(f"web_fetch cache hit | url={url!r}")
        return cached

    try:
        downloaded = _fetch_with_retry(url=url)
        if not downloaded:
            return None

        text = trafilatura.extract(
            filecontent=downloaded,
            include_links=False,
            include_tables=True,
        )
        if text:
            _cache_put(url=url, text=text)

        return text
    except Exception as e:
        logger.warning(f"web_fetch fetch failed | url={url!r} error={e}")
        return f"[fetch error: {e}]"


def _fetch_pages(urls: list[str], raw: bool = False) -> dict[str, str | None]:
    """Fetch pages concurrently and map each URL to its downloaded content."""
    fetcher = _fetch_raw_html if raw else _fetch_page
    if len(urls) == 1:
        return {urls[0]: fetcher(urls[0])}

    with ThreadPoolExecutor(max_workers=min(8, len(urls))) as ex:
        return dict(zip(urls, ex.map(fetcher, urls), strict=False))


def execute_web_fetch(call: ToolCall) -> ToolResult:
    """Fetch URLs and return extracted text or raw HTML for each page."""
    args = call.args
    urls = args["urls"]

    raw = args["raw"]
    limit = 80000 if raw else 15000
    fetched = _fetch_pages(urls=urls, raw=raw)

    lines = []
    for url in urls:
        content = fetched.get(url)
        lines.append(f"=== {url} ===")
        if not content:
            lines.append("[empty or fetch failed]")
        else:
            lines.append(content[:limit])
            if len(content) > limit:
                lines.append(f"... (truncated, {len(content)} chars total)")

        lines.append("")

    return ToolResult(
        name="web_fetch",
        status="ok",
        output="\n".join(lines).strip(),
        exit_code=0,
        command=f"web_fetch{' raw' if raw else ''} [{len(urls)} url(s)]",
    )
