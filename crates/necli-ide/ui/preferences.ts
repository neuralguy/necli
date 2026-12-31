import type { Catalogue, Services, SettingsPage } from './types.ts'

import { type Translate, translator } from './locale.ts'

const sectionsFor = (tr: Translate) => ({
  editor: {
    title: tr('Редактор', 'Editor'),
    description: tr(
      'Внешний вид и отображение кода во всех проектах IDE.',
      'Appearance and code display across all IDE projects.',
    ),
  },
  project: {
    title: tr('Проект и панели', 'Project and panels'),
    description: tr(
      'Проверки, доверие к папке и расположение панелей текущего проекта.',
      'Checks, folder trust and panel layout for this project.',
    ),
  },
  models: {
    title: tr('Модели и API', 'Models and APIs'),
    description: tr(
      'Подключения хранятся в общем профиле. Выбор модели действует в этом окне.',
      'Connections are saved in the shared profile. The selected model applies to this window.',
    ),
  },
  agent: {
    title: tr('Агент и Swarm', 'Agent and Swarm'),
    description: tr(
      'Как агент будет выполнять следующий запрос и распределять работу.',
      'How the agent handles your next request and delegates work.',
    ),
  },
  tools: {
    title: tr('Инструменты и права', 'Tools and permissions'),
    description: tr(
      'Набор инструментов хранится в профиле. Разрешения можно задать для сессии, окна или навсегда.',
      'Tools are saved in the profile. Set permissions for this session, this window or permanently.',
    ),
  },
  servers: {
    title: tr('MCP и LSP', 'MCP and LSP'),
    description: tr(
      'Внешние инструменты и языковые серверы для диагностики кода.',
      'External tools and language servers for code diagnostics.',
    ),
  },
  telegram: {
    title: 'Telegram',
    description: tr(
      'Подключение к чату IDE и уведомления бота в общем профиле.',
      'Connect to IDE chat and manage bot notifications in the shared profile.',
    ),
  },
})

const preferences = (tr: Translate) =>
  [
    {
      section: 'editor',
      id: 'theme',
      title: tr('Цветовая тема', 'Color theme'),
      description: tr(
        'Цвета интерфейса и подсветки синтаксиса.',
        'Interface colors and syntax highlighting.',
      ),
      aliases:
        'appearance color scheme theme dark light оформление фон светлая тёмная светлую тёмную тему темы режим вид',
    },
    {
      section: 'editor',
      id: 'language',
      title: tr('Язык интерфейса', 'Interface language'),
      description: tr('Для всех приложений в профиле.', 'Shared across apps in this profile.'),
      aliases: 'русский английский язык language russian english locale',
    },
    {
      section: 'editor',
      id: 'diff',
      title: tr('Сравнение версий', 'Diff layout'),
      description: tr(
        'Показывать изменения в две колонки или в одном списке.',
        'Show changes side by side or in a single list.',
      ),
      aliases: 'diff.mode inline side by side колонки рядом друг под другом изменения патч',
    },
    {
      section: 'editor',
      id: 'font',
      title: tr('Размер шрифта', 'Font size'),
      description: tr('Высота символов кода в пикселях.', 'Code font size in pixels.'),
      aliases: 'текст масштаб кегль увеличить уменьшить шрифт font size fontsize zoom px',
    },
    {
      section: 'editor',
      id: 'tabs',
      title: tr('Ширина табуляции', 'Tab width'),
      description: tr(
        'Сколько пробелов занимает символ Tab. Содержимое файла не меняется.',
        'Spaces used to display a tab. File contents stay unchanged.',
      ),
      aliases: 'отступы размер таба табы пробел tabsize tab size indent spaces',
    },
    {
      section: 'editor',
      id: 'wrap',
      title: tr('Перенос длинных строк', 'Word wrap'),
      description: tr(
        'Умещать строки по ширине редактора без горизонтальной прокрутки.',
        'Wrap long lines to fit the editor without horizontal scrolling.',
      ),
      aliases: 'переносить длинные строки переносы текста line word wrap wrapping wordwrap',
    },
    {
      section: 'project',
      id: 'command',
      title: tr('Команда проверки', 'Check command'),
      description: tr(
        'Запускается по F5 из корня проекта. Пустое поле оставляет выбор команды до запуска.',
        'Press F5 to run from the project root. Leave blank to choose a command at run time.',
      ),
      aliases: 'проверка сборка тесты тестирование запуск терминал build run command test checks',
    },
    {
      section: 'project',
      id: 'trust',
      title: tr('Доверие к папке', 'Folder trust'),
      description: tr(
        'Для работы с Git, агентом и терминалом нужно разрешить запуск команд в проекте.',
        'Allow commands in this project to use Git, the agent and the terminal.',
      ),
      aliases: 'безопасность ограниченный режим доверять папка trust trusted workspace security',
    },
    {
      section: 'project',
      id: 'panels',
      title: tr('Расположение панелей', 'Panel layout'),
      description: tr(
        'Вернуть исходные размеры и видимость панелей кода, чата и ревью.',
        'Restore the default size and visibility of the code, chat and review panels.',
      ),
      aliases: 'сброс сбросить восстановить панели окно проводник раскладка вывод reset layout sidebar',
    },
    {
      section: 'models',
      id: 'model',
      title: tr('Провайдер и модель', 'Provider and model'),
      description: tr(
        'Для следующего запроса в этом окне. Текущий ответ и очередь не изменятся.',
        'Applies to the next request in this window. The current response and queue are unaffected.',
      ),
      aliases:
        'выбор выбрать сменить список контекст провайдеры провайдеров model provider context active_api_model',
    },
    {
      section: 'models',
      id: 'provider',
      title: tr('Добавить провайдера', 'Add provider'),
      description: tr(
        'Укажите формат, базовый адрес, ключ API и идентификатор модели.',
        'Enter the format, base URL, API key and model ID.',
      ),
      aliases:
        'подключить подключение сервис токен апи ключ ключи аккаунт новый сервер модель base url endpoint api key token provider add model id',
    },
    {
      section: 'agent',
      id: 'mode',
      title: tr('Режим работы', 'Agent mode'),
      description: tr(
        'Выбор синхронизирован с чатом в этом окне. На уже отправленные запросы не влияет.',
        'Synced with chat in this window. Does not affect requests already sent.',
      ),
      aliases: 'план планирование рой сварм агент agent planning mode чат chat swarm',
    },
    {
      section: 'agent',
      id: 'minimal',
      title: tr('Компактный вывод', 'Compact output'),
      description: tr(
        'Сворачивать результаты вызовов в чате и скрывать время выполнения.',
        'Collapse call results in chat and hide execution times.',
      ),
      aliases: 'minimal display_minimal краткий минимальный',
    },
    {
      section: 'agent',
      id: 'limit',
      title: tr('Параллельные субагенты', 'Concurrent subagents'),
      description: tr(
        'Сколько исполнителей могут работать одновременно в одном запуске. Общий профиль.',
        'Maximum number of workers running at once per run. Shared across the profile.',
      ),
      aliases:
        'лимит потоков количество агенты агентов субагентов параллелизм параллельность одновременные задач воркеры workers subagent.max_concurrency limit parallel',
    },
    {
      section: 'servers',
      id: 'connect',
      title: tr('Подключение интеграций', 'Connect integrations'),
      description: tr(
        'Запустить настроенные интеграции в доверенном проекте и обновить список инструментов.',
        'Start configured integrations in a trusted project and refresh the tool list.',
      ),
      aliases: 'подключить запуск обновить серверы mcp lsp connect integrations',
    },
    {
      section: 'servers',
      id: 'mcp',
      title: tr('Серверы MCP', 'MCP servers'),
      description: tr(
        'Состояние подключений к внешним инструментам.',
        'Connection status for external tools.',
      ),
      aliases: 'расширения плагины мсп мср server plugins',
    },
    {
      section: 'servers',
      id: 'lsp',
      title: tr('Языковые серверы LSP', 'LSP language servers'),
      description: tr('Диагностика сохранённого файла по F8.', 'Press F8 to check a saved file.'),
      aliases: 'языковой ошибки кода диагностика language diagnostics server',
    },
    {
      section: 'telegram',
      id: 'silent',
      title: tr('Тихий режим', 'Silent mode'),
      description: tr(
        'Не присылать результаты инструментов по ходу работы. Итоговый ответ придёт отдельно.',
        'Hide tool results during the turn. The final response is sent separately.',
      ),
      aliases:
        'уведомления звук тишина беззвучный скрыть вывод silent notifications telegram_silent_mode',
    },
    {
      section: 'telegram',
      id: 'dump',
      title: tr('Результаты инструментов', 'Tool results'),
      description: tr(
        'В тихом режиме отправлять их перед итоговым ответом, а не только оставлять в журнале.',
        'In silent mode, send results before the final response instead of only logging them.',
      ),
      aliases: 'вывод только ответ сообщения бота telegram_silent_tool_dump',
    },
    {
      section: 'telegram',
      id: 'bot',
      title: tr('Запуск бота', 'Start bot'),
      description: tr(
        'Подключите бота к текущей сессии, настройте чаты и управление через Telegram.',
        'Connect a bot to the current session and configure chats and remote control via Telegram.',
      ),
      aliases: 'автозапуск терминал necli tg workdir bot terminal',
    },
  ] as const

function profileActions(tr: Translate): Preference[] {
  const actions = [
    ['editor', 'keybinds', tr('Сочетания клавиш', 'Keyboard shortcuts')],
    ['editor', 'statusline', tr('Строка состояния терминала', 'Terminal status bar')],
    ['project', 'sandbox', tr('Изоляция агента', 'Agent sandbox')],
    ['project', 'proxy', tr('Прокси', 'Proxy')],
    ['project', 'web', tr('Веб-поиск', 'Web search')],
    ['models', 'api', tr('Подключения и авторизация', 'Connections and sign-in')],
    ['models', 'models', tr('Модель по умолчанию', 'Default model')],
    ['models', 'routers', tr('Маршрутизация запросов', 'Request routing')],
    ['models', 'params', tr('Параметры генерации', 'Generation parameters')],
    ['models', 'helpers', tr('Вспомогательные модели и диктовка', 'Helper models and dictation')],
    ['agent', 'mentor', tr('Проверка ответов', 'Response reviews')],
    ['agent', 'agents', tr('Профили агентов', 'Agent profiles')],
    ['agent', 'prompts', tr('Инструкции', 'Instructions')],
    ['agent', 'autoprune', tr('Очистка истории', 'History pruning')],
    ['agent', 'insights', tr('Анализ работы', 'Insights')],
    ['tools', 'skills', tr('Навыки', 'Skills')],
    ['tools', 'plugin', tr('Плагины', 'Plugins')],
    ['servers', 'mcp', tr('Подключения MCP', 'MCP connections')],
    ['servers', 'lsp', tr('Конфигурации LSP', 'LSP configurations')],
  ] as const
  return actions.map(([section, action, title]) => ({
    id: 'action',
    section,
    title,
    action,
    description: '',
    aliases: action,
  }))
}

const toolAliases: Record<string, string> = {
  shell: 'выполнение команд консоль терминал шелл bash запуск terminal commands run',
  read: 'чтение файлов открыть файл папку каталог files directories',
  grep: 'поиск текста по файлам коду search file contents',
  patch_file: 'изменение редактирование правка файлов патч запись',
  create_file: 'создание файлов новый файл запись',
  web_search: 'поиск в интернете сети веб',
  web_fetch: 'скачать загрузка страницы ссылка сайт',
  subagent: 'субагенты исполнители делегирование',
  workflow: 'сценарий автоматизация swarm',
  tasks: 'фоновые задачи отмена',
  compress_history: 'сжатие контекста истории',
  expand_tool_result: 'полный результат развёрнутый вывод',
  poll: 'опрос вопросы голосование',
  pdf: 'документы пдф',
  skill: 'навыки скиллы',
  docx: 'документы ворд word',
  pptx: 'презентации слайды powerpoint',
  search_sessions: 'история сессий чаты',
}

export const decisionsFor = (tr: Translate) => ({
  ask: tr('Спрашивать', 'Ask'),
  allow: tr('Разрешить', 'Allow'),
  deny: tr('Запретить', 'Deny'),
})

export type Preference =
  & {
    section: SettingsPage
    title: string
    description: string
    aliases: string
  }
  & (
    | { id: ReturnType<typeof preferences>[number]['id'] }
    | { id: 'action'; action: string }
    | { id: 'tool'; tool: Services['tools'][number] }
    | { id: 'choice'; provider: string; model: string }
  )

const normalize = (s: string) => s.toLowerCase().replaceAll('ё', 'е')
const words = (s: string): string[] => normalize(s).match(/[\p{L}\p{N}]+/gu) ?? []
const english = "qwertyuiop[]asdfghjkl;'zxcvbnm,."
const russian = 'йцукенгшщзхъфывапролджэячсмитьбю'
const keys = new Map([...english + russian].map((c, i) => [c, (russian + english)[i]]))

function oneTypo(a: string, b: string) {
  if (a.length < 4 || b.length < 4 || Math.abs(a.length - b.length) > 1) return false
  let i = 0
  while (i < a.length && a[i] === b[i]) i++
  if (a.length !== b.length) {
    return a.length > b.length ? a.slice(i + 1) === b.slice(i) : a.slice(i) === b.slice(i + 1)
  }
  return a.slice(i + 1) === b.slice(i + 1) ||
    a[i] === b[i + 1] && a[i + 1] === b[i] && a.slice(i + 2) === b.slice(i + 2)
}

function index(pref: Preference, extra = '') {
  const section = {
    tools:
      'инструменты инструмента инструментов права доступа разрешения подтверждения включить отключить tools permissions',
    telegram: 'телеграм телега tg telegram',
    editor: 'редактор редактора editor',
    models: pref.id === 'choice' ? '' : 'модели моделей api',
    servers: 'интеграции integrations',
    agent: 'агент swarm agent',
    project: 'проект проекта панели project workspace',
  }[pref.section]
  return {
    pref,
    fields: [pref.title, `${pref.aliases} ${extra}`, section, pref.description].map(words),
  }
}

export function preferenceIndex(c?: Catalogue, services?: Services) {
  const tr = translator(c?.language)
  const sections = sectionsFor(tr)
  const decisions = decisionsFor(tr)
  const items = preferences(tr).map((pref) => {
    const extra = pref.id === 'provider'
      ? c?.templates.map((t) => `${t.id} ${t.name}`).join(' ')
      : pref.id === 'mcp' || pref.id === 'lsp'
      ? services?.[pref.id].map((s) => s.id).join(' ')
      : ''
    return index(pref, extra)
  })
  for (const action of profileActions(tr)) items.push(index(action))
  for (const tool of services?.tools ?? []) {
    items.push(index({
      section: 'tools',
      id: 'tool',
      title: tool.name,
      description: tool.description,
      aliases: `${toolAliases[tool.name] ?? ''} ${tool.rule} ${decisions[tool.rule]} ${
        tool.enabled ? 'включен enabled' : 'выключен отключен disabled'
      }`,
      tool,
    }))
  }
  const choices = c?.providers.flatMap((p) =>
    p.models.map((m) =>
      index({
        section: 'models',
        id: 'choice',
        provider: p.id,
        model: m.model_id,
        title: m.display_name || m.model_id,
        description: `${p.name || p.id} · ${m.model_id}`,
        aliases: `${p.id} ${p.name} ${m.model_id}`,
      })
    )
  ) ?? []
  return { items, choices, sections, decisions }
}

function match(word: string, term: string) {
  if (word.startsWith(term)) return 0
  if (term.length >= 4 && /^[a-z0-9]+$/.test(term)) return word.indexOf(term)
  return -1
}

function rank(fields: string[][], terms: string[], fuzzy: boolean) {
  let score = 0
  for (const term of terms) {
    let best = Infinity
    for (const [i, field] of fields.entries()) {
      for (const word of field) {
        const at = match(word, term)
        if (at === 0) best = Math.min(best, i * 2 + Number(word !== term))
        else if (at > 0) best = Math.min(best, 8 + i)
        else if (fuzzy && i < 2 && oneTypo(term, word)) best = Math.min(best, 12 + i)
      }
      if (best < 2 * (i + 1)) break
    }
    if (!Number.isFinite(best)) return Infinity
    score += best
  }
  return fields[0].join(' ') === terms.join(' ') ? -1 : score
}

const filler = new Set(
  words('как где настройки настроить изменить смена включить отключить выключить вкл выкл'),
)
const toolActions = new Set(words('разрешить запретить спрашивать allow deny ask'))
const modelQualifiers = new Set(
  words('модель модели моделей провайдер провайдера provider model models api'),
)

export function searchPreferences(catalogue: ReturnType<typeof preferenceIndex>, query: string) {
  const search = (terms: string[], fuzzy = false) => {
    const matches: { pref: Preference; score: number }[] = []
    if (!terms.length) return matches
    const toolTerms = terms.filter((term) => !toolActions.has(term))
    const title = terms.join(' ')
    for (const { pref, fields } of catalogue.items) {
      const specific = pref.id === 'tool' && toolTerms.length ? toolTerms : terms
      const score = title === normalize(catalogue.sections[pref.section].title)
        ? 0
        : rank(fields, specific, fuzzy)
      if (Number.isFinite(score)) matches.push({ pref, score })
    }
    const modelTerms = terms.filter((term) => !modelQualifiers.has(term))
    if (modelTerms.length) {
      for (const { pref, fields } of catalogue.choices) {
        const score = rank(fields, modelTerms, fuzzy)
        if (Number.isFinite(score)) matches.push({ pref, score })
      }
    }
    return matches.sort((a, b) => a.score - b.score)
  }
  let terms = words(query)
  let matches = search(terms)
  let correction = ''
  if (!matches.length && terms.length > 1) {
    const keywords = terms.filter((term) => !filler.has(term))
    if (keywords.length && keywords.length !== terms.length) {
      terms = keywords
      matches = search(terms)
    }
  }
  if (!matches.length && terms.some((term) => term.length >= 3)) {
    const swapped = [...query.toLowerCase()].map((c) => keys.get(c) ?? c).join('')
    const alternative = words(swapped)
    if (alternative.some((term) => term.length >= 3)) {
      matches = search(alternative)
      if (matches.length) {
        correction = swapped
        terms = alternative
      }
    }
  }
  if (!matches.length && terms.some((term) => term.length >= 4)) matches = search(terms, true)
  return { results: matches.map(({ pref }) => pref), terms, correction }
}

export function highlight(text: string, terms: string[]) {
  const lower = normalize(text)
  const ranges: [number, number][] = []
  for (const part of lower.matchAll(/[\p{L}\p{N}]+/gu)) {
    for (const term of terms) {
      const at = match(part[0], term)
      if (at < 0) continue
      const start = part.index + at
      ranges.push([start, start + term.length])
    }
  }
  const parts: string[] = []
  let at = 0
  for (const [start, end] of ranges.sort((a, b) => a[0] - b[0] || b[1] - a[1])) {
    if (at > start) continue
    parts.push(text.slice(at, start), text.slice(start, end))
    at = end
  }
  return [...parts, text.slice(at)]
}
