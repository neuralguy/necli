"""Search for images through DuckDuckGo and save validated downloads

Constants:
    _MAX_DOWNLOAD_MBYTES - Limits the downloaded size of one image

Objects:
    _search_cache - Stores recent image search results in least-recently-used order
    _cache_lock - Serializes access to the shared search cache
    _filename_lock - Serializes filename allocation across concurrent searches
    _reserved_filenames - Tracks filenames allocated by active downloads

Functions:
    _cache_get - Returns an unexpired cached search result
    _cache_put - Stores a search result and evicts excess cache entries
    _normalize_result - Converts a DuckDuckGo result to the internal result shape
    _search_ddg - Searches DuckDuckGo for one image query
    _query_filename_stem - Creates a filesystem-safe filename stem from a query
    _safe_name - Builds an image filename from its content type or URL suffix
    _download_one - Downloads and validates one image
    _download_many - Downloads multiple images with collision-free filenames
    _search_and_download - Searches and downloads images for one query
    execute_image_search - Executes an image search tool call
"""

from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from ddgs import DDGS
from PIL import Image

from agent.workspace import resolve_path
from config.logger import logger
from tools.runtime.models import ToolCall, ToolResult

_MAX_DOWNLOAD_MBYTES = 25

_search_cache: OrderedDict[str, tuple[float, list[dict[str, Any]]]] = OrderedDict()
_cache_lock = threading.Lock()
_filename_lock = threading.Lock()
_reserved_filenames: set[str] = set()


def _cache_get(key: str) -> list[dict[str, Any]] | None:
    """Return an unexpired cached search result"""
    with _cache_lock:
        item = _search_cache.get(key)
        if item is None:
            return None
        timestamp, results = item
        if time.time() - timestamp > 1800:
            _search_cache.pop(key, None)
            return None
        _search_cache.move_to_end(key)
        return list(results)


def _cache_put(key: str, results: list[dict[str, Any]]) -> None:
    """Store a search result and evict excess cache entries"""
    with _cache_lock:
        _search_cache[key] = (time.time(), list(results))
        _search_cache.move_to_end(key)
        while len(_search_cache) > 64:
            _search_cache.popitem(last=False)


def _normalize_result(
    *,
    image: str,
    title: str = "",
    thumbnail: str = "",
    page: str = "",
    width: Any = None,
    height: Any = None,
    source: str = "",
    provider: str = "",
) -> dict[str, Any]:
    """Convert a DuckDuckGo result to the internal result shape"""
    normalized_width = None
    normalized_height = None

    try:
        normalized_width = int(width)
    except (TypeError, ValueError):
        pass

    try:
        normalized_height = int(height)
    except (TypeError, ValueError):
        pass

    return {
        "image": image.strip(),
        "title": title.strip(),
        "thumbnail": thumbnail.strip(),
        "page": page.strip(),
        "width": normalized_width,
        "height": normalized_height,
        "source": source.strip(),
        "provider": provider,
    }


def _search_ddg(
    query: str,
    max_results: int,
    args: dict[str, Any],
) -> list[dict[str, Any]]:
    """Search DuckDuckGo for one image query"""
    kwargs: dict = {"max_results": max_results}
    if args.get("size"):
        kwargs["size"] = args["size"]
    if args.get("type"):
        kwargs["type_image"] = args["type"]

    raw_results = DDGS().images(query=query, **kwargs)
    results = []
    for raw_result in raw_results:
        results.append(
            _normalize_result(
                image=raw_result.get("image", ""),
                title=raw_result.get("title", ""),
                thumbnail=raw_result.get("thumbnail", ""),
                page=raw_result.get("url", ""),
                width=raw_result.get("width"),
                height=raw_result.get("height"),
                source=raw_result.get("source", ""),
                provider="ddg",
            )
        )
    return results


def _query_filename_stem(query: str) -> str:
    """Create a filesystem-safe filename stem from a query"""
    # Match every whitespace character
    stem = re.sub(pattern=r"\s", repl="_", string=query)
    # Match characters forbidden in Windows filenames and ASCII control characters
    stem = re.sub(
        pattern=r'[<>:"/\\|?*\x00-\x1f]',
        repl="_",
        string=stem,
    ).strip(" ._")
    return stem[:120].rstrip(" .") or "image"


def _safe_name(name_stem: str, url: str, content_type: str) -> str:
    """Build an image filename from its content type or URL suffix"""
    extensions = {
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/gif": ".gif",
        "image/webp": ".webp",
        "image/bmp": ".bmp",
        "image/svg+xml": ".svg",
        "image/tiff": ".tiff",
    }
    extension = extensions.get(content_type.split(";")[0].strip().lower())
    if extension is None:
        suffix = Path(urlsplit(url=url).path).suffix.lower()
        # Match a dot followed by one to five lowercase ASCII letters or digits
        if re.fullmatch(pattern=r"\.[a-z0-9]{1,5}", string=suffix):
            extension = suffix
        else:
            extension = ".jpg"

    return name_stem + extension


def _download_one(
    url: str,
    destination_directory: Path,
    name_stem: str,
) -> dict[str, Any]:
    """Download and validate one image"""
    result: dict[str, Any] = {
        "url": url,
        "ok": False,
        "path": None,
        "error": None,
        "width": None,
        "height": None,
        "format": None,
    }
    try:
        with httpx.stream(
            method="GET",
            url=url,
            timeout=20,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (compatible; necli-agent)"},
        ) as resp:
            resp.raise_for_status()
            content_type = resp.headers.get("content-type", "")
            chunks = bytearray()
            for chunk in resp.iter_bytes():
                chunks.extend(chunk)
                if len(chunks) > _MAX_DOWNLOAD_MBYTES * 1024 * 1024:  # Download limit in bytes
                    result["error"] = f"too large (>{_MAX_DOWNLOAD_MBYTES}MB)"
                    return result
            data = bytes(chunks)
    except Exception as error:
        result["error"] = f"download failed: {error}"
        return result

    if not data:
        result["error"] = "empty response"
        return result

    try:
        with Image.open(fp=BytesIO(data)) as image:
            image.verify()

        with Image.open(fp=BytesIO(data)) as image:
            result["width"], result["height"] = image.size
            result["format"] = image.format
    except Exception as error:
        result["error"] = f"not a valid image: {error}"
        return result

    try:
        destination_directory.mkdir(parents=True, exist_ok=True)
        path = destination_directory / _safe_name(
            name_stem=name_stem,
            url=url,
            content_type=content_type,
        )
        path.write_bytes(data)
        result["ok"] = True
        result["path"] = path
    except Exception as error:
        result["error"] = f"write failed: {error}"

    return result


def _download_many(
    urls: list[str],
    destination_directory: Path,
    query: str,
) -> list[dict[str, Any]]:
    """Download multiple images with collision-free filenames"""
    if not urls:
        return []

    query_stem = _query_filename_stem(query=query)
    # Match this query stem, an underscore, a numeric sequence, and one extension
    filename_pattern = re.compile(pattern=rf"^{re.escape(pattern=query_stem)}_(\d+)\.[^.]+$")
    existing_numbers: set[int] = set()

    with _filename_lock:
        if destination_directory.exists():
            for path in destination_directory.iterdir():
                match = filename_pattern.match(path.name)
                if path.is_file() and match is not None:
                    existing_numbers.add(int(match.group(1)))

        for name in _reserved_filenames:
            match = filename_pattern.match(name)
            if match is not None:
                existing_numbers.add(int(match.group(1)))

        start = max(existing_numbers, default=0) + 1
        name_stems = [f"{query_stem}_{start + index}" for index in range(len(urls))]
        reserved_filenames = {f"{name_stem}.reserved" for name_stem in name_stems}
        _reserved_filenames.update(reserved_filenames)

    try:
        with ThreadPoolExecutor(max_workers=min(6, len(urls))) as executor:
            futures = [
                executor.submit(
                    _download_one,
                    url,
                    destination_directory,
                    name_stem,
                )
                for url, name_stem in zip(urls, name_stems, strict=True)
            ]
            return [future.result() for future in futures]
    finally:
        with _filename_lock:
            _reserved_filenames.difference_update(reserved_filenames)


def _search_and_download(
    query: str,
    max_results: int,
    args: dict[str, Any],
    destination_directory: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Search and download images for one query"""
    size = args.get("size", "")
    type_ = args.get("type", "")
    cache_key = f"{max_results}|{size}|{type_}|{query}"

    results = _cache_get(key=cache_key)
    if results is None:
        logger.info(f"image_search | query={query!r} max={max_results}")
        results = _search_ddg(query=query, max_results=max_results, args=args)
        results = [r for r in results if r.get("image")]
        _cache_put(key=cache_key, results=results)
    else:
        logger.debug(f"image_search cache hit | query={query!r}")

    urls = [result["image"] for result in results]
    downloaded = _download_many(
        urls=urls,
        destination_directory=destination_directory,
        query=query,
    )
    return results, downloaded


def execute_image_search(call: ToolCall) -> ToolResult:
    """Execute an image search tool call"""
    args = call.args
    queries = args["queries"]
    max_results = args["max_results"]
    destination_directory = resolve_path(path="assets/images")

    all_lines: list[str] = []

    for query_index, query in enumerate(queries):
        try:
            results, downloaded = _search_and_download(
                query=query,
                max_results=max_results,
                args=args,
                destination_directory=destination_directory,
            )
        except Exception as error:
            logger.warning(f"image_search failed | query={query!r} error={error}")
            all_lines.append(f"[Query {query_index + 1}: {query}]")
            all_lines.append(f"  Error: {error}")
            all_lines.append("")
            continue

        downloaded_count = sum(1 for item in downloaded if item["ok"])
        failed_count = len(downloaded) - downloaded_count
        summary = f"Found {len(results)} image(s), downloaded {downloaded_count}"
        if failed_count:
            summary += f", {failed_count} failed/invalid"
        all_lines.append(f"[Query {query_index + 1}: {query}] — {summary}")
        all_lines.append("")

        for result_index, (result, download) in enumerate(zip(results, downloaded, strict=True)):
            dimensions = ""
            if result["width"] and result["height"]:
                dimensions = f" {result['width']}x{result['height']}"

            provider = ""
            if result["provider"]:
                provider = f" via {result['provider']}"

            title = result["title"] or "(no title)"
            all_lines.append(f"  [{result_index}] {title}{dimensions}")
            all_lines.append(f"      image:  {result['image']}")
            if result["thumbnail"]:
                all_lines.append(f"      thumb:  {result['thumbnail']}")

            if result["page"]:
                all_lines.append(f"      page:   {result['page']}")

            if result["source"] or provider:
                all_lines.append(f"      source: {result['source']}{provider}")

            if download["ok"]:
                image_format = ""
                if download["format"]:
                    image_format = f" [{download['format']}]"

                all_lines.append(f"      ↓ saved: {download['path']}{image_format}")
            else:
                all_lines.append(f"      ↓ FAILED: {download['error']}")

            all_lines.append("")

    return ToolResult(
        name="image_search",
        status="ok",
        output="\n".join(all_lines).strip(),
        exit_code=0,
    )
