import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { invoke } from '@tauri-apps/api/core'
import {
  ArrowLeft,
  Bot,
  Check,
  ChevronRight,
  Code2,
  FolderCog,
  Layers,
  Moon,
  Plug,
  Plus,
  RotateCcw,
  Search,
  SearchX,
  Send,
  ShieldCheck,
  Sun,
  X,
} from 'lucide-react'
import { Dialog, IconButton, type Props } from './common.tsx'
import { Select } from './select.tsx'
import { AgentMode, Models } from './dialogue.tsx'
import {
  decisionsFor,
  highlight,
  type Preference,
  preferenceIndex,
  searchPreferences,
} from './preferences.ts'
import type { SettingsPage } from './types.ts'

const navigation = [
  ['editor', Code2, 'Редактор', 'Editor'],
  ['project', FolderCog, 'Проект', 'Project'],
  ['models', Layers, 'Модели', 'Models'],
  ['agent', Bot, 'Агент', 'Agent'],
  ['tools', ShieldCheck, 'Инструменты', 'Tools'],
  ['servers', Plug, 'MCP и LSP', 'MCP and LSP'],
  ['telegram', Send, 'Telegram', 'Telegram'],
] as const

export function ProviderDialog({ d }: Props) {
  const templates = d.catalogue!.templates
  const [template, setTemplate] = useState(templates[0]?.id ?? '')
  const [saving, setSaving] = useState(false)
  return (
    <Dialog d={d} title={d.tr('Добавить провайдера', 'Add provider')}>
      <form
        className='stack'
        onSubmit={async (e) => {
          e.preventDefault()
          const form = e.currentTarget
          const data = Object.fromEntries(new FormData(form))
          data.template = template
          setSaving(true)
          try {
            d.provider = await invoke<string>('add_provider', data)
            d.model = String(data.model).trim()
            await d.loadModels()
            if (form.isConnected) d.openModal(null)
          } catch (e) {
            d.fail(e)
          } finally {
            setSaving(false)
          }
        }}
      >
        <div className='models'>
          <label>
            {d.tr('Имя', 'Name')}
            <input name='name' required placeholder='Local' />
          </label>
          <label>
            {d.tr('Формат', 'Format')}
            <Select
              label={d.tr('Формат', 'Format')}
              value={template}
              onChange={setTemplate}
              options={templates.map((t) => ({ value: t.id, label: t.name }))}
            />
          </label>
        </div>
        <label>
          {d.tr('Базовый адрес', 'Base URL')}
          <input
            key={template}
            name='base'
            type='url'
            required
            defaultValue={templates.find((t) => t.id === template)?.base}
          />
        </label>
        <label>
          {d.tr('Ключ API', 'API key')}
          <input name='key' type='password' autoComplete='off' />
        </label>
        <label>
          {d.tr('Идентификатор модели', 'Model ID')}
          <input name='model' required />
        </label>
        <div className='row'>
          <span className='grow' />
          <button type='button' onClick={() => d.openModal(null)} disabled={saving}>
            {d.tr('Отмена', 'Cancel')}
          </button>
          <button type='submit' className='primary' disabled={saving || d.busy}>
            <Check />
            {saving ? d.tr('Сохранение…', 'Saving…') : d.tr('Сохранить в профиле', 'Save to profile')}
          </button>
        </div>
      </form>
    </Dialog>
  )
}

function marked(text: string, terms: string[]) {
  if (!terms.length) return text
  return highlight(text, terms).map((part, i) => i % 2 ? <mark key={i}>{part}</mark> : part)
}

function Preview({ d }: Props) {
  return (
    <div className='code-sample pane' aria-label={d.tr('Предпросмотр кода', 'Code preview')}>
      <div className='row'>
        <Code2 />preview.ts<span className='grow' />
        {d.font} px · Tab {d.tabSize}
      </div>
      <div className='scroll' style={{ tabSize: d.tabSize, whiteSpace: d.wrapped ? 'pre-wrap' : 'pre' }}>
        <div>
          <em>export function</em> <b>greet</b>(name: <i>string</i>) {'{'}
        </div>
        <div>
          {'\t'}
          <em>const</em> message ={' '}
          <span>
            '{d.tr(
              'Добро пожаловать в рабочую область проекта, ',
              'Welcome to the project workspace, ',
            )}'
          </span>
        </div>
        <div>
          {'\t'}
          <em>return</em> message + name
        </div>
        <div>{'}'}</div>
      </div>
    </div>
  )
}

function Control({ d, pref, terms }: Props & { pref: Preference; terms: string[] }) {
  const { tr } = d
  const c = d.catalogue
  const locked = d.busy || !!d.configuring
  const [reset, setReset] = useState(false)
  switch (pref.id) {
    case 'theme':
      return (
        <div className='row preference-options'>
          {([['dark', tr('Тёмная', 'Dark'), Moon], ['light', tr('Светлая', 'Light'), Sun]] as const).map(
            ([id, name, Icon]) => (
              <button
                key={id}
                type='button'
                aria-pressed={d.theme === id}
                onClick={() => d.theme !== id && d.themeToggle()}
              >
                <Icon />
                {name}
              </button>
            ),
          )}
        </div>
      )
    case 'language':
    case 'diff': {
      const language = pref.id === 'language'
      return (
        <Select
          label={pref.title}
          disabled={locked || !c}
          value={language ? d.lang : c?.display?.diff ?? ''}
          onChange={(value) => d.configure(language ? 'language' : 'diff.mode', value)}
          options={language ? [{ value: 'ru', label: 'Русский' }, { value: 'en', label: 'English' }] : [
            { value: 'side_by_side', label: tr('Рядом', 'Side by side') },
            { value: 'inline', label: tr('Друг под другом', 'Inline') },
          ]}
        />
      )
    }
    case 'minimal':
      return (
        <input
          type='checkbox'
          className='pref-switch'
          aria-label={pref.title}
          checked={!!c?.display?.minimal}
          disabled={locked || !c}
          onChange={(e) => d.configure('display_minimal', e.target.checked)}
        />
      )
    case 'action':
      return (
        <button
          type='button'
          className='link'
          disabled={locked}
          aria-label={pref.title}
          onClick={() => d.profileAction(pref.action, pref.title)}
        >
          {tr('Настроить', 'Configure')}
          <ChevronRight />
        </button>
      )
    case 'font':
      return (
        <div className='row font-range'>
          <input
            aria-label={pref.title}
            type='range'
            min={11}
            max={23}
            value={d.font}
            onChange={(e) => {
              d.font = +e.target.value
              localStorage.setItem('font', e.target.value)
              d.redraw()
            }}
          />
          <output>{d.font} px</output>
        </div>
      )
    case 'tabs':
      return (
        <div className='row preference-options' role='group' aria-label={pref.title}>
          {[2, 4, 8].map((size) => (
            <button
              key={size}
              type='button'
              aria-pressed={d.tabSize === size}
              onClick={() => {
                d.tabSize = size
                localStorage.setItem('tabSize', String(size))
                d.redraw()
              }}
            >
              {size}
            </button>
          ))}
        </div>
      )
    case 'wrap':
      return (
        <input
          type='checkbox'
          className='pref-switch'
          aria-label={pref.title}
          checked={d.wrapped}
          onChange={(e) => {
            d.wrapped = e.target.checked
            localStorage.setItem('wrap', String(d.wrapped))
            d.redraw()
          }}
        />
      )
    case 'command':
      return (
        <input
          className='command'
          aria-label={pref.title}
          placeholder={tr('Например, cargo test', 'For example, cargo test')}
          autoComplete='off'
          spellCheck={false}
          defaultValue={d.command}
          onChange={(e) => {
            d.command = e.target.value
            d.persist()
          }}
        />
      )
    case 'trust':
      return d.trusted
        ? (
          <span className='row accent'>
            <ShieldCheck />
            {tr('Доверенный проект', 'Trusted project')}
          </span>
        )
        : (
          <button type='button' onClick={() => d.trust().catch(d.fail)}>
            {tr('Доверять проекту', 'Trust project')}
          </button>
        )
    case 'panels':
      return (
        <button
          type='button'
          onClick={() => {
            d.resetPanels()
            setReset(true)
          }}
        >
          {reset ? <Check /> : <RotateCcw />}
          {reset
            ? tr('Панели восстановлены', 'Panels restored')
            : tr('Восстановить панели', 'Reset panels')}
        </button>
      )
    case 'model': {
      const model = c?.providers.find((p) => p.id === d.provider)?.models.find((m) =>
        m.model_id === d.model
      )
      return (
        <div className='model-choice'>
          {c?.providers.length
            ? (
              <div className='models'>
                <Models d={d} />
              </div>
            )
            : (
              <small>
                {c
                  ? tr('Нет подключённых провайдеров', 'No connected providers')
                  : tr('Каталог недоступен', 'Model catalog unavailable')}
              </small>
            )}
          {model && (
            <small>
              {model.model_id}
              {model.context_window > 0 &&
                ` · ${tr('Контекст', 'Context')}: ${d.pretty(model.context_window)} ${
                  tr('токенов', 'tokens')
                }`}
            </small>
          )}
        </div>
      )
    }
    case 'provider':
      return (
        <button
          type='button'
          className={d.model ? '' : 'primary'}
          disabled={!c?.templates.length || locked}
          onClick={() => d.openModal('provider')}
        >
          <Plus />
          {tr('Добавить провайдера', 'Add provider')}
        </button>
      )
    case 'choice': {
      const current = d.model === pref.model && d.provider === pref.provider
      return (
        <button
          type='button'
          aria-pressed={current}
          className={current ? 'active' : ''}
          onClick={() => {
            d.provider = pref.provider
            d.model = pref.model
            d.redraw()
          }}
        >
          {current && <Check />}
          {current ? tr('Выбрана', 'Selected') : tr('Выбрать модель', 'Choose model')}
        </button>
      )
    }
    case 'mode':
      return <AgentMode d={d} />
    case 'limit':
      return c && (
        <Select
          label={pref.title}
          disabled={locked}
          value={String(c.subagentLimit)}
          onChange={(value) => d.configure('subagent.max_concurrency', +value)}
          options={Array.from(
            { length: c.maxSubagents },
            (_, i) => ({ value: String(i + 1), label: String(i + 1) }),
          )}
        />
      )
    case 'tool': {
      const t = pref.tool
      const decisions = decisionsFor(tr)
      return (
        <div className='row tool-options'>
          {t.required !== false && (
            <Select
              label={tr('Доступ ', 'Access to ') + t.name}
              value={t.rule === 'ask' ? 'ask' : t.rule + ':' + (t.scope || 'process')}
              disabled={locked || d.loadingTools}
              onChange={(value) => {
                const [rule, scope] = value.split(':')
                d.configure(t.name, rule, scope)
              }}
              options={[
                { value: 'ask', label: decisions.ask },
                ...Object.entries({
                  session: tr('сессия', 'session'),
                  process: tr('окно', 'window'),
                  forever: tr('всегда', 'always'),
                }).flatMap(([scope, title]) =>
                  (['allow', 'deny'] as const).map((rule) => ({
                    value: rule + ':' + scope,
                    label: `${decisions[rule]} · ${title}`,
                  }))
                ),
              ]}
            />
          )}
          <input
            className='pref-switch'
            type='checkbox'
            aria-label={tr('Включить ', 'Enable ') + t.name}
            title={tr('Включить в профиле', 'Enable in profile')}
            checked={t.enabled}
            disabled={locked || d.loadingTools || t.fixed}
            onChange={(e) => d.configure(t.name, e.target.checked)}
          />
        </div>
      )
    }
    case 'connect':
      return (
        <button
          type='button'
          disabled={d.loadingTools || locked}
          onClick={() => d.loadTools(true)}
        >
          <Plug />
          {tr('Подключить интеграции', 'Connect integrations')}
        </button>
      )
    case 'mcp':
    case 'lsp': {
      const servers = d.services?.[pref.id]
      if (!servers) return null
      if (!servers.length) {
        return (
          <small>
            {pref.id === 'mcp'
              ? tr('Нет подключений', 'No connections')
              : tr('Нет конфигураций', 'No configurations')}
          </small>
        )
      }
      return (
        <div className='server-list'>
          {servers.map((s) => (
            <div className='row' key={s.id}>
              <code className='grow'>{marked(s.id, terms)}</code>
              <small>
                {'status' in s
                  ? s.status === 'connected'
                    ? tr('Подключён', 'Connected')
                    : s.status === 'disconnected'
                    ? tr('Отключён', 'Disconnected')
                    : s.status
                  : s.enabled === false
                  ? tr('Выключен', 'Disabled')
                  : tr('Настроен', 'Configured')}
              </small>
            </div>
          ))}
        </div>
      )
    }
    case 'silent':
    case 'dump': {
      const silent = pref.id === 'silent'
      return (
        <input
          className='pref-switch'
          type='checkbox'
          aria-label={pref.title}
          checked={!!(silent ? c?.silent : c?.silentTools)}
          disabled={locked || !c || !silent && !c.silent}
          onChange={(e) =>
            d.configure(silent ? 'telegram_silent_mode' : 'telegram_silent_tool_dump', e.target.checked)}
        />
      )
    }
    case 'bot':
      return (
        <div className='row wrap'>
          <small>
            {c?.connected ? tr('Подключён', 'Connected') : tr('Не подключён', 'Not connected')}
          </small>
          <button type='button' disabled={locked} onClick={() => d.profileAction('tg', 'Telegram')}>
            <Plug />
            {tr('Управление ботами', 'Manage bots')}
          </button>
        </div>
      )
  }
}

const keyOf = (p: Preference) =>
  p.id === 'tool'
    ? `tool:${p.title}`
    : p.id === 'choice'
    ? JSON.stringify([p.provider, p.model])
    : p.id === 'action'
    ? `action:${p.action}`
    : p.id

export function Settings({ d }: Props) {
  const page = d.settingsPage!
  const [query, setQuery] = useState('')
  const [scope, setScope] = useState<SettingsPage>()
  const [filter, setFilter] = useState('all')
  const [cursor, setCursor] = useState(-1)
  const [limit, setLimit] = useState(60)
  const search = useRef<HTMLInputElement>(null)
  const content = useRef<HTMLDivElement>(null)
  const catalogue = useMemo(() => preferenceIndex(d.catalogue, d.services), [d.catalogue, d.services])
  const { sections, decisions } = catalogue
  const { tr } = d
  const searching = !!query.trim()
  const { results, terms, correction } = useMemo(() => searchPreferences(catalogue, query), [
    catalogue,
    query,
  ])
  const current = searching ? scope : page
  const section = current && sections[current]
  const listing = searching ? results : catalogue.items.map(({ pref }) => pref)
  const visible = listing.filter((p) => {
    if (current && p.section !== current) return false
    if (searching || current !== 'tools' || filter === 'all') return true
    if (p.id !== 'tool') return false
    if (filter === 'enabled' || filter === 'disabled') return p.tool.enabled === (filter === 'enabled')
    return p.tool.rule === filter
  })
  const updateQuery = (text: string) => {
    setQuery(text)
    if (!text.trim()) setScope(undefined)
  }
  const clear = () => {
    updateQuery('')
    search.current?.focus()
  }
  useEffect(() => {
    d.loadTools()
  }, [d])
  useEffect(() => {
    const escape = (e: KeyboardEvent) => {
      if (
        e.key !== 'Escape' || e.defaultPrevented || e.isComposing || d.modal || d.menu || d.commandView
      ) return
      e.preventDefault()
      if (query) clear()
      else d.closeSettings()
    }
    addEventListener('keydown', escape)
    return () => removeEventListener('keydown', escape)
  }, [query, d])
  useLayoutEffect(() => {
    content.current!.scrollTop = 0
    setLimit(60)
    setCursor(-1)
  }, [query, current, filter])
  useLayoutEffect(() => {
    content.current?.querySelector('.pref-current')?.scrollIntoView({ block: 'nearest' })
  }, [cursor])
  const services = searching || current === 'servers' || current === 'tools'
  const showEmpty = !visible.length && !(services && (d.loadingTools || d.toolsError))
  const elsewhere = searching && scope && results.length > 0 && !visible.length
  return (
    <div className='settings grow'>
      <main className='grow'>
        <div className='settings-bar row'>
          <h1>{tr('Настройки', 'Settings')}</h1>
          <div className='pref-search row grow'>
            <Search />
            <input
              autoFocus
              ref={search}
              id='settings-search'
              aria-label={tr('Поиск настроек', 'Search settings')}
              placeholder={tr('Найти настройку, модель или инструмент', 'Find a setting, model or tool')}
              spellCheck={false}
              autoComplete='off'
              value={query}
              onChange={(e) => updateQuery(e.target.value)}
              onBlur={() => setCursor(-1)}
              onKeyDown={(e) => {
                if (e.nativeEvent.isComposing || !searching || !visible.length) return
                if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                  e.preventDefault()
                  const n = Math.min(visible.length, limit)
                  setCursor(e.key === 'ArrowDown' ? (cursor + 1) % n : cursor <= 0 ? n - 1 : cursor - 1)
                } else if (e.key === 'Enter') {
                  e.preventDefault()
                  const rows = content.current!.querySelectorAll<HTMLElement>('.pref-row')
                  const row = rows[cursor] ?? rows[0]
                  const target = row.querySelector<HTMLElement>(
                    'input:enabled, button:enabled',
                  )
                  ;(target ?? row).focus()
                }
              }}
            />
            {query
              ? <IconButton icon={X} label={tr('Очистить поиск', 'Clear search')} onClick={clear} />
              : <kbd>Ctrl F</kbd>}
          </div>
          <button type='button' className='flat' onClick={() => d.closeSettings()}>
            <ArrowLeft />
            {tr('Назад', 'Back')}
            {!query && <kbd>Esc</kbd>}
          </button>
        </div>
        <nav
          role='tablist'
          aria-label={tr('Разделы настроек', 'Settings sections')}
          onKeyDown={(e) => {
            const tabs = Array.from(
              e.currentTarget.querySelectorAll<HTMLButtonElement>('button:enabled'),
            )
            const index = tabs.indexOf(e.target as HTMLButtonElement)
            if (e.altKey || e.ctrlKey || e.metaKey || index < 0) return
            let next: HTMLButtonElement
            if (e.key === 'Home') next = tabs[0]
            else if (e.key === 'End') next = tabs[tabs.length - 1]
            else if (e.key === 'ArrowRight') next = tabs[(index + 1) % tabs.length]
            else if (e.key === 'ArrowLeft') next = tabs.at(index - 1)!
            else return
            e.preventDefault()
            next.focus()
            next.click()
          }}
        >
          {searching && (
            <button
              type='button'
              className='flat'
              id='settings-all'
              role='tab'
              aria-selected={!scope}
              aria-controls='settings-page'
              tabIndex={scope ? -1 : 0}
              onClick={() => setScope(undefined)}
            >
              <Search />
              {tr('Все', 'All')}
              <small>{results.length}</small>
            </button>
          )}
          {navigation.map(([id, Icon, ru, en]) => {
            const count = results.filter((r) => r.section === id).length
            return (
              <button
                type='button'
                key={id}
                className='flat'
                id={'settings-' + id}
                role='tab'
                aria-selected={current === id}
                aria-controls='settings-page'
                tabIndex={current === id ? 0 : -1}
                disabled={searching && !count && current !== id}
                onClick={() => {
                  if (searching) setScope(id)
                  else {
                    d.settingsPage = id
                    setFilter('all')
                    d.refresh()
                  }
                }}
              >
                <Icon />
                {tr(ru, en)}
                {searching && <small>{count}</small>}
              </button>
            )
          })}
        </nav>
        <div
          ref={content}
          className='scroll grow'
          role='tabpanel'
          id='settings-page'
          aria-labelledby={'settings-' + (current ?? 'all')}
        >
          <div className='pref-content'>
            <div className='row wrap'>
              <h2 className='grow' aria-live='polite'>
                {searching
                  ? `${section?.title ?? tr('Результаты поиска', 'Search results')} · ${visible.length}`
                  : section?.title}
              </h2>
              {!searching && page === 'tools' && (
                <Select
                  label={tr('Фильтр инструментов', 'Filter tools')}
                  value={filter}
                  onChange={setFilter}
                  options={[
                    { value: 'all', label: tr('Все инструменты', 'All tools') },
                    { value: 'enabled', label: tr('Включённые', 'Enabled') },
                    { value: 'disabled', label: tr('Выключенные', 'Disabled') },
                    ...Object.entries(decisions).map(([value, label]) => ({ value, label })),
                  ]}
                />
              )}
            </div>
            {searching
              ? (
                <p className='muted'>
                  {correction &&
                    tr(`Поиск по «${correction}». `, `Showing results for “${correction}”. `)}
                  <kbd>↑ ↓</kbd> {tr('Выбрать', 'Select')} · <kbd>Enter</kbd>{' '}
                  {tr('Перейти к настройке', 'Go to setting')} · <kbd>Esc</kbd>{' '}
                  {tr('Сбросить поиск', 'Clear search')}
                </p>
              )
              : <p className='muted'>{section?.description}</p>}
            {searching && visible.some((p) => p.id === 'tool') && (
              <p className='muted'>{sections.tools.description}</p>
            )}
            {current === 'project' && (
              <>
                <code className='muted'>{d.project?.root}</code>
                <div className='row wrap'>
                  <b>v{d.catalogue?.version}</b>
                  <label className='row'>
                    <input
                      type='checkbox'
                      checked={!!d.catalogue?.updates}
                      disabled={d.busy}
                      onChange={(e) => d.configure('update_check_enabled', e.target.checked)}
                    />
                    {tr('Проверять обновления', 'Check for updates')}
                  </label>
                  <button type='button' onClick={() => d.checkUpdate(true)}>
                    {tr('Проверить сейчас', 'Check now')}
                  </button>
                </div>
                {d.update && (
                  <div className='stack'>
                    <button
                      type='button'
                      onClick={() =>
                        invoke('open_response_link', {
                          url: 'https://github.com/neuralguy/necli/releases/latest',
                        }).catch(d.fail)}
                    >
                      {tr('Открыть релиз', 'View release')} {d.update}
                    </button>
                    <small>
                      {tr(
                        'Чтобы обновить IDE, обновите исходники и повторите сборку.',
                        'To update the IDE, pull the latest source and rebuild.',
                      )}
                    </small>
                  </div>
                )}
              </>
            )}
            {current === 'models' && !d.model && (
              <div className='stack'>
                <h3>{tr('Первое подключение', 'First connection')}</h3>
                <span>
                  {tr(
                    'Выберите готовый API и авторизуйтесь или добавьте свой адрес ниже. Затем выберите модель.',
                    'Sign in with a supported API or enter a custom URL below. Then choose a model.',
                  )}
                </span>
              </div>
            )}
            {d.busy && (
              <p className='warn'>
                {tr(
                  'Изменение профиля и прав доступно после завершения хода.',
                  'Wait for the turn to finish before changing the profile or permissions.',
                )}
              </p>
            )}
            {services && d.loadingTools && !d.services && (
              <p role='status'>{tr('Загрузка инструментов…', 'Loading tools…')}</p>
            )}
            {services && d.toolsError && (
              <div className='row wrap error' role='alert'>
                <span className='grow'>
                  {tr('Не удалось обновить инструменты', 'Could not refresh tools')}: {d.toolsError}
                </span>
                <button type='button' onClick={() => d.loadTools()}>{tr('Повторить', 'Retry')}</button>
              </div>
            )}
            {showEmpty && (
              <div className='empty'>
                <SearchX />
                {elsewhere
                  ? (
                    <>
                      <h3>{tr('В этом разделе совпадений нет', 'No matches in this section')}</h3>
                      <button type='button' onClick={() => setScope(undefined)}>
                        {tr('Показать все результаты', 'Show all results')} · {results.length}
                      </button>
                    </>
                  )
                  : (
                    <>
                      <h3>
                        {searching
                          ? tr('Ничего не найдено', 'No results')
                          : tr('Нет подходящих инструментов', 'No matching tools')}
                      </h3>
                      {searching && (
                        <p>
                          {tr(
                            'Попробуйте «шрифт», «ключ API» или название инструмента.',
                            'Try “font”, “API key” or a tool name.',
                          )}
                        </p>
                      )}
                      <button type='button' onClick={searching ? clear : () => setFilter('all')}>
                        {searching
                          ? tr('Сбросить поиск', 'Clear search')
                          : tr('Сбросить фильтр', 'Clear filter')}
                      </button>
                    </>
                  )}
              </div>
            )}
            {!!visible.length && (
              <div className='pref-list'>
                {visible.slice(0, limit).map((pref, i) => (
                  <section
                    key={keyOf(pref)}
                    className={'pref-row' + (i === cursor ? ' pref-current' : '')}
                    data-pref={pref.id}
                    aria-label={pref.title}
                    tabIndex={-1}
                  >
                    <div className='pref-copy grow'>
                      {searching && !scope && <small>{sections[pref.section].title}</small>}
                      <h3>{marked(pref.title, terms)}</h3>
                      {pref.description && <small>{marked(pref.description, terms)}</small>}
                      {pref.id === 'bot' && (
                        <small>
                          {tr('Автозапуск в терминале', 'Start automatically in terminal')}:{' '}
                          {d.catalogue?.telegram ? tr('включён', 'enabled') : tr('выключен', 'disabled')}
                        </small>
                      )}
                    </div>
                    <Control d={d} pref={pref} terms={terms} />
                  </section>
                ))}
              </div>
            )}
            {visible.length > limit && (
              <button type='button' onClick={() => setLimit(limit + 60)}>
                {tr('Показать ещё', 'Show more')} · {visible.length - limit}
              </button>
            )}
            {!searching && page === 'editor' && <Preview d={d} />}
            {!searching && d.catalogue && (
              <small className='profile-path'>
                {tr('Общий профиль', 'Shared profile')}: {d.catalogue.profile}
              </small>
            )}
          </div>
        </div>
      </main>
    </div>
  )
}
