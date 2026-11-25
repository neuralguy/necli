import gc
import hashlib
from pathlib import Path
from weakref import ref

from necli.infrastructure.tools.runtime.result_cache import ResultCache


def test_unicode_roundtrip_and_missing_result() -> None:
    """Preserve complete Unicode text and report cache misses"""
    cache = ResultCache()
    text = ("Hello, 世界 🌍\r\nCombining: e\u0301\x00\n" * 10000) + "end"

    result_id = cache.store(text=text)

    assert result_id == hashlib.sha256(string=text.encode(encoding="utf-8")).hexdigest()[:10]
    assert cache.get(result_id=result_id) == text
    assert cache.get(result_id="missing") is None
    assert cache.size() == 1


def test_lru_refresh_and_disk_eviction() -> None:
    """Refresh accessed entries and delete the least recently used file"""
    cache = ResultCache()
    identifiers = [cache.store(text=f"result {index}") for index in range(200)]
    evicted_path = cache._entries[identifiers[1]]

    assert cache.get(result_id=identifiers[0]) == "result 0"
    cache.store(text="new result")

    assert cache.size() == 200
    assert cache.get(result_id=identifiers[0]) == "result 0"
    assert cache.get(result_id=identifiers[1]) is None
    assert not evicted_path.exists()
    assert len(list(Path(cache._storage.name).iterdir())) == 200


def test_duplicate_store_refreshes_lru() -> None:
    """Treat repeated stores as accesses without adding entries"""
    cache = ResultCache()
    identifiers = [cache.store(text=f"result {index}") for index in range(200)]

    assert cache.store(text="result 0") == identifiers[0]
    cache.store(text="new result")

    assert cache.size() == 200
    assert cache.get(result_id=identifiers[0]) == "result 0"
    assert cache.get(result_id=identifiers[1]) is None


def test_disk_storage_does_not_retain_text_and_cleans_up() -> None:
    """Keep text on disk and remove storage when its owner dies"""
    cache = ResultCache()
    text = "large Unicode output 🌍" * 10000
    result_id = cache.store(text=text)
    directory = Path(cache._storage.name)
    cache_ref = ref(cache)

    assert all(value is not text for value in vars(cache).values())
    assert all(value != text for value in cache._entries.values())
    assert cache._entries[result_id].is_file()
    del cache
    gc.collect()

    assert cache_ref() is None
    assert not directory.exists()
