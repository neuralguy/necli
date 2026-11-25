from __future__ import annotations

from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings

import textwrap
from dataclasses import dataclass

from necli.interfaces.cli.commands.registry import by_category, command_label, lookup
from necli.interfaces.shared.localization import Localization
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlay import Overlay
from necli.interfaces.cli.ui.overlays import key_hints, paint, row, scroll_window, spacer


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
            "/git": "Открыть просмотр изменений Git. Здесь можно выбрать файлы, посмотреть diff, создать коммит, убрать изменения в stash или выполнить reset",
            "/sessions": "Открыть каталог с поиском по названиям сессий. Ctrl+A переключает проекты, Ctrl+P закрепляет, Ctrl+R переименовывает, двойное Ctrl+D удаляет",
            "/export": "Скопировать текущий диалог целиком в буфер обмена как Markdown с общим количеством токенов и оценочной стоимостью сессии, включая субагентов: сообщения, ответы ассистента с моделью, временем и токенами, итоги работы с моделью и статистикой, а также вызовы инструментов с их входными данными и выводом, включая результаты фоновых команд и субагентов: завершённые вызовы по времени окончания, работающие — в конце",
            "/compress": "Сжать старую часть контекста для модели, когда диалог стал слишком длинным. Полная история на диске не удаляется",
            "/reflect": "Попросить модель найти полезные выводы из текущей сессии и предложить обновление AGENTS.md для следующих запусков",
            "/mentor": "Включить режим наставника, выбрать его модель и автоматически проверять каждое завершённое задание до принятия результата",
            "/api": "Открыть полноэкранный каталог провайдеров. Настроить адрес, формат запросов, ключи, модели, стриминг и кэширование промпта или подключить ChatGPT OAuth",
            "/models": "Выбрать модель, закрепить её по Ctrl+P в группе Pinned без удаления из списка провайдера, обновить каталоги API или настроить роутеры с таймером, одновременными запросами или автоматическим выбором модели",
            "/autoprune": "Настроить автоматическую экономию контекста: повторные чтения файлов, старые результаты инструментов и сжатие истории",
            "/proxy": "Открыть настройку общего прокси, сразу установить HTTP или SOCKS URL либо отключить прокси командой /proxy off",
            "/permissions": "Открыть полноэкранный список разрешений и настроить, какие действия инструментов разрешать, запрещать или подтверждать",
            "/tools": "Открыть полноэкранный каталог инструментов и переключать их нажатием Enter",
            "/plugin": "Открывается сразу, даже во время ответа агента. Установка плагинов из Git и локальных каталогов, маркетплейсы, включение, обновление и удаление. Инструкции плагинов выполняются через очередь агента",
            "/skills": "Посмотреть и настроить пользовательские навыки. Можно создавать свои навыки и отключать ненужные",
            "/agents": "Системные и пользовательские роли: инструменты, модель и effort. Инструкции системных ролей защищены, пользовательские роли можно создавать, менять и удалять",
            "/ui": "Открыть компактную панель настроек темы, уведомлений, полных блоков и вида изменений файлов",
            "/plan": "Свернуть или развернуть панель текущего плана. Сами шаги и их состояния команда не меняет",
            "/help": "Открыть эту справку. Сначала выберите раздел, затем переключайте его страницы стрелками ← и →",
            "/poke": "Задать маскоту побочный вопрос вне истории диалога. Без вопроса показать подсказку",
            "/mcp": "Управление MCP-серверами и внешними инструментами",
            "/lsp": "Управление LSP-серверами",
            "/helpers": "Выбор вспомогательных моделей и назначение их отдельным задачам",
            "/prompts": "Управление постоянными пользовательскими инструкциями модели",
            "/params": "Параметры генерации и таймауты",
            "/lang": "Выбор языка интерфейса",
            "/memory": "Открыть полноэкранный каталог памяти для включения, просмотра, редактирования и удаления записей",
            "/stats": "Открыть обзор расходов, контекста и использования токенов по агентам. Ходы и история оформлены как обзор, со сводкой и таблицей. Стрелки выбирают строку, p меняет период истории. Число после команды ограничивает историю последними N днями",
            "/insights": "Создать HTML-отчёт по сохранённым диалогам или открыть управление готовыми отчётами",
            "/copy": "Скопировать последние ответы ассистента в системный буфер обмена. Число после команды задаёт количество ответов",
            "/tg": "Настроить Telegram-бота, проверить подключение и включить или отключить управление текущей сессией через Telegram",
        }
    else:
        descriptions = {
            "/new": "Start a clean conversation and clear the terminal screen and scrollback. The current session remains saved and can be reopened through /sessions",
            "/branch": "Create an independent copy of the current conversation before exploring a different direction",
            "/git": "Review Git changes, select files, inspect diffs, create a commit, stash changes, or run reset",
            "/sessions": "Search session titles in a full-screen catalog. Ctrl+A toggles projects, Ctrl+P pins, Ctrl+R renames, and pressing Ctrl+D twice deletes",
            "/export": "Copy the complete current conversation to the clipboard as Markdown with total tokens and estimated session cost, including subagents: messages, assistant replies with model, duration, and tokens, working summaries with model and statistics, plus tool calls with their inputs and outputs, including background command results and subagents: completed calls by completion time and running calls at the end",
            "/compress": "Summarize old active context when a conversation becomes too long without deleting the complete stored history",
            "/reflect": "Analyze the current session and propose reusable project guidance for AGENTS.md",
            "/mentor": "Enable mentor mode, choose its model, and review every completed task automatically until accepted",
            "/api": "Open the full-screen provider catalog to configure endpoints, API formats, credentials, models, streaming, prompt caching, and multiple ChatGPT OAuth accounts",
            "/models": "Select a model, pin or unpin it with Ctrl+P in the Pinned group while keeping it under its provider, refresh API catalogs, or configure router timers, simultaneous requests or automatic model selection once per user turn",
            "/autoprune": "Control repeated-read deduplication, old tool-result folding, context compaction, and history compression",
            "/proxy": "Open proxy settings, set an HTTP or SOCKS URL directly, or disable the proxy with /proxy off",
            "/permissions": "Open the full-screen permission list to choose which tool actions run automatically, are denied, or require confirmation",
            "/tools": "Inspect registered tools in a full-screen catalog and toggle each one with Enter",
            "/plugin": "Opens immediately even during an active agent turn. Plugin instructions enter the sequential agent queue. Switch searchable Plugins and Marketplaces tabs with left/right arrows. Plugins show their marketplace and each tab has an add action below the list. Browse plugin descriptions and repository links before installing, with animated progress. Manage local or Git plugins, marketplaces, enablement, updates and removal",
            "/skills": "Browse and manage user skills or create your own instruction packages",
            "/agents": "Separate system and user roles with tools, model and effort settings. System instructions are protected, user roles support creation, editing and deletion",
            "/ui": "Open the compact settings panel to choose a theme and configure notifications, full blocks, and patch diffs",
            "/plan": "Expand or collapse the current task-plan panel without changing its steps",
            "/help": "Open this help. Choose a section first, then move through its pages with Left and Right",
            "/poke": "Ask the mascot a side question outside the conversation history, or show a usage hint without a question",
            "/mcp": "Manage MCP servers and external tools",
            "/lsp": "Manage LSP servers",
            "/helpers": "Select helper models and route supported actions",
            "/prompts": "Manage persistent user instructions for the model",
            "/params": "Configure generation parameters and timeouts",
            "/lang": "Choose the interface language",
            "/memory": "Open the full-screen memory catalog to enable memory, inspect, edit, and delete records",
            "/stats": "Open the responsive cost, context, and agent-usage overview. Turns and history share its summary and table layout. Use arrows to select rows and p to change the history period. Add a number to limit history to the latest N days",
            "/insights": "Generate an HTML report from saved conversations or manage existing reports",
            "/copy": "Copy recent assistant responses to the system clipboard. Add a number to choose how many",
            "/tg": "Configure a Telegram bot, test the connection, and enable or disable remote session control",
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
                        "Отправить или перенести строку",
                        "Enter отправляет сообщение. Esc+Enter добавляет новую строку. То же самое произойдёт, если поставить \\ в конце строки и нажать Enter",
                    ),
                    _item(
                        "Исправить уже поставленное в очередь",
                        "Нажмите ↑ на пустом поле. Последнее ожидающее сообщение вернётся в редактор, а остальные сохранят свой порядок",
                    ),
                    _item(
                        "Писать, пока агент работает",
                        "Поле ввода не блокируется во время ответа. Сообщения ставятся в очередь, а команды быстрого доступа, включая /tools, выполняются сразу. Над вводом видны до четырёх ожидающих сообщений с номерами",
                    ),
                    _item(
                        "Очистить ввод или выйти",
                        "Ctrl+D стирает весь текст основного поля ввода. Если поле пустое, нажмите дважды для подтверждения выхода",
                    ),
                    _item(
                        "Остановить работу",
                        "В меню и редакторах Ctrl+C работает как Esc. Вне этих окон Ctrl+C останавливает задачу и не меняет поле ввода. Первое нажатие просит агента остановиться, повторное отменяет текущую работу жёстко. Если выбрана строка задачи или субагента, Ctrl+X останавливает выбранную задачу. При фокусе на поле ввода Ctrl+X вырезает весь его текст в системный буфер обмена. Если копирование не удалось, текст сохраняется. В окне подробностей задачи Ctrl+X останавливает эту задачу",
                    ),
                ),
                _page(
                    "Файлы в контексте",
                    _item(
                        "Передать конкретный файл",
                        "Напишите @ и начните вводить путь, затем выберите файл из подсказок. Например: @src/necli/cli.py",
                    ),
                    _item(
                        "Передать только нужные строки",
                        "В сообщении укажите файл и словами напишите, какие строки нужно посмотреть. Синтаксис @ подключает файл целиком, диапазоны после пути не поддерживаются",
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
                        "Ctrl+O перерисовывает текущую сессию: компактный режим показывает короткие блоки, полный — развёрнутые результаты инструментов",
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
                        "Используйте, когда сначала нужен план без изменений в проекте. Доступны чтение файлов, поиск, вопросы пользователю и чтение памяти",
                    ),
                    _item(
                        "Swarm — разделить большую работу",
                        "Главный управляет задачами через subagent, plan, poll, tasks и finish, а также может использовать read, grep и shell для изучения проекта и проверок. Правки файлов делегируются, менять файлы через shell нельзя. Scout, implement и автоматический verify используют helper, merge — основную модель. После PASS координатор не повторяет проверку",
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
                        "Читает текстовые файлы и каталоги, а также PDF, изображения, таблицы, DOCX и PPTX. Для большого файла можно указать начальную строку и лимит",
                    ),
                    _item(
                        "grep",
                        "Ищет текст по регулярному выражению или выводит файлы по маске. Скрытые каталоги, зависимости и кэши исключаются автоматически",
                    ),
                    _item(
                        "patch_file и create_file",
                        "patch_file точечно заменяет найденные участки существующего файла. create_file создаёт новый файл или полностью перезаписывает существующий",
                    ),
                    _item(
                        "shell",
                        "Запускает команды в рабочем каталоге. Долгие сборки и тесты могут работать в фоне, а результат придёт отдельным уведомлением",
                    ),
                    _item("tasks", "Inspect background jobs and current-session subagent runs, phases, dependencies, models, timing, cancellation, usage, tool calls, output and results. Use include_finished for retained history or id for a specific job or run"),
                ),
                _page(
                    "Интернет и документы",
                    _item(
                        "web_search и web_fetch",
                        "web_search находит свежие источники и показывает краткие результаты. web_fetch загружает полный текст выбранных страниц для проверки деталей",
                    ),
                    _item(
                        "docx и pptx",
                        "Создают и редактируют настоящие документы Word и презентации PowerPoint. PPTX также можно проверить и отрисовать для визуального контроля",
                    ),
                    _item(
                        "poll",
                        "Показывает один или несколько вопросов с вариантами ответа. Используется, когда без решения пользователя нельзя безопасно продолжить",
                    ),
                ),
                _page(
                    "Доступ и интеграции",
                    _item(
                        "/tools",
                        "Показывает все зарегистрированные инструменты и переключает выбранный нажатием Enter. Отключённый инструмент модель вызвать не сможет",
                    ),
                    _item(
                        "/permissions",
                        "Позволяет разрешить, запретить или каждый раз подтверждать действия инструментов. Правило действует до конца сессии, до выхода из программы или постоянно",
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
                    _item(
                        "Когда не использовать",
                        "В Agent маленькие правки можно делать напрямую. В Swarm главный может использовать read, grep и shell для изучения проекта и проверок, но делегирует правки файлов",
                    ),
                ),
                _page(
                    "Пресеты и изоляция",
                    _item("Автоматическая проверка", "Implement запускается напрямую. Главный может отдельно запускать scout для исследования. check по умолчанию false. Для нетривиальной работы check=true включает verify и исправления с сохранением обоих контекстов. /agents → verify задаёт максимум проверок, по умолчанию две. Успех завершает цикл раньше. Главный не запускает verify напрямую. Критерии приёмки получают оба агента, implement во время проверки показывает часы"),
                    _item(
                        "/agents",
                        "Разделяет защищённые системные и редактируемые пользовательские роли. Для каждой настраиваются инструменты, модель и effort. Пользовательские роли наследуют конвейер и формат ответа scout, implement или verify. Пара model=default и provider=default использует настройки роли, конкретные ID переопределяют модель. Поле effort задачи переопределяет effort роли, default не передаётся провайдеру. Настройки verify применяются и к интеграционной проверке",
                    ),
                    _item(
                        "Общий рабочий каталог",
                        "По умолчанию субагенты сразу пишут в текущие файлы. Поэтому параллельным задачам обязательно назначают непересекающиеся пути",
                    ),
                    _item(
                        "isolate=true",
                        "Создаёт отдельный git-worktree в Git-каталоге текущего проекта и ветку для каждой задачи. Изменения не попадают в основной каталог, пока координатор явно их не объединит",
                    ),
                    _item(
                        "Панель выполнения",
                        "У каждой задачи есть короткая метка и название фазы. Панель показывает активные, ожидающие и завершённые задачи и позволяет открыть их вывод. Запуск фоновых субагентов или фаз автоматически переводит главного агента в waiting без вызова finish. Новое сообщение пользователя будит агента для ответа без дублирования делегированной работы, после чего ожидание результатов продолжается",
                    ),
                ),
            ),
        ),
        HelpSection(
            name="Память",
            icon=current_ui_settings().get(key="menu_icons.router"),
            description="Что сохраняется между сессиями и как этим управлять",
            pages=(
                _page(
                    "Что хранить",
                    _item(
                        "Факты о пользователе",
                        "Язык, рабочие предпочтения и другие устойчивые сведения, которые полезны в разных проектах",
                    ),
                    _item(
                        "Рабочие правила",
                        "Повторяющиеся требования к стилю и процессу, которые нельзя надёжно вывести из исходного кода",
                    ),
                    _item(
                        "Контекст проекта",
                        "Долгие цели, внешние договорённости и результаты расследований, которых нет в файлах проекта",
                    ),
                    _item(
                        "Что не нужно хранить",
                        "Факты, уже записанные в коде, документации или git, а также временные детали текущего шага и секреты",
                    ),
                ),
                _page(
                    "Области и управление",
                    _item(
                        "Project",
                        "Запись доступна только в текущем проекте. Подходит для его целей, внешних ограничений и незавершённых расследований",
                    ),
                    _item(
                        "Global",
                        "Запись подмешивается во всех проектах. Подходит для устойчивых предпочтений пользователя и общих правил работы",
                    ),
                    _item(
                        "Типы записей",
                        "user описывает пользователя, feedback — требования к работе, project — контекст задачи, reference — внешние справочные данные",
                    ),
                    _item(
                        "/memory",
                        "Там можно включить или отключить память, открыть запись в редакторе и удалить ненужную запись с подтверждением",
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
                        "Search past saved messages across all projects with optional inclusive date_from and date_to in YYYY-MM-DD format using local message dates. Results include excerpts and archive paths, exclude the active session, and do not modify history or memory",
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
                        "Выбирает активную модель среди включённых провайдеров. Внизу списка можно одновременно обновить каталоги всех API-провайдеров с добавлением новых моделей или заменой списка, а также настроить роутеры с таймером ответа и последовательными, одновременными запросами или автоматическим выбором модели через helper либо отдельную модель решений с подсказкой выбора",
                    ),
                    _item(
                        "/proxy",
                        "Задаёт общий HTTP или SOCKS-прокси для API-трафика. Прокси отдельного ключа, если он указан, относится только к этому ключу",
                    ),
                ),
                _page(
                    "Общие настройки",
                    _item(
                        "/helpers, /params, /prompts",
                        "Выбор вспомогательных моделей, параметров генерации и постоянных пользовательских инструкций",
                    ),
                    _item(
                        "/lsp, /mcp",
                        "Enter включает и выключает сервер прямо в списке. Пробел отмечает серверы для нижней кнопки «Удалить выбранные». Круглые индикаторы показывают включённость без надписей «вкл/выкл» и квадратных отметок. Выбранные для удаления серверы отмечены галочкой справа. Названия строк выровнены. Автодиагностика, остановка и удаление LSP находятся в одной секции. В MCP добавление и удаление находятся в одной секции, кнопки «Переподключить всё» нет",
                    ),
                    _item(
                        "/ui, /lang",
                        "Темы, уведомления, блоки и вид изменений файлов находятся в /ui. Enter переключает уведомления и вид изменений прямо в строке с текущим значением. Оба уровня выбора блоков оформлены компактными рамками. Enter сразу переключает и сохраняет блок без Space и отдельного подтверждения. Оформление редактируется в ui.toml. Язык меняется в /lang",
                    ),
                    _item(
                        "/poke, /memory, /insights",
                        "Вопросы маскоту, управление постоянной памятью, создание и управление отчётами Insights",
                    ),
                ),
                _page(
                    "Внешний вид и Telegram",
                    _item(
                        "/ui",
                        "Выбирает встроенную или пользовательскую тему без перезапуска, меняя extend в ui.toml. Пользовательские TOML-файлы из папки themes рядом с ui.toml обнаруживаются при открытии меню и отображаются как themes/имя. Цвета, символы и остальные параметры оформления редактируются вручную в TOML-секциях. Среди девяти встроенных тем есть фирменная палитра с мятным акцентом, чернильными фонами и согласованной подсветкой кода. Личные переопределения сохраняются при смене темы",
                    ),
                    _item(
                        "/tg",
                        "Настраивает Telegram-бота и chat ID, проверяет соединение и включает мост. После подключения события текущей сессии зеркалируются в Telegram",
                    ),
                    _item(
                        "Telegram как удалённый интерфейс",
                        "Из Telegram можно отправлять сообщения, менять модель и режим, управлять настройками, останавливать работу и следить за фоновыми задачами и субагентами",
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
                    _item("Send or add a line", "Enter sends the message. Esc+Enter or a trailing backslash inserts a newline without sending"),
                    _item("Keep typing during a run", "New messages and non-immediate commands enter the queue while the current response continues. Immediate commands, including /tools, open without waiting. Numbered message previews appear above the input"),
                    _item("Edit a queued message", "Press Up on an empty input field to bring the newest waiting message back into the editor"),
                    _item("Stop work", "In menus and editors, Ctrl+C works like Esc. Outside overlays, it interrupts work without changing input. Press again to force cancellation. In task detail overlays, Ctrl+X cancels the displayed task without waking the main agent"),
                    _item("Attach project context", "Use @path for a file or directory. File references include the complete file, so describe the relevant lines in your message. Ctrl+Space opens completion"),
                ),
                _page(
                    "Clipboard and output",
                    _item("Clear input or exit", "Ctrl+D clears all text in the main input. When it is empty, press twice to confirm exit"),
                    _item("Cut input", "Ctrl+X cancels the selected task or subagent when a task row has focus. When an input field has focus, it cuts the entire field to the system clipboard. If copying fails, the input is preserved"),
                    _item("Paste text", "Ctrl+V reads text from the system clipboard. Pastes above 5,000 characters stay compact in recalled history and history suggestions after restart but are expanded when sent"),
                    _item("Paste an image", "Ctrl+V or Ctrl+P stores the clipboard image and inserts an [imageN] marker that sends the actual image to the model"),
                    _item("Image fallback", "Configure an image model when the main model cannot process images, or when every image should be described first"),
                    _item("Compact or full output", "Ctrl+O redraws the session with shortened or expanded tool-result blocks"),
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
                    _item("Swarm", "Main coordinates through subagent, plan, poll, tasks and finish, and can use read, grep and shell to inspect the project and run checks. File edits are delegated, and shell must not modify files. Scout, implement and automatic verify default to helper, merge to main. The coordinator accepts PASS without repeating review"),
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
                    _item("read and grep", "Read supported files and directories or search project text and paths without scanning dependencies and caches"),
                    _item("patch_file and create_file", "Apply exact edits to an existing file or create and fully overwrite a file"),
                    _item("shell", "Run commands in the working directory, with background execution for long builds and test suites"),
                    _item("tasks", "Inspect background jobs and current-session subagent runs, phases, dependencies, models, timing, cancellation, usage, tool calls, output and results. Use include_finished for retained history or id for a specific job or run"),
                    _item("expand_tool_result", "Retrieve the complete text of a result that was shortened to protect the active context"),
                ),
                _page(
                    "Web, office, and access",
                    _item("Web", "Search for current sources or fetch specific pages"),
                    _item("DOCX and PPTX", "Create and edit real Word documents and PowerPoint presentations, then inspect or render them for verification"),
                    _item("/tools", "Toggle the selected tool with Enter. A disabled tool cannot be called by the model"),
                    _item("/permissions", "Choose which tools run automatically, are denied, or require confirmation for the session, process, or permanently"),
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
                    _item("Use them for large scopes", "Delegate a broad investigation or independent areas of work, not a small edit in one place"),
                    _item("Parallel tasks", "Each run supports up to 100 tasks with at most 30 running simultaneously. subagent.max_concurrency defaults to 30 and can lower this cap. Tasks in the same wave must own different files because they write directly to the shared working directory by default"),
                    _item("Phases and dependencies", "Phases run in order. depends_on transfers complete results from earlier phases. Implement starts directly. Main can schedule scout research independently"),
                    _item("Automatic verification", "Implement check defaults to false. Enable it for nontrivial changes needing independent checks. Verify reports feed back to the same implement conversation, then the same verifier rechecks. /agents verify configures the maximum number of checks, default two. Success ends early. Main cannot launch verify directly"),
                    _item("Presets", "/agents separates protected system roles from editable user roles. Configure tools, default model and effort for each role. Role models use the searchable /models catalog with pinning and a default routing option. User roles inherit a scout, implement or verify pipeline and answer contract. Use model=default and provider=default for role routing, or concrete IDs to override it. Task effort overrides role effort. Default effort is omitted from provider requests. Verify settings also apply to integration review"),
                ),
                _page(
                    "Isolation and progress",
                    _item("isolate=true", "Give every task a separate git worktree in the current project's Git directory and a branch when their changes could overlap"),
                    _item("Shared mode", "Without isolation, completed edits already exist in the current working directory and must not overlap"),
                    _item("Live panel", "Phase and label names identify each task and let you inspect waiting, active, and completed work. Invalid arguments appear on the second line of the tool block"),
                    _item("Waiting for verification", "An implement waiting for its verifier shows a clock and remains cancellable. Acceptance criteria are delivered automatically to both workers"),
                    _item("Automatic waiting", "Launching background subagents or phases suspends the main agent in waiting status without a finish call. A new user message wakes the agent to respond without duplicating delegated work, then waiting for results continues"),
                ),
            ),
        ),
        HelpSection(
            name="Memory",
            icon=current_ui_settings().get(key="menu_icons.router"),
            description="Durable facts that remain useful across sessions",
            pages=(
                _page(
                    "Memory",
                    _item("Project scope", "Facts and external constraints that apply only to the current project"),
                    _item("Global scope", "Stable user preferences and working rules that apply across projects"),
                    _item("What belongs here", "Store facts that cannot be derived from code, documentation, or git. Do not store secrets or temporary step details"),
                    _item("Management", "/memory enables, edits, and deletes records. Planning mode can only list and read them"),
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
                    _item("/sessions", "Search session titles and browse pinned and date sections. Ctrl+A toggles projects, Ctrl+P pins, Ctrl+R renames, and pressing Ctrl+D twice deletes"),
                    _item("search_sessions", "Search past saved messages across all projects with optional inclusive date_from and date_to in YYYY-MM-DD format using local message dates. Results include excerpts and archive paths, exclude the active session, and do not modify history or memory"),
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
                    _item("/api", "Manage provider endpoints, API formats, credentials, models, streaming, prompt caching, and separate ChatGPT OAuth accounts selectable in /models"),
                    _item("Multiple credentials", "Give each credential a name, proxy, balance, and RPM limit, then choose the primary credential"),
                    _item("/models", "Select the active model, refresh API catalogs, and configure routers with response timers, sequential or simultaneous requests, or automatic selection using a helper, separate decision model or Jev with a masked TypeSafe API key and optional routing guidance"),
                    _item("/proxy", "Set the global HTTP or SOCKS proxy used for API traffic"),
                ),
                _page(
                    "Interface and integrations",
                    _item("/helpers, /params, /prompts", "Configure helper models, generation parameters, and persistent model instructions"),
                    _item("/lsp, /mcp", "Enter toggles a server directly in the list. Space marks servers for the bottom Delete selected action. Round icons indicate state without on/off text or square checkboxes. Servers selected for deletion have a right-aligned checkmark. Row labels share the same indentation. LSP auto-diagnostics, stop-all, and deletion share one section. MCP addition and deletion share one section without a reconnect-all button"),
                    _item("/ui, /lang", "Choose from nine themes, including the signature mint-and-ink palette with coordinated syntax colors, and configure notifications, blocks, and patch diffs in /ui. Notifications and diff layout show their current values and toggle with Enter without submenus. Both levels of block selection use compact frames. Enter immediately toggles and saves each block without Space or a separate confirmation. Edit appearance sections in ui.toml, with one parent file in extend. Menu icons, panel borders, spacing, animations, and text styles have dedicated TOML sections. ANSI emphasis reads styles.strong and styles.secondary. Preview widths, tool and subagent summary widths, reasoning gutter, and progress-bar width are in limits. Task-history indentation and plan indentation are in spacing. Git and patch previews share colors.diff_add_fg, colors.diff_add_bg, colors.diff_del_fg and colors.diff_del_bg. Supported terminals use colors.bg_output for the terminal background after reporting their original color, which is restored on exit. Nonresponsive terminals are left unchanged. Theme selection preserves local overrides and applies without restarting. The menu rescans user TOML files in the themes directory next to ui.toml and lists them as themes/name. Choose the language in /lang"),
                    _item("/poke, /memory, /insights", "Ask the mascot questions, manage persistent memory, and generate or manage reports"),
                    _item("/tg", "Connect a Telegram bot, test the connection, and mirror the current session for remote control and progress tracking. Send photos with or without captions for image analysis"),
                    _item("Runtime data", "Configuration, sessions, memory, skills, agent presets, and other persistent state live under .data"),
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
