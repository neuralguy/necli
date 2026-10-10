from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from PIL import Image

try:
    from ddgs import DDGS
except ImportError:  # Optional image-search backend, not needed to register tools.
    DDGS = None

from necli.application.workspace_context import resolve_path
from necli.core.models.effects import ResourceEffect
from necli.core.models.mode import AgentMode
from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.core.models.tools import ToolCall, ToolDescriptor, ToolPolicy, ToolResult
from necli.infrastructure.configuration.logger import logger
from necli.infrastructure.tools.runtime.catalog import RegisteredTool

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
    if DDGS is None:
        raise RuntimeError("image search requires the optional ddgs package")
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


def _allocate_name_stem(destination_directory: Path, query: str) -> str:
    """Reserve the next collision-free filename stem for one query"""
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

        name_stem = f"{query_stem}_{max(existing_numbers, default=0) + 1}"
        _reserved_filenames.add(f"{name_stem}.reserved")

    return name_stem


def _search_and_download(
    query: str,
    skip: int,
    args: dict[str, Any],
    destination_directory: Path,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, int]:
    """Search images and download the single result selected by skip"""
    size = args.get("size", "")
    type_ = args.get("type", "")
    cache_key = f"{size}|{type_}|{query}"

    results = _cache_get(key=cache_key)

    # Minimum fetched result count so one search serves several skip values
    fetch_count = max(skip + 1, 15)

    if results is None or len(results) <= skip:
        logger.info(f"image_search | query={query!r} skip={skip}")
        results = _search_ddg(query=query, max_results=fetch_count, args=args)
        results = [r for r in results if r.get("image")]
        _cache_put(key=cache_key, results=results)
    else:
        logger.debug(f"image_search cache hit | query={query!r}")

    if skip >= len(results):
        return None, None, len(results)

    result = results[skip]
    name_stem = _allocate_name_stem(
        destination_directory=destination_directory,
        query=query,
    )

    try:
        download = _download_one(
            url=result["image"],
            destination_directory=destination_directory,
            name_stem=name_stem,
        )
    finally:
        with _filename_lock:
            _reserved_filenames.discard(f"{name_stem}.reserved")

    return result, download, len(results)


def execute_image_search(call: ToolCall) -> ToolResult:
    """Execute an image search tool call"""
    args = call.args
    query = args["query"]
    skip = args["skip"]
    destination_directory = resolve_path(path="assets/images")
    header = f"[{query} | skip={skip}]"

    try:
        result, download, found_count = _search_and_download(
            query=query,
            skip=skip,
            args=args,
            destination_directory=destination_directory,
        )
    except Exception as error:
        logger.warning(f"image_search failed | query={query!r} error={error}")
        return ToolResult(
            name="image_search",
            status="ok",
            output=f"{header}\n  Error: {error}",
            exit_code=0,
            result_kind="search_results",
            effects=(ResourceEffect(kind="network_read", resource=query),),
        )

    lines: list[str] = []

    if result is None:
        if found_count:
            lines.append(f"{header} — skip too large, only {found_count} image(s) found")
        else:
            lines.append(f"{header} — no images found")

        return ToolResult(
            name="image_search",
            status="ok",
            output="\n".join(lines),
            exit_code=0,
            result_kind="search_results",
            effects=(ResourceEffect(kind="network_read", resource=query),),
        )

    lines.append(header)

    dimensions = ""
    if result["width"] and result["height"]:
        dimensions = f" {result['width']}x{result['height']}"

    provider = ""
    if result["provider"]:
        provider = f" via {result['provider']}"

    lines.append(f"  [{skip}] {result['title'] or '(no title)'}{dimensions}")
    lines.append(f"      image:  {result['image']}")

    if result["thumbnail"]:
        lines.append(f"      thumb:  {result['thumbnail']}")

    if result["page"]:
        lines.append(f"      page:   {result['page']}")

    if result["source"] or provider:
        lines.append(f"      source: {result['source']}{provider}")

    if download["ok"]:
        image_format = ""
        if download["format"]:
            image_format = f" [{download['format']}]"

        lines.append(f"      ↓ saved: {download['path']}{image_format}")
    else:
        lines.append(f"      ↓ FAILED: {download['error']}")

    effects = [ResourceEffect(kind="network_read", resource=query)]
    result_kind = "search_results"
    data = {}

    if download["ok"]:
        effects.append(
            ResourceEffect(
                kind="create",
                resource=str(download["path"]),
                metadata={"resource_type": "filesystem"},
            )
        )
        result_kind = "file_change"
        data = {"path": str(download["path"])}

    return ToolResult(
        name="image_search",
        status="ok",
        output="\n".join(lines),
        exit_code=0,
        result_kind=result_kind,
        data=data,
        effects=tuple(effects),
    )


def assess_permission(*, call: ToolCall) -> PermissionRequest:
    """Describe image search and file creation for permission review"""
    return PermissionRequest(
        risk=RiskAssessment(
            level="tool", facts=("Searches public image indexes and may save an image",)
        ),
        operation="image_search",
        resources=(call.args["query"], "assets/images"),
        parameters={"skip": call.args["skip"]},
    )


TOOL = RegisteredTool(
    descriptor=ToolDescriptor(
        name="image_search",
        description="Search for images on the web. Searches and downloads one image to assets/images; increase skip to receive the next result for the same query",
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "description": "Search query"},
                "skip": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 49,
                    "description": "Zero-based index of the search result to download, default 0",
                    "default": 0,
                },
                "size": {
                    "type": "string",
                    "enum": ["Small", "Medium", "Large", "Wallpaper"],
                    "description": "DuckDuckGo image size filter",
                },
                "type": {
                    "type": "string",
                    "enum": ["photo", "clipart", "gif", "transparent", "line"],
                    "description": "DuckDuckGo image type filter",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        policy=ToolPolicy(
            allowed_modes=frozenset({AgentMode.AGENT}),
            scheduling="serial",
            stream_phase="inline",
            streamed_write_capable=True,
            allowed_roles=frozenset({"implementer"}),
        ),
        category="network",
        result_kind="file_change",
    ),
    handler=execute_image_search,
    permission_assessor=assess_permission,
)
