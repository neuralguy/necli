import { invoke } from '@tauri-apps/api/core'
import { useEffect, useRef, useState } from 'react'
import { Code2, GitBranch, History, RefreshCw } from 'lucide-react'
import { FileIcon, type Props } from './common.tsx'
import { Patch } from './diff.tsx'
import { type Desk, dirty } from './state.ts'
import type { Commit } from './types.ts'

type GitCommit = Commit & { sha: string }
type GitFile = NonNullable<Desk['git']>['files'][number] & { old_path?: string | null }
type Operation = { action: 'stash'; paths: string[] } | {
  action: 'reset'
  commit: GitCommit
  mode: 'mixed' | 'hard'
}
type Panel = {
  selected: Set<string>
  commit?: GitCommit
  history?: GitCommit[]
  loading?: boolean
  historyError?: string
  operation?: Operation
  busy?: boolean
  error?: string
}

const panels = new WeakMap<Desk, Panel>()

export function gitPanel(d: Desk) {
  let panel = panels.get(d)
  if (!panel) {
    panel = { selected: new Set() }
    panels.set(d, panel)
  }
  return panel
}

export function viewGitFile(d: Desk, path: string, staged = false) {
  gitPanel(d).commit = undefined
  d.gitPath = path
  d.stagedDiff = staged
  if (d.drawer) d.panel('left', false)
  d.refresh()
}

async function loadHistory(d: Desk) {
  const panel = gitPanel(d)
  if (panel.loading) return
  panel.loading = true
  panel.historyError = ''
  d.refresh()
  try {
    panel.history = await invoke<GitCommit[]>('repository', { action: 'history' })
  } catch (e) {
    panel.historyError = String(e)
  } finally {
    panel.loading = false
    d.refresh()
  }
}

export async function refreshGit(d: Desk) {
  const panel = gitPanel(d)
  await Promise.all([d.loadGit(), panel.history ? loadHistory(d) : undefined])
}

export function GitHistory({ d }: Props) {
  const panel = gitPanel(d)
  return (
    <details
      onToggle={(e) => {
        if (e.currentTarget.open && !panel.history) loadHistory(d)
      }}
    >
      <summary>{d.tr('История коммитов (до 100)', 'Commit history (up to 100)')}</summary>
      {panel.loading && <small role='status'>{d.tr('Чтение истории…', 'Reading history…')}</small>}
      {panel.historyError && (
        <div className='stack'>
          <small className='error wrap' role='alert'>{panel.historyError}</small>
          <button type='button' className='flat' disabled={panel.loading} onClick={() => loadHistory(d)}>
            <RefreshCw />
            {d.tr('Повторить', 'Retry')}
          </button>
        </div>
      )}
      {panel.history?.length === 0 && (
        <small>{d.tr('Ветка ещё не содержит коммитов', 'This branch has no commits yet')}</small>
      )}
      {panel.history?.map((commit) => (
        <button
          type='button'
          key={commit.sha}
          className={'flat wrap ' + (panel.commit?.sha === commit.sha ? 'active' : '')}
          aria-pressed={panel.commit?.sha === commit.sha}
          disabled={panel.busy || !!panel.operation}
          title={`${commit.subject} · ${commit.author} · ${commit.date}`}
          onClick={() => {
            panel.commit = commit
            if (d.drawer) d.panel('left', false)
            d.refresh()
          }}
        >
          <History />
          <code className='accent'>{commit.short_sha}</code>
          <span className='ellipsis'>{commit.subject}</span>
        </button>
      ))}
    </details>
  )
}

function Selection({ label, paths, d }: Props & { label: string; paths: string[] }) {
  const input = useRef<HTMLInputElement>(null)
  const panel = gitPanel(d)
  const count = paths.filter((p) => panel.selected.has(p)).length
  useEffect(() => {
    if (input.current) input.current.indeterminate = count > 0 && count < paths.length
  }, [count, paths.length])
  return (
    <label className='row' title={label}>
      <input
        ref={input}
        type='checkbox'
        checked={count === paths.length}
        disabled={panel.busy || !!panel.operation}
        onChange={(e) => {
          for (const path of paths) {
            if (e.target.checked) panel.selected.add(path)
            else panel.selected.delete(path)
          }
          d.refresh()
        }}
      />
      <span className='ellipsis'>{label}</span>
    </label>
  )
}

export function GitFileSelection({ d, path }: Props & { path: string }) {
  return <Selection d={d} label={`${d.tr('Выбрать', 'Select')}: ${path}`} paths={[path]} />
}

function bufferConflict(d: Desk, operation: Operation) {
  const unsaved = d.docs.filter(dirty).map((buffer) => buffer.path)
  if (operation.action === 'reset') return operation.mode === 'hard' && unsaved.length > 0
  const selected = new Set(operation.paths)
  return (d.git?.files as GitFile[] | undefined)?.some((file) =>
    selected.has(file.path) &&
    (unsaved.includes(file.path) || !!file.old_path && unsaved.includes(file.old_path))
  ) ?? false
}

export function GitStash({ d }: Props) {
  const panel = gitPanel(d)
  const folders = new Map<string, string[]>()
  const paths = d.git?.files.map((file) => file.path) ?? []
  const selected = paths.filter((path) => panel.selected.has(path))
  for (const path of paths) {
    for (let end = path.indexOf('/'); end !== -1; end = path.indexOf('/', end + 1)) {
      const folder = path.slice(0, end)
      const group = folders.get(folder) ?? []
      group.push(path)
      folders.set(folder, group)
    }
  }
  return (
    <>
      {folders.size > 0 && (
        <details>
          <summary>{d.tr('Выбор по папкам', 'Select by folder')}</summary>
          {[...folders.keys()].sort().map((folder) => (
            <Selection key={folder} d={d} label={folder + '/'} paths={folders.get(folder)!} />
          ))}
        </details>
      )}
      {paths.length > 0 && (
        <button
          type='button'
          className='flat'
          disabled={!selected.length || panel.busy || !!panel.operation}
          onClick={() => ask(d, { action: 'stash', paths: selected })}
        >
          {d.tr('Спрятать выбранные (stash)', 'Stash selected files')} · {selected.length}
        </button>
      )}
      <GitConfirmation d={d} action='stash' />
    </>
  )
}

function ask(d: Desk, operation: Operation) {
  const panel = gitPanel(d)
  if (panel.busy || panel.operation) return
  panel.error = ''
  panel.operation = operation
  d.refresh()
}

async function mutate(d: Desk, operation: Operation) {
  const panel = gitPanel(d)
  if (
    !d.trusted || operation !== panel.operation || panel.busy || d.busy || d.running ||
    bufferConflict(d, operation)
  ) return
  if (
    operation.action === 'stash' &&
    !operation.paths.every((path) => d.git?.files.some((f) => f.path === path))
  ) {
    panel.error = d.tr(
      'Список изменений обновился. Отмените операцию и выберите файлы снова.',
      'The list of changes has been updated. Cancel the operation and select the files again.',
    )
    d.refresh()
    return
  }
  panel.busy = true
  panel.operation = undefined
  panel.error = ''
  const unsaved = d.docs.filter(dirty).map((buffer) => buffer.path)
  const options = operation.action === 'stash'
    ? { paths: operation.paths, unsaved, confirmed: true }
    : { sha: operation.commit.sha, mode: operation.mode, unsaved, confirmed: true }
  d.refresh()
  try {
    await invoke('repository', { action: operation.action, options })
    if (operation.action === 'stash') panel.selected.clear()
    else panel.commit = undefined
    d.fail(
      operation.action === 'stash'
        ? d.tr('Выбранные изменения сохранены в stash', 'Selected changes stashed')
        : d.tr(`Выполнен ${operation.mode} reset`, `${operation.mode} reset completed`),
    )
  } catch (e) {
    d.fail(e)
  } finally {
    try {
      await d.index()
      await Promise.all(d.docs.map((buffer) => d.syncDoc(buffer)))
      await d.syncSnapshot()
    } catch (e) {
      d.fail(e)
    } finally {
      try {
        await refreshGit(d)
      } finally {
        panel.busy = false
        d.refresh()
      }
    }
  }
}

function GitConfirmation({ d, action }: Props & { action: Operation['action'] }) {
  const panel = gitPanel(d)
  const operation = panel.operation
  if (operation?.action !== action) return null
  const conflict = bufferConflict(d, operation)
  const active = d.busy || d.running
  return (
    <section
      className='stack pad'
      aria-label={d.tr('Подтверждение операции Git', 'Confirm Git operation')}
    >
      <strong>
        {operation.action === 'stash'
          ? `${d.tr('Спрятать выбранные файлы', 'Stash selected files')} (${operation.paths.length})?`
          : d.tr(
            `Выполнить ${operation.mode} reset до ${operation.commit.short_sha}?`,
            `Run ${operation.mode} reset to ${operation.commit.short_sha}?`,
          )}
      </strong>
      <small>
        {operation.action === 'stash'
          ? d.tr(
            'Изменения выбранных файлов будут сохранены в stash и убраны из индекса и с диска.',
            'Changes to the selected files will be stashed and removed from the index and working tree.',
          )
          : operation.mode === 'hard'
          ? d.tr(
            'Изменятся HEAD, индекс и файлы на диске. Незакоммиченные правки будут потеряны. Git может удалить мешающие неотслеживаемые файлы.',
            'HEAD, the index and files on disk will change. Uncommitted changes will be lost. Git may delete untracked files that are in the way.',
          )
          : d.tr(
            'Изменятся HEAD и индекс. Файлы на диске и открытые буферы останутся без изменений.',
            'HEAD and the index will change. Files on disk and open buffers will remain unchanged.',
          )}
      </small>
      {operation.action === 'stash' && (
        <details>
          <summary>{d.tr('Файлы в stash', 'Files to stash')}</summary>
          {operation.paths.map((path) => (
            <div key={path} className='wrap'>
              <code>{path}</code>
            </div>
          ))}
        </details>
      )}
      {conflict && (
        <small className='warn'>
          {d.tr('Сначала сохраните затронутые буферы.', 'Save the affected buffers first.')}
        </small>
      )}
      {active && (
        <small className='warn'>
          {d.tr(
            'Дождитесь завершения текущей задачи или проверки.',
            'Wait for the current task or check to finish.',
          )}
        </small>
      )}
      {panel.error && <small className='error' role='alert'>{panel.error}</small>}
      <div className='row'>
        <button
          type='button'
          className={operation.action === 'reset' && operation.mode === 'hard' ? 'danger' : undefined}
          disabled={conflict || active}
          onClick={() => mutate(d, operation)}
        >
          {d.tr('Подтвердить', 'Confirm')}
        </button>
        <button
          type='button'
          onClick={() => {
            panel.operation = undefined
            panel.error = ''
            d.refresh()
          }}
        >
          {d.tr('Отмена', 'Cancel')}
        </button>
      </div>
    </section>
  )
}

type DiffSource = { action: 'commit-diff'; commit: GitCommit } | {
  action: 'diff' | 'staged'
  path: string
}

type DiffPage = { text: string; next: number | null }

function GitPatch({ d, source }: Props & { source: DiffSource }) {
  const [offsets, setOffsets] = useState([0])
  const [page, setPage] = useState<DiffPage>()
  const [error, setError] = useState('')
  const scroll = useRef<HTMLDivElement>(null)
  const offset = offsets[offsets.length - 1]
  const sha = source.action === 'commit-diff' ? source.commit.sha : undefined
  const path = source.action === 'commit-diff' ? undefined : source.path
  const revision = path ? d.git : undefined
  const action = source.action
  useEffect(() => {
    let current = true
    invoke<DiffPage>('repository', { action, path, options: { sha, offset } }).then(
      (result) => {
        if (current) {
          setPage(result)
          setError('')
        }
      },
      (e) => {
        if (current) {
          setPage(undefined)
          setError(String(e))
        }
      },
    )
    return () => {
      current = false
    }
  }, [action, path, sha, offset, revision])
  function go(next: number[]) {
    setPage(undefined)
    setError('')
    setOffsets(next)
    if (scroll.current) scroll.current.scrollTop = 0
  }
  return (
    <>
      <div className='scroll grow' ref={scroll}>
        {error
          ? <p className='pad error' role='alert'>{error}</p>
          : !page
          ? <p className='pad' role='status'>{d.tr('Чтение diff…', 'Reading diff…')}</p>
          : !page.text
          ? (
            <p className='pad'>
              {d.tr('Нет строк diff на этой странице.', 'No diff lines on this page.')}
            </p>
          )
          : <Patch text={page.text} />}
      </div>
      <nav className='bar' aria-label={d.tr('Страницы diff', 'Diff pages')}>
        <button type='button' disabled={!offset} onClick={() => go(offsets.slice(0, -1))}>
          {d.tr('Назад', 'Back')}
        </button>
        <small aria-live='polite'>{d.tr('Страница', 'Page')} {offsets.length}</small>
        <button
          type='button'
          disabled={page?.next == null}
          onClick={() => {
            if (page?.next != null) go([...offsets, page.next])
          }}
        >
          {d.tr('Далее', 'Next')}
        </button>
      </nav>
    </>
  )
}

export function GitReview({ d }: Props) {
  const panel = gitPanel(d)
  const commit = panel.commit
  if (d.gitError) {
    return (
      <div className='empty'>
        <GitBranch />
        <h3>{d.tr('Не удалось открыть Git', 'Could not open Git')}</h3>
        <p>{d.gitError}</p>
        <button type='button' onClick={() => refreshGit(d)}>
          <RefreshCw />
          {d.tr('Повторить', 'Retry')}
        </button>
        <button type='button' className='link' onClick={d.choose}>
          {d.tr('Открыть другую папку', 'Open another folder')}
        </button>
      </div>
    )
  }
  if (commit) {
    return (
      <div className='review grow'>
        <header className='bar'>
          <GitBranch />
          <code>{commit.short_sha}</code>
          <b className='grow ellipsis' title={commit.subject}>{commit.subject}</b>
          <button
            type='button'
            className='flat'
            onClick={() => {
              if (panel.operation?.action === 'reset') panel.operation = undefined
              panel.commit = undefined
              d.refresh()
            }}
          >
            {d.tr('К изменениям', 'Back to changes')}
          </button>
        </header>
        <div className='bar'>
          <small className='grow ellipsis'>{commit.author} · {commit.date}</small>
          {(['mixed', 'hard'] as const).map((mode) => (
            <button
              key={mode}
              type='button'
              className='flat'
              disabled={panel.busy || !!panel.operation}
              onClick={() => ask(d, { action: 'reset', commit, mode })}
            >
              {mode} reset
            </button>
          ))}
        </div>
        <GitConfirmation d={d} action='reset' />
        <GitPatch key={commit.sha} d={d} source={{ action: 'commit-diff', commit }} />
      </div>
    )
  }
  const path = d.gitPath
  if (!path) {
    return (
      <div className='empty'>
        <h3>
          {d.git
            ? d.tr('В Git нет изменений', 'No Git changes')
            : d.tr('Проверяем репозиторий…', 'Checking repository…')}
        </h3>
        {d.git && !d.visible('left') && (
          <button type='button' onClick={() => d.panel('left', true)}>
            {d.tr('Открыть панель Git', 'Open Git panel')}
          </button>
        )}
      </div>
    )
  }
  const action = d.stagedDiff ? 'staged' : 'diff'
  return (
    <div className='review grow'>
      <header className='bar'>
        <FileIcon path={path} />
        <b className='grow ellipsis' title={path}>{path}</b>
        <span className='pill'>
          {d.stagedDiff ? d.tr('В индексе', 'Staged') : d.tr('Рабочее дерево', 'Working tree')}
        </span>
        {d.files.includes(path) && (
          <button type='button' className='flat' onClick={() => d.open(path)}>
            <Code2 />
            {d.tr('Открыть', 'Open')}
          </button>
        )}
      </header>
      <GitPatch key={`${action}:${path}`} d={d} source={{ action, path }} />
    </div>
  )
}
