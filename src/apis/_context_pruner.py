"""Pruning старых native tool results из истории перед отправкой в API.

Native function calling — единственный поддерживаемый протокол: вызов хранится
в AIMessage.tool_calls, результат — в ToolMessage с соответствующим tool_call_id.
Pruner вытесняет устаревшие/повторные read-результаты и старые тяжёлые tool
outputs, не мутируя оригинальный session.messages.
"""

from __future__ import annotations

import re
from typing import Any

from apis.messages import AIMessage, HumanMessage, ToolMessage
from config.logger import logger


def _is_real_user(msg) -> bool:
    """True для НАСТОЯЩЕЙ реплики юзера (с клавиатуры).

    Служебные HumanMessage (extras-план/статистика, multimodal-картинки
    инструментов) помечены additional_kwargs={"synthetic": True} и за раунд
    не считаются — иначе раунды «сжимаются» между репликами юзера.
    """
    if not isinstance(msg, HumanMessage):
        return False
    return not (getattr(msg, "additional_kwargs", None) or {}).get("synthetic")


_READ_NAMES = {"read"}
_WRITE_NAMES = {"patch_file", "create_file"}
# Инструменты, чей ВЫВОД (не файл) вытесняется по возрасту: снимок состояния,
# перечитать «тем же» нельзя — только повторный вызов. Применяем C (крупный
# рано) и D (любой через _HARD_EVICT_ROUNDS), без A/B (нет пути/дедупа).
_TOOL_EVICT_NAMES = {
    "shell",
    "web_search",
    "web_fetch",
    "lsp_references",
    "lsp_hover",
}
# Паттерн заголовка результата read: "[path lines A-B of N]" или "[path · N lines]".
_READ_HEADER_RANGE_RE = re.compile(r"^\[(.+?)\s+lines\s+(\d+)-(\d+)\s+of\s+(\d+)\]")
_READ_HEADER_FULL_RE = re.compile(r"^\[(.+?)\s+·\s+(\d+)\s+lines")

# Скилл-результаты (вывод инструмента `skill` — тело SKILL.md). Вытесняются по
# собственному порогу: текст инструкции нужен только пока скилл активно используется.
_SKILL_NAMES = {"skill"}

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


def _estimate_context_chars(messages: list) -> int:
    total = 0
    for msg in messages:
        c = getattr(msg, "content", None)
        if isinstance(c, str):
            total += len(c)
    return total


def _old_uncompressed_tool_chars(
    messages: list,
    keep_recent_rounds: int,
    native_rounds: dict[str, int] | None = None,
) -> tuple[int, int]:
    """Return chars in old uncompressed native tool outputs and total context chars."""
    current = sum(1 for m in messages if _is_real_user(m))
    cutoff = current - max(0, keep_recent_rounds)
    old_chars = 0
    if native_rounds is None:
        native_rounds = _native_round_map(messages)
    for msg in messages:
        if not isinstance(msg, ToolMessage):
            continue
        content = _get_text_content(msg)
        name = getattr(msg, "name", "") or ""
        if (
            content is None
            or _EVICT_MARKER in content
            or name not in (_READ_NAMES | _TOOL_EVICT_NAMES)
        ):
            continue
        tc_id = getattr(msg, "tool_call_id", "") or ""
        r = native_rounds.get(tc_id)
        if r is not None and r <= cutoff:
            old_chars += len(content)
    return old_chars, _estimate_context_chars(messages)


def _native_round_map(messages: list) -> dict[str, int]:
    """Return tool_call_id → user round without shared mutable state.

    prune_messages may run concurrently in ``asyncio.to_thread`` for helper,
    subagent and main-model requests.  A module-global cache let one request
    overwrite another request's round map halfway through compaction.
    """
    result: dict[str, int] = {}
    round_idx = 0
    for msg in messages:
        if _is_real_user(msg):
            round_idx += 1
        elif isinstance(msg, AIMessage):
            for tc in getattr(msg, "tool_calls", []) or []:
                tc_id = tc.get("id") or ""
                if tc_id:
                    result[tc_id] = round_idx
    return result


_EVICT_MARKER = "[content evicted to save tokens"


_EOF_SENTINEL = 10**9  # «до конца файла» — точный конец неизвестен без чтения


def _extract_range_from_result(block: str) -> tuple[int, int] | None:
    """Извлекает диапазон из заголовка результата read.

    Форматы заголовков:
      [path lines 120-200 of 500]  → (120, 200)
      [path · 500 lines]           → (1, 500) — полное чтение
      [path · 500 lines (showing first 1000)] → (1, 1000)
    """
    first_line = block.split("\n", 1)[0]
    m = _READ_HEADER_RANGE_RE.match(first_line)
    if m:
        return (int(m.group(2)), int(m.group(3)))
    m = _READ_HEADER_FULL_RE.match(first_line)
    if m:
        total = int(m.group(2))
        # Проверим "(showing first N)" — усечённое чтение
        trunc = re.search(r"showing first (\d+)", first_line)
        if trunc:
            return (1, int(trunc.group(1)))
        return (1, total)
    return None


def _paths_from_args(args: Any) -> list[str]:
    """Достаёт пути из native tool_call args (read/create_file/...)."""
    if not isinstance(args, dict):
        return []
    p = args.get("path")
    if isinstance(p, str) and p:
        return [p]
    if isinstance(p, list):
        return [str(x) for x in p if x]
    return []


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


def _scan_round_writes(messages: list) -> dict[str, int]:
    """For each path, return the latest user round that modified it via native tools."""
    writes: dict[str, int] = {}
    round_idx = 0
    for msg in messages:
        if _is_real_user(msg):
            round_idx += 1
        elif isinstance(msg, AIMessage):
            for tc in getattr(msg, "tool_calls", []) or []:
                if (tc.get("name") or "") in _WRITE_NAMES:
                    for path in _paths_from_args(tc.get("args")):
                        writes[path] = max(writes.get(path, 0), round_idx)
    return writes


def _scan_read_paths(messages: list) -> dict[str, int]:
    """For each path, return the latest user round that read it via native tools."""
    reads: dict[str, int] = {}
    round_idx = 0
    for msg in messages:
        if _is_real_user(msg):
            round_idx += 1
        elif isinstance(msg, AIMessage):
            for tc in getattr(msg, "tool_calls", []) or []:
                if (tc.get("name") or "") in _READ_NAMES:
                    for path in _paths_from_args(tc.get("args")):
                        reads[path] = max(reads.get(path, 0), round_idx)
    return reads


def _range_from_read_args(args: Any) -> tuple[int, int] | None:
    """Диапазон строк из native-аргументов read: {offset, limit} → (offset, offset+limit-1).

    offset по умолчанию 1, limit по умолчанию 1000 (как в tools/files/read.py).
    Возвращает None если args не словарь или offset/limit не числа.
    """
    if not isinstance(args, dict):
        return None
    offset = args.get("offset", 1)
    limit = args.get("limit", 1000)
    if not isinstance(offset, int) or not isinstance(limit, int):
        return None
    offset = max(offset, 1)
    if limit < 1:
        limit = 1000
    return (offset, offset + limit - 1)


def _scan_read_ranges(messages: list) -> dict[str, list[tuple[int, tuple[int, int]]]]:
    """Map path to native read ranges with their user round."""
    reads: dict[str, list[tuple[int, tuple[int, int]]]] = {}
    round_idx = 0
    for msg in messages:
        if _is_real_user(msg):
            round_idx += 1
        elif isinstance(msg, AIMessage):
            for tc in getattr(msg, "tool_calls", []) or []:
                if (tc.get("name") or "") not in _READ_NAMES:
                    continue
                rng = _range_from_read_args(tc.get("args"))
                if not rng:
                    continue
                for path in _paths_from_args(tc.get("args")):
                    reads.setdefault(path, []).append((round_idx, rng))
    return reads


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
    if any(read_rounds.get(p, 0) > block_round for p in paths):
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
    from html import unescape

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
    current_round: int,
    write_rounds: dict[str, int],
    read_rounds: dict[str, int],
    evicted_paths: set[str],
    age_eviction: bool = True,
    read_ranges: dict[str, list[tuple[int, tuple[int, int]]]] | None = None,
    tool_fold_rounds: int = 0,
    keep_recent_rounds: int = 10,
    collapse_all: bool = False,
) -> tuple[list, int, int, dict[str, dict[str, int]]]:
    """Native-проход: вытесняет старые read-ToolMessage.

    Путь read-результата восстанавливается из tool_call_id в предыдущем
    AIMessage (по имени read и совпадению id). Возвращает
    (новый список, pruned_blocks, saved_chars).
    """
    # Карта tool_call_id → (round, paths) для read-вызовов + round для tool-вызовов.
    call_meta: dict[str, tuple[int, list[str]]] = {}
    tool_meta: dict[str, int] = {}
    skill_meta: dict[str, int] = {}
    round_idx = 0
    for msg in messages:
        if _is_real_user(msg):
            round_idx += 1
        elif isinstance(msg, AIMessage):
            for tc in getattr(msg, "tool_calls", []) or []:
                name = tc.get("name") or ""
                tc_id = tc.get("id") or ""
                if name in _READ_NAMES and tc_id:
                    call_meta[tc_id] = (round_idx, _paths_from_args(tc.get("args")))
                elif name in _TOOL_EVICT_NAMES and tc_id:
                    tool_meta[tc_id] = round_idx
                elif name in _SKILL_NAMES and tc_id:
                    skill_meta[tc_id] = round_idx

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
        msg_name = getattr(msg, "name", "") or ""
        tc_id = getattr(msg, "tool_call_id", "") or ""
        content = _get_text_content(msg)
        if content is None or _EVICT_MARKER in content:
            result.append(msg)
            continue
        # Вывод тяжёлых инструментов — folding (мягко) затем вытеснение по возрасту (C/D).
        if msg_name in _TOOL_EVICT_NAMES:
            t_round = tool_meta.get(tc_id)
            if t_round is None or t_round >= current_round:
                result.append(msg)
                continue
            fold_reason = _should_fold_tool(
                t_round,
                current_round,
                tool_fold_rounds,
                keep_recent_rounds=keep_recent_rounds,
            )
            if fold_reason is not None:
                new_content = (
                    f"{_EVICT_MARKER} — {fold_reason}. (tool output folded, tool call kept)]"
                )
                saved_chars = len(content) - len(new_content)
                saved += saved_chars
                pruned += 1
                feature_stats["tool_folding"]["blocks"] += 1
                feature_stats["tool_folding"]["saved_chars"] += saved_chars
                result.append(_set_text_content(msg, new_content))
                continue
            reason = _should_evict_tool(
                t_round,
                current_round,
                len(content),
                age_eviction,
                keep_recent_rounds=keep_recent_rounds,
                collapse_all=collapse_all,
            )
            if reason is None:
                result.append(msg)
                continue
            new_content = f"{_EVICT_MARKER} — {reason}. Re-run the tool if you need this output.]"
            saved_chars = len(content) - len(new_content)
            saved += saved_chars
            pruned += 1
            feature_stats["context_compaction"]["blocks"] += 1
            feature_stats["context_compaction"]["saved_chars"] += saved_chars
            result.append(_set_text_content(msg, new_content))
            continue
        # Skill-инструкция — вытеснение по собственному порогу (окно активности).
        if msg_name in _SKILL_NAMES:
            s_round = skill_meta.get(tc_id)
            if s_round is None or s_round >= current_round:
                result.append(msg)
                continue
            reason = _should_evict_skill(s_round, current_round)
            if reason is None:
                result.append(msg)
                continue
            new_content = (
                f"{_EVICT_MARKER} — {reason}. Reload the skill (skill tool) if you still need it.]"
            )
            saved += len(content) - len(new_content)
            pruned += 1
            result.append(_set_text_content(msg, new_content))
            continue
        if msg_name not in _READ_NAMES:
            result.append(msg)
            continue
        meta = call_meta.get(tc_id)
        if meta is None:
            result.append(msg)
            continue
        block_round, paths = meta
        # Свежий раунд не трогаем.
        if block_round >= current_round:
            result.append(msg)
            continue
        block_range = _extract_range_from_result(content)
        reason = _should_evict(
            paths,
            block_round,
            current_round,
            len(content),
            write_rounds,
            read_rounds,
            age_eviction,
            read_ranges=read_ranges,
            block_range=block_range,
            keep_recent_rounds=keep_recent_rounds,
            collapse_all=collapse_all,
        )
        if reason is None:
            result.append(msg)
            continue
        path_disp = ", ".join(paths) if paths else "(unknown)"
        new_content = f"{_EVICT_MARKER} — {reason}. Re-read with read if needed: {path_disp}]"
        saved_chars = len(content) - len(new_content)
        saved += saved_chars
        pruned += 1

        if reason in {
            "file modified in later round",
            "superseded by a later read of the same file",
            "range already read earlier (dedup)",
        }:
            feature = "file_dedup"
        else:
            feature = "context_compaction"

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
    from config.logger import log_span

    with log_span("context.prune", message_count=len(messages)):
        if not messages:
            return messages, {
                "pruned_blocks": 0,
                "saved_chars": 0,
                "features": {},
            }

        native_rounds = _native_round_map(messages)
        total_chars = _estimate_context_chars(messages)
        est_tokens = total_chars // 4
        share_threshold = _share_threshold(est_tokens)
        compaction_on = age_eviction and est_tokens >= max(1, min_context_tokens)
        collapse_all = False

        if compaction_on and share_threshold is not None:
            old_chars, total_chars = _old_uncompressed_tool_chars(
                messages, keep_recent_rounds, native_rounds
            )
            collapse_all = total_chars > 0 and (old_chars / total_chars) >= share_threshold

            if collapse_all:
                logger.info(
                    "context.compaction: collapsing all old tool outputs "
                    "(share={:.0%}, threshold={:.0%}, est_tokens={})",
                    old_chars / total_chars,
                    share_threshold,
                    est_tokens,
                )

        current_round = sum(1 for m in messages if _is_real_user(m))
        if current_round <= 1:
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

        write_rounds = _scan_round_writes(messages)
        read_rounds = _scan_read_paths(messages)
        read_ranges = _scan_read_ranges(messages) if enable_range_dedup else None
        evicted_paths: set[str] = set()

        result = list(messages)
        pruned_blocks = 0
        saved = 0

        result, native_pruned, native_saved, feature_stats = _prune_native(
            result,
            current_round,
            write_rounds,
            read_rounds,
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

        from config.logger import info

        info("context.prune.complete", pruned_blocks=pruned_blocks, saved_chars=saved)
        return result, {
            "pruned_blocks": pruned_blocks,
            "saved_chars": saved,
            "features": feature_stats,
        }
