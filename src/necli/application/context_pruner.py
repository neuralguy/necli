from __future__ import annotations

import re
from html import unescape
from typing import Any

from necli.application.diagnostics import emit, span
from necli.core.models.effects import ContextRetention
from necli.core.models.provider_messages import AIMessage, HumanMessage, ToolMessage
from necli.core.models.tools import ToolExecutionRecord
from necli.core.ports.diagnostics import DiagnosticSink


def _is_real_user(msg) -> bool:
    """True для НАСТОЯЩЕЙ реплики юзера (с клавиатуры).

    Служебные HumanMessage (extras-план/статистика, multimodal-картинки
    инструментов) помечены additional_kwargs={"synthetic": True} и за раунд
    не считаются — иначе раунды «сжимаются» между репликами юзера.
    """
    if not isinstance(msg, HumanMessage):
        return False
    return not (getattr(msg, "additional_kwargs", None) or {}).get("synthetic")


_MIN_EVICT_CHARS = 2000
# Жёсткий потолок (триггер D): чтение старше этого числа раундов вытесняется
# независимо от размера — даже мелкие.
_HARD_EVICT_ROUNDS = 10

# Compaction запускается только когда контекст >= _MIN_COMPACTION_TOKENS.
# Если старые НЕсжатые tool-выводы занимают >= порога всего контекста —
# сворачиваются ВСЕ разом (в короткие заглушки). После сжатия их доля
# становится 0% и следующий compaction произойдёт только после накопления
# новой массы. Порог зависит от размера контекста:
#   100–199k → 70%, 200–499k → 60%, 500k+ → 55%.
_MIN_COMPACTION_TOKENS = 100_000


def _share_threshold(est_tokens: int) -> float | None:
    """Порог доли старых tool-выводов или None (контекст ещё мал для компакции)."""
    if est_tokens < _MIN_COMPACTION_TOKENS:
        return None
    if est_tokens < 200_000:
        return 0.70
    if est_tokens < 500_000:
        return 0.60
    return 0.55


def _old_uncompressed_tool_chars(
    messages: list,
    keep_recent_rounds: int,
    native_rounds: dict[str, int],
    total_chars: int,
) -> tuple[int, int]:
    """Return chars in old uncompressed native tool outputs and total context chars"""
    cutoff = native_rounds_current(messages) - max(0, keep_recent_rounds)
    old_chars = 0
    for msg in messages:
        if not isinstance(msg, ToolMessage):
            continue
        content = _get_text_content(msg)
        if content is None or _EVICT_MARKER in content:
            continue
        tc_id = getattr(msg, "tool_call_id", "") or ""
        r = native_rounds.get(tc_id)
        if r is not None and r <= cutoff:
            old_chars += len(content)
    return old_chars, total_chars


def native_rounds_current(messages: list) -> int:
    """Return the number of real user rounds in a history"""
    return sum(1 for m in messages if _is_real_user(m))


_EVICT_MARKER = "[content evicted to save tokens"


def _get_text_content(msg: Any) -> str | None:
    """Возвращает str-контент сообщения если он строковый. Multimodal list пропускаем."""
    c = getattr(msg, "content", None)
    if isinstance(c, str):
        return c
    return None


def _set_text_content(msg: Any, new_text: str) -> Any:
    """Создаёт копию сообщения с заменённым text-контентом."""
    cls = type(msg)
    kwargs: dict = {"content": new_text}
    add_kw = getattr(msg, "additional_kwargs", None)
    if add_kw:
        kwargs["additional_kwargs"] = dict(add_kw)
    if isinstance(msg, ToolMessage):
        kwargs["tool_call_id"] = getattr(msg, "tool_call_id", "")
        kwargs["name"] = getattr(msg, "name", "tool")
    elif isinstance(msg, AIMessage):
        tc = getattr(msg, "tool_calls", None)
        if tc:
            kwargs["tool_calls"] = list(tc)
    return cls(**kwargs)


class _NativeScan:
    """Hold every per-round lookup a pruning pass needs from one history scan"""

    __slots__ = (
        "current_round",
        "read_ranges",
        "read_rounds",
        "rounds",
        "total_chars",
        "write_rounds",
    )

    def __init__(self) -> None:
        """Initialize empty lookup tables for every recorded native call"""
        self.rounds: dict[str, int] = {}
        self.write_rounds: dict[str, int] = {}
        self.read_rounds: dict[str, int] = {}
        self.read_ranges: dict[str, list[tuple[int, tuple[int, int]]]] = {}
        self.current_round = 0
        self.total_chars = 0


def _scan_native_messages(messages: list, *, collect_ranges: bool = True) -> _NativeScan:
    """Collect pruning lookups from canonical execution records in one pass"""
    scan = _NativeScan()
    scan.current_round = native_rounds_current(messages)

    round_idx = 0

    for msg in messages:
        if _is_real_user(msg):
            round_idx += 1

        content = _get_text_content(msg)

        if content is not None:
            scan.total_chars += len(content)

        if not isinstance(msg, ToolMessage):
            continue

        call_id = msg.tool_call_id
        scan.rounds[call_id] = round_idx
        additional = getattr(msg, "additional_kwargs", None) or {}
        serialized = additional.get("execution_record")

        if not serialized:
            continue

        record = ToolExecutionRecord.from_dict(data=serialized)
        call_id = record.call.id or getattr(msg, "tool_call_id", "")
        round_index = round_idx
        scan.rounds[call_id] = round_index
        read_effects = [effect for effect in record.result.effects if effect.kind == "read"]

        for effect in read_effects:
            paths = []

            if effect.resource:
                paths.append(effect.resource)

            for path in paths:
                scan.read_rounds[path] = max(scan.read_rounds.get(path, 0), round_index)

            if collect_ranges and effect.start is not None:
                range_end = effect.end

                if range_end is None:
                    range_end = _EOF_SENTINEL

                scan.read_ranges.setdefault(effect.resource, []).append(
                    (round_index, (effect.start, range_end))
                )

        for effect in record.result.effects:
            if effect.kind in {"create", "modify", "delete"} and effect.resource:
                scan.write_rounds[effect.resource] = max(
                    scan.write_rounds.get(effect.resource, 0), round_index
                )

    return scan


_EOF_SENTINEL = 10**9


def _range_dedup_reason(
    paths: list[str],
    block_range: tuple[int, int] | None,
    block_round: int,
    read_ranges: dict[str, list[tuple[int, tuple[int, int]]]],
    write_rounds: dict[str, int],
) -> str | None:
    """Триггер E — range-dedup: каждый путь уже полностью прочитан в более раннем раунде,
    и файл с тех пор не менялся → контент не передаём, только напоминание.

    Идентичный и вложенный (⊆) диапазоны не выдаются повторно. Частичное
    перекрытие НЕ дедупится — новый read остаётся целиком (решение пользователя).
    Полное чтение «до конца» (_EOF_SENTINEL) трактуется как покрывающее любой
    диапазон, начинающийся не раньше него.
    """
    if not paths or block_range is None:
        return None
    covered = True
    for p in paths:
        if write_rounds.get(p, 0) >= block_round:
            return None  # файл менялся в текущем/более позднем раунде — контент актуален
        # Не строим список всех prior ranges для КАЖДОГО read-блока. В native
        # с длинной историей это превращалось в O(N²): каждый новый read заново
        # копировал/просматривал всю историю диапазонов того же файла перед
        # каждым API request. Список хронологический, поэтому проверяем на месте
        # и выходим сразу при первом покрывающем диапазоне.
        start, end = block_range
        path_covered = False
        for r, (seen_start, seen_end) in read_ranges.get(p, []):
            if r >= block_round:
                break
            if end == _EOF_SENTINEL:
                path_covered = seen_start <= start and seen_end == _EOF_SENTINEL
            else:
                path_covered = seen_start <= start and end <= seen_end
            if path_covered:
                break
        if not path_covered:
            covered = False
            break
    if not covered:
        return None
    return "range already read earlier (dedup)"


def _should_evict(
    paths: list[str],
    block_round: int,
    current_round: int,
    block_chars: int,
    write_rounds: dict[str, int],
    read_rounds: dict[str, int],
    age_eviction: bool = True,
    read_ranges: dict[str, list[tuple[int, tuple[int, int]]]] | None = None,
    block_range: tuple[int, int] | None = None,
    keep_recent_rounds: int = 10,
    collapse_all: bool = False,
) -> str | None:
    """Возвращает причину eviction или None. Применяет триггеры A/B/C/D/E.

    age_eviction=False отключает возрастные триггеры C/D (Fix 2: их гейтит
    порог контекста в caller — пока контекст мал, возрастное вытеснение не
    нужно и только дробит prompt-cache). A/B (устаревший/дедуп) применяются
    ВСЕГДА: это корректность, срабатывают редко (только при re-read/write).
    E (range-dedup) работает только когда переданы read_ranges и block_range.
    """
    if not paths:
        return None
    # A. файл изменён в более позднем раунде
    if any(write_rounds.get(p, 0) > block_round for p in paths):
        return "file modified in later round"
    # B. тот же путь прочитан позже — ранняя копия лишняя (дедуп)
    if read_ranges is not None and block_range is not None:
        start, end = block_range
        superseded = all(
            any(
                later_round > block_round and later_start <= start and later_end >= end
                for later_round, (later_start, later_end) in read_ranges.get(path, [])
            )
            for path in paths
        )

        if superseded:
            return "superseded by a later read of the same file"
    elif any(read_rounds.get(path, 0) > block_round for path in paths):
        return "superseded by a later read of the same file"
    # E. range-dedup — диапазон уже читали раньше, файл не менялся
    if read_ranges is not None and block_range is not None:
        reason = _range_dedup_reason(
            paths,
            block_range,
            block_round,
            read_ranges,
            write_rounds,
        )
        if reason is not None:
            return reason
    if not age_eviction:
        return None
    age = current_round - block_round
    hard_cap = max(_HARD_EVICT_ROUNDS, keep_recent_rounds)
    # Массовая компакция: сворачиваем ВСЕ старые блоки независимо от размера.
    if collapse_all and age >= keep_recent_rounds:
        return f"collapsed with old tool output mass ({age} rounds old)"
    # C. старое крупное чтение (свежие N раундов не трогаем)
    if age >= keep_recent_rounds and block_chars >= _MIN_EVICT_CHARS:
        return f"stale read ({age} rounds old)"
    # D. жёсткий потолок — любое чтение старше hard_cap
    if age >= hard_cap:
        return f"very old read ({age} rounds old)"
    return None


def _should_evict_tool(
    block_round: int,
    current_round: int,
    block_chars: int,
    age_eviction: bool = True,
    keep_recent_rounds: int = 10,
    collapse_all: bool = False,
) -> str | None:
    """Возраст-вытеснение вывода инструмента: C (крупный рано) + D (любой через потолок).

    Чисто возрастное → при age_eviction=False (контекст мал) пропускаем.
    collapse_all=True — массовая компакция: любой вывод старше
    keep_recent_rounds сворачивается независимо от размера.
    """
    if not age_eviction:
        return None
    age = current_round - block_round
    if collapse_all and age >= keep_recent_rounds:
        return f"collapsed with old tool output mass ({age} rounds old)"
    if age >= keep_recent_rounds and block_chars >= _MIN_EVICT_CHARS:
        return f"stale tool output ({age} rounds old)"
    if age >= max(_HARD_EVICT_ROUNDS, keep_recent_rounds):
        return f"very old tool output ({age} rounds old)"
    return None


def _should_evict_skill(block_round: int, current_round: int) -> str | None:
    """Вытеснение skill-инструкции: после _SKILL_EVICT_ROUNDS раундов (любой размер).

    Совпадает с окном активности скилла — за порогом скилл «забывается», его
    инструменты снова скрыты, держать текст SKILL.md в контексте незачем.
    """
    age = current_round - block_round
    if age >= 5:
        return f"skill instructions expired ({age} rounds old)"
    return None


def _should_fold_tool(
    block_round: int,
    current_round: int,
    tool_fold_rounds: int,
    *,
    keep_recent_rounds: int = 10,
) -> str | None:
    """Fold-порог: вывод инструмента старше tool_fold_rounds раундов сворачивается.

    Это МЯГКАЯ эвристика (не зависящая от age_eviction): она экономит токены
    для стабильных длинных выводов (shell/web/lsp), которые иначе держались бы
    дословно до жёсткого eviction.
    """
    if tool_fold_rounds <= 0:
        return None
    age = current_round - block_round
    if age >= max(tool_fold_rounds, keep_recent_rounds):
        return f"tool output folded ({age} rounds old)"
    return None


def _runtime_results_summary(text: str) -> str:
    """Summarize tool labels from synthetic runtime result records"""
    result_tags = re.findall(r"<result\s+([^>]*)>", text)
    items = []
    for attrs_text in result_tags:
        attrs = {
            key: unescape(value)
            for key, value in re.findall(r'([a-zA-Z_]\w*)="([^"]*)"', attrs_text)
        }
        tool = attrs.get("tool") or "tool"
        command = attrs.get("command") or tool
        exit_code = attrs.get("exit_code")
        label = f"{tool}: {command}"
        if exit_code:
            label += f" exit_code={exit_code}"
        items.append(label)
    if not items:
        items.append("runtime tool results")
    summary = "; ".join(items)
    if len(summary) > 500:
        summary = summary[:497].rstrip() + "..."
    return (
        f'<runtime_tool_results_summary count="{len(result_tags)}" '
        f'chars="{len(text)}">{summary}</runtime_tool_results_summary>'
    )


def _prune_runtime_tool_results(messages: list, keep_last: int = 3) -> tuple[list, int, int]:
    """Replace older synthetic runtime result messages with compact summaries"""
    indexes = []
    for i, msg in enumerate(messages):
        if not isinstance(msg, HumanMessage):
            continue
        if not (getattr(msg, "additional_kwargs", None) or {}).get("synthetic"):
            continue
        text = _get_text_content(msg)
        if text and text.lstrip().startswith("<runtime_tool_results"):
            indexes.append(i)

    if len(indexes) <= keep_last:
        return messages, 0, 0

    compress = set(indexes[:-keep_last])
    result = list(messages)
    pruned = 0
    saved = 0
    for i in compress:
        text = _get_text_content(messages[i])
        if not text or text.lstrip().startswith("<runtime_tool_results_summary"):
            continue
        new_text = _runtime_results_summary(text)
        if new_text == text:
            continue
        result[i] = _set_text_content(messages[i], new_text)
        pruned += 1
        saved += len(text) - len(new_text)
    return result, pruned, saved


def _prune_native(
    messages: list,
    scan: _NativeScan,
    evicted_paths: set[str],
    age_eviction: bool = True,
    read_ranges: dict[str, list[tuple[int, tuple[int, int]]]] | None = None,
    tool_fold_rounds: int = 0,
    keep_recent_rounds: int = 10,
    collapse_all: bool = False,
) -> tuple[list, int, int, dict[str, dict[str, int]]]:
    """Prune tool outputs using canonical effects and retention metadata"""
    result: list = []
    pruned = 0
    saved = 0
    feature_stats = {
        "file_dedup": {"blocks": 0, "saved_chars": 0},
        "tool_folding": {"blocks": 0, "saved_chars": 0},
        "context_compaction": {"blocks": 0, "saved_chars": 0},
    }

    for msg in messages:
        if not isinstance(msg, ToolMessage):
            result.append(msg)
            continue

        content = _get_text_content(msg)
        metadata = getattr(msg, "additional_kwargs", None) or {}
        serialized = metadata.get("execution_record")

        if content is None or _EVICT_MARKER in content:
            result.append(msg)
            continue

        record = None

        if serialized:
            record = ToolExecutionRecord.from_dict(data=serialized)
        tc_id = getattr(msg, "tool_call_id", "") or ""
        block_round = scan.rounds.get(tc_id)
        if block_round is None:
            result.append(msg)
            continue

        if record is None:
            reason = _should_evict_tool(
                block_round=block_round,
                current_round=scan.current_round,
                block_chars=len(content),
                age_eviction=age_eviction,
                keep_recent_rounds=keep_recent_rounds,
                collapse_all=collapse_all,
            )

            if reason is not None:
                new_content = (
                    f"{_EVICT_MARKER} — {reason}. Re-run the tool if you need this output.]"
                )
                saved_chars = len(content) - len(new_content)
                saved += saved_chars
                pruned += 1
                feature_stats["context_compaction"]["blocks"] += 1
                feature_stats["context_compaction"]["saved_chars"] += saved_chars
                result.append(_set_text_content(msg, new_content))
            else:
                result.append(msg)

            continue

        if record.retention == ContextRetention.PERSISTENT:
            result.append(msg)
            continue

        effects = record.result.effects
        reads = [effect for effect in effects if effect.kind == "read" and effect.resource]
        paths = [effect.resource for effect in reads]
        reason = None
        feature = "context_compaction"

        if record.retention == ContextRetention.EPHEMERAL:
            reason = _should_evict_skill(block_round=block_round, current_round=scan.current_round)
        elif reads:
            block_range = None

            if reads[0].start is not None:
                range_end = reads[0].end

                if range_end is None:
                    range_end = _EOF_SENTINEL

                block_range = (reads[0].start, range_end)

            reason = _should_evict(
                paths=paths,
                block_round=block_round,
                current_round=scan.current_round,
                block_chars=len(content),
                write_rounds=scan.write_rounds,
                read_rounds=scan.read_rounds,
                age_eviction=age_eviction,
                read_ranges=read_ranges,
                block_range=block_range,
                keep_recent_rounds=keep_recent_rounds,
                collapse_all=collapse_all,
            )

            if reason in {
                "file modified in later round",
                "superseded by a later read of the same file",
                "range already read earlier (dedup)",
            }:
                feature = "file_dedup"

        elif age_eviction or tool_fold_rounds:
            fold_reason = _should_fold_tool(
                block_round=block_round,
                current_round=scan.current_round,
                tool_fold_rounds=tool_fold_rounds,
                keep_recent_rounds=keep_recent_rounds,
            )

            if fold_reason is not None:
                reason = fold_reason
                feature = "tool_folding"
            else:
                reason = _should_evict_tool(
                    block_round=block_round,
                    current_round=scan.current_round,
                    block_chars=len(content),
                    age_eviction=age_eviction,
                    keep_recent_rounds=keep_recent_rounds,
                    collapse_all=collapse_all,
                )

        if reason is None:
            result.append(msg)
            continue

        if feature == "tool_folding":
            new_content = f"{_EVICT_MARKER} — {reason}. (tool output folded, tool call kept)]"
        elif reads:
            new_content = (
                f"{_EVICT_MARKER} — {reason}. Re-read with read if needed: {', '.join(paths)}]"
            )
        else:
            new_content = f"{_EVICT_MARKER} — {reason}. Re-run the tool if you need this output.]"

        saved_chars = len(content) - len(new_content)
        saved += saved_chars
        pruned += 1
        feature_stats[feature]["blocks"] += 1
        feature_stats[feature]["saved_chars"] += saved_chars
        evicted_paths.update(paths)
        result.append(_set_text_content(msg, new_content))

    return result, pruned, saved, feature_stats


def prune_messages(
    messages: list,
    age_eviction: bool = True,
    tool_fold_rounds: int = 0,
    enable_range_dedup: bool = True,
    keep_recent_rounds: int = 10,
    min_context_tokens: int = _MIN_COMPACTION_TOKENS,
    *,
    diagnostics: DiagnosticSink,
) -> tuple[list, dict]:
    """Возвращает (новый список, stats). Оригинал не модифицируется.

    age_eviction: когда False — возрастные триггеры C/D и tool-age
    отключены, остаются только A/B (устаревшие/дедуп, корректность) и
    skill-вытеснение (синхрон с окном активности скилла). Caller выставляет
    False пока контекст мал, чтобы не дробить prompt-cache почти каждый раунд.

    tool_fold_rounds > 0 включает мягкое сворачивание tool-выводов старше N
    раундов (shell/web/lsp). enable_range_dedup=True включает range-dedup
    (триггер E) — уже прочитанные диапазоны повторно не передаются.

    stats: {"pruned_blocks": N, "saved_chars": M}
      frozen_until — индекс ПОСЛЕ последнего «замороженного» (уже вытесненного)
      сообщения; используется провайдером для стабильного cache breakpoint (Fix 3).
    """
    with span(
        sink=diagnostics, event_name="context.prune", values={"message_count": len(messages)}
    ):
        if not messages:
            return messages, {
                "pruned_blocks": 0,
                "saved_chars": 0,
                "features": {},
            }

        scan = _scan_native_messages(messages, collect_ranges=enable_range_dedup)
        total_chars = scan.total_chars
        est_tokens = total_chars // 4
        share_threshold = _share_threshold(est_tokens)
        compaction_on = age_eviction and est_tokens >= max(1, min_context_tokens)
        collapse_all = False

        if compaction_on and share_threshold is not None:
            old_chars, total_chars = _old_uncompressed_tool_chars(
                messages,
                keep_recent_rounds,
                scan.rounds,
                total_chars,
            )
            collapse_all = total_chars > 0 and (old_chars / total_chars) >= share_threshold

            if collapse_all:
                emit(
                    sink=diagnostics,
                    level="info",
                    event_name="context.compaction",
                    message=f"context.compaction: collapsing all old tool outputs (share={old_chars / total_chars:.0%}, threshold={share_threshold:.0%}, est_tokens={est_tokens})",
                    values={
                        "share": old_chars / total_chars,
                        "threshold": share_threshold,
                        "est_tokens": est_tokens,
                    },
                )

        if scan.current_round <= 1:
            if compaction_on:
                result, runtime_pruned, runtime_saved = _prune_runtime_tool_results(list(messages))
            else:
                result, runtime_pruned, runtime_saved = list(messages), 0, 0
            features = {}

            if runtime_pruned:
                features["context_compaction"] = {
                    "blocks": runtime_pruned,
                    "saved_chars": runtime_saved,
                }

            return result, {
                "pruned_blocks": runtime_pruned,
                "saved_chars": runtime_saved,
                "features": features,
            }

        read_ranges = scan.read_ranges if enable_range_dedup else None
        evicted_paths: set[str] = set()

        result = list(messages)
        pruned_blocks = 0
        saved = 0

        result, native_pruned, native_saved, feature_stats = _prune_native(
            result,
            scan,
            evicted_paths,
            compaction_on,
            read_ranges=read_ranges,
            tool_fold_rounds=tool_fold_rounds,
            keep_recent_rounds=keep_recent_rounds,
            collapse_all=collapse_all,
        )
        pruned_blocks += native_pruned
        saved += native_saved

        if compaction_on:
            result, runtime_pruned, runtime_saved = _prune_runtime_tool_results(result)
            pruned_blocks += runtime_pruned
            saved += runtime_saved
            feature_stats["context_compaction"]["blocks"] += runtime_pruned
            feature_stats["context_compaction"]["saved_chars"] += runtime_saved

        feature_stats = {name: values for name, values in feature_stats.items() if values["blocks"]}

        emit(
            sink=diagnostics,
            level="info",
            event_name="context.prune.complete",
            values={"pruned_blocks": pruned_blocks, "saved_chars": saved},
        )
        return result, {
            "pruned_blocks": pruned_blocks,
            "saved_chars": saved,
            "features": feature_stats,
        }
