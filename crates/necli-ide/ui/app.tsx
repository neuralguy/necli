import { type CSSProperties, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { createRoot } from 'react-dom/client'
import { listen } from '@tauri-apps/api/event'
import {
  Bell,
  ChevronDown,
  CircleAlert,
  Code2,
  Command,
  Crosshair,
  FolderOpen,
  GitBranch,
  GitPullRequest,
  History,
  LayoutDashboard,
  MessageSquare,
  Network,
  PanelLeft,
  PanelRight,
  Search,
  Settings as SettingsIcon,
  Shield,
  Terminal,
  X,
} from 'lucide-react'
import { basename, checkState, Desk, dirty } from './state.ts'
import { Translation } from './locale.ts'
import { languageName } from './editor.tsx'
import { label, workerName } from './activity.ts'
import { parseLocation, rankFiles } from './navigation.ts'
import { Dialog, FileIcon, IconButton, type Props, Resize } from './common.tsx'
import { Chat, Decide, Inspector, Sessions } from './dialogue.tsx'
import { Changes, Review } from './review.tsx'
import { Comparison, SplitDiff } from './diff.tsx'
import { Code, Console, Explorer } from './workspace.tsx'
import { Studio } from './studio.tsx'
import { ProviderDialog, Settings } from './settings.tsx'
import { Swarm } from './swarm.tsx'
import './app.css'
import './response.css'
import './commands.css'
import { CommandWindow, keyString } from './commands.tsx'

function defaults(d: Desk) {
  const { tr } = d
  const noHits = d.page !== 'code' || d.section !== 'search' || !d.matches?.files.length
  return [
    ['file', tr('Открыть папку', 'Open folder'), 'Ctrl Shift O', d.choose, false, FolderOpen],
    [
      'commands',
      tr('Палитра команд', 'Command palette'),
      'Ctrl Shift P',
      () => d.openModal('commands'),
      false,
      Command,
    ],
    ['file', tr('Новый файл', 'New file'), 'Ctrl N', () => d.openModal('new')],
    [
      'file',
      tr('Сохранить', 'Save'),
      'Ctrl S',
      () => d.save(),
      d.page !== 'code' || !(d.doc && dirty(d.doc)),
    ],
    ['file', tr('Сохранить всё', 'Save all'), 'Ctrl Shift S', () => d.saveAll(), !d.docs.some(dirty)],
    [
      'file',
      tr('Закрыть вкладку', 'Close tab'),
      'Ctrl W',
      () => d.doc && d.close(d.doc),
      d.page !== 'code' || !d.doc,
    ],
    ['edit', tr('Отменить', 'Undo'), 'Ctrl Z', () => d.editing.undo(), !d.editing.view],
    ['edit', tr('Повторить', 'Redo'), 'Ctrl Shift Z', () => d.editing.redo(), !d.editing.view],
    ['edit', tr('Найти в файле', 'Find in file'), 'Ctrl F', () => d.editing.find(), !d.editing.view],
    [
      'edit',
      tr('Найти и заменить', 'Find and replace'),
      'Ctrl H',
      () => d.editing.find(true),
      !d.editing.view,
    ],
    ['edit', tr('Поиск по проекту', 'Search project'), 'Ctrl Shift F', () => d.explore('search')],
    [
      'go',
      tr('Следующее совпадение в проекте', 'Next project match'),
      'F4',
      () => d.stepMatch(1),
      noHits,
    ],
    [
      'go',
      tr('Предыдущее совпадение в проекте', 'Previous project match'),
      'Shift F4',
      () => d.stepMatch(-1),
      noHits,
    ],
    ['view', tr('Левая панель', 'Left panel'), 'Ctrl B', () => d.panel('left'), !d.hasSidebar],
    ['view', tr('Правая панель', 'Right panel'), 'Ctrl Alt B', () => d.panel('right'), !d.hasInspector],
    ['view', tr('Панель вывода', 'Output panel'), 'Ctrl J', () => d.toggleOutput()],
    ['view', tr('Сменить тему', 'Switch theme'), '', () => d.themeToggle()],
    [
      'pages',
      tr('История сессий', 'Session history'),
      '',
      () => {
        d.sessionBrowser = true
        d.showChat(true)
        d.focusPrompt = false
        d.panel('left', true)
      },
      false,
      (d.page !== 'task' || !d.visible('left')) && History,
    ],
    [
      'pages',
      tr('Студия', 'Studio'),
      '',
      () => d.navigate('studio'),
      d.page === 'studio',
      LayoutDashboard,
    ],
    ['pages', 'Swarm', '', () => d.showSwarm(), d.page === 'swarm', Network],
    ['pages', tr('Настройки', 'Settings'), 'Ctrl ,', () => d.navigate('settings')],
    ['go', tr('Код', 'Code'), '', () => d.showCode(), d.page === 'code'],
    ['go', tr('Ревью', 'Review'), '', () => d.navigate('review'), d.page === 'review'],
    ['go', tr('Проводник', 'Explorer'), 'Ctrl Shift E', () => d.explore('files')],
    ['go', tr('Открытые вкладки', 'Open tabs'), '', () => d.openModal('tabs'), !d.docs.length],
    [
      'go',
      tr('Предыдущая вкладка', 'Previous tab'),
      'Ctrl PageUp',
      () => d.cycleTab(-1),
      d.page !== 'code' || d.docs.length < 2,
    ],
    [
      'go',
      tr('Следующая вкладка', 'Next tab'),
      'Ctrl PageDown',
      () => d.cycleTab(1),
      d.page !== 'code' || d.docs.length < 2,
    ],
    ['go', 'Git', 'Ctrl Shift G', () => {
      d.review = 'git'
      d.navigate('review')
      d.panel('left', true)
    }],
    ['go', tr('Найти файл', 'Find file'), 'Ctrl P', () => d.openModal('files')],
    [
      'go',
      tr('К строке и столбцу', 'Go to line and column'),
      'Ctrl G',
      () => d.openModal('line'),
      !d.editing.view,
    ],
    ['go', tr('К чату', 'Go to chat'), 'Ctrl L', () => d.showChat()],
    ['go', tr('Новая сессия', 'New session'), '', () => d.switchSession(), d.busy || d.loading],
    ['go', tr('Центр результатов', 'Results center'), '', () => {
      d.studio = 'results'
      d.navigate('studio')
    }],
    ['run', tr('Показать терминал', 'Show terminal'), 'Ctrl `', () => d.showTerminal()],
    ['run', tr('Новый терминал', 'New terminal'), 'Ctrl Shift `', () => d.newTerminal()],
    [
      'run',
      d.running ? tr('Текущая проверка', 'Current check') : tr('Запустить проверку', 'Run check'),
      'F5',
      () => d.checkCommand(),
    ],
    ['run', tr('Диагностика LSP', 'LSP diagnostics'), 'F8', () => d.diagnose(), !!d.workerDoc],
    ['window', tr('Закрыть окно', 'Close window'), '', () => d.requestClose(), false, X],
  ] as const
}

function actions(d: Desk) {
  return defaults(d).map(([group, label, key, fn, disabled, icon]) =>
    [group, label, d.shortcuts[key] ?? key, fn, disabled, icon] as const
  )
}
function Header({ d }: Props) {
  const expanded = d.menu === 'project'
  const code = d.page === 'code'
  const chatOpen = code && d.visible('right')
  const { tr } = d
  const left = d.page === 'task'
    ? tr('Сессии', 'Sessions')
    : d.page === 'review'
    ? tr('Изменения', 'Changes')
    : tr('Проводник', 'Explorer')
  return (
    <header className='top'>
      <div className='project-area row'>
        {d.hasSidebar && (
          <IconButton
            icon={PanelLeft}
            label={`${left} (Ctrl+B)`}
            active={d.visible('left')}
            onClick={() => d.panel('left')}
          />
        )}
        <div
          className='menu'
          onKeyDown={(e) => {
            if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
            e.preventDefault()
            const menu = e.currentTarget
            if (!expanded) {
              d.menu = 'project'
              d.redraw()
            }
            requestAnimationFrame(() => {
              const items = [...menu.querySelectorAll<HTMLButtonElement>('.dropdown button')]
              const index = items.indexOf(document.activeElement as HTMLButtonElement)
              if (e.key === 'ArrowDown') (items[index + 1] ?? items[0])?.focus()
              else (index > 0 ? items[index - 1] : items.at(-1))?.focus()
            })
          }}
        >
          <button
            type='button'
            className='flat project'
            aria-expanded={expanded}
            aria-label={`necli · ${tr('Меню проекта', 'Project menu')}`}
            title={d.project?.root}
            onClick={() => {
              d.menu = expanded ? '' : 'project'
              d.refresh()
            }}
          >
            <img src='mark.svg' width='20' alt='' />
            <strong>necli</strong>
            <ChevronDown />
          </button>
          {expanded && (
            <div className='dropdown scroll'>
              <small className='ellipsis' title={d.project?.root}>{d.project?.root}</small>
              {actions(d).map(([group, name, key, fn, disabled, Icon]) => {
                if (!Icon || disabled) return null
                return (
                  <button
                    type='button'
                    key={name}
                    className={'flat ' + group}
                    onClick={() => {
                      d.menu = ''
                      d.refresh()
                      fn()
                    }}
                  >
                    <Icon />
                    {name}
                    {key && <kbd>{key}</kbd>}
                  </button>
                )
              })}
            </div>
          )}
        </div>
      </div>
      <button
        type='button'
        className='finder'
        title={tr('Найти файл (Ctrl+P)', 'Find file (Ctrl+P)')}
        aria-label={tr('Найти файл', 'Find file')}
        onClick={() => d.openModal('files')}
      >
        <Search />
        <span>{tr('Найти файл', 'Find file')}</span>
        <kbd>Ctrl P</kbd>
      </button>
      <nav className='modes' aria-label={tr('Разделы', 'Sections')}>
        {d.requests > 0 && (
          <button
            type='button'
            className='attention'
            title={tr('Нужен ответ', 'Response needed')}
            onClick={() => d.openModal('pending')}
          >
            <Bell />
            {d.requests}
          </button>
        )}
        {!code && (
          <button type='button' className='flat' onClick={() => d.showCode()}>
            <Code2 />
            {d.tr('Код', 'Code')}
          </button>
        )}
        <button
          type='button'
          className='flat'
          aria-current={d.page === 'review' ? 'page' : undefined}
          onClick={() => d.navigate('review')}
        >
          <GitPullRequest />
          {d.tr('Ревью', 'Review')}
        </button>
        <button
          type='button'
          className='flat'
          aria-current={d.page === 'task' ? 'page' : undefined}
          aria-pressed={code ? chatOpen : undefined}
          title={chatOpen
            ? tr('Скрыть панель чата (Ctrl+Alt+B)', 'Hide chat (Ctrl+Alt+B)')
            : tr('Открыть чат (Ctrl+L)', 'Open chat (Ctrl+L)')}
          onClick={() => chatOpen ? d.panel('right', false) : d.showChat()}
        >
          <MessageSquare />
          {d.tr('Чат', 'Chat')}
        </button>
        {d.page !== 'settings' && (
          <IconButton
            icon={SettingsIcon}
            label={d.tr('Настройки (Ctrl+,)', 'Settings (Ctrl+,)')}
            onClick={() => d.navigate('settings')}
          />
        )}
        {d.page === 'task' && (
          <IconButton
            icon={PanelRight}
            label={tr('Инспектор (Ctrl+Alt+B)', 'Inspector (Ctrl+Alt+B)')}
            active={d.visible('right')}
            onClick={() => d.panel('right')}
          />
        )}
      </nav>
    </header>
  )
}

function Position({ d }: Props) {
  return useSyncExternalStore(d.subscribe, () => `${d.cursor.line}:${d.cursor.column}`)
}

function Footer({ d }: Props) {
  const { tr } = d
  const b = d.doc, latest = d.jobs[0]
  const code = d.page === 'code'
  const activity = d.busy && d.page !== 'task' && !(code && d.visible('right') && d.inspector === 'chat')
  const status = d.catalogue?.statusline
  const git = (code || status?.enabled) && status?.git !== false && d.git
  if (!code && d.trusted && !d.running && !activity && !git && !d.update) return null
  return (
    <footer className='status'>
      {!d.trusted && (
        <button
          type='button'
          title={tr(
            'Разрешить Git, агента и запуск команд в этой папке',
            'Allow Git, the agent and commands in this folder',
          )}
          onClick={() => d.trust().catch(d.fail)}
        >
          <Shield />
          {tr('Ограниченный режим', 'Restricted mode')}
        </button>
      )}
      {git && (
        <button
          type='button'
          onClick={() => {
            d.review = 'git'
            d.navigate('review')
          }}
        >
          <GitBranch />
          <span className='ellipsis'>{git.branch}</span>
        </button>
      )}
      {(code || d.running) && (
        <button
          type='button'
          aria-label={tr('Вывод и терминал', 'Output and terminal')}
          aria-pressed={code && d.bottomOpen}
          onClick={() => d.toggleOutput()}
          title={tr('Вывод и терминал (Ctrl+J)', 'Output and terminal (Ctrl+J)')}
        >
          <Terminal />
          {d.preparing
            ? tr('Подготовка…', 'Preparing…')
            : latest && d.stateLabel(checkState(latest, d.current))}
        </button>
      )}
      {code && d.workerDoc && (
        <span className='ellipsis' title={d.workerDoc.path}>
          {tr('Рабочая копия', 'Working copy')} · {d.workerDoc.path}
        </span>
      )}
      <span className='grow' />
      {d.update && (
        <button type='button' onClick={() => d.openSettings('project')}>
          {tr('Релиз', 'Release')} {d.update}
        </button>
      )}
      {code && d.following && (
        <button
          type='button'
          aria-pressed='true'
          className='tracking'
          onClick={() => d.unfollow()}
          title={tr('Перестать следить · Esc', 'Stop following · Esc')}
        >
          <Crosshair />
          <span className='ellipsis'>
            {tr('Слежение', 'Following')} · {'index' in d.following
              ? `${label(d.following.index)} ${workerName(d.following, tr)}`
              : tr('Агент', 'Agent')}
          </span>
          <X />
        </button>
      )}
      {d.last && activity && !d.following && (
        <button type='button' onClick={() => d.showChat(true)}>
          <i className='dot live' />
          {d.stateLabel(d.last.state)}
        </button>
      )}
      {code && b && (
        <>
          <button
            type='button'
            className='position'
            title={tr('Строка и столбец · Перейти (Ctrl+G)', 'Line and column · Go to (Ctrl+G)')}
            onClick={() => d.openModal('line')}
          >
            <Position d={d} />
          </button>
          <span title={`UTF-8 · ${b.base.includes('\r\n') ? 'CRLF' : 'LF'}`}>
            {languageName(b.path) || tr('Текст', 'Plain text')}
          </span>
        </>
      )}
    </footer>
  )
}

function Picker({ d }: Props) {
  const { tr } = d
  const groups = {
    file: tr('Файл', 'File'),
    edit: tr('Правка', 'Edit'),
    go: tr('Перейти', 'Go'),
    view: tr('Вид', 'View'),
    pages: tr('Разделы', 'Sections'),
    run: tr('Запуск', 'Run'),
    window: tr('Окно', 'Window'),
    agent: tr('Агент', 'Agent'),
    commands: tr('Команды', 'Commands'),
  }
  const [query, setQuery] = useState(''), [selected, setSelected] = useState(0)
  const [opening, setOpening] = useState(false), [error, setError] = useState('')
  const mode = d.modal, commands = mode === 'commands'
  const file = mode === 'files' || mode === 'tabs'
  const { query: text, target } = file
    ? parseLocation(query)
    : { query: query.trim(), target: undefined }
  const docs = new Map(d.docs.map((b) => [b.path, b]))
  const paths = useMemo(() => {
    if (commands) return []
    if (target && !text) return d.doc ? [d.path] : []
    const tabs = d.docs.map((b) => b.path)
    if (mode === 'tabs') return text ? rankFiles(tabs, text, tabs) : tabs
    return rankFiles(d.files, text, tabs)
  }, [mode, text, !!target, d.files, d.path, d.docs.length])
  const command = text.toLowerCase().replace(/[\s+]+/g, ' ')
  const terms = command.split(' ')
  const matches = commands
    ? [
      ...actions(d),
      ...[
        ['compress', tr('Сжать историю', 'Compress history')],
        ['reflect', tr('Проверить ответ', 'Review response')],
        ['poke', tr('Задать вопрос отдельно', 'Ask a side question')],
        ['export', tr('Копировать беседу в Markdown', 'Copy conversation as Markdown')],
        ['copy', tr('Копировать последний ответ', 'Copy last reply')],
        ['stats', tr('Общая статистика', 'Overall statistics')],
        ['ui', tr('Оформление профиля', 'Profile appearance')],
      ].map(([id, name]) =>
        ['agent', name, '', () => d.profileAction(id, name), d.busy || d.loading] as const
      ),
    ].filter(([group, name, key, , disabled]) =>
      !disabled && group !== 'commands' &&
      terms.every((t) => `${groups[group]} ${name} ${key}`.toLowerCase().includes(t))
    ).map(([group, name, key, fn]) => ({
      name,
      detail: groups[group],
      key,
      fn,
      exact: !!command && (name.toLowerCase() === command || key.toLowerCase() === command),
    })).sort((a, b) => Number(b.exact) - Number(a.exact))
    : paths.map((name) => ({
      name,
      detail: name.slice(0, Math.max(0, name.lastIndexOf('/'))),
      key: name === d.path ? tr('Текущий', 'Current') : docs.has(name) ? tr('Открыт', 'Open') : '',
      fn: () => {
        if (mode === 'attach') return d.attachFile(name).catch(d.fail)
        if (mode === 'material') return d.showMaterial(name)
        return d.open(
          name,
          mode === 'tabs' && docs.get(name)?.preview,
          target,
          (e) => setError(String(e)),
        )
      },
    }))
  const list = useRef<HTMLDivElement>(null)
  const run = async (i: number) => {
    const item = matches[i]
    if (!item || opening) return
    if (file) {
      setError('')
      setOpening(true)
      await item.fn()
      setOpening(false)
    } else {
      list.current?.closest('dialog')?.close()
      d.openModal(null)
      item.fn()
    }
    d.redraw()
  }
  useEffect(() => {
    list.current?.children[selected]?.scrollIntoView({ block: 'nearest' })
  }, [selected, query])
  return (
    <>
      <div className='quick-input row'>
        <Search />
        <input
          autoFocus
          role='combobox'
          aria-expanded='true'
          aria-autocomplete='list'
          aria-controls='quick-results'
          readOnly={opening}
          aria-activedescendant={matches[selected] && `result-${selected}`}
          autoComplete='off'
          spellCheck={false}
          aria-label={tr('Быстрый поиск', 'Quick search')}
          placeholder={commands
            ? tr('Действие или сочетание клавиш', 'Action or keyboard shortcut')
            : file
            ? tr('Имя файла или путь:строка:столбец', 'Filename or path:line:column')
            : tr('Имя файла или путь', 'Filename or path')}
          onChange={(e) => {
            setError('')
            setQuery(e.target.value)
            setSelected(0)
          }}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || opening || !matches.length) return
            if (e.key === 'Enter') {
              e.preventDefault()
              run(selected)
              return
            }
            const step = { ArrowDown: 1, ArrowUp: -1, PageDown: 6, PageUp: -6 }[e.key]
            if (step) {
              e.preventDefault()
              setSelected(Math.max(0, Math.min(matches.length - 1, selected + step)))
            }
          }}
        />
        {opening
          ? <small role='status'>{tr('Открываю…', 'Opening…')}</small>
          : target && <span className='pill'>{target.line}:{target.start + 1}</span>}
      </div>
      <div
        className='picker scroll'
        ref={list}
        id='quick-results'
        role='listbox'
        aria-label={tr('Результаты', 'Results')}
      >
        {matches.map((m, i) => {
          const doc = !commands && docs.get(m.name)
          return (
            <button
              type='button'
              className={i === selected ? 'active' : ''}
              role='option'
              id={`result-${i}`}
              aria-selected={i === selected}
              tabIndex={-1}
              key={m.name}
              title={m.name}
              onPointerMove={() => !opening && setSelected(i)}
              onClick={() => run(i)}
            >
              {!commands && <FileIcon path={m.name} />}
              <span className='ellipsis'>{commands ? m.name : basename(m.name)}</span>
              {doc && dirty(doc) && <i className='dot' aria-label={tr('Не сохранён', 'Unsaved')} />}
              {m.detail && (
                <small className='ellipsis parent-path'>
                  <bdi dir='ltr'>{m.detail}</bdi>
                </small>
              )}
              <span className='grow' />
              {m.key && <kbd>{m.key}</kbd>}
            </button>
          )
        })}
        {!matches.length && <p className='muted pad'>{tr('Ничего не найдено', 'No results')}</p>}
      </div>
      {error && <small className='error wrap' role='alert'>{error}</small>}
      <div className='quick-hints row'>
        <kbd>↑ ↓</kbd> {tr('Выбрать', 'Select')} <kbd>Enter</kbd> {commands
          ? tr('Выполнить', 'Run')
          : mode === 'attach'
          ? tr('Прикрепить', 'Attach')
          : tr('Открыть', 'Open')}
        <span className='grow' />
        <kbd>Esc</kbd> {tr('Закрыть', 'Close')}
      </div>
    </>
  )
}

function Overlay({ d }: Props) {
  const { tr } = d
  const m = d.modal, b = d.target
  if (!m) return null
  if (m === 'files' || m === 'tabs' || m === 'commands' || m === 'attach' || m === 'material') {
    return (
      <Dialog
        d={d}
        title={{
          files: tr('Найти файл', 'Find file'),
          tabs: tr('Открытые вкладки', 'Open tabs'),
          commands: tr('Палитра команд', 'Command palette'),
          attach: tr('Прикрепить файл', 'Attach file'),
          material: tr('Открыть в Студии', 'Open in Studio'),
        }[m]}
      >
        <Picker d={d} />
      </Dialog>
    )
  }
  if (m === 'line' && d.doc) {
    return (
      <Dialog d={d} title={tr('Перейти к строке', 'Go to line')}>
        <form
          className='stack'
          onSubmit={(e) => {
            e.preventDefault()
            const { target } = parseLocation(':' + new FormData(e.currentTarget).get('position'))
            if (target && d.workerDoc) {
              d.openModal(null)
              d.editing.jump = { path: d.workerDoc.path, ...target }
            } else if (target) d.open(d.path, d.doc?.preview, target)
          }}
        >
          <div className='row'>
            <input
              autoFocus
              className='grow'
              name='position'
              pattern='[1-9][0-9]*(:[1-9][0-9]*)?'
              required
              placeholder={tr('Строка или строка:столбец', 'Line or line:column')}
              aria-label={tr('Строка и столбец', 'Line and column')}
            />
            <button type='submit' className='primary'>{tr('Перейти', 'Go')}</button>
          </div>
          <small>
            {tr('Строк в файле', 'Lines in file')}: {d.editing.view?.state.doc.lines} ·{' '}
            {tr('Сейчас', 'Current')} {d.cursor.line}:{d.cursor.column}
          </small>
        </form>
      </Dialog>
    )
  }
  if (m === 'provider') return <ProviderDialog d={d} />
  if (m === 'new' || m === 'folder' || m === 'rename' || m === 'delete') {
    const title = {
      new: tr('Новый файл', 'New file'),
      folder: tr('Новая папка', 'New folder'),
      rename: tr('Переименовать', 'Rename'),
      delete: tr('Удалить', 'Delete'),
    }[m]
    return (
      <Dialog d={d} title={title}>
        <form
          className='stack'
          onSubmit={(e) => {
            e.preventDefault()
            d.editTree(m, String(new FormData(e.currentTarget).get('path') ?? ''))
          }}
        >
          <code className='wrap'>{d.treePath || d.project?.root}</code>
          {m === 'delete'
            ? (
              <p>
                {d.folders.includes(d.treePath)
                  ? tr(
                    'Навсегда удалить папку со всем содержимым?',
                    'Permanently delete this folder and all its contents?',
                  )
                  : tr('Навсегда удалить файл?', 'Permanently delete this file?')}
              </p>
            )
            : (
              <input
                autoFocus
                name='path'
                required
                aria-label={title}
                defaultValue={m === 'rename' ? basename(d.treePath) : ''}
                onFocus={(e) => e.currentTarget.select()}
                placeholder={tr('Имя или относительный путь', 'Name or relative path')}
              />
            )}
          <div className='row'>
            <span className='grow' />
            <button type='button' onClick={() => d.openModal(null)}>{tr('Отмена', 'Cancel')}</button>
            <button
              type='submit'
              disabled={d.editingTree}
              className={m === 'delete' ? 'danger' : 'primary'}
            >
              {m === 'rename' || m === 'delete' ? title : tr('Создать', 'Create')}
            </button>
          </div>
        </form>
      </Dialog>
    )
  }
  if (m === 'pending') {
    return (
      <Dialog d={d} title={tr('Запросы', 'Requests')} wide>
        {!d.requests && <p>{tr('Нет действий, требующих ответа.', 'No actions require a response.')}</p>}
        {d.pending.map((q) => <Decide d={d} q={q} key={q.id} />)}
        {d.docs.filter((b) => b.disk !== undefined).map((b) => (
          <button
            type='button'
            key={b.path}
            onClick={() => {
              d.target = b
              d.openModal('conflict')
            }}
          >
            {tr('Конфликт', 'Conflict')} · {b.path}
          </button>
        ))}
      </Dialog>
    )
  }
  if (m === 'preview') {
    return (
      <Dialog d={d} title={tr('Запрос и вложения', 'Prompt and attachments')} wide>
        <b>{d.provider} / {d.model} · {d.mode}</b>
        <pre>{d.outgoing || tr('Нет текста', 'No text')}</pre>
        {d.draft.attachments.filter((a) => a.image).map((a, i) => (
          <code key={i}>{a.path} · {tr('изображение с диска', 'image from disk')}</code>
        ))}
        <small>
          {tr(
            'Движок также добавит историю сессии, системные инструкции и доступные инструменты.',
            'The engine also includes session history, system instructions and available tools.',
          )}
        </small>
      </Dialog>
    )
  }
  if (m === 'quit') {
    return (
      <Dialog d={d} title={tr('Закрыть окно?', 'Close window?')}>
        <p>
          {tr(
            'Несохранённые изменения и черновики будут потеряны. Активные процессы будут остановлены.',
            'Unsaved changes and drafts will be lost. Running processes will stop.',
          )}
        </p>
        {d.docs.filter(dirty).map((b) => <code key={b.path}>{b.path}</code>)}
        <div className='row'>
          <button type='button' onClick={() => d.openModal(null)}>{tr('Остаться', 'Stay')}</button>
          <button type='button' className='danger' onClick={() => d.quit()}>
            {tr('Закрыть без сохранения', 'Close without saving')}
          </button>
          <button
            type='button'
            className='primary'
            onClick={async () => {
              if (await d.saveAll()) d.quit()
            }}
          >
            {tr('Сохранить файлы и выйти', 'Save files and exit')}
          </button>
        </div>
      </Dialog>
    )
  }
  if (m === 'close' && b) {
    return (
      <Dialog d={d} title={`${tr('Сохранить', 'Save')} ${b.path}?`}>
        <div className='row'>
          <button type='button' onClick={() => d.openModal(null)}>{tr('Отмена', 'Cancel')}</button>
          <button type='button' onClick={() => d.close(b, true)}>{tr('Не сохранять', 'Discard')}</button>
          <button
            type='button'
            className='primary'
            onClick={async () => {
              if (await d.save(b)) d.close(b)
            }}
          >
            {tr('Сохранить', 'Save')}
          </button>
        </div>
      </Dialog>
    )
  }
  if (m === 'conflict' && b) {
    return (
      <Dialog d={d} title={tr('Конфликт · ', 'Conflict · ') + b.path} wide>
        <p>
          {b.disk
            ? tr('На диске другая версия.', 'The file on disk has changed.')
            : tr('На диске файл удалён.', 'The file was deleted from disk.')}{' '}
          {tr('Сравнение: диск → редактор.', 'Comparing disk → editor.')}
        </p>
        <Comparison a={b.disk?.text || ''} b={b.text} />
        <details>
          <summary>{tr('Исходная версия', 'Original version')}</summary>
          <pre>{b.base}</pre>
        </details>
        <div className='row'>
          <button type='button' onClick={() => d.openModal(null)}>{tr('Вернуться', 'Back')}</button>
          <button type='button' onClick={() => d.reload(b)}>
            {b.disk ? tr('Взять с диска', 'Use disk version') : tr('Отбросить буфер', 'Discard buffer')}
          </button>
          <button
            type='button'
            className='danger'
            onClick={async () => {
              if (await d.save(b, true)) d.openModal(null)
            }}
          >
            {tr('Записать буфер', 'Write buffer to disk')}
          </button>
        </div>
      </Dialog>
    )
  }
  return null
}

function App({ d }: Props) {
  useSyncExternalStore(d.subscribe, d.getVersion)
  useEffect(() => {
    document.documentElement.lang = d.lang
  }, [d.lang])
  const dismissMenu = (e: { target: EventTarget }) => {
    if (d.menu && !(e.target as Element).closest('.menu')) {
      d.menu = ''
      d.refresh()
    }
  }
  useEffect(() => {
    if (d.focusPrompt) {
      document.querySelector<HTMLTextAreaElement>('#prompt')?.focus()
      d.focusPrompt = false
    }
  })
  useEffect(() => {
    const close = listen('request-close', () => d.requestClose()).catch(d.fail)
    const focus = () => d.sync()
    const resize = () => d.resize()
    const keys = (e: KeyboardEvent) => {
      if (e.isComposing || d.commandView) return
      if (
        e.key !== 'Escape' && !e.ctrlKey && !e.metaKey && !e.altKey && !/^F\d+$/.test(e.key)
      ) return
      if (document.querySelector('.popup:popover-open')) return
      const terminal = e.target instanceof Element && e.target.closest('.xterm')
      if (!terminal && (e.ctrlKey || e.metaKey) && e.code === 'KeyR') {
        e.preventDefault()
        return
      }
      if (e.key === 'Escape') {
        if (d.menu) {
          e.preventDefault()
          d.menu = ''
          document.querySelector<HTMLButtonElement>('.project')?.focus()
          d.refresh()
        } else if (
          !d.modal && !d.drawer && d.following && !terminal &&
          !(e.target instanceof Element && e.target.closest('.cm-search, .find-bar, input'))
        ) {
          d.unfollow()
        } else if (
          !d.modal && d.workerView && (d.page === 'task' ||
            d.page === 'code' && d.inspector === 'chat' && d.visible('right')) &&
          d.drawer !== 'left'
        ) {
          e.preventDefault()
          d.backToChat()
        } else if (!d.modal && d.drawer) {
          e.preventDefault()
          e.stopPropagation()
          d.panel(d.drawer, false)
        }
        return
      }
      if (d.modal) return
      if (
        d.page === 'settings' && (e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey &&
        (e.code === 'KeyF' || e.code === 'Comma')
      ) {
        e.preventDefault()
        const search = document.querySelector<HTMLInputElement>('#settings-search')
        search?.focus()
        search?.select()
        return
      }
      if (terminal) {
        if (
          !(e.ctrlKey || e.metaKey) || e.altKey ||
          !(e.code === 'Backquote' || e.code === 'KeyJ' && !e.shiftKey)
        ) return
        e.preventDefault()
        e.stopPropagation()
        if (e.shiftKey) d.newTerminal()
        else d.toggleOutput()
        d.redraw()
        return
      }
      const key = keyString(e)
      if (
        ['Ctrl Z', 'Ctrl Shift Z', 'Ctrl F', 'Ctrl H', 'Ctrl G'].includes(key) &&
        e.target instanceof Element &&
        e.target.closest('input, textarea, .choice, [contenteditable]:not(.cm-content)') &&
        !(e.target.closest('.find-bar') && ['Ctrl H', 'Ctrl F', 'Ctrl G'].includes(key))
      ) return
      const action = defaults(d).find((a) => (d.shortcuts[a[2]] ?? a[2]) === key && key)
      if (action) {
        e.preventDefault()
        e.stopPropagation()
        if (!action[4]) {
          d.menu = ''
          action[3]()
          d.redraw()
        }
      }
    }
    addEventListener('keydown', keys, true)
    addEventListener('focus', focus)
    addEventListener('resize', resize)
    const poll = setInterval(() => {
      if (document.hasFocus() && d.doc && !d.workerDoc && d.ready && !d.modal) d.syncDoc(d.doc)
    }, 3000)
    const telegram = setInterval(() => d.inbox(), 1200)
    const versions = setInterval(() => {
      if (document.hasFocus() && !d.running && d.jobs.length) d.syncSnapshot()
    }, 12000)
    return () => {
      close.then((fn) => fn?.())
      removeEventListener('keydown', keys, true)
      removeEventListener('focus', focus)
      removeEventListener('resize', resize)
      clearInterval(poll)
      clearInterval(versions)
      clearInterval(telegram)
    }
  }, [])
  if (!d.catalogue && !d.notice && !d.ready) return null
  return (
    <Display d={d}>
      <div
        className='app'
        data-theme={d.theme}
        style={{
          ...d.themeStyle,
          '--left': `${d.left}px`,
          '--right': `${d.right}px`,
          '--font': `${d.font}px`,
        } as CSSProperties}
        onFocus={dismissMenu}
        onPointerDown={dismissMenu}
      >
        <Header d={d} />
        <div className='work grow' hidden={!d.workspace}>
          {d.drawer && (
            <button
              type='button'
              className='scrim'
              aria-label={d.tr('Закрыть панель', 'Close panel')}
              onClick={() => d.drawer && d.panel(d.drawer, false)}
            />
          )}
          {d.visible('left') && (
            <aside className={'left-pane' + (d.drawer === 'left' ? ' drawer' : '')}>
              {d.drawer !== 'left' && <Resize d={d} axis='left' />}
              {d.page === 'task'
                ? <Sessions d={d} />
                : d.page === 'review'
                ? <Changes d={d} />
                : <Explorer d={d} />}
            </aside>
          )}
          <main className='main grow'>
            {d.page === 'code'
              ? <Code d={d} />
              : d.page === 'task'
              ? <Chat d={d} />
              : d.page === 'review'
              ? <Review d={d} />
              : null}
            <Console d={d} />
          </main>
          {d.visible('right') && (
            <aside className={'right-pane' + (d.drawer === 'right' ? ' drawer' : '')}>
              {d.drawer !== 'right' && <Resize d={d} axis='right' />}
              <Inspector d={d} />
            </aside>
          )}
        </div>
        {d.page === 'settings'
          ? <Settings d={d} />
          : d.page === 'studio'
          ? <Studio d={d} />
          : d.page === 'swarm'
          ? <Swarm d={d} />
          : null}
        <Footer d={d} />
        <Overlay key={d.modal} d={d} />
        {d.commandView && (
          <CommandWindow
            d={d}
            keys={defaults(d).filter((a) => a[2]).map((a) => [a[1], a[2]] as const)}
            permission={(q, answer) => <Decide key={q.id} d={d} q={q} answer={answer} />}
          />
        )}
        {d.notice && !d.modal && (
          <div className='notice row' role='alert'>
            <CircleAlert />
            <span className='grow'>{d.notice}</span>
            <IconButton
              label={d.tr('Закрыть сообщение', 'Dismiss message')}
              icon={X}
              onClick={() => {
                d.notice = ''
                d.refresh()
              }}
            />
          </div>
        )}
      </div>
    </Display>
  )
}

function Display({ d, children }: Props & { children: React.ReactNode }) {
  return (
    <Translation.Provider value={d.tr}>
      <SplitDiff value={d.catalogue?.display?.diff === 'side_by_side'}>{children}</SplitDiff>
    </Translation.Provider>
  )
}

const desk = new Desk()
addEventListener('unhandledrejection', (event) => desk.fail(event.reason))
createRoot(document.getElementById('root')!).render(<App d={desk} />)
desk.init().catch(desk.fail)
