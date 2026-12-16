from __future__ import annotations

import textwrap
from dataclasses import dataclass
from typing import TYPE_CHECKING

from necli.interfaces.cli.commands.registry import by_category, command_label, lookup
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlay import Overlay
from necli.interfaces.cli.ui.overlays import key_hints, paint, row, scroll_window, spacer
from necli.interfaces.shared.localization import Localization

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


@dataclass(frozen=True)
class HelpItem:
    """Store one titled explanation shown as a separate content block"""

    title: str
    body: str


@dataclass(frozen=True)
class HelpPage:
    """Store one help page and its ordered blocks"""

    title: str
    items: tuple[HelpItem, ...]


@dataclass(frozen=True)
class HelpSection:
    """Store one top-level help section and its pages"""

    name: str
    icon: str
    description: str
    pages: tuple[HelpPage, ...]


def _item(title: str, body: str) -> HelpItem:
    """Create one help block"""
    return HelpItem(title=title, body=body)


def _page(title: str, *items: HelpItem) -> HelpPage:
    """Create one help page"""
    return HelpPage(title=title, items=items)


def _command_description(name: str, *, localization: Localization) -> str:
    """Return a practical description for one registered command"""
    if localization.get_lang() == "ru":
        descriptions = {
            "/new": "Начать новый диалог с пустым контекстом и очистить экран и историю прокрутки терминала. Текущая сессия сохранится и останется доступной через /sessions",
            "/branch": "Создать отдельную копию текущего диалога. Подходит для эксперимента, который не должен менять дальнейшую историю исходной сессии",
            "/git": "Открыть просмотр изменений Git. Здесь можно выбрать файлы, посмотреть diff, создать коммит, убрать изменения в stash или выполнить reset. Ctrl+B скрывает или показывает дерево файлов. Режим diff берётся из /ui",
            "/sessions": "Открыть каталог с поиском по названиям сессий. Ctrl+A переключает проекты, Ctrl+P закрепляет, Ctrl+R переименовывает, двойное Ctrl+D удаляет. При очистке сессий старше 14 дней сохраняются закреплённые и 100 последних сессий",
            "/export": "Скопировать текущий диалог целиком в буфер обмена как Markdown с общим количеством токенов и оценочной стоимостью сессии, включая субагентов: сообщения, ответы ассистента с моделью, временем и токенами, итоги работы с моделью и статистикой, а также вызовы инструментов с их входными данными и выводом, включая результаты фоновых команд и субагентов: завершённые вызовы по времени окончания, вызовы без записанного результата — в конце",
            "/compress": "Сжать старую часть контекста для модели, не удаляя полную историю. Во время сохранения терминал принимает ввод, а агент ждёт",
            "/reflect": "Вывести полный промпт рефлексии в историю терминала и попросить модель найти полезные выводы из текущей сессии для AGENTS.md",
            "/mentor": "Включить режим наставника, выбрать его модель и автоматически проверять каждое завершённое задание до принятия результата",
            "/api": "Открыть полноэкранный каталог провайдеров с поиском и столбцами Base URL, ключей, моделей и баланса. При добавлении провайдера модели загружаются автоматически, если его сервер отдаёт список. Ключ можно ввести сразу или пропустить для сервера без авторизации. Настроить адрес, формат запросов, ключи, модели, стриминг и кэширование промпта или подключить ChatGPT OAuth",
            "/models": "Выбрать модель, закрепить её по Ctrl+P в группе Pinned без удаления из списка провайдера, обновить каталоги API или настроить роутеры с таймером, одновременными запросами или автоматическим выбором модели. Для последовательного роутера можно задать число кругов и паузу между ними",
            "/autoprune": "Настроить автоматическую экономию контекста: повторные чтения файлов, старые результаты инструментов и сжатие истории",
            "/proxy": "Открыть настройку общего прокси, сразу установить HTTP или SOCKS URL либо отключить прокси командой /proxy off",
            "/permissions": "Открыть полноэкранный список разрешений и настроить, какие действия инструментов разрешать, запрещать или подтверждать",
            "/sandbox": "Выбрать, какие папки доступны инструментам агента. Выбор сохраняется в настройках",
            "/tools": "Открыть полноэкранный список инструментов, которые можно включать и отключать нажатием Enter",
            "/plugin": "Открывается сразу, даже во время ответа агента. Установка плагинов из Git и локальных каталогов, маркетплейсы, включение, обновление и удаление. Space включает или отключает выбранный установленный плагин, Enter открывает его действия. Инструкции плагинов выполняются через очередь агента",
            "/skills": "Посмотреть и настроить пользовательские навыки. Можно создавать свои навыки и отключать ненужные",
            "/agents": "Системные и пользовательские роли: инструменты, модель и effort. Инструкции системных ролей защищены, пользовательские роли можно создавать, менять и удалять",
            "/ui": "Открыть компактную панель настроек темы, уведомлений, полных блоков и вида изменений файлов",
            "/keybinds": "Переназначить клавиши основного ввода с проверкой конфликтов и немедленным сохранением в config.json. Пустое значение восстанавливает стандартное сочетание, off отключает действие. Можно сбросить все сочетания. Клавиши меню не меняются",
            "/statusline": "Выбрать элементы строки статуса: провайдер, модель, баланс и лимиты, сообщения, токены и стоимость агентов, контекст, Git и очередь. Enter переключает и сохраняет элемент в ui.toml, предпросмотр над меню сразу показывает результат на фиктивных данных. Можно скрыть всю строку, сохранив отдельные настройки",
            "/plan": "Свернуть или развернуть панель текущего плана. Сами шаги и их состояния команда не меняет",
            "/help": "Открыть эту справку. Сначала выберите раздел, затем переключайте его страницы стрелками ← и →",
            "/poke": "Задать маскоту побочный вопрос вне истории диалога. Без вопроса показать подсказку",
            "/mcp": "Управление MCP-серверами stdio и HTTP",
            "/lsp": "Управление LSP-серверами",
            "/helpers": "Выбрать модели-хелперы и их задачи, настроить API-ключи Groq и SubQ",
            "/prompts": "Управление постоянными пользовательскими инструкциями модели",
            "/params": "Параметры генерации и таймауты",
            "/lang": "Выбор языка интерфейса",
            "/stats": "Открыть обзор расходов, контекста и использования токенов по агентам. Ходы и история оформлены как обзор, со сводкой и таблицей. Стрелки выбирают строку, p меняет период истории. Число после команды ограничивает историю последними N днями",
            "/insights": "Создать HTML-отчёт по сохранённым диалогам или открыть управление готовыми отчётами",
            "/copy": "Скопировать последние ответы ассистента в системный буфер обмена. Число после команды задаёт количество ответов",
            "/tg": "Настроить Telegram-бота, проверить подключение и включить или отключить управление текущей сессией через Telegram. Ожидающее сообщение можно удалить из очереди кнопкой «Отменить» в ответе бота. Команда /export в боте отправляет историю текущей сессии файлом Markdown",
        }
    else:
        descriptions = {
            "/new": "Start a clean conversation and clear the terminal screen and scrollback. The current session remains saved and can be reopened through /sessions",
            "/branch": "Create an independent copy of the current conversation before exploring a different direction",
            "/git": "Review Git changes, select files, inspect diffs, create a commit, stash changes, or run reset. Ctrl+B hides or shows the file tree. Diff layout follows /ui",
            "/sessions": "Search session titles in a full-screen catalog. Ctrl+A toggles projects, Ctrl+P pins, Ctrl+R renames, and pressing Ctrl+D twice deletes. Cleanup removes sessions older than 14 days except pinned sessions and the 100 most recent",
            "/export": "Copy the complete current conversation to the clipboard as Markdown with total tokens and estimated session cost, including subagents: messages, assistant replies with model, duration, and tokens, working summaries with model and statistics, plus tool calls with their inputs and outputs, including background command results and subagents: completed calls by completion time and calls without a recorded result at the end",
            "/compress": "Summarize old active context without deleting stored history. The terminal accepts input while the agent waits for the save",
            "/reflect": "Print the full reflection prompt to terminal scrollback, then analyze the current session and propose reusable project guidance for AGENTS.md",
            "/mentor": "Enable mentor mode, choose its model, and review every completed task automatically until accepted",
            "/api": "Open the full-screen provider catalog with search and separate Base URL, key-count, model-count, and balance columns to configure endpoints, API formats, credentials, models, streaming, prompt caching, and multiple ChatGPT OAuth accounts",
            "/models": "Select a model, pin or unpin it with Ctrl+P in the Pinned group with the provider ID after its label while keeping it under its provider, refresh API catalogs, or configure router timers, simultaneous requests or automatic model selection once per user turn. For sequential routers, set the number of rounds and the pause between them",
            "/autoprune": "Control repeated-read deduplication, old tool-result folding, context compaction, and history compression",
            "/proxy": "Open proxy settings, set an HTTP or SOCKS URL directly, or disable the proxy with /proxy off",
            "/permissions": "Open the full-screen permission list to choose which tool actions run automatically, are denied, or require confirmation",
            "/sandbox": "Choose which folders agent tools can access. The selection is saved in settings",
            "/tools": "Browse tools with configurable availability in a full-screen catalog and toggle them with Enter",
            "/plugin": "Opens immediately even during an active agent turn. Plugin instructions enter the sequential agent queue. Switch searchable Plugins and Marketplaces tabs with left/right arrows. Plugins show their marketplace and each tab has an add action below the list. Space enables or disables the selected installed plugin, while Enter opens its actions. Browse plugin descriptions and repository links before installing, with animated progress. Manage local or Git plugins, marketplaces, enablement, updates and removal",
            "/skills": "Browse and manage user skills or create your own instruction packages",
            "/agents": "Separate system and user roles with tools, model and effort settings. System instructions are protected, user roles support creation, editing and deletion",
            "/ui": "Open the compact settings panel to choose a theme and configure notifications, full blocks, and patch diffs",
            "/keybinds": "Remap input shortcuts with conflict validation and immediate persistence in config.json. Empty input restores the default, off disables an action, and reset restores all shortcuts. Menu keys stay unchanged",
            "/statusline": "Choose status-line elements: provider, model, balance and limits, messages, agent tokens and costs, context, Git, and queue. Enter toggles and saves each element in ui.toml, and the fictional preview above the menu updates immediately. Hide the whole line without resetting individual choices",
            "/plan": "Expand or collapse the current task-plan panel without changing its steps",
            "/help": "Open this help. Choose a section first, then move through its pages with Left and Right",
            "/poke": "Ask the mascot a side question outside the conversation history, or show a usage hint without a question",
            "/mcp": "Manage stdio and HTTP MCP servers",
            "/lsp": "Manage LSP servers",
            "/helpers": "Select helper models and action routes, or configure Groq and SubQ API keys",
            "/prompts": "Manage persistent user instructions for the model",
            "/params": "Configure generation parameters and timeouts",
            "/lang": "Choose the interface language",
            "/stats": "Open the responsive cost, context, and agent-usage overview. Turns and history share its summary and table layout. Use arrows to select rows and p to change the history period. Add a number to limit history to the latest N days",
            "/insights": "Generate an HTML report from saved conversations or manage existing reports",
            "/copy": "Copy recent assistant responses to the system clipboard. Add a number to choose how many",
            "/tg": "Configure a Telegram bot, test the connection, and enable or disable remote session control. Waiting messages can be removed from the queue using Cancel in the bot's reply. Use /export in the bot to download the current session history as a Markdown file",
        }

    # Keep the reference usable when a new command is registered before the
    # long-form help copy is written for that command.
    description = descriptions.get(name)
    if description is not None:
        return description
    definition = lookup(name=name)
    return localization.t(key=definition.desc_key) if definition is not None else name


def _command_pages(*, localization: Localization) -> tuple[HelpPage, ...]:
    """Build command reference pages from the current registry"""
    pages: list[HelpPage] = []

    for _category, label_key, commands in by_category():
        pages.append(
            _page(
                localization.t(key=label_key),
                *(
                    _item(
                        title=command_label(name=command.name),
                        body=_command_description(name=command.name, localization=localization),
                    )
                    for command in commands
                ),
            )
        )

    return tuple(pages)


def _russian_sections(*, localization: Localization) -> tuple[HelpSection, ...]:
    """Build practical Russian help content"""
    return (
        HelpSection(
            name="Команды",
            icon=current_ui_settings().get(key="menu_icons.plan"),
            description="Что делает каждая команда с / и когда её использовать",
            pages=_command_pages(localization=localization),
        ),
        HelpSection(
            name="Ввод и файлы",
            icon=current_ui_settings().get(key="menu_icons.keyboard"),
            description="Как писать сообщения, прикладывать файлы и работать во время ответа",
            pages=(
                _page(
                    "Сообщения",
                    _item(
                        "!command",
                        "Если ввод начинается с !, весь оставшийся текст выполняется как shell-команда в рабочей папке без модели и отправки в Telegram. Пробелы, кавычки, |, &&, &, перенаправления и переносы строк сохраняются. Команда запускается при отправке, даже если агент занят. Пустой ! ничего не делает. Команды сохраняются в истории ввода, но не в контексте модели. Каждый запуск независим: cd и переменные окружения не сохраняются между командами. Enter на строке задачи печатает текущий вывод, Ctrl+X останавливает процесс. Результат показывается блоком shell. Разрешения инструментов модели к прямым командам не применяются",
                    ),
                    _item(
                        "Настройка клавиш",
                        "Ниже указаны стандартные сочетания. /keybinds меняет клавиши основного ввода с немедленным сохранением. Клавиши меню и Esc не меняются",
                    ),
                    _item(
                        "Отправить или перенести строку",
                        "Enter отправляет сообщение. Esc+Enter добавляет новую строку. То же самое произойдёт, если поставить \\ в конце строки и нажать Enter",
                    ),
                    _item(
                        "Исправить уже поставленное в очередь",
                        "Нажмите ↑ на пустом поле. Последнее ожидающее сообщение вернётся в редактор, а остальные сохранят свой порядок",
                    ),
                    _item(
                        "Недавние команды",
                        "Стрелки вверх и вниз листают историю ввода вне подсказок и меню. В нижней рамке под полем ввода видна позиция и общее количество, например 13/100, считая от самой новой записи. При возврате к текущему черновику счётчик скрывается",
                    ),
                    _item(
                        "Писать, пока агент работает",
                        "Поле ввода не блокируется во время ответа. Сообщения ставятся в очередь, а команды быстрого доступа, включая /tools, выполняются сразу. Над вводом видны до четырёх ожидающих сообщений с номерами. Сообщения, отправленные во время ответа, и обычные команды, включая /compress, ждут окончательного завершения работы агента и всех фоновых задач и субагентов. Если отправить обычное сообщение уже во время ожидания фона, оно уйдёт агенту без ожидания старой очереди",
                    ),
                    _item(
                        "Очистить ввод или выйти",
                        "Ctrl+D стирает весь текст основного поля ввода. Если поле пустое, нажмите дважды для подтверждения выхода",
                    ),
                    _item(
                        "Остановить работу",
                        "В меню и редакторах Ctrl+C работает как Esc. Вне этих окон Ctrl+C останавливает задачу и не меняет поле ввода. Первое нажатие просит агента остановиться, повторное отменяет текущую работу жёстко и ждёт завершения очистки без автоматического выхода. Дальнейшие нажатия во время очистки игнорируются и не завершают программу. Если выбрана строка задачи или субагента, Ctrl+X останавливает выбранную задачу. При фокусе на поле ввода Ctrl+X вырезает весь его текст в системный буфер обмена. Если копирование не удалось, текст сохраняется. В окне подробностей задачи Ctrl+X останавливает эту задачу. Метки прерванных задач однократно добавляются в начало следующего сообщения пользователя для модели",
                    ),
                ),
                _page(
                    "Файлы в контексте",
                    _item(
                        "Передать конкретный файл",
                        'Напишите @ и начните вводить путь, выберите файл стрелками и нажмите Enter для вставки. Поддерживаются кириллица и абсолютные пути внутри проекта. Пути с пробелами заключайте в кавычки: @"мои заметки.txt"',
                    ),
                    _item(
                        "Передать только нужные строки",
                        "Укажите в сообщении, какие строки важны. Диапазоны после @пути не поддерживаются. Модель получает содержимое файла с пометкой, что перечитывать его не нужно. Большие файлы помечаются как неполные",
                    ),
                    _item(
                        "Передать каталог или весь проект",
                        "@src/ добавляет дерево каталога и содержимое подходящих файлов, а @all — весь проект. Для крупного проекта лучше передавать только нужные файлы",
                    ),
                    _item(
                        "Открыть подсказки вручную",
                        "Ctrl+Space показывает доступные slash-команды и пути к файлам",
                    ),
                ),
                _page(
                    "Буфер обмена и изображения",
                    _item(
                        "Вставить текст",
                        "Ctrl+V вставляет текст из системного буфера обмена. Вставка больше 5 000 символов всегда отображается компактным маркером, включая историю и автодополнение после перезапуска, но при отправке раскрывается полностью",
                    ),
                    _item(
                        "Вставить изображение",
                        "Ctrl+V или Ctrl+P сохраняет изображение из буфера и добавляет в сообщение маркер [imageN]. При отправке маркер заменяется самим изображением",
                    ),
                    _item(
                        "Если основная модель не принимает изображения",
                        "В настройках можно выбрать отдельную модель для изображений. В режиме fallback она используется только после ошибки основной модели, а в режиме обработки всех изображений — всегда",
                    ),
                    _item(
                        "Переключить подробность вывода",
                        "Ctrl+O переключает компактный и полный режимы истории, текущего рассуждения, ответа и предпросмотра инструментов, не сбрасывая вывод. Команды shell и пути файлов в ожидающих правках занимают по одной строке в обоих режимах. По умолчанию компактная история вмещает 100 000 символов фактического вывода, полная — 500 000. Скрытый текст и коды оформления не учитываются. Лимиты настраиваются через limits.compact_replay_chars и limits.expanded_replay_chars в ui.toml. Блоки остаются целыми, даже если последний блок не помещается в лимит. Сохранённая история и контекст модели не меняются. Slash-команды и их вывод видны только при запуске. Компактный предпросмотр результата инструмента ограничен 1 000 символов и показывает число скрытых строк. Настройка limits.compact_preview_chars применяется только к компактному предпросмотру. Если текущий вывод не помещается на экран, видны его последние строки, поле ввода и активные подсказки. Завершённые блоки целиком попадают в историю терминала",
                    ),
                ),
            ),
        ),
        HelpSection(
            name="Режимы работы",
            icon=current_ui_settings().get(key="menu_icons.modes"),
            description="Чем отличаются Agent, Planning, Swarm и планы задач",
            pages=(
                _page(
                    "Основные режимы",
                    _item(
                        "Agent — выполнить задачу",
                        "Используйте по умолчанию. В этом режиме модель может читать проект, менять файлы, запускать команды и проверять результат",
                    ),
                    _item(
                        "Planning — сначала разобраться",
                        "Используйте, когда сначала нужен план без изменений в проекте. Доступны чтение файлов, поиск и вопросы пользователю",
                    ),
                    _item(
                        "Swarm — Python-сценарии для нескольких работников",
                        "По умолчанию модель координирует работу через workflow. Напрямую отвечает на простые вопросы, уточняет объём задачи и делает точечные правки с очевидной проверкой. По пути или ID запускается актуальный скрипт из .necli/workflow/. В Agent вместо workflow доступен одиночный subagent",
                    ),
                    _item(
                        "Переключение",
                        "Tab циклически меняет режим. Новый режим применяется к следующему отправленному сообщению",
                    ),
                ),
                _page(
                    "План задачи",
                    _item(
                        "План задачи",
                        "Для многоэтапной работы агент ведёт список шагов с текущим статусом. /plan сворачивает или разворачивает эту панель, не удаляя сам план",
                    ),
                ),
            ),
        ),
        HelpSection(
            name="Инструменты",
            icon=current_ui_settings().get(key="menu_icons.commands"),
            description="Какие действия доступны агенту и как управлять доступом",
            pages=(
                _page(
                    "Проект и команды",
                    _item(
                        "read",
                        "Читает текстовые файлы и каталоги, а также PDF, изображения, таблицы, DOCX и PPTX. В блокнотах Jupyter (.ipynb) показывает исходный текст ячеек под заголовками Cell N: без результатов выполнения. offset задаёт число пропускаемых строк с нуля, limit — число возвращаемых строк полного содержимого или списка каталога. По умолчанию offset=0 и limit=1000. Номера строк в результате начинаются с 1. Выбранный диапазон передаётся агентам без вырезания середины",
                    ),
                    _item(
                        "grep",
                        "Ищет текст по регулярному выражению или выводит файлы по маске. Скрытые каталоги, зависимости и кэши исключаются автоматически",
                    ),
                    _item(
                        "patch_file и create_file",
                        "patch_file точечно заменяет найденные участки существующего файла. По умолчанию изменённые фрагменты в заменённых строках подчёркиваются в обеих раскладках. create_file создаёт новый файл или полностью перезаписывает существующий",
                    ),
                    _item(
                        "shell",
                        "Запускает команды в рабочем каталоге. Долгие сборки и тесты могут работать в фоне, а результат придёт отдельным уведомлением",
                    ),
                    _item("tasks", "Inspect background jobs and current-session subagent runs. Use include_finished for history or id for details. Use action: cancel with id to stop a job or run, optionally selecting a public 1-based worker_index"),
                ),
                _page(
                    "Интернет и документы",
                    _item(
                        "web_search и web_fetch",
                        "web_search находит свежие источники и показывает краткие результаты. web_fetch загружает полный текст выбранных страниц для проверки деталей",
                    ),
                    _item(
                        "docx",
                        "Создаёт, редактирует и показывает структуру документов Word. Настраивает таблицы и диаграммы. Принимает jsonPath при создании и сохраняет JSON рядом с документом через export_json",
                    ),
                    _item("pptx", "Создаёт, редактирует, изучает, отрисовывает и проверяет презентации PowerPoint. Поддерживает редактируемые диаграммы и таблицы, печатные страницы заметок, ссылки, альтернативный текст и переходы между слайдами. Принимает jsonPath при создании и сохраняет JSON рядом с презентацией через export_json. Экспорт PDF требует LibreOffice. Синтаксис — в скилле pptx-mastery"),
                    _item(
                        "poll",
                        "Shows questions in a framed card with a question counter. Use Up/Down to select options and Left/Right to browse questions while preserving selections. Enter confirms an answer. For multiple selections, mark options with Space and activate Continue. The poll finishes when every question has a confirmed answer",
                    ),
                ),
                _page(
                    "Доступ и интеграции",
                    _item(
                        "/tools",
                        "Показывает только инструменты, которые можно включить или отключить нажатием Enter. Отключённый инструмент модель вызвать не сможет",
                    ),
                    _item(
                        "/permissions",
                        "Позволяет разрешить, запретить или каждый раз подтверждать действия инструментов. Правило действует до конца сессии, до выхода из программы или постоянно. Сброс в ask возвращает подтверждение для выбранного инструмента, даже если включено «Разрешить всё»",
                    ),
                    _item(
                        "/sandbox",
                        "Открывает доступ ко всем папкам, только к текущей папке или к списку папок через точку с запятой. Ограничения действуют даже после подтверждения в /permissions. Для shell нужен Linux с Bubblewrap",
                    ),
                    _item(
                        "MCP",
                        "Подключает внешние инструменты через настроенные stdio-серверы. После подключения их функции появляются в общем списке инструментов",
                    ),
                ),
            ),
        ),
        HelpSection(
            name="Субагенты",
            icon=current_ui_settings().get(key="menu_icons.skill"),
            description="Когда делегировать работу и как устроены параллельные задачи",
            pages=(
                _page(
                    "Когда использовать",
                    _item(
                        "Большое исследование",
                        "Субагент полезен, когда нужно независимо изучить много файлов или проверить отдельную гипотезу, не раздувая основной контекст",
                    ),
                    _item(
                        "Несколько независимых частей",
                        "Параллельные задачи подходят только для областей, которые не меняют одни и те же файлы. Координатор собирает их результаты после завершения",
                    ),
                    _item(
                        "Последовательные этапы",
                        "Фазы выполняются по порядку, задачи внутри фазы могут идти параллельно. depends_on автоматически передаёт результаты указанных задач из предыдущих фаз",
                    ),
                    _item("Ответ по JSON Schema", "В Swarm задайте Task(schema=...), чтобы получить проверенное значение в result.output. Без схемы остаётся отчёт роли. Для verify со схемой скрипт сам оценивает ответ"),
                    _item(
                        "Как Swarm распределяет работу",
                        "До начала разработки координатор задаёт общие интерфейсы и распределяет независимые части параллельно. По умолчанию действуют модели ролей: scout выясняет недостающее, implement отвечает за изменения и локальные проверки, verify проверяет совместную работу частей. На доработку возвращаются только нерешённые пункты",
                    ),
                ),
                _page(
                    "Пресеты и изоляция",
                    _item("Независимая проверка", "В Swarm depends_on передаёт отчёт implement и критерии, а workspace_from — снимок файлов. В изоляции verify должен указать одни и те же реализации в обоих полях. Скрипт решает, что делать с verdict: pass или fail"),
                    _item(
                        "/agents",
                        "Разделяет защищённые системные и редактируемые пользовательские роли. Для каждой настраиваются инструменты, модель и effort. Пользовательские роли наследуют конвейер и формат ответа scout, implement или verify. Пара model=default и provider=default использует настройки роли, конкретные ID переопределяют модель. Поле effort задачи переопределяет effort роли, default не передаётся провайдеру. Настройки verify применяются и к интеграционной проверке",
                    ),
                    _item(
                        "Общий рабочий каталог",
                        "По умолчанию субагенты сразу пишут в текущие файлы. Поэтому параллельным задачам обязательно назначают непересекающиеся пути",
                    ),
                    _item(
                        "workflow.configure(isolate=True)",
                        "Создаёт отдельный Git-worktree для каждой задачи. Публикуются только реализации, выбранные через workflow.complete и прошедшие итоговую проверку. Рабочий checkout не меняется",
                    ),
                    _item(
                        "Панель выполнения",
                        "Панель показывает имя файла сценария без .py и ход выполнения. В ней можно остановить весь прогон или отдельного работника. После запуска workflow главный агент переходит в ожидание и продолжает работу после получения результата. В headless вызов ждёт завершения скрипта. При успехе агент получает только значение из return или summary при публикации. Полные отчёты сохраняются отдельно",
                    ),
                ),
            ),
        ),
        HelpSection(
            name="Сессии и контекст",
            icon=current_ui_settings().get(key="menu_icons.context"),
            description="Как сохраняются диалоги, ветки, токены и сжатие истории",
            pages=(
                _page(
                    "Сессии",
                    _item(
                        "/new",
                        "Начинает чистый диалог. Текущая история перед этим сохраняется автоматически и остаётся доступной через /sessions",
                    ),
                    _item(
                        "/sessions",
                        "Ищет по названиям диалогов и группирует их по закреплению и дате. Ctrl+A переключает проекты, Ctrl+P закрепляет, Ctrl+R переименовывает, двойное Ctrl+D удаляет",
                    ),
                    _item(
                        "/branch",
                        "Копирует текущую историю в новую независимую сессию. Используйте перед экспериментом, если хотите сохранить исходное направление разговора",
                    ),
                    _item(
                        "search_sessions",
                        "Search past saved messages across all projects with optional inclusive date_from and date_to in YYYY-MM-DD format using local message dates. Results include excerpts and archive paths, exclude the active session, and do not modify history",
                    ),
                    _item(
                        "Что сохраняется",
                        "В каталоге сессии хранятся сообщения, вызовы инструментов, количество токенов и стоимость. При открытии диалог снова показывается в терминале",
                    ),
                ),
                _page(
                    "Контекст модели",
                    _item(
                        "/compress",
                        "Заменяет старую часть активного контекста краткой выжимкой. Полная история на диске не удаляется и остаётся доступной для статистики и просмотра",
                    ),
                    _item(
                        "/autoprune",
                        "Управляет автоматической экономией контекста: не отправляет повторные чтения, сворачивает старые результаты инструментов и запускает LLM-сжатие по заданным порогам",
                    ),
                    _item(
                        "Когда сжимать",
                        "Сжатие полезно в длинном разговоре, когда близок лимит контекста или новая большая задача должна продолжить текущую сессию. Для несвязанной темы лучше /new",
                    ),
                ),
                _page(
                    "Статистика и экспорт",
                    _item(
                        "/stats",
                        "Адаптивный обзор расходов сессии, контекста, доли кэша и использования токенов по агентам. Ходы и история используют ту же рамку, сводку и выровненные таблицы, с подробностями выбранной строки внизу. Стрелки выбирают строку, p меняет период истории. Ввод показан без кэша, кэш указан отдельно. Число после команды ограничивает историю последними N днями",
                    ),
                    _item(
                        "/insights",
                        "Анализирует сохранённые диалоги выбранной моделью и создаёт самостоятельный HTML-отчёт с наблюдениями и рекомендациями",
                    ),
                    _item(
                        "/copy [N]",
                        "Копирует последние N ответов ассистента в системный буфер. Без числа копируется один последний ответ",
                    ),
                ),
            ),
        ),
        HelpSection(
            name="Настройка",
            icon=current_ui_settings().get(key="menu_icons.settings"),
            description="Провайдеры, модели, интерфейс и внешние подключения",
            pages=(
                _page(
                    "Провайдеры и модели",
                    _item(
                        "/api",
                        "Добавляет и редактирует API-провайдеры, их адреса, формат запросов, ключи и модели. Здесь же подключаются отдельные аккаунты ChatGPT через OAuth с переключением в /models",
                    ),
                    _item(
                        "Несколько API-ключей",
                        "Для одного провайдера можно хранить несколько ключей. У каждого настраиваются название, прокси, баланс и лимит RPM, а один ключ выбирается основным",
                    ),
                    _item(
                        "/models",
                        "Выбирает активную модель среди включённых провайдеров. Внизу списка можно одновременно обновить каталоги всех API-провайдеров с добавлением новых моделей или заменой списка, а также настроить роутеры с таймером ответа и последовательными, одновременными запросами или автоматическим выбором модели через helper либо отдельную модель решений с подсказкой выбора. Последовательный режим начинает с последнего рабочего маршрута. Число кругов и пауза между ними настраиваются в карточке роутера. По умолчанию — один круг и пауза 2 секунды, если есть следующий круг. Значение 0 отключает паузу. Модель переключается сразу, даже если агент работает. Незавершённый запрос без запущенных инструментов повторяется на новой модели, а результаты уже запущенных инструментов передаются ей в следующем запросе",
                    ),
                    _item(
                        "/proxy",
                        "Задаёт общий HTTP или SOCKS-прокси для API провайдеров и Telegram. Прокси отдельного ключа, если он указан, относится только к этому ключу",
                    ),
                ),
                _page(
                    "Общие настройки",
                    _item(
                        "/helpers, /params, /prompts",
                        "Выбор вспомогательных моделей, настройка ключей Groq и SubQ, параметры генерации и пользовательские инструкции. Выбранная модель, параметры и активная роль меняются только в текущем экземпляре и сохраняются как значения по умолчанию для новых запусков. Библиотека сохранённых ролей общая для одного каталога данных",
                    ),
                    _item(
                        "/lsp, /mcp",
                        "Enter включает и выключает сервер прямо в списке. Пробел отмечает серверы для нижней кнопки «Удалить выбранные». Круглые индикаторы показывают включённость без надписей «вкл/выкл» и квадратных отметок. Выбранные для удаления серверы отмечены галочкой справа. Названия строк выровнены. Автодиагностика, остановка и удаление LSP находятся в одной секции. В MCP добавление и удаление находятся в одной секции, кнопки «Переподключить всё» нет",
                    ),
                    _item(
                        "/ui, /keybinds, /lang",
                        "Темы, уведомления, блоки и вид изменений файлов находятся в /ui. /keybinds переназначает клавиши основного ввода без изменения клавиш меню. Enter переключает уведомления и вид изменений прямо в строке с текущим значением. Оба уровня выбора блоков оформлены компактными рамками. Enter сразу переключает и сохраняет блок без Space и отдельного подтверждения. Оформление редактируется в ui.toml. Язык меняется в /lang",
                    ),
                    _item(
                        "/statusline",
                        "Enter переключает видимость провайдера, модели, баланса и лимитов, сообщений, токенов и стоимости основного агента и субагентов, контекста, Git и сводки очереди. Настройки сохраняются в секции statusline файла ui.toml. Предпросмотр над меню использует фиктивные данные и обновляется сразу после каждого переключения. Десять сегментов индикатора контекста включаются на 0%, 5%, 10%, 15%, 30%, 50%, 65%, 80%, 90% и 100%. Первый виден даже при нулевом использовании, пять сегментов заполнены при 30%. Общий цвет заполненных сегментов зависит от их количества: половина бара жёлтая, полный бар красный. Между порогами цвет не меняется. Все включённые секции видны даже в пустой сессии. На узком терминале предпросмотр переносится, а не скрывает секции. За пределами меню отображаются настоящие данные. Для роутера показываются лимиты только того аккаунта, который последним ответил через него в текущем чате. Отключение всей строки сохраняет выбор отдельных элементов. Скрытые элементы не возвращаются при уменьшении ширины терминала. Уведомления и управление очередью остаются доступны",
                    ),
                    _item(
                        "/poke, /insights",
                        "Вопросы маскоту, создание и управление отчётами Insights",
                    ),
                ),
                _page(
                    "Внешний вид и Telegram",
                    _item(
                        "/ui",
                        "Выбирает встроенную или пользовательскую тему без перезапуска, меняя extend в ui.toml. У трёх встроенных тем (necli, moss-paper и observatory) есть светлый и тёмный варианты. Пользовательские TOML-файлы из папки themes рядом с ui.toml обнаруживаются при открытии меню и отображаются как themes/имя. Цвета, символы и остальные параметры оформления редактируются вручную в TOML-секциях. Палитра задаётся в colors, стили Markdown — в markdown_styles, а оформление кода — в styles.inline_code и syntax. В подменю «Отображение diff» можно отдельно переключить раскладку и подчёркивание изменений в патчах. Подчёркивание не меняет цвет текста. Правый отступ блоков Create и Patch задаётся через spacing.file_preview_right_margin. Личные переопределения сохраняются при смене темы",
                    ),
                    _item(
                        "/tg",
                        "Настраивает Telegram-бота и chat ID, проверяет соединение и включает мост. При каждом подключении сообщения и нажатия кнопок за время отключения отбрасываются. После подключения события текущей сессии зеркалируются в Telegram. Бот сообщает о запуске и штатной остановке агента на выбранном языке. Фото, отправленные как фото, агент получает как изображения. Файлы, включая изображения, отправленные как документы, сохраняются в папку attachments сессии и передаются агенту по пути. Голосовые сообщения расшифровываются через Groq. Попросите агента из терминала или чата отправить файл в Telegram без отдельного подтверждения",
                    ),
                    _item(
                        "Telegram как удалённый интерфейс",
                        "Из Telegram можно отправлять сообщения, менять модель и режим, останавливать работу и следить за фоновыми задачами и субагентами. Статус и настройки не ждут очереди ответов. В паузе workflow модель меняется сразу. Во время активного хода бот подтверждает выбор и применяет его после завершения или паузы без остановки задачи. Кнопка «Прервать» останавливает активный ход или ожидающий workflow. Если клиент разделил длинное задание, бот собирает части в одну задачу и закрепляет карточку-превью. Откройте «Настройки» в боте: там объясняется, для чего нужен каждый раздел и с чего начать. Кнопка «Сессии» открывает каталог рабочей папки с поиском по названию и дате, закреплением и статистикой сессий. При продолжении бот показывает до пяти превью задач в формате живого статуса с нумерацией вызовов инструментов, каждое с финальным ответом",
                    ),
                    _item(
                        "Фоновые запуски в превью задачи Telegram",
                        "В любом режиме, включая тихий, запуски workflow, субагентов и фоновых команд появляются под превью задачи: одна кнопка в ряду, до трёх запусков на странице. Кнопки переключают содержимое того же сообщения. В workflow откройте работника по номеру и вернитесь к списку через «Сводка». Первая кнопка в деталях возвращает к превью задачи. После завершения открытая карточка показывает итог и остаётся на экране, пока вы не вернётесь к превью задачи",
                    ),
                    _item(
                        "HTTP-сервер",
                        "Команда serve запускает отдельный HTTP API на 127.0.0.1:8080. GET /health проверяет доступность. POST /run принимает JSON с prompt и необязательным stream для SSE. Каждый запрос начинает отдельный диалог. --token или NECLI_SERVE_TOKEN включает Bearer-авторизацию, обязательную вне loopback. Действия с подтверждением запрещены, если их не разрешают сохранённые правила или --allow-all",
                    ),
                ),
            ),
        ),
    )


def _english_sections(*, localization: Localization) -> tuple[HelpSection, ...]:
    """Build practical English help content"""
    return (
        HelpSection(
            name="Commands",
            icon=current_ui_settings().get(key="menu_icons.plan"),
            description="What each / command does and when to use it",
            pages=_command_pages(localization=localization),
        ),
        HelpSection(
            name="Input and files",
            icon=current_ui_settings().get(key="menu_icons.keyboard"),
            description="Messages, project files, clipboard content, and the queue",
            pages=(
                _page(
                    "Messages and files",
                    _item(
                        "!command",
                        "Start input with ! to run all remaining text as a shell command in the workspace without calling the model or mirroring it to Telegram. Spaces, quotes, |, &&, &, redirections, and newlines retain their shell meaning. Submission starts execution immediately even while the agent is busy. A bare ! does nothing. Commands stay in input history, not model context. Each process is independent: cd and environment changes do not persist across submissions. Enter on the task row opens the live output menu, Ctrl+X stops the process. Final output uses a shell block. Model-tool permissions do not apply to direct commands",
                    ),
                    _item("Custom shortcuts", "The shortcuts below are defaults. Change main-input keys through /keybinds with immediate persistence. Menu keys and Escape stay unchanged"),
                    _item("Send or add a line", "Enter sends the message. Esc+Enter or a trailing backslash inserts a newline without sending"),
                    _item("Keep typing during a run", "New messages and non-immediate commands enter the queue while the current response continues. Immediate commands, including /tools, open without waiting. Numbered message previews appear above the input. Messages submitted during a response and ordinary commands such as /compress stay queued until the agent finishes and no background jobs or subagents remain. New messages submitted during a background pause go to the agent without waiting for the earlier queue"),
                    _item("Edit a queued message", "Press Up on an empty input field to bring the newest waiting message back into the editor"),
                    _item("Recent commands", "Up and Down browse input history outside completions and overlays. The lower frame beneath the input shows position/total, such as 13/100, counting from the newest entry. Returning to the current draft hides the counter"),
                    _item("Stop work", "In menus and editors, Ctrl+C works like Esc. Outside overlays, it interrupts work without changing input. Press again to force cancellation and wait for cleanup without an automatic exit. Further presses during cleanup are ignored and never force process exit. In task detail overlays, Ctrl+X cancels the displayed task without waking the main agent. One-time interruption markers are prepended to the next user message sent to the model"),
                    _item("Attach project context", 'Use @path for a file or directory, including Unicode names and absolute paths inside the project. Quote spaces as @"my notes.txt". @all attaches the project. Tell the model which lines matter in your message. Included contents are labeled so the model can use them without rereading. Large files are marked as partial. Ctrl+Space opens completion, arrows select a path, and Enter inserts it'),
                ),
                _page(
                    "Clipboard and output",
                    _item("Clear input or exit", "Ctrl+D clears all text in the main input. When it is empty, press twice to confirm exit"),
                    _item("Cut input", "Ctrl+X cancels the selected task or subagent when a task row has focus. When an input field has focus, it cuts the entire field to the system clipboard. If copying fails, the input is preserved"),
                    _item("Paste text", "Ctrl+V reads text from the system clipboard. Pastes above 5,000 characters stay compact in recalled history and history suggestions after restart but are expanded when sent"),
                    _item("Paste an image", "Ctrl+V or Ctrl+P stores the clipboard image and inserts an [imageN] marker that sends the actual image to the model"),
                    _item("Image fallback", "Configure an image model to describe photos after the first failed main-model request, including photos restored from history. Successful requests keep the original photos in history. The all-images mode describes new photos before the main request"),
                    _item("Compact or full output", "Ctrl+O toggles compact or expanded history, live reasoning, the active answer block and streamed tool previews without resetting live output. Live shell commands and pending patch paths stay on one line in both modes. The default replay budgets are 100,000 rendered characters in compact mode and 500,000 in expanded mode, excluding hidden text and ANSI sequences. Configure limits.compact_replay_chars and limits.expanded_replay_chars in ui.toml. Blocks remain whole, including a newest block that exceeds the budget. Saved history and model context are unchanged. Slash commands and their output are shown only when executed, not during replay. Compact tool results also stop at 1,000 visible characters. Both line and character limits show the number of hidden lines, combining omitted wrapped preview rows and lines already hidden by the per-tool limit without changing saved results or model-visible data. Configure limits.compact_preview_chars in ui.toml. Expanded tool blocks bypass the preview limit. Oversized live output shows its newest rendered rows while keeping input and active completions visible. Completed blocks are printed in full to terminal history"),
                ),
            ),
        ),
        HelpSection(
            name="Working modes",
            icon=current_ui_settings().get(key="menu_icons.modes"),
            description="Agent, Planning, Swarm, and task plans",
            pages=(
                _page(
                    "Modes",
                    _item("Agent", "The default mode for inspecting the project, changing files, running commands, and checking the result"),
                    _item("Planning", "A read-only mode for investigation and planning before any project changes are made"),
                    _item("Swarm", "The coordinator uses workflows by default. Simple questions, scoping and localized edits with an obvious check can be handled directly. A path or ID runs the current script in .necli/workflow/. Identical runs reuse successful tasks, including from interrupted runs. Editing the script resets reuse. Keep the script deterministic: random generators are not allowed"),
                    _item("Switch modes", "Tab cycles through modes and applies the selected mode to the next submitted message"),
                ),
                _page(
                    "Task plans",
                    _item("Task plan", "Multi-step work can maintain a checklist with statuses. /plan only expands or collapses its live panel"),
                ),
            ),
        ),
        HelpSection(
            name="Tools",
            icon=current_ui_settings().get(key="menu_icons.commands"),
            description="Project actions, web access, documents, and permissions",
            pages=(
                _page(
                    "Project tools",
                    _item("read and grep", "Read supported files and sorted directories with a zero-based offset counting skipped lines and a limit counting returned lines. Unknown file formats return an error listing supported formats. Jupyter notebooks (.ipynb) show cell sources under Cell N: headings without execution outputs. Defaults are offset=0 and limit=1000, while output line numbers start at 1. Preserve the entire selected range for main agents and subagents. Search project text and paths without scanning dependencies and caches"),
                    _item("patch_file and create_file", "Apply exact edits to an existing file or create and fully overwrite a file. By default, patch previews underline changed fragments within replacement lines in both layouts"),
                    _item("shell", "Run commands in the working directory using Bash on POSIX and PowerShell on Windows, with UTF-8 input/output and background execution for long builds and test suites"),
                    _item("tasks", "Inspect background jobs and current-session subagent runs. Use include_finished for history or id for details. Use action: cancel with id to stop a job or run, optionally selecting a public 1-based worker_index"),
                    _item("expand_tool_result", "Retrieve the complete text of a result that was shortened to protect the active context"),
                ),
                _page(
                    "Web, office, and access",
                    _item("Web", "Search for current sources or fetch specific pages"),
                    _item("DOCX", "Create, edit, and inspect Word documents. Customize tables and charts. Pass jsonPath to create from JSON or use export_json to save JSON next to the document"),
                    _item("PPTX", "Create, edit, inspect, render, and validate PowerPoint presentations with editable charts and tables, printable speaker notes, links, alternative text, and slide transitions. Pass jsonPath to create from JSON or use export_json to save JSON next to the presentation. PDF export requires LibreOffice. See the pptx-mastery skill for syntax"),
                    _item("poll", "Shows questions in a framed card with a question counter. Use Up/Down to select options and Left/Right to browse questions while preserving selections. Enter confirms an answer. For multiple selections, mark options with Space and activate Continue. The poll finishes when every question has a confirmed answer"),
                    _item("/tools", "Only tools with configurable availability are listed. Toggle the selected tool with Enter. A disabled tool cannot be called by the model"),
                    _item("/permissions", "Choose which tools run automatically, are denied, or require confirmation for the session, process, or permanently. Resetting one tool to ask restores confirmation even after Allow all. Excludes finish, compress_history and poll, which need no permission checks"),
                    _item("/sandbox", "Allow all folders, only the current folder, or a semicolon-separated list. Permission grants cannot override this limit. Restricted shell requires Linux with Bubblewrap"),
                ),
            ),
        ),
        HelpSection(
            name="Subagents",
            icon=current_ui_settings().get(key="menu_icons.skill"),
            description="Delegation, parallel work, phases, presets, and isolation",
            pages=(
                _page(
                    "Delegation",
                    _item("How Swarm divides work", "Before implementation the coordinator defines shared interfaces and assigns independent parts in parallel. Tasks use configured role models by default. Scouts find missing facts, implementers make and check changes, and a verifier tests the combined behavior. Only unresolved findings go back to their owners"),
                    _item("Parallel tasks", "Each run supports up to 100 tasks with at most 30 running simultaneously. subagent.max_concurrency defaults to 30 and can lower this cap. Tasks in the same wave must own different files because they write directly to the shared working directory by default"),
                    _item("Phases and dependencies", "Phases run in order. depends_on transfers reports and criteria from earlier phases. workspace_from inherits committed files. In isolation, verify must list the same implementations in both fields"),
                    _item("Scout limits", "Scout stays within the assigned scope. Tools remain available without a cumulative call cap. Repeated identical calls are rejected, and a scout that repeatedly makes no new executable calls is stopped. Wall-clock and context budgets still apply"),
                    _item("Final answers", "Workers use their role's report unless a Swarm task supplies Task(schema=...). The validated JSON value is returned in result.output. With a schema, the script interprets verify output itself"),
                    _item("Research progress", "Workers have no research-call limit or research-progress stop condition. Only scouts receive reminders to return findings. Implement, verify and merge receive no progress reminders. Wall-clock and context budgets still apply"),
                    _item("Tool protocol", "For standard role reports, textual XML tool calls and JSON batch envelopes are stopped before their arguments enter worker output. Workers receive up to two native-call corrections, then fail with a protocol error"),
                    _item("Independent verification", "Without a custom schema, Swarm verify returns pass or fail independently of execution status. Python decides whether to retry, stop or continue. A separate review gates isolated publication"),
                    _item("Presets", "/agents separates protected system roles from editable user roles. Configure tools, default model and effort for each role. Role models use the searchable /models catalog with pinning and a default routing option. User roles inherit a scout, implement or verify pipeline and answer contract. Use model=default and provider=default for role routing, or concrete IDs to override it. Task effort overrides role effort. Default effort is omitted from provider requests. Verify settings also apply to integration review"),
                ),
                _page(
                    "Isolation and progress",
                    _item("workflow.configure(isolate=True)", "Use a separate Git worktree for each task. Return workflow.complete with selected implementation results to publish only those changes after final review"),
                    _item("Shared mode", "Without isolation, completed edits already exist in the current working directory and must not overlap"),
                    _item("Live panel", "Phase and label names identify each task and let you inspect waiting, active, and completed work. Invalid arguments appear on the second line of the tool block"),
                    _item("Workflow reports", "On success the agent receives only the script's return value or publication summary. Full reports are archived separately. Live progress shows the source filename without .py and lets you cancel the workflow or individual workers"),
                    _item("Automatic waiting", "Interactive Agent and Swarm pause the main agent while delegation runs. New messages submitted during the pause go to the agent without stopping background work or releasing the earlier queue. Headless workflows wait for the final result in the tool call"),
                ),
            ),
        ),
        HelpSection(
            name="Sessions and context",
            icon=current_ui_settings().get(key="menu_icons.context"),
            description="Saved conversations, branches, compression, and usage",
            pages=(
                _page(
                    "Sessions",
                    _item("/new", "Start a clean conversation while preserving the current session on disk"),
                    _item("/sessions", "Search session titles and browse pinned and date sections. Ctrl+A toggles projects, Ctrl+P pins, Ctrl+R renames, and pressing Ctrl+D twice deletes. Large histories offer tail, full replay or no display before loading messages, without changing model context"),
                    _item("search_sessions", "Search past saved messages across all projects with optional inclusive date_from and date_to in YYYY-MM-DD format using local message dates. Results include excerpts and archive paths, exclude the active session, and do not modify history"),
                    _item("/branch", "Create an independent copy of the current conversation before exploring another direction"),
                    _item("/compress", "Replace old active model context with a summary while preserving the complete stored history"),
                ),
                _page(
                    "Context and reports",
                    _item("/autoprune", "Configure repeated-read deduplication, old tool-result folding, context compaction, and model-based history compression"),
                    _item("/stats", "View the responsive overview of session cost, context, cache share and agent usage. Turns and history share its frame, summary and aligned tables, with selected-row details below. Use arrows to select rows and p to change the history period. Input excludes cache reads shown separately. Add a number to limit history to the latest N days"),
                    _item("/insights", "Analyze stored conversations and generate a standalone HTML report"),
                    _item("/copy [N]", "Copy the latest N assistant responses to the system clipboard"),
                ),
            ),
        ),
        HelpSection(
            name="Settings",
            icon=current_ui_settings().get(key="menu_icons.settings"),
            description="Providers, models, interface options, and integrations",
            pages=(
                _page(
                    "Providers and models",
                    _item("/api", "Manage provider endpoints, API formats, credentials, models, streaming, prompt caching, and separate ChatGPT OAuth accounts selectable in /models. Adding a provider imports available models automatically. Enter its API key or skip it for an endpoint that does not require authentication"),
                    _item("Multiple credentials", "Give each credential a name, proxy, balance, and RPM limit, then choose the primary credential"),
                    _item("/models", "Select the active model, refresh API catalogs, and configure routers with response timers, sequential or simultaneous requests, or automatic selection using a helper or separate decision model with optional routing guidance. Sequential mode starts with the last working route. Set the maximum number of passes and the pause between them in the router details. The defaults are one pass and a two-second pause if another pass remains. Set the pause to 0 to skip it. The selection takes effect immediately, even during an active turn. An unfinished request without started tools restarts on the new model. Results from tools that already started are sent to the new model in the next request"),
                    _item("/proxy", "Set the global HTTP or SOCKS proxy for provider and Telegram API requests"),
                ),
                _page(
                    "Interface and integrations",
                    _item("/helpers, /params, /prompts", "Configure helper models, Groq and SubQ API keys, generation parameters, and model instructions. Model selection, generation parameters, and the active role change only in this invocation and are saved as defaults for future launches. Saved roles share a library within the same data root"),
                    _item("/lsp, /mcp", "Enter toggles a server directly in the list. Space marks servers for the bottom Delete selected action. Round icons indicate state without on/off text or square checkboxes. Servers selected for deletion have a right-aligned checkmark. Row labels share the same indentation. LSP auto-diagnostics, stop-all, and deletion share one section. MCP addition and deletion share one section without a reconnect-all button"),
                    _item("/ui, /lang", "Choose a built-in or custom theme and configure notifications, blocks, and patch diffs in /ui. The three built-in themes (necli, moss-paper, and observatory) each have dark and light variants. Set palette roles in colors, Markdown styles in markdown_styles, and code styling in styles.inline_code and syntax. Enter toggles notifications directly. The Diff display submenu has separate toggles for layout and underlining changed patch fragments. Underlining preserves the existing text colors. Both levels of block selection use compact frames. Enter immediately toggles and saves each block without Space or a separate confirmation. Edit appearance sections in ui.toml, with one parent file in extend. Menu icons, panel borders, spacing, animations, and text styles have dedicated TOML sections. ANSI emphasis reads styles.strong and styles.secondary. Preview widths, tool and subagent summary widths, reasoning gutter, and progress-bar width are in limits. Task-history indentation and plan indentation are in spacing. Use spacing.file_preview_right_margin for the right margin of Create and Patch blocks. Git and patch previews share colors.diff_add_fg, colors.diff_add_bg, colors.diff_del_fg and colors.diff_del_bg. Supported terminals use colors.bg_output for the terminal background after reporting their original color, which is restored on exit. Nonresponsive terminals are left unchanged. Theme selection preserves local overrides and applies without restarting. Appearance is cached during each response, and manual TOML edits apply on the next message or slash command. The menu rescans user TOML files in the themes directory next to ui.toml and lists them as themes/name. Choose the language in /lang"),
                    _item("/keybinds", "Customize input shortcuts. Use ctrl+j, alt+enter, function keys or navigation keys. Empty input restores the default, off disables an action, and reset restores all defaults. Conflicts are rejected, changes apply immediately and persist in config.json, and menu keys stay unchanged"),
                    _item("/statusline", "Use Enter to toggle provider, model, balance and limits, messages, main-agent and subagent tokens and costs, context, Git, and the queue summary. Choices are saved under statusline in ui.toml. The preview above the menu uses fictional data and updates immediately after each toggle. The ten context-bar segments activate at 0%, 5%, 10%, 15%, 30%, 50%, 65%, 80%, 90%, and 100% usage. The first is visible even at zero usage, and five segments are filled at 30%. All filled segments share one color based on the filled fraction: half-filled bars are yellow and fully filled bars are red. The color stays unchanged between segment thresholds. Every enabled section is visible even in an empty session. Narrow terminals wrap the preview instead of omitting sections. Real data remains in use outside the menu. For a router, subscription limits come only from the account that last served it in the current chat. Hiding the whole line preserves individual choices. Hidden elements stay hidden in narrow terminals. Notices and queue controls remain available"),
                    _item("/poke, /insights", "Ask the mascot questions and generate or manage reports"),
                    _item("Background runs in the Telegram task preview", "In every delivery mode, including Silent mode, running workflows, subagents and background commands appear as buttons below their task preview, one per row and up to three per page. Each button shows the task or workflow name after 🤖, or the command after ⏳. The buttons switch views in the same message. Select a workflow worker by number and choose Overview to go back to the worker list. The first button in details returns to the task preview. When an entry finishes, its button disappears from the task preview. Open details show the final status and stay on screen until you go back"),
                    _item("/tg", "Connect a Telegram bot, test the connection, and mirror the current session for remote control and progress tracking. Status and settings bypass queued agent output. Model selection applies immediately during a workflow wait. During an active turn the bot acknowledges the choice and applies it when the turn finishes or pauses. Interrupt stops the active turn or the workflow it is waiting for. Each connection discards messages and button interactions accumulated while offline. The bot announces agent startup and graceful shutdown in the configured language. Photos sent as photos reach the agent as images. Files, including images sent as documents, are saved in the receiving session's attachments directory and passed to the agent by path. Telegram voice notes are transcribed through Groq. Ask the agent from the terminal or the chat to send a file to Telegram without a separate confirmation. When the client splits a long task, the bot combines its parts and pins the task preview card. Open Settings in the bot for an explanation of each section and how to get started. Use the Sessions button to search the current workspace by title or date, pin sessions, and view their statistics. Continuing replays up to five task previews in the live status layout with numbered tool calls, each followed by the final answer"),
                    _item("HTTP server", "The serve command starts a separate HTTP API on 127.0.0.1:8080. GET /health checks liveness. POST /run accepts a JSON prompt and optional stream flag for SSE. Each request starts an isolated conversation. Use --token or NECLI_SERVE_TOKEN for Bearer authentication, required outside loopback. Tools requiring confirmation are denied unless configured rules or --allow-all permit them"),
                    _item("Runtime data", "Configuration, sessions, skills, agent presets, and other persistent state live under .data"),
                ),
            ),
        ),
    )


def _help_sections(*, localization: Localization) -> tuple[HelpSection, ...]:
    """Select help content for the active language"""
    if localization.get_lang() == "ru":
        return _russian_sections(localization=localization)

    return _english_sections(localization=localization)


def _wrap_item(item: HelpItem, width: int) -> list[str]:
    """Wrap one titled block across the available width"""
    body = textwrap.wrap(text=item.body, width=max(20, width - 4))
    lines = [paint(text=f"  {item.title}", role="accent", bold=True)]
    lines.extend(f"  {line}" for line in body)
    lines.append("")
    return lines


def _render_content(page: HelpPage, width: int, height: int) -> str:
    """Render page blocks as one continuous column"""
    content = [line for item in page.items for line in _wrap_item(item=item, width=width)]

    if content:
        content.pop()

    visible = content[: max(1, height)]
    hidden = len(content) - len(visible)

    if hidden > 0:
        visible.append(
            paint(
                text=f"  … {tr(key='shell.more_lines', n=hidden)}",
                role="dim_text",
            )
        )

    return "\n".join(visible)


class HelpSectionsOverlay(Overlay):
    """Let the user choose a top-level help section"""

    def __init__(self, sections: tuple[HelpSection, ...]) -> None:
        """Initialize section selection"""
        super().__init__()
        self.sections = sections
        self.selected = 0

    def render(self, width: int) -> str:
        """Render section names and practical descriptions"""
        lines = [
            paint(text=f"{current_ui_settings().get(key='menu_icons.overview')} {tr(key='help.overview_title')}", role="accent", bold=True),
            paint(text=tr(key="help.overview_hint"), role="dim_text"),
            spacer(),
        ]
        budget = max(3, self.shell.overlay_budget() - len(lines))
        start, end, above, below = scroll_window(
            total=len(self.sections),
            selected=self.selected,
            budget=budget,
        )

        if above:
            lines.append(paint(text=f"  {current_ui_settings().get(key='symbols.input_tokens')} {tr(key='shell.more_lines', n=above)}", role="dim_text"))

        for index in range(start, end):
            section = self.sections[index]
            lines.append(
                row(
                    label=f"{section.icon}  {section.name}",
                    hint=section.description,
                    selected=index == self.selected,
                    width=width,
                    badge=tr(key="help.pages", n=len(section.pages)),
                    mark=str(index + 1),
                    mark_role="dim_text",
                )
            )

        if below:
            lines.append(paint(text=f"  {current_ui_settings().get(key='symbols.output_tokens')} {tr(key='shell.more_lines', n=below)}", role="dim_text"))

        return "\n".join(lines)

    def hint(self) -> str:
        """Return section navigation hints"""
        return key_hints(
            ("↑↓", tr(key="settings.choose")),
            ("Enter", tr(key="settings.open")),
            ("Esc", tr(key="common.cancel")),
            ("1-9", tr(key="help.quick_select")),
        )

    def version(self) -> tuple[int, int]:
        """Return the section selector state"""
        return self.selected, len(self.sections)

    def handle_key(self, key: str, event) -> bool:
        """Handle section selection and closing"""
        del event

        if key in ("up", "k"):
            self.selected = (self.selected - 1) % len(self.sections)
        elif key in ("down", "j"):
            self.selected = (self.selected + 1) % len(self.sections)
        elif key == "enter":
            self.finish(self.selected)
        elif key in ("escape", "c-c", "q", "Q"):
            self.finish(None)
        elif len(key) == 1 and key.isdigit():
            choice = int(key) - 1

            if 0 <= choice < len(self.sections):
                self.finish(choice)

        return True


class HelpPagesOverlay(Overlay):
    """Display pages within one selected help section"""

    expand_height = True

    def __init__(self, section: HelpSection) -> None:
        """Initialize page navigation"""
        super().__init__()
        self.section = section
        self.page = 0

    def render(self, width: int) -> str:
        """Render the selected page as one wide column"""
        page = self.section.pages[self.page]
        heading = paint(
            text=f"{self.section.icon} {self.section.name} — {page.title}",
            role="accent",
            bold=True,
        )
        page_number = paint(
            text=tr(
                key="help.page_number",
                current=self.page + 1,
                total=len(self.section.pages),
            ),
            role="dim_text",
        )
        body = _render_content(
            page=page,
            width=width,
            height=max(1, self.shell.overlay_budget() - 4),
        )
        dots: list[str] = []

        for index in range(len(self.section.pages)):
            if index == self.page:
                dots.append(paint(text=current_ui_settings().get(key="menu_icons.enabled"), role="accent"))
            else:
                dots.append(paint(text=current_ui_settings().get(key="menu_icons.disabled"), role="dim_text"))

        return "\n".join(
            (heading, page_number, spacer(), body, spacer(), f"  {' '.join(dots)}")
        )

    def hint(self) -> str:
        """Return page navigation hints"""
        return key_hints(
            ("←→", tr(key="help.navigate_pages")),
            ("Esc", tr(key="help.sections")),
            ("Home", tr(key="help.first_page")),
            ("End", tr(key="help.last_page")),
        )

    def version(self) -> tuple[int, str]:
        """Return the current page state"""
        return self.page, self.section.name

    def handle_key(self, key: str, event) -> bool:
        """Handle page navigation and returning to sections"""
        del event

        if key in ("escape", "c-c", "q", "Q"):
            self.finish(None)
        elif key in ("left", "up", "h", "k"):
            self.page = (self.page - 1) % len(self.section.pages)
        elif key in ("right", "down", "l", "j"):
            self.page = (self.page + 1) % len(self.section.pages)
        elif key == "home":
            self.page = 0
        elif key == "end":
            self.page = len(self.section.pages) - 1
        elif key == "pageup":
            self.page = max(0, self.page - 3)
        elif key == "pagedown":
            self.page = min(len(self.section.pages) - 1, self.page + 3)
        elif len(key) == 1 and key.isdigit():
            choice = int(key) - 1

            if 0 <= choice < len(self.section.pages):
                self.page = choice

        return True


async def help_interactive(*, ui: UiDependencies, shell: Shell) -> None:
    """Open the section selector and selected topic pages"""
    sections = _help_sections(localization=ui.localization)
    cursor = 0

    while True:
        overlay = HelpSectionsOverlay(sections=sections)
        overlay.selected = cursor
        section_index = await shell.run_overlay(overlay=overlay)

        if section_index is None:
            return

        cursor = section_index
        await shell.run_overlay(HelpPagesOverlay(section=sections[section_index]))
