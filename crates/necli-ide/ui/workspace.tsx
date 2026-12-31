import { lazy, memo, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowDown,
  ArrowRight,
  ArrowUp,
  Check,
  ChevronDown,
  ChevronRight,
  ChevronsDownUp,
  FileCode2,
  FilePlus2,
  Filter,
  FolderOpen,
  FolderPlus,
  FolderSearch,
  GitBranch,
  List,
  LockKeyhole,
  type LucideIcon,
  MessageSquare,
  Minus,
  Paperclip,
  Pencil,
  Pin,
  PinOff,
  Plus,
  RefreshCw,
  Save,
  Terminal,
  Trash2,
  TriangleAlert,
  X,
} from 'lucide-react'
import { Checks, HistoryList, Problems } from './checks.tsx'
import { Editor } from './editor.tsx'
import '@xterm/xterm/css/xterm.css'
import { basename, checkState, dirty } from './state.ts'
import { FileIcon, IconButton, type Props, Resize } from './common.tsx'
import { GitFileSelection, GitHistory, gitPanel, GitStash, refreshGit, viewGitFile } from './git.tsx'
import type { Job } from './types.ts'
import { treeRows } from './navigation.ts'
import { Popup } from './select.tsx'
import { useTr } from './locale.ts'

const Shell = lazy(() => import('./terminal.tsx'))
const rowHeight = 26
type RowProps = Props & {
  row: ReturnType<typeof treeRows>[number]
  index: number
  current: boolean
  active: boolean
  unsaved: boolean
  change?: string
}

const TreeRow = memo(function TreeRow({ d, row, index, current, active, unsaved, change }: RowProps) {
  const { path, level, opened, pos, size } = row
  const tr = useTr()
  return (
    <button
      type='button'
      title={path}
      role='treeitem'
      aria-haspopup='menu'
      aria-level={level}
      aria-posinset={pos}
      aria-setsize={size}
      tabIndex={current ? 0 : -1}
      data-index={index}
      style={{
        top: index * rowHeight,
        height: rowHeight,
        paddingLeft: `min(${7 + (level - 1) * 14}px, 43%)`,
      }}
      aria-expanded={opened}
      aria-current={active ? 'page' : undefined}
      className={'row tree-item ' + (active ? 'active' : '')}
      onClick={() => opened === undefined ? d.open(path, true) : d.toggleFolder(path)}
      onDoubleClick={() => {
        if (opened === undefined) d.open(path)
      }}
    >
      {opened === undefined ? <FileIcon path={path} /> : opened ? <ChevronDown /> : <ChevronRight />}
      <span className='ellipsis'>{basename(path)}</span>
      {unsaved && <i className='dot' aria-label={tr('Не сохранён', 'Unsaved')} />}
      {change && (
        <span
          className={'tree-status ' + (change === 'M' ? 'warn' : 'accent')}
          aria-label={'Git: ' + change}
        >
          {change}
        </span>
      )}
    </button>
  )
})

function Tree({ d }: Props) {
  const root = useRef<HTMLDivElement>(null)
  const [menu, setMenu] = useState<{ anchor: HTMLElement; x: number; y: number; path: string }>()
  const tree = useMemo(() => {
    const dirs = new Map<string, Set<string>>()
    for (const path of d.folders) dirs.set(path, new Set())
    for (const path of [...d.folders, ...d.files]) {
      let prefix = ''
      for (const part of path.split('/')) {
        if (!dirs.has(prefix)) dirs.set(prefix, new Set())
        const full = prefix ? prefix + '/' + part : part
        dirs.get(prefix)!.add(full)
        prefix = full
      }
    }
    const order = new Intl.Collator('ru', { numeric: true, sensitivity: 'base' })
    const sorted = new Map<string, string[]>()
    for (const [name, entries] of dirs) {
      sorted.set(
        name,
        [...entries].sort((a, b) => Number(dirs.has(b)) - Number(dirs.has(a)) || order.compare(a, b)),
      )
    }
    return sorted
  }, [d.files, d.folders])
  const items: [LucideIcon, string, () => void, string?][] = []
  if (menu) {
    const { path } = menu
    const folder = tree.has(path)
    const parent = folder ? path : path.slice(0, Math.max(0, path.lastIndexOf('/')))
    if (path && !folder) {
      items.push(
        [FileCode2, d.tr('Открыть', 'Open'), () => d.open(path)],
        [Paperclip, d.tr('Прикрепить к чату', 'Attach to chat'), () => d.attachFile(path).catch(d.fail)],
      )
    }
    items.push(
      [FilePlus2, d.tr('Новый файл', 'New file'), () => d.openModal('new', parent)],
      [FolderPlus, d.tr('Новая папка', 'New folder'), () => d.openModal('folder', parent)],
    )
    if (path) {
      items.push(
        [Pencil, d.tr('Переименовать', 'Rename'), () => d.openModal('rename', path), 'F2'],
        [Trash2, d.tr('Удалить', 'Delete'), () => d.openModal('delete', path), 'Del'],
      )
    }
  }
  const status = useMemo(() => new Map(d.git?.files.map((f) => [f.path, f.status])), [d.git])
  const unsaved = new Set(d.docs.filter(dirty).map((b) => b.path))
  const activePath = d.workerDoc?.path ?? d.path
  const rows = useMemo(() => treeRows(tree, d.expanded), [tree, d.expanded])
  const current = useMemo(() => {
    let path = activePath
    while (path) {
      const index = rows.findIndex((r) => r.path === path)
      if (index >= 0) return index
      path = path.slice(0, Math.max(0, path.lastIndexOf('/')))
    }
    return 0
  }, [rows, activePath])
  const [viewport, setViewport] = useState({ top: 0, height: innerHeight })
  const [focused, setFocused] = useState(-1)
  const focusNext = useRef(-1)
  useLayoutEffect(() => {
    const el = root.current!
    const measure = () => setViewport({ top: el.scrollTop, height: el.clientHeight })
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    el.addEventListener('scroll', measure)
    return () => {
      observer.disconnect()
      el.removeEventListener('scroll', measure)
    }
  }, [])
  useLayoutEffect(() => {
    if (focusNext.current >= 0) {
      root.current?.querySelector<HTMLButtonElement>(`[data-index="${focusNext.current}"]`)?.focus()
      focusNext.current = -1
    }
  }, [focused])
  useEffect(() => {
    root.current?.querySelector('[aria-current]')?.scrollIntoView({ block: 'nearest' })
  }, [activePath])
  const first = Math.max(0, Math.floor(viewport.top / rowHeight) - 8)
  const end = Math.min(rows.length, Math.ceil((viewport.top + viewport.height) / rowHeight) + 8)
  const indices = new Set<number>()
  for (let i = first; i < end; i++) indices.add(i)
  if (rows.length) indices.add(current)
  if (rows[focused]) indices.add(focused)
  if (menu?.path) indices.add(Number(menu.anchor.dataset.index))
  return (
    <>
      <div
        className='scroll tree'
        role='tree'
        aria-label={d.tr('Файлы проекта', 'Project files')}
        ref={root}
        tabIndex={rows.length ? -1 : 0}
        onFocus={(e) => setFocused(Number(e.target.dataset.index ?? -1))}
        onBlur={(e) => {
          if (!e.currentTarget.contains(e.relatedTarget)) setFocused(-1)
        }}
        onKeyDown={(e) => {
          const index = Number((e.target as HTMLElement).dataset.index)
          const row = rows[index]
          if (!row) return
          const { path, opened, parent } = row
          const key = e.key
          if (key === 'F2' || key === 'Delete') {
            e.preventDefault()
            d.openModal(key === 'F2' ? 'rename' : 'delete', path)
            return
          }
          if (
            !['ArrowDown', 'ArrowUp', 'ArrowRight', 'ArrowLeft', 'Home', 'End', 'Escape', 'Enter']
              .includes(key)
          ) return
          e.preventDefault()
          if (key === 'Escape') return d.editing.view?.focus()
          if (key === 'Enter' && opened === undefined) return d.open(path)
          if (
            key === 'Enter' || key === 'ArrowRight' && opened === false || key === 'ArrowLeft' && opened
          ) {
            return d.toggleFolder(path)
          }
          if (key === 'ArrowRight' && rows[index + 1]?.parent !== index) return
          const next = key === 'Home'
            ? 0
            : key === 'End'
            ? rows.length - 1
            : key === 'ArrowLeft'
            ? parent
            : index + (key === 'ArrowUp' ? -1 : 1)
          if (next !== index && rows[next]) {
            focusNext.current = next
            setFocused(next)
          }
        }}
        onContextMenu={(e) => {
          e.preventDefault()
          const item = (e.target as Element).closest<HTMLButtonElement>('.tree-item')
          const anchor = item ?? e.currentTarget
          const rect = anchor.getBoundingClientRect()
          setMenu({
            anchor,
            x: e.clientX || rect.left + 12,
            y: e.clientY || rect.top + 12,
            path: item?.title ?? '',
          })
        }}
      >
        <div className='tree-rows' role='presentation' style={{ height: rows.length * rowHeight }}>
          {[...indices].sort((a, b) => a - b).map((index) => {
            const row = rows[index]
            return row && (
              <TreeRow
                key={row.path}
                d={d}
                row={row}
                index={index}
                current={index === current}
                active={activePath === row.path}
                unsaved={unsaved.has(row.path)}
                change={status.get(row.path)}
              />
            )
          })}
        </div>
        {!tree.size && (
          <p className='muted pad'>
            {d.ready
              ? d.tr('Нет файлов в проекте', 'No files in this project')
              : d.tr('Открываю проект…', 'Opening project…')}
          </p>
        )}
      </div>
      {menu && (
        <Popup
          anchor={menu.anchor}
          point={menu}
          role='menu'
          close={() => setMenu(undefined)}
          className='tree-menu'
        >
          <small className='ellipsis' title={menu.path || d.project?.root}>
            {basename(menu.path) || d.project?.name}
          </small>
          {items.map(([Icon, label, action, shortcut]) => (
            <button
              key={label}
              type='button'
              role='menuitem'
              className={Icon === Trash2 ? 'flat danger' : 'flat'}
              onClick={() => {
                setMenu(undefined)
                action()
              }}
            >
              <Icon />
              {label}
              {shortcut && <kbd>{shortcut}</kbd>}
            </button>
          ))}
        </Popup>
      )}
      {d.fileNote && <small className='pad'>{d.fileNote}</small>}
    </>
  )
}

function SearchPane({ d }: Props) {
  const [filter, setFilter] = useState(!!d.searchFilter)
  const results = useRef<HTMLDivElement>(null)
  const search = useRef<HTMLInputElement>(null)
  const pathInput = useRef<HTMLInputElement>(null)
  const m = d.matches, current = d.activeHit
  const total = m?.files.reduce((sum, f) => sum + f.hits.length, 0)
  useLayoutEffect(() => {
    if (!d.searching && !d.matches && d.searchText) d.search()
  }, [d])
  useEffect(() => {
    if (!current) return
    const hit = results.current?.querySelector<HTMLButtonElement>('.hit[aria-current]')
    const group = hit?.closest('details')
    if (group) group.open = true
    hit?.scrollIntoView({ block: 'nearest' })
  }, [current])
  return (
    <>
      <div
        className='search-controls'
        onKeyDown={async (e) => {
          if (e.nativeEvent.isComposing) return
          if (e.key === 'Escape') {
            e.preventDefault()
            d.editing.view?.focus()
            return
          }
          if (!(e.target instanceof HTMLInputElement)) return
          if (e.key === 'Enter') {
            e.preventDefault()
            if (e.target !== search.current) {
              if (!d.matches) d.search()
              search.current?.focus()
            } else if (d.matches) {
              results.current?.querySelector<HTMLButtonElement>('details[open] .hit')?.click()
            } else {
              const first = (await d.search())?.files[0]
              if (first && document.activeElement === e.target) d.open(first.path, true, first.hits[0])
            }
          } else if (e.key === 'ArrowDown') {
            e.preventDefault()
            results.current?.querySelector<HTMLButtonElement>('details[open] .hit')?.focus()
          }
        }}
      >
        <div className='find-field row'>
          <input
            ref={search}
            id='search'
            className='grow'
            type='search'
            aria-label={d.tr('Поиск по проекту', 'Search project')}
            spellCheck={false}
            placeholder={d.tr('Найти текст', 'Find text')}
            defaultValue={d.searchText}
            onChange={(e) => {
              d.searchText = e.target.value
              d.search(true)
            }}
          />
          {([['sensitive', d.tr('Учитывать регистр', 'Match case'), 'Aa'], [
            'regexp',
            d.tr('Регулярное выражение', 'Regular expression'),
            '.*',
          ]] as const)
            .map(([key, title, name]) => (
              <button
                type='button'
                key={key}
                title={title}
                aria-label={title}
                aria-pressed={d[key]}
                className={'flat toggle ' + (d[key] ? 'active' : '')}
                onClick={() => {
                  d[key] = !d[key]
                  d.search()
                  search.current?.focus()
                }}
              >
                {name}
              </button>
            ))}
          <IconButton
            icon={Filter}
            label={d.tr('Фильтр по пути', 'Filter by path')}
            active={filter}
            onClick={() => {
              setFilter(!filter)
              if (!filter) requestAnimationFrame(() => pathInput.current?.focus())
              else search.current?.focus()
              if (filter && d.searchFilter) {
                d.searchFilter = ''
                d.search()
              }
            }}
          />
        </div>
        {filter && (
          <input
            ref={pathInput}
            className='path-filter'
            type='search'
            aria-label={d.tr('Фрагмент пути', 'Partial path')}
            placeholder={d.tr('Часть пути, например src/', 'Partial path, e.g. src/')}
            defaultValue={d.searchFilter}
            onChange={(e) => {
              d.searchFilter = e.target.value
              d.search(true)
            }}
          />
        )}
        {(d.searching || m) && (
          <div className='row search-summary'>
            <small role='status' className='grow'>
              {d.searching
                ? d.tr('Поиск…', 'Searching…')
                : total
                ? `${d.tr('Найдено', 'Matches')}: ${total}${m?.truncated ? '+' : ''} · ${
                  d.tr('Файлов', 'Files')
                }: ${m?.files.length}`
                : d.tr('Совпадений нет', 'No matches')}
            </small>
            {!!total && (
              <>
                <IconButton
                  icon={ArrowUp}
                  label={d.tr('Предыдущее совпадение (Shift+F4)', 'Previous match (Shift+F4)')}
                  onClick={() => d.stepMatch(-1)}
                />
                <IconButton
                  icon={ArrowDown}
                  label={d.tr('Следующее совпадение (F4)', 'Next match (F4)')}
                  onClick={() => d.stepMatch(1)}
                />
              </>
            )}
          </div>
        )}
      </div>
      <div
        className='scroll search-results'
        ref={results}
        onKeyDown={(e) => {
          if (e.key === 'Escape') search.current?.focus()
          if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return
          e.preventDefault()
          const rows = [...e.currentTarget.querySelectorAll<HTMLButtonElement>('details[open] .hit')]
          const i = rows.indexOf(e.target as HTMLButtonElement) + (e.key === 'ArrowDown' ? 1 : -1)
          if (i < 0) search.current?.focus()
          else rows[i]?.focus()
        }}
      >
        {d.searchError && <pre role='alert' className='error'>{d.searchError}</pre>}
        {m?.files.map(({ path, hits, buffer }) => (
          <details open key={path}>
            <summary title={path} className='row'>
              <ChevronRight />
              <FileIcon path={path} />
              <span className='ellipsis'>{basename(path)}</span>
              {path.includes('/') && (
                <small className='ellipsis parent-path'>
                  <bdi dir='ltr'>{path.slice(0, path.lastIndexOf('/'))}</bdi>
                </small>
              )}
              {buffer && (
                <i
                  className='dot'
                  title={d.tr('Несохранённые изменения', 'Unsaved changes')}
                />
              )}
              <span className='grow' />
              <small>{hits.length}</small>
            </summary>
            {hits.map((h) => {
              const active = h === current
              return (
                <button
                  type='button'
                  key={h.line + ':' + h.start}
                  className={'hit' + (active ? ' active' : '')}
                  title={`${path}:${h.line}:${h.start + 1}\n${h.before}${h.matched}${h.after}`}
                  aria-current={active ? 'location' : undefined}
                  onClick={() => d.open(path, true, h)}
                >
                  <span>{h.line}</span>
                  <code>
                    <span>
                      <bdi dir='ltr'>{h.before}</bdi>
                    </span>
                    <mark>{h.matched || '│'}</mark>
                    <span>{h.after}</span>
                  </code>
                </button>
              )
            })}
          </details>
        ))}
        {m && (m.truncated || m.skipped > 0) && (
          <small>
            {m.truncated
              ? d.tr(
                'Показана часть результатов. Уточните запрос. ',
                'Partial results. Refine your search. ',
              )
              : ''}
            {m.skipped ? `${d.tr('Пропущено файлов', 'Files skipped')}: ${m.skipped}` : ''}
          </small>
        )}
      </div>
    </>
  )
}

export function GitPane({ d }: Props) {
  const message = useRef<HTMLTextAreaElement>(null)
  const panel = gitPanel(d)
  const locked = panel.busy || !!panel.operation
  return (
    <div className='scroll git-pane stack'>
      <div className='row'>
        <GitBranch />
        <b className='ellipsis'>{d.git?.branch || 'Git'}</b>
      </div>
      {d.gitError
        ? <small className='wrap'>{d.gitError}</small>
        : !d.git
        ? <p>{d.tr('Чтение репозитория…', 'Reading repository…')}</p>
        : (
          <>
            <GitStash d={d} />
            <GitHistory d={d} />
            {!!d.git.files.length && (
              <div className='label'>{d.tr('Файлы', 'Files')} · {d.git.files.length}</div>
            )}
            {d.git.files.map((f) => (
              <div
                key={f.path}
                className={'git-file ' +
                  (!panel.commit && f.path === d.gitPath && !d.stagedDiff ? 'active' : '')}
              >
                <button
                  type='button'
                  className='flat git-path'
                  title={f.path}
                  disabled={!!panel.operation}
                  onClick={() => viewGitFile(d, f.path)}
                >
                  <b>{f.status}</b>
                  <span className='ellipsis'>{basename(f.path)}</span>
                  {f.path.includes('/') && (
                    <small className='ellipsis'>{f.path.slice(0, f.path.lastIndexOf('/'))}</small>
                  )}
                </button>
                <div className='row'>
                  <GitFileSelection d={d} path={f.path} />
                  <small className='ok'>+{f.stats.added + f.stats.modified}</small>
                  <small className='error'>−{f.stats.deleted + f.stats.modified}</small>
                  <span className='grow' />
                  <IconButton
                    icon={Plus}
                    label={d.tr('Добавить в индекс', 'Stage file')}
                    disabled={locked}
                    onClick={() => d.gitAction('stage', f.path)}
                  />
                </div>
              </div>
            ))}
            {!!d.git.files.length && (
              <>
                <div className='label'>{d.tr('В индексе', 'Staged')} · {d.git.staged.length}</div>
                {d.git.staged.map((path) => (
                  <div
                    key={path}
                    className={'row staged ' +
                      (!panel.commit && path === d.gitPath && d.stagedDiff ? 'active' : '')}
                  >
                    <button
                      type='button'
                      className='flat grow'
                      title={path}
                      disabled={!!panel.operation}
                      onClick={() => viewGitFile(d, path, true)}
                    >
                      <Check />
                      <span className='ellipsis'>{basename(path)}</span>
                    </button>
                    <IconButton
                      icon={Minus}
                      label={d.tr('Убрать из индекса', 'Unstage file')}
                      disabled={locked}
                      onClick={() => d.gitAction('unstage', path)}
                    />
                  </div>
                ))}
                <textarea
                  rows={2}
                  placeholder={d.tr('Сообщение коммита', 'Commit message')}
                  ref={message}
                  defaultValue={d.commitMessage}
                  onChange={(e) => {
                    d.commitMessage = e.target.value
                    d.refresh()
                  }}
                />
                <button
                  type='button'
                  className='primary'
                  disabled={locked || !d.commitMessage.trim() || !d.git.staged.length}
                  onClick={() =>
                    d.gitAction('commit', undefined, d.commitMessage).then((ok) => {
                      if (ok) {
                        d.commitMessage = ''
                        if (message.current) message.current.value = ''
                        refreshGit(d)
                      }
                    })}
                >
                  <Check />
                  {d.tr('Создать коммит', 'Commit')}
                </button>
              </>
            )}
          </>
        )}
    </div>
  )
}

export function Explorer({ d }: Props) {
  useLayoutEffect(() => {
    if (!d.focusExplorer) return
    d.focusExplorer = false
    if (d.section === 'search') {
      const field = document.querySelector<HTMLInputElement>('#search')!
      field.value = d.searchText
      field.select()
    } else document.querySelector<HTMLElement>('.tree [tabindex="0"], .tree[tabindex="0"]')?.focus()
  })
  return (
    <>
      <nav className='panel-tabs explorer-tabs' aria-label={d.tr('Проводник', 'Explorer')}>
        <button
          type='button'
          title={d.tr('Файлы (Ctrl+Shift+E)', 'Files (Ctrl+Shift+E)')}
          aria-pressed={d.section === 'files'}
          className={d.section === 'files' ? 'active' : ''}
          onClick={() => d.explore('files')}
        >
          {d.tr('Файлы', 'Files')}
        </button>
        <button
          type='button'
          title={d.tr('Поиск (Ctrl+Shift+F)', 'Search (Ctrl+Shift+F)')}
          aria-pressed={d.section === 'search'}
          aria-label={d.tr('Поиск', 'Search')}
          className={d.section === 'search' ? 'active' : ''}
          onClick={() => d.explore('search')}
        >
          {d.tr('Поиск', 'Search')}
        </button>
        <span className='grow' />
        {d.section === 'search' && !!d.searchText && (
          <IconButton
            icon={RefreshCw}
            label={d.tr('Повторить поиск', 'Repeat search')}
            disabled={d.searching}
            onClick={() => d.search()}
          />
        )}
        {d.section === 'files' && d.expanded.size > 0 && (
          <div className='tree-tools row'>
            <IconButton
              icon={ChevronsDownUp}
              label={d.tr('Свернуть папки', 'Collapse folders')}
              onClick={() => {
                d.expanded = new Set()
                d.refresh()
              }}
            />
          </div>
        )}
      </nav>
      {d.section === 'search' ? <SearchPane d={d} /> : <Tree d={d} />}
    </>
  )
}

export function CheckCard({ d, job }: { job: Job } & Props) {
  const status = checkState(job, d.current)
  return (
    <div className='job stack'>
      <div className='row'>
        <b className={status === 'passed' ? 'ok' : status === 'error' ? 'error' : 'warn'}>
          {d.stateLabel(status)}
        </b>
        <span className='grow' />
        <small>{job.time}</small>
      </div>
      <code className='wrap'>{job.command}</code>
      <small>
        {d.tr('Снимок', 'Snapshot')} {job.version?.slice(0, 10) || d.tr('неполный', 'incomplete')}
        {job.status !== 'running' ? ` · ${d.tr('код', 'exit code')} ${job.exit_code}` : ''}
      </small>
      <div className='row'>
        <button
          type='button'
          onClick={() => {
            d.check = job
            d.showOutput('output')
          }}
        >
          {d.tr('Вывод', 'Output')}
        </button>
        <button type='button' disabled={d.running} onClick={() => d.checkCommand(job.command)}>
          <RefreshCw />
          {d.tr('Повторить', 'Run again')}
        </button>
      </div>
    </div>
  )
}

export function Console({ d }: Props) {
  const root = useRef<HTMLDivElement>(null)
  const single = d.terminals.length === 1 ? d.terminals[0] : undefined
  useLayoutEffect(() => {
    if (!d.focusTerminal) return
    const term = root.current?.querySelector<HTMLElement>('.shell:not([hidden]) textarea')
    if (!term) return
    d.focusTerminal = false
    term.focus()
    root.current?.querySelector('.terminal-tabs .active')?.scrollIntoView({
      block: 'nearest',
      inline: 'nearest',
    })
  })
  return (
    <div
      ref={root}
      className='console'
      hidden={!d.bottomOpen || d.page !== 'code'}
      style={{ height: d.height }}
    >
      <Resize d={d} axis='height' />
      <div className='panel-tabs tabs-line'>
        {(d.jobs.length > 0 || d.output === 'history') && (
          <button
            type='button'
            className={d.output === 'history' ? 'active' : ''}
            onClick={() => d.showOutput('history')}
          >
            {d.tr('История', 'History')}
          </button>
        )}
        <button
          type='button'
          className={d.output === 'terminal' ? 'active' : ''}
          title={d.tr('Показать терминал (Ctrl+`)', 'Show terminal (Ctrl+`)')}
          onClick={() => d.showTerminal()}
        >
          <Terminal />
          {d.tr('Терминал', 'Terminal')}
          {single?.done && d.tr(' · завершён', ' · exited')}
        </button>
        <span className='grow' />
        {d.output === 'terminal' && (
          <>
            <IconButton
              icon={Plus}
              label={d.tr('Новый терминал (Ctrl+Shift+`)', 'New terminal (Ctrl+Shift+`)')}
              onClick={() => d.newTerminal()}
            />
            {single && (
              <IconButton
                icon={Trash2}
                label={single.done
                  ? d.tr('Закрыть терминал', 'Close terminal')
                  : d.tr('Завершить терминал', 'Kill terminal')}
                onClick={() => d.closeTerminal(single.id)}
              />
            )}
          </>
        )}
        <IconButton
          icon={X}
          label={d.tr('Скрыть вывод (Ctrl+J)', 'Hide output (Ctrl+J)')}
          onClick={() => d.toggleOutput()}
        />
      </div>
      {d.output === 'output' && <Checks d={d} />}
      {d.output === 'history' && <HistoryList d={d} />}
      {d.output === 'problems' && <Problems d={d} />}
      {d.output === 'terminal' && !d.terminalId && (
        <button
          type='button'
          className='flat'
          onClick={() => d.newTerminal()}
        >
          {d.tr('Открыть терминал', 'Open terminal')}
          <kbd>Ctrl+`</kbd>
        </button>
      )}
      {d.output === 'terminal' && d.terminals.length > 1 && (
        <div className='row terminal-tabs'>
          {d.terminals.map((t) => (
            <div className={'row' + (t.id === d.terminalId ? ' active' : '')} key={t.id}>
              <button
                type='button'
                aria-pressed={t.id === d.terminalId}
                className='flat'
                onClick={() => {
                  d.terminalId = t.id
                  d.showTerminal()
                }}
              >
                {d.tr('Терминал', 'Terminal')} {t.id}
                {t.done ? d.tr(' · завершён', ' · exited') : ''}
              </button>
              <IconButton
                icon={X}
                label={`${
                  t.done
                    ? d.tr('Закрыть терминал', 'Close terminal')
                    : d.tr('Завершить терминал', 'Kill terminal')
                } ${t.id}`}
                onClick={() =>
                  d.closeTerminal(t.id)}
              />
            </div>
          ))}
        </div>
      )}
      <Suspense>
        {d.terminals.map((t) => (
          <Shell
            key={t.id}
            theme={d.theme}
            visible={d.output === 'terminal' && t.id === d.terminalId && d.page === 'code' &&
              d.bottomOpen}
            ready={d.refresh}
            done={() => {
              t.done = true
              d.refresh()
            }}
            fail={d.fail}
          />
        ))}
      </Suspense>
    </div>
  )
}

export function Code({ d }: Props) {
  const b = d.doc
  const names = new Map<string, number>()
  for (const { path } of d.docs) {
    const name = basename(path)
    names.set(name, (names.get(name) ?? 0) + 1)
  }
  const tabs = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const bar = tabs.current
    if (!bar) return
    const reveal = () =>
      bar.querySelector('.current')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    const scroll = (e: WheelEvent) => {
      if (e.deltaY && !e.deltaX && bar.scrollWidth > bar.clientWidth) {
        e.preventDefault()
        bar.scrollLeft += e.deltaY
      }
    }
    const resize = new ResizeObserver(reveal)
    resize.observe(bar)
    bar.addEventListener('wheel', scroll)
    return () => {
      resize.disconnect()
      bar.removeEventListener('wheel', scroll)
    }
  }, [b, d.docs.length, b?.pinned])
  return (
    <div className='editing-area'>
      {b
        ? (
          <>
            <div className='editor-pane'>
              <div className='tab-strip row'>
                <div className='file-tabs grow' ref={tabs}>
                  {d.workerDoc && (
                    <div
                      className='file-tab current isolated-tab'
                      title={`${d.tr('Рабочая копия', 'Working copy')} · ${b.path} · ${
                        d.tr('Только чтение', 'Read only')
                      }`}
                    >
                      <LockKeyhole />
                      <span className='ellipsis'>{d.workerDoc.owner} · {basename(b.path)}</span>
                      <IconButton
                        icon={X}
                        label={d.tr('Закрыть рабочую копию', 'Close working copy')}
                        onClick={() => d.close(b)}
                      />
                    </div>
                  )}
                  {d.docs.map((f) => (
                    <div
                      className={'file-tab ' + (b === f ? 'current ' : '') +
                        (f.preview ? 'preview' : '')}
                      key={f.path}
                      onMouseDown={(e) => {
                        if (e.button === 1) e.preventDefault()
                      }}
                      onAuxClick={(e) => {
                        if (e.button === 1) d.close(f)
                      }}
                    >
                      <button
                        type='button'
                        aria-current={f === b ? 'page' : undefined}
                        title={f.path}
                        onClick={() => d.open(f.path, f.preview)}
                        onDoubleClick={() => {
                          f.preview = false
                          d.refresh()
                        }}
                      >
                        <FileIcon path={f.path} />
                        <span className='ellipsis'>{basename(f.path)}</span>
                        {names.get(basename(f.path))! > 1 &&
                          (
                            <small className='ellipsis parent-path'>
                              <bdi dir='ltr'>{f.path.split('/').slice(0, -1).join('/') || '.'}</bdi>
                            </small>
                          )}
                        {dirty(f) && <i className='dot' aria-label={d.tr('Не сохранён', 'Unsaved')} />}
                        {f.disk !== undefined && (
                          <TriangleAlert aria-label={d.tr('Конфликт версий', 'Version conflict')} />
                        )}
                      </button>
                      <IconButton
                        icon={f.pinned ? PinOff : Pin}
                        active={f.pinned}
                        label={f.pinned ? d.tr('Открепить', 'Unpin') : d.tr('Закрепить', 'Pin')}
                        onClick={() => {
                          f.pinned = !f.pinned
                          f.preview = false
                          d.docs.sort((a, b) => Number(b.pinned) - Number(a.pinned))
                          d.persist()
                        }}
                      />
                      <IconButton
                        icon={X}
                        label={d.tr('Закрыть ', 'Close ') + f.path}
                        onClick={() => d.close(f)}
                      />
                    </div>
                  ))}
                </div>
                {d.docs.length > 1 && (
                  <IconButton
                    icon={List}
                    label={d.tr('Открытые вкладки', 'Open tabs')}
                    onClick={() => d.openModal('tabs')}
                  />
                )}
                {dirty(b) && (
                  <IconButton
                    icon={Save}
                    label={d.tr('Сохранить (Ctrl+S)', 'Save (Ctrl+S)')}
                    onClick={() => d.save()}
                  />
                )}
                <IconButton
                  icon={Paperclip}
                  label={d.cursor.selected
                    ? d.tr('Прикрепить выделение к чату', 'Attach selection to chat')
                    : d.tr('Прикрепить файл к чату', 'Attach file to chat')}
                  onClick={() => d.attachEditor(!!d.cursor.selected)}
                />
              </div>
              {b.disk !== undefined && (
                <button
                  type='button'
                  className='attention'
                  onClick={() => {
                    d.target = b
                    d.openModal('conflict')
                  }}
                >
                  <TriangleAlert />
                  {d.tr('На диске другая версия. Сравнить', 'File changed on disk. Compare')}
                  <ArrowRight />
                </button>
              )}
              <Editor
                doc={b}
                tabs={d.docs}
                editing={d.editing}
                wrapped={d.wrapped}
                tabSize={d.tabSize}
                onUpdate={d.onEdit}
                onLeave={d.autosave}
                readOnly={!!d.workerDoc}
              />
            </div>
          </>
        )
        : !d.ready
        ? <div className='empty muted'>{d.tr('Открываем проект…', 'Opening project…')}</div>
        : (
          <div className='welcome stack'>
            <button type='button' onClick={() => d.openModal('files')}>
              <FolderSearch />
              {d.tr('Найти файл', 'Find file')}
              <kbd>Ctrl P</kbd>
            </button>
            <button type='button' onClick={() => d.openModal('new')}>
              <FileCode2 />
              {d.tr('Новый файл', 'New file')}
              <kbd>Ctrl N</kbd>
            </button>
            <button type='button' onClick={() => d.showChat()}>
              <MessageSquare />
              {d.tr('Открыть чат', 'Open chat')}
              <kbd>Ctrl L</kbd>
            </button>
            <button type='button' onClick={d.choose}>
              <FolderOpen />
              {d.tr('Открыть папку', 'Open folder')}
              <kbd>Ctrl Shift O</kbd>
            </button>
          </div>
        )}
    </div>
  )
}
