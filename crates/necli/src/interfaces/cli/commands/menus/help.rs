use crate::interfaces::{
    cli::{
        commands::registry::{by_category, command_label, lookup},
        ui::{
            overlay::{Overlay, OverlayProperties},
            rendering::Renderable,
        },
    },
    shared::localization::Localization,
};
use crossterm::event::Event;
use ratatui::{
    style::Stylize,
    text::{Line, Text},
};
use tokio::sync::oneshot;

#[derive(Clone, Debug)]
pub struct HelpItem {
    pub title: String,
    pub body: String,
}
#[derive(Clone, Debug)]
pub struct HelpPage {
    pub title: String,
    pub items: Vec<HelpItem>,
}
#[derive(Clone, Debug)]
pub struct HelpSection {
    pub name: String,
    pub icon: String,
    pub description: String,
    pub pages: Vec<HelpPage>,
}
fn item(title: &str, body: &str) -> HelpItem {
    HelpItem {
        title: title.into(),
        body: body.into(),
    }
}
fn page(title: &str, items: Vec<HelpItem>) -> HelpPage {
    HelpPage {
        title: title.into(),
        items,
    }
}
fn section(name: &str, icon: &str, description: &str, pages: Vec<HelpPage>) -> HelpSection {
    HelpSection {
        name: name.into(),
        icon: icon.into(),
        description: description.into(),
        pages,
    }
}
fn tr(localization: &Localization<'_>, key: &str) -> String {
    localization
        .t(key, &Default::default())
        .unwrap_or_else(|_| key.into())
}
fn command_description(name: &str, localization: &Localization<'_>) -> String {
    let source = if localization.get_lang() == "ru" {
        DESCRIPTIONS_RU
    } else {
        DESCRIPTIONS_EN
    };
    if let Some((_, text)) = source.iter().find(|(key, _)| *key == name) {
        return (*text).into();
    }
    lookup(name).map_or_else(|| name.into(), |d| tr(localization, d.desc_key))
}
fn command_pages(localization: &Localization<'_>) -> Vec<HelpPage> {
    by_category()
        .into_iter()
        .map(|(_, label, commands)| {
            let items = commands
                .into_iter()
                .map(|cmd| {
                    item(
                        &command_label(cmd.name),
                        &command_description(cmd.name, localization),
                    )
                })
                .collect();
            page(&tr(localization, label), items)
        })
        .collect()
}
pub fn help_sections(
    localization: &Localization<'_>,
    settings: &dyn crate::core::ports::settings::SettingsPort,
) -> Vec<HelpSection> {
    let icon = |key: &str| {
        settings
            .get(key, "".into())
            .as_str()
            .unwrap_or_default()
            .to_owned()
    };
    if localization.get_lang() == "ru" {
        russian_sections(localization, &icon)
    } else {
        english_sections(localization, &icon)
    }
}

use crate::core::ports::settings::SettingsPort;
use crate::interfaces::cli::ui::overlays::{
    color_role, menu_hints, menu_row, scroll_window, symbol,
};
use ratatui::text::Span;
use std::{cell::Cell, sync::Arc};

pub struct HelpSectionsOverlay {
    sections: Arc<Vec<HelpSection>>,
    settings: Arc<dyn SettingsPort>,
    selected: usize,
    height: Cell<usize>,
    hint: String,
    response: Option<oneshot::Sender<Option<usize>>>,
}

impl HelpSectionsOverlay {
    pub fn new(
        sections: Arc<Vec<HelpSection>>,
        settings: Arc<dyn SettingsPort>,
        selected: usize,
        response: oneshot::Sender<Option<usize>>,
    ) -> Self {
        let hint = menu_hints(
            settings.as_ref(),
            &[
                ("↑↓", "settings.choose"),
                ("Enter", "settings.open"),
                ("Esc", "common.cancel"),
                ("1-9", "help.quick_select"),
            ],
        );
        Self {
            sections,
            settings,
            selected,
            height: Cell::new(12),
            hint,
            response: Some(response),
        }
    }
    fn finish(&mut self, choice: Option<usize>) {
        if let Some(response) = self.response.take() {
            let _ = response.send(choice);
        }
    }
}
impl Overlay for HelpSectionsOverlay {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties::default()
    }
    fn hint(&self) -> &str {
        self.hint.trim_start()
    }
    fn is_finished(&self) -> bool {
        self.response.is_none()
    }
    fn set_viewport(&self, rows: usize, _: usize) {
        self.height.set(rows);
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        let width = usize::from(width);
        let settings = self.settings.as_ref();
        let loc = Localization::new(settings);
        let muted = color_role(settings, "dim_text");
        let indent = settings
            .get("spacing.menu_indent", 2.into())
            .as_u64()
            .unwrap_or(2)
            .min(width as u64) as usize;
        let gap = settings
            .get("spacing.menu_column_gap", 2.into())
            .as_u64()
            .unwrap_or(2)
            .min(width as u64) as usize;
        let mut lines = vec![
            Line::styled(
                format!(
                    "{} {}",
                    symbol(settings, "menu_icons.overview", "≡"),
                    tr(&loc, "help.overview_title")
                ),
                color_role(settings, "accent").bold(),
            ),
            Line::styled(tr(&loc, "help.overview_hint"), muted),
            Line::default(),
        ];
        let limit = self.height.get().saturating_sub(lines.len()).max(3);
        let (start, end, above, below) = scroll_window(self.sections.len(), self.selected, limit);
        let more = |count, up| {
            let text = loc
                .t(
                    "shell.more_lines",
                    serde_json::json!({"n":count}).as_object().unwrap(),
                )
                .unwrap_or_default();
            let marker = symbol(
                settings,
                if up {
                    "symbols.input_tokens"
                } else {
                    "symbols.output_tokens"
                },
                if up { "↑" } else { "↓" },
            );
            Line::styled(format!("  {marker} {text}"), muted)
        };
        if above > 0 {
            lines.push(more(above, true));
        }
        for index in start..end {
            let section = &self.sections[index];
            let pages = loc
                .t(
                    "help.pages",
                    serde_json::json!({"n":section.pages.len()})
                        .as_object()
                        .unwrap(),
                )
                .unwrap_or_default();
            let selected = index == self.selected;
            let mut cells = vec![
                Span::styled(format!("{} ", index + 1), muted),
                Span::raw(format!("{}  {}", section.icon, section.name)),
            ];
            let secondary = if selected {
                color_role(settings, "fg_primary")
            } else {
                muted
            }
            .remove_modifier(ratatui::style::Modifier::BOLD);
            let mut free = width.saturating_sub(
                indent
                    + 3
                    + cells
                        .iter()
                        .map(|span| {
                            crate::interfaces::cli::ui::text_layout::visible_width(&span.content)
                        })
                        .sum::<usize>(),
            );
            for mut extra in [
                Span::raw(pages),
                Span::styled(section.description.clone(), secondary),
            ] {
                if free <= gap || extra.content.is_empty() {
                    continue;
                }
                free = free.saturating_sub(gap + extra.width());
                extra.content = format!("{}{}", " ".repeat(gap), extra.content).into();
                cells.push(extra);
            }
            lines.push(menu_row(cells, width, selected, indent, settings));
        }
        if below > 0 {
            lines.push(more(below, false));
        }
        Renderable::Styled(Text::from(lines))
    }
    fn handle_key(&mut self, key: &str, _: Option<&Event>) -> bool {
        let n = self.sections.len();
        if n == 0 {
            self.finish(None);
            return true;
        }
        match key {
            "up" | "k" => self.selected = (self.selected + n - 1) % n,
            "down" | "j" => self.selected = (self.selected + 1) % n,
            "enter" => self.finish(Some(self.selected)),
            "escape" | "c-c" | "ctrl-c" | "q" | "Q" => self.finish(None),
            key => {
                if let Some(index) = key
                    .parse::<usize>()
                    .ok()
                    .and_then(|i| i.checked_sub(1))
                    .filter(|&i| i < n)
                {
                    self.finish(Some(index));
                }
            }
        }
        true
    }
}

pub struct HelpPagesRequest {
    pub section: HelpSection,
    pub page_number: String,
    pub hint: String,
    pub settings: Arc<dyn SettingsPort>,
    pub response: oneshot::Sender<()>,
}
pub struct HelpPagesOverlay {
    request: HelpPagesRequest,
    page: usize,
    height: Cell<usize>,
    finished: bool,
}
impl HelpPagesOverlay {
    pub fn new(request: HelpPagesRequest) -> Self {
        Self {
            request,
            page: 0,
            height: Cell::new(24),
            finished: false,
        }
    }
}
/// Wrap help text by character columns rather than terminal cell widths.
/// An internal word hyphen may finish a line; option prefixes and negative
/// numbers, on the other hand, must stay attached.
fn wrap(body: &str, width: usize) -> Vec<String> {
    let width = width.max(1);
    let alpha = |c: char| c.is_alphabetic() || c == '_';
    let mut lines = Vec::new();
    let mut line = Vec::<char>::new();
    for word in body.split_whitespace() {
        let chars: Vec<char> = word.chars().collect();
        let mut start = 0;
        let mut breaks = Vec::new();
        let mut i = 0;
        while i < chars.len() {
            if chars[i] == '-' {
                let left = i >= 2
                    && alpha(chars[i - 1])
                    && (alpha(chars[i - 2])
                        || (i >= 3 && chars[i - 2] == '-' && alpha(chars[i - 3])));
                let right = i + 2 < chars.len()
                    && alpha(chars[i + 1])
                    && (alpha(chars[i + 2])
                        || (i + 3 < chars.len() && chars[i + 2] == '-' && alpha(chars[i + 3])));
                if left && right {
                    breaks.push(i + 1);
                } else if i > 0 && chars[i - 1].is_alphanumeric() {
                    let end = i + chars[i..].iter().take_while(|&&ch| ch == '-').count();
                    if end > i + 1 && end < chars.len() && chars[end].is_alphanumeric() {
                        breaks.extend([i, end]);
                        i = end - 1;
                    }
                }
            }
            i += 1;
        }
        breaks.push(chars.len());
        for end in breaks {
            let gap = usize::from(start == 0 && !line.is_empty());
            if end - start <= width && line.len() + gap + end - start > width {
                lines.push(line.drain(..).collect());
            } else if gap > 0 && line.len() < width {
                line.push(' ');
            }
            for &ch in &chars[start..end] {
                if line.len() == width {
                    lines.push(line.drain(..).collect::<String>().trim_end().to_owned());
                }
                line.push(ch);
            }
            start = end;
        }
    }
    if !line.is_empty() {
        lines.push(line.into_iter().collect());
    }
    lines
}

impl Overlay for HelpPagesOverlay {
    fn properties(&self) -> OverlayProperties {
        OverlayProperties {
            expand_height: true,
            ..Default::default()
        }
    }
    fn hint(&self) -> &str {
        &self.request.hint
    }
    fn set_viewport(&self, rows: usize, _: usize) {
        self.height.set(rows);
    }
    fn render(&self, width: u16) -> Renderable<'_> {
        let settings = self.request.settings.as_ref();
        let loc = Localization::new(settings);
        let accent = color_role(settings, "accent");
        let muted = color_role(settings, "dim_text");
        let section = &self.request.section;
        let page = &section.pages[self.page];
        let number = self
            .request
            .page_number
            .replace("{current}", &(self.page + 1).to_string())
            .replace("{total}", &section.pages.len().to_string());
        let mut lines = vec![
            Line::styled(
                format!("{} {} — {}", section.icon, section.name, page.title),
                accent.bold(),
            ),
            Line::styled(number, muted),
            Line::default(),
        ];
        let mut body = Vec::new();
        for item in &page.items {
            body.push(Line::styled(format!("  {}", item.title), accent.bold()));
            body.extend(
                wrap(&item.body, usize::from(width).saturating_sub(4).max(20))
                    .into_iter()
                    .map(|line| Line::raw(format!("  {line}"))),
            );
            body.push(Line::default());
        }
        body.pop();
        let available = self.height.get().saturating_sub(4).max(1);
        let hidden = body.len().saturating_sub(available);
        lines.extend(body.into_iter().take(available));
        if hidden > 0 {
            let more = loc
                .t(
                    "shell.more_lines",
                    serde_json::json!({"n":hidden}).as_object().unwrap(),
                )
                .unwrap_or_default();
            lines.push(Line::styled(format!("  … {more}"), muted));
        }
        lines.push(Line::default());
        let mut dots = vec![Span::raw("  ")];
        for i in 0..section.pages.len() {
            let (glyph, paint) = if i == self.page {
                (symbol(settings, "menu_icons.enabled", "●"), accent)
            } else {
                (symbol(settings, "menu_icons.disabled", "○"), muted)
            };
            dots.push(Span::styled(glyph, paint));
            dots.push(Span::raw(" "));
        }
        lines.push(Line::from(dots));
        Renderable::Styled(Text::from(lines))
    }
    fn handle_key(&mut self, key: &str, _: Option<&Event>) -> bool {
        let count = self.request.section.pages.len();
        match key {
            "escape" | "c-c" | "q" | "Q" => self.finished = true,
            "left" | "up" | "h" | "k" => self.page = (self.page + count - 1) % count,
            "right" | "down" | "l" | "j" => self.page = (self.page + 1) % count,
            "home" => self.page = 0,
            "end" => self.page = count - 1,
            "pageup" => self.page = self.page.saturating_sub(3),
            "pagedown" => self.page = (self.page + 3).min(count - 1),
            key => {
                if let Some(index) = key
                    .parse::<usize>()
                    .ok()
                    .and_then(|i| i.checked_sub(1))
                    .filter(|i| *i < count)
                {
                    self.page = index;
                }
            }
        }
        true
    }
    fn is_finished(&self) -> bool {
        self.finished
    }
}

const DESCRIPTIONS_RU: &[(&str, &str)] = &[
("/new", "Начать новый диалог с пустым контекстом и очистить экран и историю прокрутки терминала. Текущая сессия сохранится и останется доступной через /sessions"),
("/branch", "Создать отдельную копию текущего диалога. Подходит для эксперимента, который не должен менять дальнейшую историю исходной сессии"),
("/git", "Открыть просмотр изменений Git. Здесь можно выбрать файлы, посмотреть diff, создать коммит, убрать изменения в stash или выполнить reset. Ctrl+B скрывает или показывает дерево файлов. Режим diff берётся из /ui"),
("/sessions", "Открыть каталог с поиском по названиям сессий. Ctrl+A переключает проекты, Ctrl+P закрепляет, Ctrl+R переименовывает, двойное Ctrl+D удаляет"),
("/export", "Скопировать текущий диалог целиком в буфер обмена как Markdown с общим количеством токенов и оценочной стоимостью сессии, включая субагентов: сообщения, ответы ассистента с моделью, временем и токенами, итоги работы с моделью и статистикой, а также вызовы инструментов с их входными данными и выводом, включая результаты фоновых команд и субагентов: завершённые вызовы по времени окончания, вызовы без записанного результата — в конце"),
("/compress", "Сжать старую часть контекста для модели, не удаляя полную историю. Во время сохранения терминал принимает ввод, а агент ждёт"),
("/reflect", "Вывести полный промпт рефлексии в историю терминала и попросить модель найти полезные выводы из текущей сессии для AGENTS.md"),
("/mentor", "Включить режим наставника, выбрать его модель и автоматически проверять каждое завершённое задание до принятия результата"),
("/api", "Открыть полноэкранный каталог провайдеров с поиском и столбцами Base URL, ключей, моделей и баланса. При добавлении провайдера модели загружаются автоматически, если его сервер отдаёт список. Ключ можно ввести сразу или пропустить для сервера без авторизации. Настроить адрес, формат запросов, ключи, модели, стриминг и кэширование промпта или подключить ChatGPT OAuth. В карточке аккаунта можно проверить число доступных сбросов лимитов и использовать один после подтверждения"),
("/models", "Выбрать модель, закрепить её по Ctrl+P в группе Pinned без удаления из списка провайдера, обновить каталоги API или настроить роутеры с таймером, одновременными запросами или автоматическим выбором модели"),
("/autoprune", "Настроить автоматическую экономию контекста: повторные чтения файлов, старые результаты инструментов и сжатие истории"),
("/proxy", "Открыть настройку общего прокси, сразу установить HTTP или SOCKS URL либо отключить прокси командой /proxy off"),
("/permissions", "Открыть полноэкранный список разрешений и настроить, какие действия инструментов разрешать, запрещать или подтверждать"),
("/sandbox", "Выбрать, какие папки доступны инструментам агента. Выбор сохраняется в настройках"),
("/tools", "Открыть полноэкранный список инструментов, которые можно включать и отключать нажатием Enter"),
("/plugin", "Открывается сразу, даже во время ответа агента. Установка плагинов из Git и локальных каталогов, маркетплейсы, включение, обновление и удаление. Space включает или отключает выбранный установленный плагин, Enter открывает его действия. Инструкции плагинов выполняются через очередь агента"),
("/skills", "Посмотреть и настроить пользовательские навыки. Можно создавать свои навыки и отключать ненужные"),
("/agents", "Системные и пользовательские роли: инструменты, модель и effort. Инструкции системных ролей защищены, пользовательские роли можно создавать, менять и удалять"),
("/ui", "Открыть компактную панель настроек темы, уведомлений, полных блоков и вида изменений файлов"),
("/keybinds", "Переназначить клавиши основного ввода с проверкой конфликтов и немедленным сохранением в config.json. Пустое значение восстанавливает стандартное сочетание, off отключает действие. Можно сбросить все сочетания. Клавиши меню не меняются"),
("/statusline", "Выбрать элементы строки статуса: провайдер, модель, баланс и лимиты, сообщения, токены и стоимость агентов, контекст, Git и очередь. Enter переключает и сохраняет элемент в ui.toml, предпросмотр над меню сразу показывает результат на фиктивных данных. Можно скрыть всю строку, сохранив отдельные настройки"),
("/plan", "Свернуть или развернуть панель текущего плана. Сами шаги и их состояния команда не меняет"),
("/help", "Открыть эту справку. Сначала выберите раздел, затем переключайте его страницы стрелками ← и →"),
("/poke", "Задать маскоту побочный вопрос вне истории диалога. Без вопроса показать подсказку"),
("/web", "Выберите источник и переместите его выше или ниже. Без ключа Tavily пропускается"),
("/mcp", "Управление MCP-серверами stdio и HTTP"),
("/lsp", "Управление LSP-серверами"),
("/helpers", "Выбрать модели-хелперы и их задачи, настроить API-ключи Groq и SubQ"),
("/prompts", "Управление постоянными пользовательскими инструкциями модели"),
("/params", "Параметры генерации и таймауты"),
("/lang", "Выбор языка интерфейса"),
("/stats", "Открыть обзор расходов, контекста и использования токенов по агентам. Ходы и история оформлены как обзор, со сводкой и таблицей. Стрелки выбирают строку, p меняет период истории. Число после команды ограничивает историю последними N днями"),
("/insights", "Создать HTML-отчёт по сохранённым диалогам или открыть управление готовыми отчётами"),
("/copy", "Скопировать последние ответы ассистента в системный буфер обмена. Число после команды задаёт количество ответов"),
("/tg", "Настроить Telegram-бота, проверить подключение и включить или отключить управление текущей сессией через Telegram. Если бот подключён к терминалу, отправьте ему /control или нажмите «Управление» после /start, чтобы увидеть экран и управлять мышью и клавиатурой. Ожидающее сообщение можно удалить из очереди кнопкой «Отменить» в ответе бота. Команда /export в боте отправляет историю текущей сессии файлом Markdown"),
];

const DESCRIPTIONS_EN: &[(&str, &str)] = &[
("/new", "Start a clean conversation and clear the terminal screen and scrollback. The current session remains saved and can be reopened through /sessions"),
("/branch", "Create an independent copy of the current conversation before exploring a different direction"),
("/git", "Review Git changes, select files, inspect diffs, create a commit, stash changes, or run reset. Ctrl+B hides or shows the file tree. Diff layout follows /ui"),
("/sessions", "Search session titles in a full-screen catalog. Ctrl+A toggles projects, Ctrl+P pins, Ctrl+R renames, and pressing Ctrl+D twice deletes"),
("/export", "Copy the complete current conversation to the clipboard as Markdown with total tokens and estimated session cost, including subagents: messages, assistant replies with model, duration, and tokens, working summaries with model and statistics, plus tool calls with their inputs and outputs, including background command results and subagents: completed calls by completion time and calls without a recorded result at the end"),
("/compress", "Summarize old active context without deleting stored history. The terminal accepts input while the agent waits for the save"),
("/reflect", "Print the full reflection prompt to terminal scrollback, then analyze the current session and propose reusable project guidance for AGENTS.md"),
("/mentor", "Enable mentor mode, choose its model, and review every completed task automatically until accepted"),
("/api", "Open the full-screen provider catalog with search and separate Base URL, key-count, model-count, and balance columns to configure endpoints, API formats, credentials, models, streaming, prompt caching, and multiple ChatGPT OAuth accounts. Open an account to check available limit resets and confirm before using one"),
("/models", "Select a model, pin or unpin it with Ctrl+P in the Pinned group with the provider ID after its label while keeping it under its provider, refresh API catalogs, or configure router timers, simultaneous requests or automatic model selection once per user turn"),
("/autoprune", "Control repeated-read deduplication, old tool-result folding, context compaction, and history compression"),
("/proxy", "Open proxy settings, set an HTTP or SOCKS URL directly, or disable the proxy with /proxy off"),
("/permissions", "Open the full-screen permission list to choose which tool actions run automatically, are denied, or require confirmation"),
("/sandbox", "Choose which folders agent tools can access. The selection is saved in settings"),
("/tools", "Browse tools with configurable availability in a full-screen catalog and toggle them with Enter"),
("/plugin", "Opens immediately even during an active agent turn. Plugin instructions enter the sequential agent queue. Switch searchable Plugins and Marketplaces tabs with left/right arrows. Plugins show their marketplace and each tab has an add action below the list. Space enables or disables the selected installed plugin, while Enter opens its actions. Browse plugin descriptions and repository links before installing, with animated progress. Manage local or Git plugins, marketplaces, enablement, updates and removal"),
("/skills", "Browse and manage user skills or create your own instruction packages"),
("/agents", "Separate system and user roles with tools, model and effort settings. System instructions are protected, user roles support creation, editing and deletion"),
("/ui", "Open the compact settings panel to choose a theme and configure notifications, full blocks, and patch diffs"),
("/keybinds", "Remap input shortcuts with conflict validation and immediate persistence in config.json. Empty input restores the default, off disables an action, and reset restores all shortcuts. Menu keys stay unchanged"),
("/statusline", "Choose status-line elements: provider, model, balance and limits, messages, agent tokens and costs, context, Git, and queue. Enter toggles and saves each element in ui.toml, and the fictional preview above the menu updates immediately. Hide the whole line without resetting individual choices"),
("/plan", "Expand or collapse the current task-plan panel without changing its steps"),
("/help", "Open this help. Choose a section first, then move through its pages with Left and Right"),
("/poke", "Ask the mascot a side question outside the conversation history, or show a usage hint without a question"),
("/web", "Select a search source and move it up or down. Tavily is skipped without a key"),
("/mcp", "Manage stdio and HTTP MCP servers"),
("/lsp", "Manage LSP servers"),
("/helpers", "Select helper models and action routes, or configure Groq and SubQ API keys"),
("/prompts", "Manage persistent user instructions for the model"),
("/params", "Configure generation parameters and timeouts"),
("/lang", "Choose the interface language"),
("/stats", "Open the responsive cost, context, and agent-usage overview. Turns and history share its summary and table layout. Use arrows to select rows and p to change the history period. Add a number to limit history to the latest N days"),
("/insights", "Generate an HTML report from saved conversations or manage existing reports"),
("/copy", "Copy recent assistant responses to the system clipboard. Add a number to choose how many"),
("/tg", "Configure a Telegram bot, test the connection, and enable or disable remote session control. When the bot is connected to the terminal, send /control or choose Control after /start to view the screen and use the mouse and keyboard. Waiting messages can be removed from the queue using Cancel in the bot's reply. Use /export in the bot to download the current session history as a Markdown file"),
];

fn russian_sections(
    localization: &Localization<'_>,
    icon: &dyn Fn(&str) -> String,
) -> Vec<HelpSection> {
    vec![
section("Команды", &icon("menu_icons.plan"), "Что делает каждая команда с / и когда её использовать", command_pages(localization)),
section("Ввод и файлы", &icon("menu_icons.keyboard"), "Как писать сообщения, прикладывать файлы и работать во время ответа", vec![
page("Сообщения", vec![
item("!command", "Если ввод начинается с !, весь оставшийся текст выполняется как shell-команда в рабочей папке без модели и отправки в Telegram. Пробелы, кавычки, |, &&, &, перенаправления и переносы строк сохраняются. Команда запускается при отправке, даже если агент занят. Пустой ! ничего не делает. Команды сохраняются в истории ввода, но не в контексте модели. Каждый запуск независим: cd и переменные окружения не сохраняются между командами. Enter на строке задачи печатает текущий вывод, Ctrl+X останавливает процесс. Результат показывается блоком shell. Разрешения инструментов модели к прямым командам не применяются"),
item("Настройка клавиш", "Ниже указаны стандартные сочетания. /keybinds меняет клавиши основного ввода с немедленным сохранением. Клавиши меню и Esc не меняются"),
item("Отправить или перенести строку", "Enter отправляет сообщение. Esc+Enter добавляет новую строку. То же самое произойдёт, если поставить \\ в конце строки и нажать Enter"),
item("Исправить уже поставленное в очередь", "Нажмите ↑ на пустом поле. Последнее ожидающее сообщение вернётся в редактор, а остальные сохранят свой порядок"),
item("Недавние команды", "Стрелки вверх и вниз листают историю ввода вне подсказок и меню. В нижней рамке под полем ввода видна позиция и общее количество, например 13/100, считая от самой новой записи. При возврате к текущему черновику счётчик скрывается"),
item("Писать, пока агент работает", "Поле ввода не блокируется во время ответа. Сообщения ставятся в очередь, а команды быстрого доступа, включая /tools, выполняются сразу. Над вводом видны до четырёх ожидающих сообщений с номерами. Сообщения, отправленные во время ответа, и обычные команды, включая /compress, ждут окончательного завершения работы агента и всех фоновых задач и субагентов. Если отправить обычное сообщение уже во время ожидания фона, оно уйдёт агенту без ожидания старой очереди"),
item("Очистить ввод или выйти", "Ctrl+D стирает весь текст основного поля ввода. Если поле пустое, нажмите дважды для подтверждения выхода"),
item("Остановить работу", "В меню и редакторах Ctrl+C работает как Esc. Вне этих окон Ctrl+C останавливает задачу и не меняет поле ввода. Первое нажатие просит агента остановиться, повторное отменяет текущую работу жёстко и ждёт завершения очистки без автоматического выхода. Дальнейшие нажатия во время очистки игнорируются и не завершают программу. Если выбрана строка задачи или субагента, Ctrl+X останавливает выбранную задачу. При фокусе на поле ввода Ctrl+X вырезает весь его текст в системный буфер обмена. Если копирование не удалось, текст сохраняется. В окне подробностей задачи Ctrl+X останавливает эту задачу. Метки прерванных задач однократно добавляются в начало следующего сообщения пользователя для модели"),
]),
page("Файлы в контексте", vec![
item("Передать конкретный файл", "Напишите @ и начните вводить путь, выберите файл стрелками и нажмите Enter для вставки. Поддерживаются кириллица и абсолютные пути внутри проекта. Пути с пробелами заключайте в кавычки: @\"мои заметки.txt\""),
item("Передать только нужные строки", "Укажите в сообщении, какие строки важны. Диапазоны после @пути не поддерживаются. Модель получает содержимое файла с пометкой, что перечитывать его не нужно. Большие файлы помечаются как неполные"),
item("Передать каталог или весь проект", "@src/ добавляет дерево каталога и содержимое подходящих файлов, а @all — весь проект. Для крупного проекта лучше передавать только нужные файлы"),
item("Открыть подсказки вручную", "Ctrl+Space показывает доступные slash-команды и пути к файлам"),
]),
page("Буфер обмена и изображения", vec![
item("Вставить текст", "Ctrl+V вставляет текст из системного буфера обмена. Вставка больше 5 000 символов всегда отображается компактным маркером, включая историю и автодополнение после перезапуска, но при отправке раскрывается полностью"),
item("Вставить изображение", "Ctrl+V или Ctrl+P сохраняет изображение из буфера и добавляет в сообщение маркер [imageN]. При отправке маркер заменяется самим изображением"),
item("Если основная модель не принимает изображения", "В настройках можно выбрать отдельную модель для изображений. В режиме fallback она используется только после ошибки основной модели, а в режиме обработки всех изображений — всегда"),
item("Переключить подробность вывода", "Ctrl+O переключает компактный и полный режимы истории, текущего рассуждения, ответа и предпросмотра инструментов, не сбрасывая вывод. Команды shell и пути файлов в ожидающих правках занимают по одной строке в обоих режимах. По умолчанию компактная история вмещает 100 000 символов фактического вывода, полная — 500 000. Скрытый текст и коды оформления не учитываются. Лимиты настраиваются через limits.compact_replay_chars и limits.expanded_replay_chars в ui.toml. Блоки остаются целыми, даже если последний блок не помещается в лимит. Сохранённая история и контекст модели не меняются. Slash-команды и их вывод видны только при запуске. Компактный предпросмотр результата инструмента ограничен 1 000 символов и показывает число скрытых строк. Настройка limits.compact_preview_chars применяется только к компактному предпросмотру. Если текущий вывод не помещается на экран, видны его последние строки, поле ввода и активные подсказки. Завершённые блоки целиком попадают в историю терминала"),
]),
]),
section("Режимы работы", &icon("menu_icons.modes"), "Чем отличаются Agent, Planning, Swarm и планы задач", vec![
page("Основные режимы", vec![
item("Agent — выполнить задачу", "Используйте по умолчанию. В этом режиме модель может читать проект, менять файлы, запускать команды и проверять результат"),
item("Planning — сначала разобраться", "Используйте, когда сначала нужен план без изменений в проекте. Доступны чтение файлов, поиск и вопросы пользователю"),
item("Swarm — Rust-сценарии для нескольких работников", "По умолчанию модель координирует работу через workflow. Напрямую отвечает на простые вопросы, уточняет объём задачи и делает точечные правки с очевидной проверкой. По пути или ID запускается актуальный скрипт из .necli/workflow/. В Agent вместо workflow доступен одиночный subagent"),
item("Переключение", "Tab циклически меняет режим. Новый режим применяется к следующему отправленному сообщению"),
]),
page("План задачи", vec![
item("План задачи", "Для многоэтапной работы агент ведёт список шагов с текущим статусом. /plan сворачивает или разворачивает эту панель, не удаляя сам план"),
]),
]),
section("Инструменты", &icon("menu_icons.commands"), "Какие действия доступны агенту и как управлять доступом", vec![
page("Проект и команды", vec![
item("read", "Читает текстовые файлы и каталоги, а также PDF, изображения, таблицы, DOCX и PPTX. В блокнотах Jupyter (.ipynb) показывает исходный текст ячеек под заголовками Cell N: без результатов выполнения. offset задаёт число пропускаемых строк с нуля, limit — число возвращаемых строк полного содержимого или списка каталога. По умолчанию offset=0 и limit=1000. Номера строк в результате начинаются с 1. Выбранный диапазон передаётся агентам без вырезания середины"),
item("grep", "Ищет текст по регулярному выражению или выводит файлы по маске. Скрытые каталоги, зависимости и кэши исключаются автоматически"),
item("patch_file и create_file", "patch_file точечно заменяет найденные участки существующего файла. По умолчанию изменённые фрагменты в заменённых строках подчёркиваются в обеих раскладках. create_file создаёт новый файл или полностью перезаписывает существующий"),
item("shell", "Запускает команды в рабочем каталоге. Долгие сборки и тесты могут работать в фоне, а результат придёт отдельным уведомлением"),
item("tasks", "Inspect background jobs and current-session subagent runs. Use include_finished for history or id for details. Use action: cancel with id to stop a job or run, optionally selecting a public 1-based worker_index"),
]),
page("Интернет и документы", vec![
item("web_search и web_fetch", "web_search находит свежие источники и показывает краткие результаты. web_fetch загружает полный текст выбранных страниц для проверки деталей"),
item("docx", "Создаёт, редактирует и показывает структуру документов Word. Настраивает таблицы и диаграммы. Принимает jsonPath при создании и сохраняет JSON рядом с документом через export_json"),
item("pptx", "Создаёт, редактирует, изучает, отрисовывает и проверяет презентации PowerPoint. Поддерживает редактируемые диаграммы и таблицы, печатные страницы заметок, ссылки, альтернативный текст и переходы между слайдами. Принимает jsonPath при создании и сохраняет JSON рядом с презентацией через export_json. Экспорт PDF требует LibreOffice. Синтаксис — в скилле pptx-mastery"),
item("poll", "Shows questions in a framed card with a question counter. Use Up/Down to select options and Left/Right to browse questions while preserving selections. Enter confirms an answer. For multiple selections, mark options with Space and activate Continue. The poll finishes when every question has a confirmed answer"),
]),
page("Доступ и интеграции", vec![
item("/tools", "Показывает только инструменты, которые можно включить или отключить нажатием Enter. Отключённый инструмент модель вызвать не сможет"),
item("/permissions", "Позволяет разрешить, запретить или каждый раз подтверждать действия инструментов. Правило действует до конца сессии, до выхода из программы или постоянно. Сброс в ask возвращает подтверждение для выбранного инструмента, даже если включено «Разрешить всё»"),
item("/sandbox", "Открывает доступ ко всем папкам, только к текущей папке или к списку папок через точку с запятой. Ограничения действуют даже после подтверждения в /permissions. Для shell нужен Linux с Bubblewrap"),
item("MCP", "Подключает внешние инструменты через настроенные stdio-серверы. После подключения их функции появляются в общем списке инструментов"),
]),
]),
section("Субагенты", &icon("menu_icons.skill"), "Когда делегировать работу и как устроены параллельные задачи", vec![
page("Когда использовать", vec![
item("Большое исследование", "Субагент полезен, когда нужно независимо изучить много файлов или проверить отдельную гипотезу, не раздувая основной контекст"),
item("Несколько независимых частей", "Параллельные задачи подходят только для областей, которые не меняют одни и те же файлы. Координатор собирает их результаты после завершения"),
item("Последовательные этапы", "Фазы выполняются по порядку, задачи внутри фазы могут идти параллельно. depends_on автоматически передаёт результаты указанных задач из предыдущих фаз"),
item("Ответ по JSON Schema", "В Swarm задайте task.schema, чтобы получить проверенное значение в result.output. Без схемы остаётся отчёт роли. Для verify со схемой скрипт сам оценивает ответ"),
item("Как Swarm распределяет работу", "До начала разработки координатор задаёт общие интерфейсы и распределяет независимые части параллельно. По умолчанию действуют модели ролей: scout выясняет недостающее, implement отвечает за изменения и локальные проверки, verify проверяет совместную работу частей. На доработку возвращаются только нерешённые пункты"),
]),
page("Пресеты и изоляция", vec![
item("Независимая проверка", "В Swarm depends_on передаёт отчёт implement и критерии, а workspace_from — снимок файлов. В изоляции verify должен указать одни и те же реализации в обоих полях. Скрипт решает, что делать с verdict: pass или fail"),
item("/agents", "Разделяет защищённые системные и редактируемые пользовательские роли. Для каждой настраиваются инструменты, модель и effort. Модель роли можно выбрать в каталоге как в /models с поиском и закреплением по Ctrl+P или вернуть маршрутизацию по умолчанию. Пользовательские роли наследуют конвейер и формат ответа scout, implement или verify. Пара model=default и provider=default использует настройки роли, конкретные ID переопределяют модель. Поле effort задачи переопределяет effort роли, default не передаётся провайдеру. Настройки verify применяются и к интеграционной проверке"),
item("Общий рабочий каталог", "По умолчанию субагенты сразу пишут в текущие файлы. Поэтому параллельным задачам обязательно назначают непересекающиеся пути"),
item("workflow.configure(true, None)?", "Создаёт отдельный Git-worktree для каждой задачи. Публикуются только реализации, выбранные через workflow.complete и прошедшие итоговую проверку. Рабочий checkout не меняется"),
item("Панель выполнения", "Панель показывает имя файла сценария без .rs и ход выполнения. В ней можно остановить весь прогон или отдельного работника. После запуска workflow главный агент переходит в ожидание и продолжает работу после получения результата. В headless вызов ждёт завершения скрипта. При успехе агент получает только значение из return или summary при публикации. Полные отчёты сохраняются отдельно"),
]),
]),
section("Сессии и контекст", &icon("menu_icons.context"), "Как сохраняются диалоги, ветки, токены и сжатие истории", vec![
page("Сессии", vec![
item("/new", "Начинает чистый диалог. Текущая история перед этим сохраняется автоматически и остаётся доступной через /sessions"),
item("/sessions", "Ищет по названиям диалогов и группирует их по закреплению и дате. Ctrl+A переключает проекты, Ctrl+P закрепляет, Ctrl+R переименовывает, двойное Ctrl+D удаляет"),
item("/branch", "Копирует текущую историю в новую независимую сессию. Используйте перед экспериментом, если хотите сохранить исходное направление разговора"),
item("search_sessions", "Search past saved messages across all projects with optional inclusive date_from and date_to in YYYY-MM-DD format using local message dates. Results include excerpts and archive paths, exclude the active session, and do not modify history"),
item("Что сохраняется", "В каталоге сессии хранятся сообщения, вызовы инструментов, количество токенов и стоимость. При открытии диалог снова показывается в терминале"),
]),
page("Контекст модели", vec![
item("/compress", "Заменяет старую часть активного контекста краткой выжимкой. Полная история на диске не удаляется и остаётся доступной для статистики и просмотра"),
item("/autoprune", "Управляет автоматической экономией контекста: не отправляет повторные чтения, сворачивает старые результаты инструментов и запускает LLM-сжатие по заданным порогам"),
item("Когда сжимать", "Сжатие полезно в длинном разговоре, когда близок лимит контекста или новая большая задача должна продолжить текущую сессию. Для несвязанной темы лучше /new"),
]),
page("Статистика и экспорт", vec![
item("/stats", "Адаптивный обзор расходов сессии, контекста, доли кэша и использования токенов по агентам. Ходы и история используют ту же рамку, сводку и выровненные таблицы, с подробностями выбранной строки внизу. Стрелки выбирают строку, p меняет период истории. Ввод показан без кэша, кэш указан отдельно. Число после команды ограничивает историю последними N днями"),
item("/insights", "Анализирует сохранённые диалоги выбранной моделью и создаёт самостоятельный HTML-отчёт с наблюдениями и рекомендациями"),
item("/copy [N]", "Копирует последние N ответов ассистента в системный буфер. Без числа копируется один последний ответ"),
]),
]),
section("Настройка", &icon("menu_icons.settings"), "Провайдеры, модели, интерфейс и внешние подключения", vec![
page("Провайдеры и модели", vec![
item("/api", "Добавляет и редактирует API-провайдеры, их адреса, формат запросов, ключи и модели. Здесь же подключаются отдельные аккаунты ChatGPT через OAuth с переключением в /models. В карточке аккаунта можно проверить число сбросов лимитов и подтвердить сброс"),
item("Несколько API-ключей", "Для одного провайдера можно хранить несколько ключей. У каждого настраиваются название, прокси, баланс и лимит RPM, а один ключ выбирается основным"),
item("/models", "Выбирает активную модель среди включённых провайдеров. Внизу списка можно одновременно обновить каталоги всех API-провайдеров с добавлением новых моделей или заменой списка, а также настроить роутеры с таймером ответа и последовательными, одновременными запросами или автоматическим выбором модели через helper либо отдельную модель решений с подсказкой выбора. Последовательный режим начинает с последнего рабочего маршрута. Число кругов и пауза между ними настраиваются в карточке роутера. По умолчанию — один круг и пауза 2 секунды, если есть следующий круг. Значение 0 отключает паузу. Модель переключается сразу, даже если агент работает. Незавершённый запрос без запущенных инструментов повторяется на новой модели, а результаты уже запущенных инструментов передаются ей в следующем запросе"),
item("/proxy", "Задаёт общий HTTP или SOCKS-прокси для API провайдеров и Telegram. Прокси отдельного ключа, если он указан, относится только к этому ключу"),
]),
page("Общие настройки", vec![
item("/helpers, /params, /prompts", "Выбор вспомогательных моделей, настройка ключей Groq и SubQ, параметры генерации и пользовательские инструкции. Выбранная модель, параметры и активная роль меняются только в текущем экземпляре и сохраняются как значения по умолчанию для новых запусков. Библиотека сохранённых ролей общая для одного каталога данных"),
item("/lsp, /mcp", "Enter включает и выключает сервер прямо в списке. Пробел отмечает серверы для нижней кнопки «Удалить выбранные». Круглые индикаторы показывают включённость без надписей «вкл/выкл» и квадратных отметок. Выбранные для удаления серверы отмечены галочкой справа. Названия строк выровнены. Автодиагностика, остановка и удаление LSP находятся в одной секции. В MCP добавление и удаление находятся в одной секции, кнопки «Переподключить всё» нет"),
item("/ui, /keybinds, /lang", "Темы, уведомления, блоки и вид изменений файлов находятся в /ui. /keybinds переназначает клавиши основного ввода без изменения клавиш меню. Enter переключает уведомления и вид изменений прямо в строке с текущим значением. Оба уровня выбора блоков оформлены компактными рамками. Enter сразу переключает и сохраняет блок без Space и отдельного подтверждения. Оформление редактируется в ui.toml. Язык меняется в /lang"),
item("/statusline", "Enter переключает видимость провайдера, модели, баланса и лимитов, сообщений, токенов и стоимости основного агента и субагентов, контекста, Git и сводки очереди. Настройки сохраняются в секции statusline файла ui.toml. Предпросмотр над меню использует фиктивные данные и обновляется сразу после каждого переключения. Десять сегментов индикатора контекста включаются на 0%, 5%, 10%, 15%, 30%, 50%, 65%, 80%, 90% и 100%. Первый виден даже при нулевом использовании, пять сегментов заполнены при 30%. Общий цвет заполненных сегментов зависит от их количества: половина бара жёлтая, полный бар красный. Между порогами цвет не меняется. Все включённые секции видны даже в пустой сессии. На узком терминале предпросмотр переносится, а не скрывает секции. За пределами меню отображаются настоящие данные. Для роутера показываются лимиты только того аккаунта, который последним ответил через него в текущем чате. Отключение всей строки сохраняет выбор отдельных элементов. Скрытые элементы не возвращаются при уменьшении ширины терминала. Уведомления и управление очередью остаются доступны"),
item("/poke, /insights", "Вопросы маскоту, создание и управление отчётами Insights"),
]),
page("Внешний вид и Telegram", vec![
item("/ui", "Выбирает встроенную или пользовательскую тему без перезапуска, меняя extend в ui.toml. У трёх встроенных тем (necli, moss-paper и observatory) есть светлый и тёмный варианты. Пользовательские TOML-файлы из папки themes рядом с ui.toml обнаруживаются при открытии меню и отображаются как themes/имя. Цвета, символы и остальные параметры оформления редактируются вручную в TOML-секциях. Палитра задаётся в colors, стили Markdown — в markdown_styles, а оформление кода — в styles.inline_code и syntax. В подменю «Отображение diff» можно отдельно переключить раскладку и подчёркивание изменений в патчах. Подчёркивание не меняет цвет текста. Правый отступ блоков Create и Patch задаётся через spacing.file_preview_right_margin. Windows Terminal применяет colors.bg_output ко всему окну и при выходе возвращает цвета фона и курсора из профиля. В других консолях Windows фон меняется только в области интерфейса. Личные переопределения сохраняются при смене темы"),
item("/tg", "Настраивает Telegram-бота и chat ID, проверяет соединение и включает мост. При каждом подключении сообщения и нажатия кнопок за время отключения отбрасываются. После подключения события текущей сессии зеркалируются в Telegram. Бот сообщает о запуске и штатной остановке агента на выбранном языке. Фото, отправленные как фото, агент получает как изображения. Файлы, включая изображения, отправленные как документы, сохраняются в папку attachments сессии и передаются агенту по пути. Голосовые сообщения расшифровываются через Groq. Попросите агента из терминала или чата отправить файл в Telegram без отдельного подтверждения"),
item("Telegram как удалённый интерфейс", "Из Telegram можно отправлять сообщения, менять модель и режим, останавливать работу и следить за фоновыми задачами и субагентами. Статус и настройки не ждут очереди ответов. В паузе workflow модель меняется сразу. Во время активного хода бот подтверждает выбор и применяет его после завершения или паузы без остановки задачи. Кнопка «Прервать» останавливает активный ход или ожидающий workflow. Если клиент разделил длинное задание, бот собирает части в одну задачу и закрепляет карточку-превью. Откройте «Настройки» в боте: там объясняется, для чего нужен каждый раздел и с чего начать. Кнопка «Сессии» открывает каталог рабочей папки с поиском по названию и дате, закреплением и статистикой сессий. При продолжении бот показывает до пяти превью задач в формате живого статуса с нумерацией вызовов инструментов, каждое с финальным ответом"),
item("Фоновые запуски в превью задачи Telegram", "В любом режиме, включая тихий, запуски workflow, субагентов и фоновых команд появляются под превью задачи: одна кнопка в ряду, до трёх запусков на странице. Кнопки переключают содержимое того же сообщения. В workflow откройте работника по номеру и вернитесь к списку через «Сводка». Первая кнопка в деталях возвращает к превью задачи. После завершения открытая карточка показывает итог и остаётся на экране, пока вы не вернётесь к превью задачи"),
item("HTTP-сервер", "Команда serve запускает отдельный HTTP API на 127.0.0.1:8080. GET /health проверяет доступность. POST /run принимает JSON с prompt и необязательным stream для SSE. Каждый запрос начинает отдельный диалог. --token или NECLI_SERVE_TOKEN включает Bearer-авторизацию, обязательную вне loopback. Действия с подтверждением запрещены, если их не разрешают сохранённые правила или --allow-all"),
]),
]),
]
}

fn english_sections(
    localization: &Localization<'_>,
    icon: &dyn Fn(&str) -> String,
) -> Vec<HelpSection> {
    vec![
section("Commands", &icon("menu_icons.plan"), "What each / command does and when to use it", command_pages(localization)),
section("Input and files", &icon("menu_icons.keyboard"), "Messages, project files, clipboard content, and the queue", vec![
page("Messages and files", vec![
item("!command", "Start input with ! to run all remaining text as a shell command in the workspace without calling the model or mirroring it to Telegram. Spaces, quotes, |, &&, &, redirections, and newlines retain their shell meaning. Submission starts execution immediately even while the agent is busy. A bare ! does nothing. Commands stay in input history, not model context. Each process is independent: cd and environment changes do not persist across submissions. Enter on the task row opens the live output menu, Ctrl+X stops the process. Final output uses a shell block. Model-tool permissions do not apply to direct commands"),
item("Custom shortcuts", "The shortcuts below are defaults. Change main-input keys through /keybinds with immediate persistence. Menu keys and Escape stay unchanged"),
item("Send or add a line", "Enter sends the message. Esc+Enter or a trailing backslash inserts a newline without sending"),
item("Keep typing during a run", "New messages and non-immediate commands enter the queue while the current response continues. Immediate commands, including /tools, open without waiting. Numbered message previews appear above the input. Messages submitted during a response and ordinary commands such as /compress stay queued until the agent finishes and no background jobs or subagents remain. New messages submitted during a background pause go to the agent without waiting for the earlier queue"),
item("Edit a queued message", "Press Up on an empty input field to bring the newest waiting message back into the editor"),
item("Recent commands", "Up and Down browse input history outside completions and overlays. The lower frame beneath the input shows position/total, such as 13/100, counting from the newest entry. Returning to the current draft hides the counter"),
item("Stop work", "In menus and editors, Ctrl+C works like Esc. Outside overlays, it interrupts work without changing input. Press again to force cancellation and wait for cleanup without an automatic exit. Further presses during cleanup are ignored and never force process exit. In task detail overlays, Ctrl+X cancels the displayed task without waking the main agent. One-time interruption markers are prepended to the next user message sent to the model"),
item("Attach project context", "Use @path for a file or directory, including Unicode names and absolute paths inside the project. Quote spaces as @\"my notes.txt\". @all attaches the project. Tell the model which lines matter in your message. Included contents are labeled so the model can use them without rereading. Large files are marked as partial. Ctrl+Space opens completion, arrows select a path, and Enter inserts it"),
]),
page("Clipboard and output", vec![
item("Clear input or exit", "Ctrl+D clears all text in the main input. When it is empty, press twice to confirm exit"),
item("Cut input", "Ctrl+X cancels the selected task or subagent when a task row has focus. When an input field has focus, it cuts the entire field to the system clipboard. If copying fails, the input is preserved"),
item("Paste text", "Ctrl+V reads text from the system clipboard. Pastes above 5,000 characters stay compact in recalled history and history suggestions after restart but are expanded when sent"),
item("Paste an image", "Ctrl+V or Ctrl+P stores the clipboard image and inserts an [imageN] marker that sends the actual image to the model"),
item("Image fallback", "Configure an image model to describe photos after the first failed main-model request, including photos restored from history. Successful requests keep the original photos in history. The all-images mode describes new photos before the main request"),
item("Compact or full output", "Ctrl+O toggles compact or expanded history, live reasoning, the active answer block and streamed tool previews without resetting live output. Live shell commands and pending patch paths stay on one line in both modes. The default replay budgets are 100,000 rendered characters in compact mode and 500,000 in expanded mode, excluding hidden text and ANSI sequences. Configure limits.compact_replay_chars and limits.expanded_replay_chars in ui.toml. Blocks remain whole, including a newest block that exceeds the budget. Saved history and model context are unchanged. Slash commands and their output are shown only when executed, not during replay. Compact tool results also stop at 1,000 visible characters. Both line and character limits show the number of hidden lines, combining omitted wrapped preview rows and lines already hidden by the per-tool limit without changing saved results or model-visible data. Configure limits.compact_preview_chars in ui.toml. Expanded tool blocks bypass the preview limit. Oversized live output shows its newest rendered rows while keeping input and active completions visible. Completed blocks are printed in full to terminal history"),
]),
]),
section("Working modes", &icon("menu_icons.modes"), "Agent, Planning, Swarm, and task plans", vec![
page("Modes", vec![
item("Agent", "The default mode for inspecting the project, changing files, running commands, and checking the result"),
item("Planning", "A read-only mode for investigation and planning before any project changes are made"),
item("Swarm", "The coordinator uses workflows by default. Simple questions, scoping and localized edits with an obvious check can be handled directly. A path or ID runs the current script in .necli/workflow/. Identical runs reuse successful tasks, including from interrupted runs. Editing the script resets reuse. Keep the script deterministic: random generators are not allowed"),
item("Switch modes", "Tab cycles through modes and applies the selected mode to the next submitted message"),
]),
page("Task plans", vec![
item("Task plan", "Multi-step work can maintain a checklist with statuses. /plan only expands or collapses its live panel"),
]),
]),
section("Tools", &icon("menu_icons.commands"), "Project actions, web access, documents, and permissions", vec![
page("Project tools", vec![
item("read and grep", "Read supported files and sorted directories with a zero-based offset counting skipped lines and a limit counting returned lines. Unknown file formats return an error listing supported formats. Jupyter notebooks (.ipynb) show cell sources under Cell N: headings without execution outputs. Defaults are offset=0 and limit=1000, while output line numbers start at 1. Preserve the entire selected range for main agents and subagents. Search project text and paths without scanning dependencies and caches"),
item("patch_file and create_file", "Apply exact edits to an existing file or create and fully overwrite a file. By default, patch previews underline changed fragments within replacement lines in both layouts"),
item("shell", "Run commands in the working directory using Bash on POSIX and PowerShell on Windows, with UTF-8 input/output and background execution for long builds and test suites"),
item("tasks", "Inspect background jobs and current-session subagent runs. Use include_finished for history or id for details. Use action: cancel with id to stop a job or run, optionally selecting a public 1-based worker_index"),
item("expand_tool_result", "Retrieve the complete text of a result that was shortened to protect the active context"),
]),
page("Web, office, and access", vec![
item("Web", "Search for current sources or fetch specific pages"),
item("DOCX", "Create, edit, and inspect Word documents. Customize tables and charts. Pass jsonPath to create from JSON or use export_json to save JSON next to the document"),
item("PPTX", "Create, edit, inspect, render, and validate PowerPoint presentations with editable charts and tables, printable speaker notes, links, alternative text, and slide transitions. Pass jsonPath to create from JSON or use export_json to save JSON next to the presentation. PDF export requires LibreOffice. See the pptx-mastery skill for syntax"),
item("poll", "Shows questions in a framed card with a question counter. Use Up/Down to select options and Left/Right to browse questions while preserving selections. Enter confirms an answer. For multiple selections, mark options with Space and activate Continue. The poll finishes when every question has a confirmed answer"),
item("/tools", "Only tools with configurable availability are listed. Toggle the selected tool with Enter. A disabled tool cannot be called by the model"),
item("/permissions", "Choose which tools run automatically, are denied, or require confirmation for the session, process, or permanently. Resetting one tool to ask restores confirmation even after Allow all. Excludes finish, compress_history and poll, which need no permission checks"),
item("/sandbox", "Allow all folders, only the current folder, or a semicolon-separated list. Permission grants cannot override this limit. Restricted shell requires Linux with Bubblewrap"),
]),
]),
section("Subagents", &icon("menu_icons.skill"), "Delegation, parallel work, phases, presets, and isolation", vec![
page("Delegation", vec![
item("How Swarm divides work", "Before implementation the coordinator defines shared interfaces and assigns independent parts in parallel. Tasks use configured role models by default. Scouts find missing facts, implementers make and check changes, and a verifier tests the combined behavior. Only unresolved findings go back to their owners"),
item("Parallel tasks", "Each workflow supports up to 500 tasks, with up to 100 per phase. At most 50 subagents can run simultaneously. Set subagent.max_concurrency to a lower value to limit parallelism. Tasks in the same wave must own different files because they write directly to the shared working directory by default"),
item("Phases and dependencies", "Phases run in order. depends_on transfers reports and criteria from earlier phases. workspace_from inherits committed files. In isolation, verify must list the same implementations in both fields"),
item("Scout limits", "Scout stays within the assigned scope. Tools remain available without a cumulative call cap. Repeated identical calls are rejected, and a scout that repeatedly makes no new executable calls is stopped. Wall-clock and context budgets still apply"),
item("Final answers", "Workers use their role's report unless the workflow sets task.schema. The validated JSON value is returned in result.output. With a schema, the script interprets verify output itself"),
item("Research progress", "Workers have no research-call limit or research-progress stop condition. Only scouts receive reminders to return findings. Implement, verify and merge receive no progress reminders. Wall-clock and context budgets still apply"),
item("Tool protocol", "For standard role reports, textual XML tool calls and JSON batch envelopes are stopped before their arguments enter worker output. Workers receive up to two native-call corrections, then fail with a protocol error"),
item("Independent verification", "Without a custom schema, Swarm verify returns pass or fail independently of execution status. The Rust workflow decides whether to retry, stop or continue. A separate review gates isolated publication"),
item("Presets", "/agents separates protected system roles from editable user roles. Configure tools, default model and effort for each role. Role models use the searchable /models catalog with pinning and a default routing option. User roles inherit a scout, implement or verify pipeline and answer contract. Use model=default and provider=default for role routing, or concrete IDs to override it. Task effort overrides role effort. Default effort is omitted from provider requests. Verify settings also apply to integration review"),
]),
page("Isolation and progress", vec![
item("workflow.configure(true, None)?", "Use a separate Git worktree for each task. Return workflow.complete with selected implementation results to publish only those changes after final review"),
item("Shared mode", "Without isolation, completed edits already exist in the current working directory and must not overlap"),
item("Live panel", "Phase and label names identify each task and let you inspect waiting, active, and completed work. Invalid arguments appear on the second line of the tool block"),
item("Workflow reports", "On success the agent receives only the script's return value or publication summary. Full reports are archived separately. Live progress shows the source filename without .rs and lets you cancel the workflow or individual workers"),
item("Automatic waiting", "Interactive Agent and Swarm pause the main agent while delegation runs. New messages submitted during the pause go to the agent without stopping background work or releasing the earlier queue. Headless workflows wait for the final result in the tool call"),
]),
]),
section("Sessions and context", &icon("menu_icons.context"), "Saved conversations, branches, compression, and usage", vec![
page("Sessions", vec![
item("/new", "Start a clean conversation while preserving the current session on disk"),
item("/sessions", "Search session titles and browse pinned and date sections. Ctrl+A toggles projects, Ctrl+P pins, Ctrl+R renames, and pressing Ctrl+D twice deletes. Large histories offer tail, full replay or no display before loading messages, without changing model context"),
item("search_sessions", "Search past saved messages across all projects with optional inclusive date_from and date_to in YYYY-MM-DD format using local message dates. Results include excerpts and archive paths, exclude the active session, and do not modify history"),
item("/branch", "Create an independent copy of the current conversation before exploring another direction"),
item("/compress", "Replace old active model context with a summary while preserving the complete stored history"),
]),
page("Context and reports", vec![
item("/autoprune", "Configure repeated-read deduplication, old tool-result folding, context compaction, and model-based history compression"),
item("/stats", "View the responsive overview of session cost, context, cache share and agent usage. Turns and history share its frame, summary and aligned tables, with selected-row details below. Use arrows to select rows and p to change the history period. Input excludes cache reads shown separately. Add a number to limit history to the latest N days"),
item("/insights", "Analyze stored conversations and generate a standalone HTML report"),
item("/copy [N]", "Copy the latest N assistant responses to the system clipboard"),
]),
]),
section("Settings", &icon("menu_icons.settings"), "Providers, models, interface options, and integrations", vec![
page("Providers and models", vec![
item("/api", "Manage provider endpoints, API formats, credentials, models, streaming, prompt caching, and separate ChatGPT OAuth accounts selectable in /models. Open an account to check available limit resets and confirm before using one. Adding a provider imports available models automatically. Enter its API key or skip it for an endpoint that does not require authentication"),
item("Multiple credentials", "Give each credential a name, proxy, balance, and RPM limit, then choose the primary credential"),
item("/models", "Select the active model, refresh API catalogs, and configure routers with response timers, sequential or simultaneous requests, or automatic selection using a helper or separate decision model with optional routing guidance. Sequential mode starts with the last working route. Set the maximum number of passes and the pause between them in the router details. The defaults are one pass and a two-second pause if another pass remains. Set the pause to 0 to skip it. The selection takes effect immediately, even during an active turn. An unfinished request without started tools restarts on the new model. Results from tools that already started are sent to the new model in the next request"),
item("/proxy", "Set the global HTTP or SOCKS proxy for provider and Telegram API requests"),
]),
page("Interface and integrations", vec![
item("/helpers, /params, /prompts", "Configure helper models, Groq and SubQ API keys, generation parameters, and model instructions. Model selection, generation parameters, and the active role change only in this invocation and are saved as defaults for future launches. Saved roles share a library within the same data root"),
item("/lsp, /mcp", "Enter toggles a server directly in the list. Space marks servers for the bottom Delete selected action. Round icons indicate state without on/off text or square checkboxes. Servers selected for deletion have a right-aligned checkmark. Row labels share the same indentation. LSP auto-diagnostics, stop-all, and deletion share one section. MCP addition and deletion share one section without a reconnect-all button"),
item("/ui, /lang", "Choose a built-in or custom theme and configure notifications, blocks, and patch diffs in /ui. The three built-in themes (necli, moss-paper, and observatory) each have dark and light variants. Set palette roles in colors, Markdown styles in markdown_styles, and code styling in styles.inline_code and syntax. Enter toggles notifications directly. The Diff display submenu has separate toggles for layout and underlining changed patch fragments. Underlining preserves the existing text colors. Both levels of block selection use compact frames. Enter immediately toggles and saves each block without Space or a separate confirmation. Edit appearance sections in ui.toml, with one parent file in extend. Menu icons, panel borders, spacing, animations, and text styles have dedicated TOML sections. ANSI emphasis reads styles.strong and styles.secondary. Preview widths, tool and subagent summary widths, reasoning gutter, and progress-bar width are in limits. Task-history indentation and plan indentation are in spacing. Use spacing.file_preview_right_margin for the right margin of Create and Patch blocks. Git and patch previews share colors.diff_add_fg, colors.diff_add_bg, colors.diff_del_fg and colors.diff_del_bg. Windows Terminal applies colors.bg_output and restores the profile background and cursor on exit. Other Windows consoles paint the interface area only. On Unix, the background changes only if the terminal reports its original color, which is restored on exit. Theme selection preserves local overrides and applies without restarting. Appearance is cached during each response, and manual TOML edits apply on the next message or slash command. The menu rescans user TOML files in the themes directory next to ui.toml and lists them as themes/name. Choose the language in /lang"),
item("/keybinds", "Customize input shortcuts. Use ctrl+j, alt+enter, function keys or navigation keys. Empty input restores the default, off disables an action, and reset restores all defaults. Conflicts are rejected, changes apply immediately and persist in config.json, and menu keys stay unchanged"),
item("/statusline", "Use Enter to toggle provider, model, balance and limits, messages, main-agent and subagent tokens and costs, context, Git, and the queue summary. Choices are saved under statusline in ui.toml. The preview above the menu uses fictional data and updates immediately after each toggle. The ten context-bar segments activate at 0%, 5%, 10%, 15%, 30%, 50%, 65%, 80%, 90%, and 100% usage. The first is visible even at zero usage, and five segments are filled at 30%. All filled segments share one color based on the filled fraction: half-filled bars are yellow and fully filled bars are red. The color stays unchanged between segment thresholds. Every enabled section is visible even in an empty session. Narrow terminals wrap the preview instead of omitting sections. Real data remains in use outside the menu. For a router, subscription limits come only from the account that last served it in the current chat. Hiding the whole line preserves individual choices. Hidden elements stay hidden in narrow terminals. Notices and queue controls remain available"),
item("/poke, /insights", "Ask the mascot questions and generate or manage reports"),
item("Background runs in the Telegram task preview", "In every delivery mode, including Silent mode, running workflows, subagents and background commands appear as buttons below their task preview, one per row and up to three per page. Each button shows the task or workflow name after 🤖, or the command after ⏳. The buttons switch views in the same message. Select a workflow worker by number and choose Overview to go back to the worker list. The first button in details returns to the task preview. When an entry finishes, its button disappears from the task preview. Open details show the final status and stay on screen until you go back"),
item("/tg", "Connect a Telegram bot, test the connection, and mirror the current session for remote control and progress tracking. Status and settings bypass queued agent output. Model selection applies immediately during a workflow wait. During an active turn the bot acknowledges the choice and applies it when the turn finishes or pauses. Interrupt stops the active turn or the workflow it is waiting for. Each connection discards messages and button interactions accumulated while offline. The bot announces agent startup and graceful shutdown in the configured language. Photos sent as photos reach the agent as images. Files, including images sent as documents, are saved in the receiving session's attachments directory and passed to the agent by path. Telegram voice notes are transcribed through Groq. Ask the agent from the terminal or the chat to send a file to Telegram without a separate confirmation. When the client splits a long task, the bot combines its parts and pins the task preview card. Open Settings in the bot for an explanation of each section and how to get started. Use the Sessions button to search the current workspace by title or date, pin sessions, and view their statistics. Continuing replays up to five task previews in the live status layout with numbered tool calls, each followed by the final answer"),
item("HTTP server", "The serve command starts a separate HTTP API on 127.0.0.1:8080. GET /health checks liveness. POST /run accepts a JSON prompt and optional stream flag for SSE. Each request starts an isolated conversation. Use --token or NECLI_SERVE_TOKEN for Bearer authentication, required outside loopback. Tools requiring confirmation are denied unless configured rules or --allow-all permit them"),
item("Runtime data", "Configuration, sessions, skills, agent presets, and other persistent state live under .data"),
]),
]),
]
}

#[cfg(test)]
mod wrap_tests {
    #[test]
    fn russian_and_english_hyphenation_matches_textwrap() {
        assert_eq!(
            super::wrap("как shell-команда в папке", 11),
            ["как shell-", "команда в", "папке"]
        );
        assert_eq!(super::wrap("foo --api bar", 6), ["foo", "--api", "bar"]);
        assert_eq!(super::wrap("longidentifier", 5), ["longi", "denti", "fier"]);
    }
}
