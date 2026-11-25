# Necli → Rust: полный контролируемый план миграции

**Статус:** проектный план, не разрешение на удаление Python-кода. **Снимок исходников:** 17.10.2026, `dev`, проект `necli` 3.0.0. **Принцип:** сначала доказанная эквивалентность, затем переключение. **Оригинал:** сохраняется до подписания финальной приёмки.

## 0. Назначение и ограничения

Создать полностью нативный исполняемый Necli на Rust, сохранив поведение агента, CLI, headless, Telegram, провайдеров, пользовательские файлы и данные. Перенос функциональный, а не буквальный: Python-специфичные зависимости, глобальные локаторы, лишние копии, повторная сериализация, цикл перерисовки заменяются подходящими Rust-абстракциями.

**Нарушение любого из следующих требований блокирует релиз:**

1. Работающий Python-Necli остаётся независимым исходным эталоном; новая реализация размещается в отдельном Cargo workspace, без перезаписи существующих `src/necli/**`, `DOCS.md`, `.data/**`, `pptx-engine-rs/**` и `docx-engine-rs/**` до явной сдачи соответствующего компонента.
2. Все публичные интерфейсы Necli сохраняются: `necli cli`, `necli run`, slash-команды, модельные инструменты, схемы аргументов, доступные режимы, события, ответы и коды выхода. Изменение внутренних файлов и расположения кода допускается; изменение их внешних контрактов требует отдельного согласованного решения.
3. Rust читает существующие `config.json`, `apis.json`, `chatgpt_auth.json`, `ui.toml`, `history`, `sessions/**`, `memory/**`, `skills/**`, `agents/**`, `prompts/**`, `hooks.json`, `mcp_servers.json`, `lsp_servers.json`, SQLite пула Telegram, `subagents/**`, `insights/**`; всё, что Rust пишет, не разрушает возможность отката к Python.
4. Нет потери ответов, tool results, внешних файлов, подтверждений пользователя, сообщений Telegram и статусных событий; нет повторного исполнения уже выполненных инструментов при resume/replay.
5. Не выносить чувствительные секреты в фикстуры, репозиторий и профили; все проверки с операциями записи/запуска/сети происходят в изолированной копии `NECLI_HOME`, тестовых Git-репозиториях и при контролируемых моках.
6. Полный функционал означает и редко используемые функции (пул ботов, X11-контроль, OAuth, темы, защита OOXML, экспорт, аналитика), а не только быстрый чат в терминале. Неподдерживаемая возможность означает НЕГОТОВЫЙ модуль, а не удалённую возможность.
7. Никаких оптимизаций, которые изменяют порядок side effects, право на запуск инструментов или доставку событий. Для CLI-внешнего вида применяется визуальный golden test и список допустимых несемантических отличий.

### 0.1 Фактический масштаб

- `src/necli`: **527 Python-модулей, ~99 504 строк** (без тестов): `interfaces` 166/~42 192; `infrastructure` 146/~36 346; `application` 96/~12 011; `core` 67/~3 119; `bootstrap` 34/~2 238; `resources` 14/~3 539; точки входа. Тестов `test*.py`: **370 файлов**.
- Действующий `src/necli` организован по `core / application / infrastructure / interfaces / bootstrap / resources`; правила импортов в `tests/architecture/ownership.py`.
- Уже есть **`docx-engine-rs/`** с тестами совместимости и **`pptx-engine-rs/`** (по текущему снимку отдельная Rust-реализация). Это кандидаты на включение в workspace только после полного сравнения с публичными Python-инструментами и проверки того, что изменения в их рабочем дереве закончены.
- Разделы `DOCS.md` полезны как карта системы, но **истина о поведении — исполняемый код и проверяемые контракты**. Документация не заменяет тестов.
- На момент составления плана в рабочем дереве есть чужие незавершённые изменения (`DOCS.md`, `subagent_view.py`, UI-тест, `pptx-engine-rs/`). Их не включать в плановый коммит и не стирать.

## 1. Инвентаризация: сохраняем или меняем реализацию

| Область | Авторитетные файлы Python | Функция остаётся | Оптимизация и устройство Rust |
|---|---|---|---|
| Domain | `core/models/**`, `core/ports/**` | Все типы, события, режимы, дескрипторы и значения | `struct`/`enum`, `serde`, типизированные ошибки; `Arc<dyn Trait>`/generic там, где оправдано; внутри без `serde_json::Value` при известной схеме |
| Agent loop | `application/agent/loop_kernel.py`, `engine.py`, `runner.py`, `requests.py` | Общее ядро для main и subagents, контроль завершения, порядок сообщений | Один `AgentEngine`, типизированные переходы состояний, `tokio` tasks; запрет дублирующих циклов агента |
| Streaming | `application/agent/stream*.py`, `native_tool_stream.py` | Дельты text/reasoning/arguments, `finish`, inline/deferred calls, reset, interruption, retry | Потоковый UTF-8/SSE/JSON parser без повторного чтения всего накопленного JSON; bounded channels и backpressure |
| Провайдеры | `infrastructure/providers/**` | OpenAI-compatible, Anthropic, ChatGPT OAuth, прокси, каталоги, retries, usage, routers | `reqwest`/HTTP, WebSocket, единый контракт provider adapter; клиент/connection pools; реальные заголовки/ошибки в golden fixtures |
| Маршрутизаторы | `provider_plugins.py`, `router_provider.py`, `model_routes.py` | Последовательный/параллельный выбор, дедлайн первого ответа, отмена проигравших, winning child usage | `select!`, управление cancel scope; строго запретить подмену после появления первого токена |
| Инструменты | `bootstrap/tool_registry.py`, `infrastructure/tools/**` | Все встроенные и MCP инструменты, JSON Schema, права, modes, roles | Реестр дескрипторов + обработчики, централизованная валидация, строгая типизация результатов, без специальных веток в loop |
| Shell / jobs | `tools/shell.py`, `tools/runtime/background.py` | Foreground/background, process groups, output, уведомления, cancel | `tokio::process`, отдельные stdout/stderr readers, ограниченные буферы, process-group termination по ОС, реакция на закрытие |
| Файлы и Git | `tools/files/**`, `infrastructure/git.py`, `workspace/**` | read/grep/create/patch, Git UI, worktrees, CAS handoff, merge | Byte-oriented patch, файлы через буферы и atomics, `git` CLI для точной семантики команд; без опасной замены worktree алгоритма на абстрактную библиотеку |
| Scheduler | `application/agent/subagents/**`, `application/agent/subagent_api.py` | Scout/implement/verify/auto-merge, role matrix, phases/DAG, лимиты, независимые context, provenance | Task DAG + semaphore + supervisor, отдельный `CancellationToken` каждой задачи, детерминированная доставка результатов |
| Sessions / context | `application/sessions/**`, `application/context_pruner.py`, `infrastructure/persistence/sessions.py` | История, compression boundaries, replay, экспорт, токены, стоимость, resume/branch/new | Версионные структуры, snapshot+append events при необходимости **без смены читаемого дискового формата**; incremental replay |
| Memory / prompts | `application/memory/**`, `prompts/**`, `presets/**`, `skills/**` | Активация, инструкции, очистка и сохранение | `include_str!`/`include_bytes!` для defaults, файлы пользователя как данные; index/cache с корректной invalidation |
| Hooks / permissions | `infrastructure/hooks/**`, `application/permissions/**` | `PreToolUse`, `PostToolUse`, `UserPromptSubmit`, `Stop`, ask/allow/deny, scopes | Разрешения как явный policy decision; async command/HTTP hooks, deadlines; не использовать UI как permission authority |
| CLI/UI | `interfaces/cli/ui/**`, `interfaces/cli/commands/**` | Настоящий scrollback, динамическая зона, slash, menus, overlays, themes, shortcuts, clipboard, Markdown, streams, diffs | `ratatui` + `crossterm` в inline/hybrid режиме, кастомный input editor и блочная история; рисовать только видимые элементы, один владелец terminal state |
| Headless | `interfaces/headless/**` | `run`, stdin/stdout/stderr, json/full-json, flags, exit codes, non-interactive | Первый новый frontend: просто event projection без terminal runtime, golden JSON output |
| Telegram | `interfaces/telegram/**`, `infrastructure/persistence/telegram_pool.py` | Бот-пул, silent mode, команды, фото, callbacks, удалённый X11 | `teloxide` или прямой Bot API, `rusqlite`, файловые блокировки, один shared agent runtime; никакого второго engine |
| Документы | `infrastructure/documents/docx/**`, `pptx/**`, tools/files | Полные action contracts, потеребезопасные edits, OOXML, render/validate | Подключить существующие Rust libraries после дифференциальных тестов; поддерживать lossless неизвестные ZIP-part/relationships |
| Другие форматы | `tools/files/read.py`, `infrastructure/latex.py` | PDF/image/CSV/XLSX/HTML/Math/LaTeX | Отдельные readers/adapters; выбор Rust PDF/XLSX/HTML crates только после golden corpus, без тихого урезания функционала |
| Insights, lifecycle | `application/insights/**`, `interfaces/shared/insights/**`, `bootstrap/**` | HTML reports, cleanup, notifications, updates, lifecycle | Композиция по явным зависимостям, HTML/CSS/JS ресурсы сохранить, async cleanup и security checks |

## 2. Целевая структура Cargo workspace

```text
rust/                                 # независим от работающего Python-Necli
  Cargo.toml                           # workspace dependencies, профили, lint
  rust-toolchain.toml
  crates/
    necli-core/                       # модели, ошибки, события, контракты
    necli-config/                     # пути, настройки, темы, ресурсные defaults
    necli-storage/                    # sessions, memory, plans, archives, SQLite
    necli-providers/                  # transport, OAuth, routers, model catalogs
    necli-tools/                      # registry, policies, validation, built-ins, MCP/LSP
    necli-agent/                      # main/shared model loop, streaming, execution
    necli-subagents/                  # DAG, role validation, worktree orchestration
    necli-documents/                  # facade на существующие DOCX/PPTX libs
    necli-ui/                         # input, inline terminal, markdown, overlays
    necli-headless/                   # stdout/json projector
    necli-telegram/                   # Telegram adapter, authorized delivery
    necli-bootstrap/                  # composition root и lifecycle
    necli/                            # один основной бинарник necli cli/run
  tests/
    fixtures/                         # эталонные сообщения, файлы, протоколы
    compatibility/                    # golden/differential, offline transport
    pty/                              # терминальная интеграция
    e2e/                              # энд-ту-энд smoke и управление ресурсами
```

Workspace начинает с **нескольких осмысленных крейтов**, не с 500 крейтов по числу Python-файлов. Предложенная раскладка — целевая, а границы можно уточнить после технической разведки. У каждого крейта есть публичная API-граница, `lib.rs`, своя папка тестов и зависимости только вниз по графу. `necli-bootstrap` один знает реализации всех портов; `necli-core` не должен зависеть ни от UI, ни от HTTP, ни от стораджа. Общий core не содержит ни `Mutex`-глобалов, ни синглтонов с пользовательским состоянием.

**Типичные зависимости, исследовать и зафиксировать в `Cargo.lock`:** `tokio`, `tokio-util` (`CancellationToken`), `futures`, `serde`, `serde_json`, `schemars`/JSON-schema validation, `thiserror` и `anyhow` на границах, `reqwest`+TLS, WebSocket-клиент, `tracing`, `clap`, `ratatui`, `crossterm`, `unicode-segmentation`, `unicode-width`, `pulldown-cmark`/совместимый parser, `syntect` или tree-sitter для syntax, `toml_edit`, `rusqlite`, `rmcp` как кандидат официального MCP SDK, `teloxide` как кандидат Telegram. `git` CLI сохранить основным способом Git-effects. Не фиксировать будущие версии только по именам: проверить MSRV, Linux/Windows/macOS, API и транзитивные native deps. `ratatui::Viewport::Inline` и `Terminal::insert_before` рассмотреть для постоянного scrollback, но подтвердить PTY-тестами до утверждения UI-архитектуры.

**Владение и concurrency:** один `Runtime` хранит `Arc` сервисов, один `SessionActor` владеет записью сессии, `AgentRun` владеет независимым cancellation tree, модель и сеть живут в I/O tasks; TUI event loop один владеет буфером экрана. Между задачами передаются typed messages по bounded `mpsc`; CPU-heavy parsing/office/large diff выносятся в `spawn_blocking` или специальные worker threads с предельным количеством. Не ставить глобальный `Arc<Mutex<AppState>>` вокруг всех подсистем.

## 3. Программа совместимости: готовится до переписывания

### 3.1 Снимок контрактов (freeze)

Зафиксировать commit SHA и manifest не только исходников, но и зависимостей; хранить checksum golden fixtures. Для каждого внешнего действия записать: вход, нормализованный результат, порядок событий, side effects, файлы, exit code, cancellation point, error class, redacted diagnostics. Список 17 встроенных инструментов автоматически сверять с `_BUILTINS` в `bootstrap/tool_registry.py` (включая управляющий `finish`); внешние MCP инструменты тестировать отдельно.

**Корпуса:**
- Agent: обычный текст без инструментов, tool→`finish`, некорректный `finish`, reminder, valid/invalid tool calls, split JSON escaping/surrogates, confirmed inline read/grep, deferred tools, interruption, Retry, SSE errors, pending notifications, Stop hooks, no duplicate render.
- Provider: OpenAI-compatible, Anthropic, ChatGPT OAuth, обновление токена, SSE и WebSocket, multipart images, proxy, 429/401/5xx, stream gaps, router race/fallback, model discovery/usage. Ответы провайдеров записать через санкционированные, очищенные от секретов fixtures; **live tests запускать только вручную**.
- Tools: каждый action и аргумент, JSON Schema validation, пользовательские разрешения, разная допустимость в `agent/planning/swarm/scout/implement/verify`, shell background cancellation, path traversal, Patch corner cases, read PDF/XLSX/CSV/HTML/image, DOCX/PPTX, MCP/LSP lifecycle.
- State: настоящее **копирование** нескольких старых сессий, empty/corrupt/legacy configs, JSON с дополнительными полями, тема TOML с цепочкой `extend`, комментариями, подменой темы во время работы, миграции старых JSON; байтовые golden файлов и diff.
- UI: golden ANSI/terminal cell snapshots для текста, reasoning, tool statuses, diff, Git, context, Markdown+LaTeX, `finish`, `.data` directory, overlays, PTY interactions, resize 40/80/120/200, Unicode combining marks, emoji, pasted multiline, Ctrl+O/X/C, Tab, Enter, arrow actions.
- Subagents: serial, concurrent, failed wave, cancellation, exact `FINDINGS/CODE/IMPORTS`, role checks, shared vs isolated, worktree, merge, CAS handoff, retry after failure, no main continuation during delegated task.
- Telegram: unauthorized chat rejection, pool lock and switch, silent delivery, photos, callback edits, polls, background status, task cancellation, optional authorized X11 controls.

### 3.2 Differential runner

1. Подготовить **одинаковые redacted fixtures и fake clock/seed**. Python-Necli исполняется в своей копии тестового `NECLI_HOME`, Rust-Necli в другой. Не подключать оба к реальному пулу Telegram или одному пользовательскому session database.
2. Ввести строгий replayable provider transport, fake tool executor, fake files, deterministic scheduler для сравнения **последовательности доменных событий**, а не только финального текста. Сравнивать имена инструментов, аргументы, разрешения, tool result IDs, stop reasons, counters.
3. Отдельно сравнивать **содержимое файлов и side effects**; замаскировать только случайные ID, timestamps, непостоянные адреса, если это подтверждённо не часть контракта. Порядок parallel completions сравнивать по частичному порядку, не произвольным случайным индексам.
4. Дифф для JSON делать структурный; для TOML проверять структуру И сохранение исходного форматирования там, где есть операция редактирования; для OOXML — XML canonical diff/ZIP parts plus байтовую сохранность нетронутых частей.
5. Для каждого fixture — статус `PASS / FAIL / EXPECTED DIFFERENCE / NOT IMPLEMENTED`, владелец, evidence, git SHA, минимальный reproducer. `EXPECTED DIFFERENCE` разрешён только с явным reason и review, без общего `ignore`.

### 3.3 Глобальные критерии качества

- **Поведение:** 100% обязательных P0/P1 контрактов и не менее 100% записанного реестра функциональных сценариев. Никакие незакрытые изменения в security, permission, data loss, execution ordering, tool schemas не допускаются. Не считать тест с неподдержанным feature успешным.
- **Хранение:** любой тестовый архив `.data` открывается Rust, повторно открывается Python **после Rust read-only**; в write-path в течение переходного периода Python тоже читает без потери информации. `backup → atomic write → readback → fallback`, roundtrip и восстановление после kill -9.
- **Производительность:** отдельно cold startup, idle CPU/RSS, 1000 стрим-чанков, 100k Markdown, ввод 20k, 1000 session events, 100 subagent tool events, 100 параллельных задач на fake providers, 5000 file completions. Нельзя объявлять успех только по `cargo bench`: нужны реальные PTY и end-to-end профили.
- **Надёжность:** нет `unwrap`/`panic!` на недоверенном внешнем вводе, graceful shutdown на SIGINT, отсутствие дублированных финальных ответов/утечек задач, проверка `cargo clippy`, `cargo fmt`, `cargo test`, `cargo audit` и тестов архитектуры.

## 4. Подробные фазы переноса

Каждая фаза работает по правилу **SCOUT → IMPLEMENT → VERIFY**, плюс отдельная Rust/Python differential-проверка; после любой проваленной проверки возврат к последнему зелёному checkpoint. Зависимости фаз определяют порядок, но внутри независимых адаптеров возможна параллельная работа. Все точки переключения реализуются через composition root/feature flags, а не через `if python...` во всех модулях. В миграционном bridge строгая версия wire protocol, request ID, bounded queues, timeouts, process exit/error handling. Bridge только временный и удаляется перед `Rust-only`.

### Фаза 0 — заморозка эталона и матрица функций

**Источник:** весь `src/necli`, `_BUILTINS`, `COMMAND_DEFINITIONS`, `DOCS.md`, тестовые fixtures, фактические JSON/TOML layouts, packaged prompts.

**Работы:** инвентарь вызовов, пользовательских действий и их контрактов, базовые CPU/RSS/latency/PTY замеры и единый функциональный ledger. Для каждого режима/feature назначить владельца и группу тестов. Сохранить source `git rev-parse HEAD`, дату, hash of manifests; не путать свежие незакоммиченные модификации с эталоном. Зафиксировать end-user сценарии и security controls.

**Готово, когда:** нет неопознанных публичных команд и tools, значения по умолчанию и пути выписаны, golden corpus и repro harness запускаются. **Rollback:** нет воздействия на старую программу.

### Фаза 1 — Rust workspace, CI и совместимый launcher

**Исходники:** `cli.py`, `runtime.py`, `bootstrap/terminal_entry.py`, `bootstrap/process.py`.

**Работы:** каркас crates, minimal executable `necli`, clap help/errors, cross-platform flags; обёртка для сравнительных запусков `python|rust` через *отдельные* home-каталоги. Можно временно использовать Python subprocess adapter для ещё не перенесённых сервисов, но без implicit Python imports/embedded interpreter в финальной архитектуре. Взаимодействие только через typed JSONL с явным protocol version или на тестовом уровне через fixture, без привязки к Python object references.

**Готово, когда:** `cargo check/test/clippy/fmt`, повторяемые builds, корректные `--help`, `cli/run` аргументы и exit codes, нет мутирования пользовательского home. **Rollback:** вызывается старый `uv run necli`.

### Фаза 2 — модели, события, портовые контракты и ошибки

**Исходники:** `core/models/**`, `core/ports/**`, `core/json_parser.py`, `core/model_mapper.py`, `core/models/provider_messages.py`, `core/models/streaming.py`.

**Работы:** перенести structs/enums и serde внешние имена, необязательные и старые поля; `AgentEvent`, `ModelEvent`, `ToolCall`, `ToolResult`, `ToolPolicy`, `SessionSnapshot`, `Usage`, `ToolDescriptor`, `Mode`. Trait signatures отражают реальные зависимости. Разделить transport protobuf-like DTO и внутренние typed domain values; provenance source_call_id, response vs tool-result identities. Фактические сериализации сравнивать JSON golden snapshot. `Arc` использовать только для разделяемых immutable справочников; сессионное mutable state остаётся у владельца.

**Готово, когда:** все доменные формы сериализуются/десериализуются по golden fixtures, новые и старые поля корректно обрабатываются; в `necli-core` нет зависимостей на HTTP/UI/ФС. **Rollback:** нет IO.

### Фаза 3 — конфигурация, темы, состояние и миграции

**Исходники:** `infrastructure/configuration/**`, `infrastructure/persistence/**`, `application/sessions/**`, `application/memory/**`, `resources/bundle/**`.

**Работы:** `NECLI_HOME` priority, checkout-local `.data`, `~/.necli` для установленного бинарника; JSON configs и атомарная запись, file locks, permissions secrets, загрузка 30-дневной истории и cleanup/pins. `ui.toml` inheritance (один parent), validation, backward migration from ui.json и комментарии, themes/locales как assets. Session `history.json`, records, compression boundaries, retained results, notes, exports, subagent snapshots; копировать архив в memory-mapped/streaming reader лишь если файл большой, без произвольного обрезания. Телеграм SQLite схему не менять без отдельной миграции.

**Готово, когда:** N свежих и N legacy копий могут быть прочитаны и перезаписаны в тестовом home, checksum нетронутых файлов, успешная проверка rollback на Python, аварийная запись не портит файл; тема меняется без перезапуска. **Rollback:** backup и старый JSON/TOML формат, не включать необратимые миграции.

### Фаза 4 — модельные транспорты и нормализация стрима

**Исходники:** `infrastructure/providers/**`, `core/models/request.py`, `provider_messages.py`, `application/agent/stream_request.py`.

**Работы:** OpenAI-compatible Chat Completions; Anthropic Messages; ChatGPT OAuth/Responses (SSE и WebSocket), token refresh, `service_tier`, `reasoning.mode`, generation settings; keys rotation/balance, proxies, model catalog, discovery, usage; sequential и parallel routers с отменой проигравших. Разбирать chunks инкрементально, без склеивания больших буферов на каждый токен. Явно отделять retry transport from agent continuation. Не включать UI-зависимости.

**Готово, когда:** golden wire request и event trace идентичен Python для каждого поддержанного wire family, multipart/vision payloads читаются, EOF/retry/interruption закрывают сокеты, confirmed tool calls не повторяются. Один настоящий live smoke на добровольно предоставленных test credentials отдельно от CI. **Rollback:** router/provider selected из composition, Python по умолчанию.

### Фаза 5 — канонический ToolRegistry, policy и разрешения

**Исходники:** `infrastructure/tools/runtime/catalog.py`, `arg_validation.py`, `application/tools/**`, `application/permissions/**`, `infrastructure/configuration/permissions.py`, `bootstrap/tool_registry.py`.

**Работы:** описать все 17 built-ins как descriptors в одном registry, role+mode restrictions, JSON Schema validation/default/coercion and error mapping, user-disabled tools, process/session/permanent ask/allow/deny; hooks guards/timeout/stop checks; tool result expansion cache scoped per run. Не объединять инструмент `finish` с обычными work-tools при accounting.

**Готово, когда:** каждый `ToolDescriptor` и разрешённый набор tools по каждой mode/role соответствует Python, negative tests для bypass, один permission prompt и cancellation контур на всю систему. **Rollback:** feature flag на весь tool runner.

### Фаза 6 — встроенные инструменты, файловые форматы и IO

**Исходники:** `infrastructure/tools/{shell.py,tasks.py,finish.py,memory_tool.py,...}`, `tools/files/**`, `tools/web/**`, `tools/runtime/background.py`, `mcp_client.py`, `lsp_client.py`.

**Работы:** `read/grep/create_file/patch_file`, shell foreground/background, web_search/web_fetch, `memory/skill/plan/tasks/poll/expand_tool_result/finish`, MCP lifecycle + named dynamic tools, LSP diagnostics, image/PDF/CSV/XLSX/HTML extracts. Для больших выводов хранить bounded preview + full data by run-id. Shell command OS handling: Linux process groups и SIGKILL semantics, Windows CTRL_BREAK/process trees, no shell escapes from parsed arguments. `grep` и markdown previews сохраняют точные диапазоны, сохраняя line-ending/encoding.

**Готово, когда:** offline fixtures всех built-ins, document-read fixtures, permission checks, cancellation, stdout/stderr, path traversal, MCP reconnect, child process orphan tests. Любой failure возвращает валидный tool error без несанкционированной записи. **Rollback:** адаптеры Rust меняются поштучно только при full green с единым registry.

### Фаза 7 — общий агентский цикл и основная бизнес-логика

**Исходники:** `application/agent/**`, `application/conversation.py`, `application/model_*`, `application/context_pruner.py`, `application/autoprune_policy.py`.

**Работы:** перенести `ModelToolLoop` и `AgentEngine`, session-owned `AgentRun`, сообщения и native-call stream, интерактивные события. В виде state machine: `AwaitModel → CollectModelEvent → ExecuteInlineConfirmed → ExecuteDeferred → EvaluateStop → Finish/Waiting/Cancelled`; отделить run-scoped `ApiSession`, tool cache, event sink, current UI projection. Provisional `finish` видим при стриминге, но только валидированный результат закрывает ход; при ошибке Stop hook provisional ответ не становится подтверждённым. Timeout, retry/backpressure, autoprune, compression, usage, helper/image route внутри используемых application services. Не разрешать новые модельные запросы, пока ожидается делегированная работа.

**Готово, когда:** differential trace main `finish`, tool batches, native previews with UTF-8 escapes, model stop, cancellation, usage, auto-compression passes; ни один результат инструмента не дублируется в сессии, replay не исполняет side effects повторно. **Rollback:** запуск старого агента, а не перевод середины незавершённого run между движками.

### Фаза 8 — первый полноценный интерфейс: headless

**Исходники:** `interfaces/headless/**`, `bootstrap/terminal_root.py`, `headless/command.py`.

**Работы:** команда `necli run` без терминальных UI-зависимостей; stdin + positional prompt, `--base-url/--key/--api/--model`, `--json`, `--full-json`, `--quiet`, `--timeout`, `--allow-all`, model overrides, error output, deterministic JSON event order, minimal resources. Проверка pipe, SIGPIPE, graceful shutdown, stdout только content, stderr только progress.

**Готово, когда:** локальный fake provider выполняет end-to-end Rust `run` (без Python процесса), CLI flags/output matches, fake tools и сессии работают. Первое **реальное полезное Rust-Necli**. **Rollback:** `uv run necli run`.

### Фаза 9 — скиллы, память, планы, mentor и вспомогательные workflows

**Исходники:** `application/{skills,memory,presets,prompts,planning,insights,maintenance}`, `interfaces/cli/commands/mentor*`, `resources/prompts/*`.

**Работы:** prompts 1:1, role / user instructions, skill activation, project AGENTS.md, session compression/reflect/insights, plan state/actions and persistence, mentor external review/repair rounds with max-round guard; separate helper model routing without changing main conversation policy. Не изменять prompt templates во время parity migration.

**Готово, когда:** актуальные prompts+token budgets parity, `mentor` review and repair, plans and memory preserved across restarts, all user skill and role hooks available. **Rollback:** Python frontend/runner feature selection.

### Фаза 10 — субагенты, swarm, background delegation и изолированные Git worktrees

**Исходники:** `application/agent/subagents/**`, `application/agent/subagent_api.py`, `infrastructure/workspace/**`, `infrastructure/subagents/**`, `tools/subagent.py`, `tools/tasks.py`.

**Работы:** `scout/implement/verify/automatic merge`, prompts+permissions per role, separate model conversations, DAG wave scheduling, `max_concurrency`, failures, time budgets, cancellation tree, activity display, subagent tool effects accounting. `swarm` phases and dependency forwarding, each implement paired with verify, source range `path - N:M` injection and read permission. `isolate=true` provisions worktrees, integration and independent verification, CAS handoff, retained recovery. `isolate=false` writes current workdir with provenance but no fake isolation. Main agent automatically `waiting` on delegated subagent runs; completion notifications do not create extra model requests or wake early.

**Готово, когда:** fake-model stress run 100 tasks, no data race/cross-run state leakage, exact role policy and DAG ordering, cancellation stops child process/session, worktrees and merge handoffs behave identically; Git user checkout unchanged on failed merge. **Rollback:** retire entire run at boundary, never switch ownership of live tasks.

### Фаза 11 — низкоуровневый TUI, ввод и постоянный scrollback

**Исходники:** `interfaces/cli/ui/{shell,layout,output,text_layout,shell_keys,...}.py`, `ui/agent/{stream_blocks,stream_projection,render_store,replay}.py`.

**Работы:** один terminal actor. `crossterm` input/resize/clipboard events, `ratatui` widgets within **inline viewport** plus native scrollback above active area. Не использовать fullscreen alternate-screen как основной режим, поскольку Necli должен оставлять историю в scrollback. Выполненные Markdown-блоки однократно вставляются выше нижней live-зоны, динамический незавершённый блок заменяется до фиксации. Не print и одновременно draw одну и ту же строку. Внешние утилиты, ctrl keys, Unicode grapheme width и cursor mapping, bracketed paste, multiline, autosuggest, overlay focus, Ctrl+O, Ctrl+X, Tab modes, Enter/Space Git должны совпадать.

**Оптимизация:** state reducer `(AppState, Action) → State + Effects`, frame coalescing, bounded channel для model deltas; dirty rectangles/diffed cells; фиксированный frame budget; incremental Markdown parser и fragments, cached syntax by revision; cache normal input shape только при изменении текста/ширины, virtualization больших журналов; async history replay; нет `Path.resolve`/fs I/O при каждой отрисовке. UI event loop никогда не ждёт сеть/Git/zip/сериализацию.

**Готово, когда:** PTY тесты 8× UI режимов, silent background stream, корректный resize/scrollback, crash panic restore, 20k input и 100 subagents плавнее baseline при одинаковых fixtures; snapshot match по смысловым spans, цветовому theme и спецсимволам. **Rollback:** Python `cli` целиком, не смешивать два владельца терминала.

### Фаза 12 — все CLI-меню, slash-команды и визуальные сценарии

**Исходники:** `interfaces/cli/commands/**`, `interfaces/cli/commands/menus/**`, `resources/bundle/ui/**`, `resources/bundle/locales/**`.

**Работы:** все команды из `COMMAND_DEFINITIONS`, все overlays (`/git`, `/models`, `/api`, `/ui`, `/permissions`, `/mcp`, `/lsp`, `/lang`, `/skills`, `/agents`, `/memory`, `/stats`, `/sessions`, `/tasks`, `/mentor`, `/plan`, `/insights`, `/poke`, `/tg` и др.), status/work indicators, diff/patched/create/read/grep/live stream animations, markdown and syntax/code fences, mascot, notifications, focus, menu pagination, localized hints. Каталог slash-команд однажды объявляется как metadata, из него же строятся `/help` и автодополнение. Theme TOML parser поддерживает все настройки и отсутствие hardcode UI, как в Python.

**Готово, когда:** каждая команда имеет smoke и golden кадр, UI theme reload/legacy migrate работает, Ctrl+O/C/X/P/V/Enter/Space имеют те же semantics, отсутствие потерянных пустых строк в create, scrollback корректно после long burst, нет потерянных очередных static blocks. **Rollback:** Python `cli` целиком.

### Фаза 13 — Telegram, пул ботов и удалённый desktop

**Исходники:** `interfaces/telegram/**`, `infrastructure/desktop.py`, `application/telegram_pool.py`, `infrastructure/persistence/telegram_pool.py`.

**Работы:** общий event sink/transcript и session actor с CLI, авторизованные chat IDs, длинный polling, callback actions, keyboards, photos and attachments, `/start/new/status/plan/stop/compress/settings/menu/mode/silent`, prompts/polls, model/routers, background and subagent views, pending callbacks, silent message buffering. SQLite pool и POSIX advisory locks должны быть бинарно совместимы с существующим Python process. Операции screenshot X11, mouse click, typing/key combos за отдельным строго авторизованным trait adapter. Обеспечить запрет двойного long poll одного токена и при crash/restart очищать ownership.

**Готово, когда:** локальный mock Telegram Bot API, live integration только на выделенном тестовом боте, pool race tests with 2 processes, unauthorized chat forbidden, X11 optional tests, сообщения не задваиваются и не теряются. **Rollback:** только один владелец конкретного Telegram token, атомарно stop one/start other.

### Фаза 14 — DOCX/PPTX и прочие сложные документы

**Исходники:** Python `infrastructure/documents/{docx,pptx}`, `tools/files/{docx_tool,pptx_tool,read}`, текущие `docx-engine-rs` и `pptx-engine-rs`.

**Работы:** не переписывать уже готовые на Rust части без причины; провести action-by-action матрицу `create/edit/inspect/help` DOCX и `create/edit/inspect/render/validate/help` PPTX, включая nested options, argument defaults/errors. Existing Rust engines могут быть присоединены как workspace dependencies через публичный library API; нынешний JSONL stdin/stdout использовать как временный bridge/CLI compatibility harness, а не обязаловку на каждую операцию в финальном процессе. Проверить невидимые OOXML features: styled runs, tables, fonts, headers/footers, footnotes, comments, tracked changes, charts and embedded workbooks, OMML math, bookmarks, sections, themes, protection, media/unknown ZIP entries, slide SVG/PNG, shapes, image transforms, validation.

**Готово, когда:** полный тестовый corpus Python vs Rust по каждому action, ZIP canonical validation, losslessness unknown parts, meaningful error parity, visual comparison images with stated tolerance. Существующий Rust тест на отдельные свойства OOXML НЕ закрывает автоматически всю функциональную матрицу. PDF/CSV/XLSX/image readers сравнивать отдельно, включая encrypted/malformed input.

### Фаза 15 — packaging, платформы, безопасность, эксплуатация

**Исходники:** `bootstrap/**`, `infrastructure/observability/**`, `infrastructure/configuration/data_cleanup.py`, `scripts/**`, README/DOCS/AGENTS.

**Работы:** release Rust binaries Linux x86_64/aarch64, Windows x64, macOS arm64/x64 в матрице поддержки; правильный config dir и resource locator для бинарника (отличается от source checkout!), immutable embedded bundle с optional seeded user files; atomics, file permissions, TLS/root CAs and proxies, keyboard handling, shutdown restore, diagnostics logs/traces, update/install/upgrade, release checksums, `NECLI_HOME` isolation, optional telemetry. `cargo audit`, dep licenses (PDF/Office libraries особенно), integration with external OS tools. Не объявлять Windows+Telegram POSIX-lock или X11 remote desktop кроссплатформенными, если таких возможностей и раньше не было.

**Готово, когда:** вся ОС-матрица проходит portable + OS-specific tests, clean install/upgrade/resume, no sensitive fields in diagnostics, no unhandled panic, clean shutdown and profile.

### Фаза 16 — финальная приёмка и смена бинарника

**Работы:** объявить freeze Python feature surface, запустить полный differential corpus, offline integrations, 24h soak с mock streams/jobs, эксперименты с failure injection, performance profiling, golden visual review. Двухэтапный запуск: alpha с явным `necli-rs`, затем beta на **копиях** пользовательских данных, и только после доказанной совместимости сделать `necli` Rust по умолчанию. В течение переходного периода сохранить работающий старый executable и backup скрипт. В открытых sessions нельзя незаметно менять backend mid-turn. Телеграм pool transfer одноразовый и с lock.

**Готово, когда:** все обязательные матрицы `PASS`, любой файл читается после roundtrip, `cargo test/clippy/fmt/audit`, PTY images и документы, сохранение данных и cancellation, подтверждение Python-free runtime. Удалять мосты Python только после подтверждённой Rust parity. Python исходники можно архивировать/перенести в separate `legacy` branch, не удалять для экономии на review прежде приёмки.

**Rollback:** остановить Rust, восстановить backup config только если версия письма менялась, выполнить old binary, не переисполнять уже записанные side effects, провести smoke восстановления и только потом продолжать работу. Release не считается успешным без проверенного rollback.

## 5. Карта зависимостей и порядок переключения

```text
[0 Freeze] → [1 Workspace] → [2 Core + contracts] → [3 State]
                       └───────────────────────┐
[2] → [4 Providers] → [5 Tool policy] → [6 Tools] → [7 Agent]
                                          │          │
                                  [9 Aux workflows] [8 Headless]
                                          │          │
                                          └────┬─────┘
                                               ↓
                              [10 Subagents / isolated Git]
                                    ↓             ↓
                        [11 TUI / scrollback]   [13 Telegram]
                                    ↓             │
                             [12 CLI menus]       │
                                    └─────┬───────┘
                                          ↓
                          [14 Docs full parity, all readers]
                                          ↓
                           [15 Packaging / platform]
                                          ↓
                              [16 Full cutover]
```

Фазы 3, 4 и оформление fixtures можно частично параллелить после Core; офисные движки можно независимо доводить на Rust в течение ранних фаз, но основной Necli считать завершённым только после интеграции. Совместимость на границах фиксирует API, не исходную форму реализации. После каждого этапа один интеграционный commit на русском с изменениями только этого этапа, regression summary и rollback path. Если два агента работают параллельно, они используют отдельные worktrees/файлы и сливаются после независимой VERIFY фазы.

## 6. Реалистичный план первых десяти дней

**Десять дней — агрессивное окно на фундамент и первый работоспособный срез, не честная гарантия переписывания 99,5 тысяч строк с полной функциональной эквивалентностью.** Даже параллельные LLM-агенты не отменяют интеграционные дефекты, проверку безопасности и редкие платформенные сценарии. Если первые этапы идут быстрее — ускорять следующие, а не пропускать gates.

| День | Цель | Результат, без которого следующий день не засчитывается |
|---|---|---|
| 1 | Freeze Python contracts, inventory, сохранение baseline CPU/RSS, тестовый home и дифференциальный harness | Все публичные инструменты, slash, modes и файлы включены в матрицу; baseline snapshot воспроизводится |
| 2 | Cargo workspace, `necli` binary, traits, serde DTO, errors, локальные fixtures | `cargo check/fmt/clippy/test`, стартующий headless skeleton, JSON roundtrip |
| 3 | Paths/settings/session compat + prompt bundles | Rust открывает старую копию сессии read-only, config/TOML/JSON defaults эквивалентны |
| 4 | Provider stream core + первый OpenAI-compatible fake provider | SSE/stream errors/tool deltas, no side effects, golden traces проходят |
| 5 | Provider adapter остальные форматы, OAuth/routers skeleton, credential storage | Fake Anthropic, ChatGPT и routers сравниваются; genuine OAuth остаётся закрытым gate до live проверки |
| 6 | Tool registry, policies, permission scope и essential read/grep/patch/shell | Same tool schemas/mode permissions; в тестовом репозитории не может выполниться запрещённая запись |
| 7 | Shared `ModelToolLoop`, tool results, confirmed inline calls и `finish` | Основной поток на fake provider заканчивается корректным `finish`, без повторной записи и tool execution |
| 8 | Первый headless вертикальный срез: prompt → model → tool → finish → saved session | Полный тестовый `necli run` Rust-only, deterministic `--json/full-json`, resume на тестовом home |
| 9 | Subagents DAG minimal + Rust terminal inline spike и сравнение rich/ratatui scrollback | Отдельные golden проверки scheduler; UI experiment прошёл хотя бы Linux PTY и resize |
| 10 | Интеграционный аудит, стабилизация core/transport/tools, документирование доказанных пробелов | Последний зелёный milestone tagged, regression suite, обновлённая матрица функций, краткий отчёт о рисках и следующем critical path |

Этот план **не исключает** прогресс по независимым Rust DOCX/PPTX и Telegram в отдельных ветках. Он запрещает объявлять общий релиз завершённым, если они ещё не проверены. Параллельные задачи с высокой связностью нельзя бездумно запускать одновременно: единые core DTO и API сначала стабилизируются, только затем масштабируется реализация.

### 6.1 Следующие итерации после 10-го дня

- Итерация B: полностью закрыть провайдеры и инструменты; shared agent с memory/skills/hooks/planning/compression, надёжный headless; критерий — feature parity по JSON и side effects.
- Итерация C: все subagent/swarm/worktree сценарии, background supervisor; критерий — стресс, cancellation, Git CAS, provenance.
- Итерация D: полноценный scrollback TUI и все команды/меню, mascot/clipboard/Unicode, перерисовка и replay; критерий — PTY golden и реальные производительные профили.
- Итерация E: Telegram pool + X11, документы и прочие formats, insights и cross-platform releases; критерий — platform/format/e2e parity.
- Итерация F: soak/canary, rollback drill, Rust-only/no-Python smoke, release cutover; критерий — матрица зелёная без незакрытых блокеров.

Сроки следующих итераций зависят от фактической полноты тестов и доступности внешних сервисов. Оценку в днях нужно пересчитать по результатам пилотного среза; нельзя честно обещать всё за оставшийся срок, не измерив скорость разработки и реальный процент покрытых функций.

## 7. Модульные gates перед переносом следующей границы

Для каждой задачи, включая мелкие изменения:

1. **SCOUT:** указаны конкретные Python-файлы/функции, инварианты, дисковые и сетевые контракты, edge cases, существующие tests и API зависимых модулей. Выдано `FINDINGS`, включая source ranges/ссылки.
2. **IMPLEMENT:** код в соответствующем Rust crate без скрытого вызова Python; unit tests и golden fixtures; сохранены Error semantics, source IDs, event order и side effects. Инструмент и UI должны сохранять все правила разрешений.
3. **VERIFY A (синтаксис):** `cargo fmt --check`, `cargo clippy -- -D warnings`, `cargo test` для конкретных crates, `cargo deny/audit` в security CI; никаких отключений проверок без evidence.
4. **VERIFY B (поведение):** deterministic differential runner, replay recorded provider chunks, test fixtures. Критические сценарии нет разрешённых «визуальных отличий», особенно при permissions/cancellation.
5. **VERIFY C (производительность):** одинаковая среда, cold и warm, пять-семь повторов, latency p50/p95/p99, CPU/RSS, худший кадр, event loop blocking, число перерисовок, количество аллокаций; сравнить с последним Python baseline.
6. **COMMIT:** короткое русское предложение, только файлы текущей задачи; рядом machine-readable proof (`manifest`, `results.json`, `samples`). Никакого `git add -A` в грязном репозитории. Один интеграционный commit после принятой VERIFY, не раньше.
7. **ROLLBACK GATE:** бинарный флаг можно выключить целиком; существующий пользовательский home не мигрируется на месте; версии schema и backup подтверждены.

Группы задач `SCOUT/IMPLEMENT/VERIFY` распределять через независимые worktrees, один merge owner. **Не редактировать одновременно одинаковые контрактные файлы `necli-core`**: их владение должно быть строго сериализовано. Субагент VERIFY должен проверять и фактическую исполненную работу, а не просто слова IMPLEMENT о прохождении тестов.

## 8. Самые опасные несовместимости и как их закрыть

| Риск | Почему он специфичен для Necli | Обязательная проверка |
|---|---|---|
| `finish` и provisional stream | Native-call аргумент начинает отображаться до подтверждения/Stop hook | Тесты split surrogate, invalid JSON, interrupt, stop hook reject, no duplicate print |
| Потеря tool-call ordering | Inline confirmed вызовы могут быть выполнены до конца SSE, но deferred tools ожидают финала | Проверки событий, отказа, retry-with-partial-call и tool-result IDs |
| `Arc/Mutex` поверх всех сервисов | Тормоза в UI и serialization из-за глобальной конкуренции за lock | Раздельные actors/queues, flamegraphs и блокировки под стрессом |
| Перерисовка TUI и scrollback | Fullscreen перерисует то, что раньше навсегда уходило в scrollback | Проверка `ratatui::Viewport::Inline`, static insert-once, Ctrl+O replay, resize в разных терминалах |
| OAuth + WebSocket | Нестандартный transport и протокол подписки отличается от обычного Responses API | Recorded frames, refresh, discovery, errors, network failure, live opt-in |
| Parallel routers | Проигравший provider может продолжать stream/token usage после выбора победителя | Cancellation, single winner, no mixed partials, correct charged child |
| Permission policy | UI, model advertised schema и worker role сами по себе не обеспечивают запрет исполнения | Tool runtime enforcement for malformed JSON, MCP, hooks, shell, worktree |
| Сохранённая сессия | Системные сообщения, компрессия и transcript replay используются повторно после рестарта | Cross-version roundtrip, replay never re-executes, preserve IDs and archived text |
| Git merge/worktree | Ошибка может записать результат в checkout пользователя или потерять recovery | Isolated Git E2E, CAS conflict, dirty check, no user checkout mutation |
| Telegram bot pool | Две версии могут одновременно читать один бот-токен, если мигрировать вживую | POSIX lock interoperability, atomic handoff, authorization and no duplicate delivery |
| Office ZIP части | Редактор может неявно уничтожить неизвестные элементы template | ZIP binary/semantic golden, unchanged parts check, visual PNG, page count |
| PDF/HTML/XLSX parsers | Rust-библиотеки не обязательно дают эквивалент Python-parsers | Golden corpus с таблицами, шрифтами, формулами, ссылками, пустыми листами |
| Старые TOML/JSON | `serde` может отбросить новые/unknown поля, `toml` может потерять комментарии | Preserve non-owned fields/formatting, defensive schema read, no irreversible edit |
| Платформенные пределы | Linux-only POSIX lock/X11 уже ограничены; Windows process trees отличаются | Separate platform matrix, explicitly preserve old limitations without inventing support |

## 9. Метрики и фактические условия приёмки

**Параметры производительности утверждаются после Phase 0**, но плановый бюджет для самой реализации:

| Сценарий | Состояние для сравнения | Ожидаемая качественная цель, подлежащая верификации |
|---|---|---|
| Idle terminal | Python 3.0 с текущими оптимизациями | Нет постоянной загрузки CPU без анимации/событий |
| Working stream + tools | 1000 делт на fake provider | Одинаковое число и порядок смысловых событий, redraw capped, без dropped events |
| 20k input + emoji | `prompt_toolkit` slow path | Текст/курсор редактируются на уровне visible viewport, UI не блокируется на десятки мс |
| `/tasks`, mentor, subagent history 100 events | Python после round-2 caching | Не замедлить уже оптимизированный Python на повторной странице; cold render отдельно |
| 100 fake subagents | Python DAG/permission+traces | Нет лишних модельных запросов и неожиданной сериализации, exact cancellation semantics |
| Archive resume 1000 событий | Python session reader + replay | Нет повторного tool execution и заметной блокировки input loop |
| Memory use | Python RSS at idle and under load | Буферы ограничены, нет линейного роста от просмотренных страниц, cache memory cap |

**Hard release blockers:** corrupt data; wrong tool permission; lost/double executed side effect; bot token read by two processes; invalid provider tool-call IDs; early agent resume; loss of unknown OOXML parts; failure to restore terminal; absent feature from mandatory matrix. Performance target не имеет права отменять correctness или security blocker.

## 10. Что категорически НЕ надо делать

- Переписывать 527 Python-файлов в 527 одноимённых Rust-модулей; переносить `dict[str, Any]` повсюду вместо typed domain.
- Заменять текущий `ModelToolLoop` тремя независимыми циклами для main/subagent/Telegram.
- Делать UI приоритетом раньше протокола events и headless backend: красивый экран со сломанными tool calls не считается Necli.
- Использовать обычный fullscreen TUI без настоящего терминального scrollback, поскольку это изменение базового UX Necli.
- Делать `spawn` на каждый SSE-токен, держать `Mutex` на render+network одновременно или при каждом кадре читать настройки с диска.
- Кэшировать данные без учета ширины, ревизии, темы, состояния prompt и отмены; Rust не спасает от неправильной invalidation.
- Вводить новый бинарный формат сессий посреди миграции без двустороннего reader/backup.
- Считать существующий `docx-engine-rs` или `pptx-engine-rs` автоматически полноценными заменами публичного `docx`/`pptx` tool.
- Подменять доказательства словами «модель проверила», списком зелёных mocks без golden и парой ручных сообщений.
- Удалять старый Python runtime и tools до зелёного финального чеклиста.

## 11. Контрольный чеклист Rust-only release

- [ ] 100% зарегистрированных built-ins, all native schemas, authorization/mode/role matrix
- [ ] OpenAI-compatible + Anthropic + ChatGPT OAuth SSE/WebSocket, models, proxies, routers, discovery, retry, usage/cost
- [ ] Core one-loop: `finish`, plain reply, inline/deferred, cancellations, pending/background, hooks, session projection
- [ ] Session & settings: legacy JSON/TOML, archive/replay/compression, memory, skills, prompts, agents, logs, exports, cleanup
- [ ] Full headless CLI flags, JSON/full-json, exit codes, stdin/TTY, stdout/stderr
- [ ] CLI every slash, keyboard shortcut, overlay, scrollback, Markdown/diff/syntax/colors, notifications and theme reload
- [ ] Subagents: SCOUT/IMPLEMENT/VERIFY, phased swarm, auto merge, task cap, isolated Git, independent verification
- [ ] Mentor/plan/autoprune/background monitoring/insights/poke/mascot equivalents
- [ ] Telegram full command surface, authorization, bot pool, silent mode, images, X11 desktop where supported
- [ ] DOCX/PPTX all public operations and advanced preserved parts; PDF/XLSX/image/HTML reading parity
- [ ] Linux/Windows/macOS target policy explicitly documented and tested, no regression on previously supported systems
- [ ] Golden/differential offline + PTY + recovery + soak + security, no critical unexplained deviations
- [ ] No Python interpreter/package needed during `necli` normal operation or to complete any advertised core feature
- [ ] Atomic upgrade/rollback tested on copies of real old data; original Python client remains available as emergency fallback

## 12. Итоговое архитектурное решение

**Сохраняем** доменную архитектуру, external schemas, prompts, user data, workflows, tool policy, фактическую семантику интерфейсов. **Переделываем** форму владения состоянием, модель событий, экраны, кэширование, сканирование, parsers, процессные контуры под Rust. **Используем** уже созданные нативные Office библиотеки только после exhaustive parity. **Не удаляем** исходный Python Necli до финального выпуска.

Маршрут: **Golden contracts → Core → Persistence → Transport → Tools → Agent → Headless → Subagents → TUI/menus → Telegram → Documents → Cutover**. Работоспособные вертикальные срезы и независимые gates после каждого шага важнее формального процента переписанных исходных файлов.
