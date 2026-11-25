from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

try:
    import trafilatura
except ImportError:  # Optional web-page extraction backend.
    trafilatura = None


from necli.core.models.effects import ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolDescriptor, ToolPolicy
from necli.infrastructure.tools.runtime.catalog import RegisteredTool
from necli.infrastructure.configuration.logger import logger
from necli.core.models.tools import ToolCall, ToolResult

_MAX_RETRIES = 2


_fetch_cache: OrderedDict[str, tuple[float, object]] = OrderedDict()
_cache_lock = threading.Lock()


def _cache_get(url: str) -> object | None:
    """Return a fresh cached payload for a URL and update its recency."""
    with _cache_lock:
        item = _fetch_cache.get(url)
        if item is None:
            return None

        ts, payload = item
        if time.time() - ts > 3600:
            _fetch_cache.pop(url, None)
            return None

        _fetch_cache.move_to_end(url)
        return payload


def _cache_put(url: str, payload: object) -> None:
    """Store a fetched payload and evict the least recently used entries."""
    with _cache_lock:
        _fetch_cache[url] = (time.time(), payload)
        _fetch_cache.move_to_end(url)
        while len(_fetch_cache) > 100:
            _fetch_cache.popitem(last=False)


def _fetch_with_retry(url: str) -> str | None:
    """Fetch a page with trafilatura and retry failures before the final attempt."""
    if trafilatura is None:
        raise RuntimeError("web fetch requires the optional trafilatura package")
    for attempt in range(_MAX_RETRIES):
        try:
            return trafilatura.fetch_url(url=url)
        except Exception:
            time.sleep(attempt + 1)

    return trafilatura.fetch_url(url=url)


def _fetch_raw_html(url: str) -> str | None:
    """Fetch raw HTML with trafilatura and cache the downloaded page."""
    cache_key = "raw::" + url
    cached: str | None = _cache_get(url=cache_key)
    if cached is not None:
        logger.debug(f"web_fetch raw cache hit | url={url!r}")
        return cached

    try:
        downloaded = _fetch_with_retry(url=url)
    except Exception as e:
        logger.warning(f"web_fetch raw fetch failed | url={url!r} error={e}")
        return f"[raw fetch error: {e}]"

    if downloaded:
        _cache_put(url=cache_key, payload=downloaded)

    return downloaded


# Matches an HTML title element with optional attributes, capturing its inner text across line breaks
_HTML_TITLE_PATTERN = re.compile(pattern=r"(?is)<title[^>]*>(.*?)</title>")


def _page_title(html: str) -> str | None:
    """Extract and normalize the page title from raw HTML"""
    match = _HTML_TITLE_PATTERN.search(string=html)
    if match is None:
        return None

    title = re.sub(pattern=r"\s+", repl=" ", string=match.group(1)).strip()
    return title or None


def _fetch_page(url: str) -> tuple[str | None, str | None]:
    """Fetch a page title with extracted readable text, using the payload cache."""
    if trafilatura is None:
        return None, "[fetch error: web fetch requires the optional trafilatura package]"

    cached = _cache_get(url=url)
    if isinstance(cached, tuple):
        logger.debug(f"web_fetch cache hit | url={url!r}")
        return cached

    try:
        downloaded = _fetch_with_retry(url=url)
        if not downloaded:
            return None, None

        title = _page_title(html=downloaded)
        text = trafilatura.extract(
            filecontent=downloaded,
            include_links=False,
            include_tables=True,
        )
        if text:
            _cache_put(url=url, payload=(title, text))

        return title, text
    except Exception as e:
        logger.warning(f"web_fetch fetch failed | url={url!r} error={e}")
        return None, f"[fetch error: {e}]"


def _fetch_pages(urls: list[str], raw: bool = False) -> dict[str, object | None]:
    """Fetch pages concurrently and map each URL to its downloaded payload."""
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
    for index, url in enumerate(urls, start=1):
        payload = fetched.get(url)
        lines.append(f"{index}. {url}:")

        if raw:
            title = None
            content = payload
        else:
            title, content = payload

        if title:
            lines.append(f"Title - {title}")

        if not content:
            lines.append("[empty or fetch failed]")
        else:
            lines.append(f"Content - {content[:limit]}")
            if len(content) > limit:
                lines.append(f"... (truncated, {len(content)} chars total)")

        lines.append("")

    return ToolResult(
        name="web_fetch",
        status="ok",
        output="\n".join(lines).strip(),
        exit_code=0,
        command=f"web_fetch{' raw' if raw else ''} [{len(urls)} url(s)]",
        result_kind="page",
        data={"urls": urls},
        effects=(ResourceEffect(kind="network_read", resource=", ".join(urls)),),
    )


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe the requested page downloads for permission review"""
    return PermissionRequest(
        risk=RiskAssessment(level="read_only", facts=("Downloads public web pages",)),
        operation="web_fetch",
        resources=tuple(call.args["urls"]),
        parameters={"raw": call.args["raw"]},
    )


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="web_fetch",
        description="Fetch content from URLs",
        input_schema={
            "type": "object",
            "properties": {
                "urls": {"type": "array", "items": {"type": "string"}, "minItems": 1, "description": "URLs to fetch"},
                "raw": {"type": "boolean", "description": "Return raw HTML markup instead of extracted text", "default": False},
            },
            "required": ["urls"],
        },
        policy=ToolPolicy(allowed_modes=frozenset(AgentMode), scheduling="parallel_safe", stream_phase="inline", read_only=True, allowed_roles=frozenset({"implement", "verify"})),
        category="network",
        result_kind="page",
    ),
    handler=execute_web_fetch,
    permission_assessor=assess_permission,
)
