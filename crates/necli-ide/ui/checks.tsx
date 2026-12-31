import { type ReactNode, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { ArrowDownToLine, CircleAlert, Play, RefreshCw, Square } from 'lucide-react'
import { IconButton, type Props } from './common.tsx'
import { outputLinks } from './navigation.ts'
import { checkState, dirty } from './state.ts'
import type { Job } from './types.ts'

function Result({ job, d }: Props & { job: Job }) {
  const state = checkState(job, d.current)
  const label = d.stateLabel(state)
  const seconds = job.finished_at - job.started_at
  const duration = seconds <= 0
    ? ''
    : seconds < 1
    ? ` · ${Math.round(seconds * 1000)} ${d.tr('мс', 'ms')}`
    : ` · ${seconds.toLocaleString(d.lang, { minimumFractionDigits: 1, maximumFractionDigits: 1 })} ${
      d.tr('с', 's')
    }`
  const code = job.status !== 'running' ? ` · ${d.tr('код', 'exit code')} ${job.exit_code}` : ''
  return (
    <small
      className={'check-state ' + (state === 'passed' ? 'ok' : state === 'error' ? 'error' : 'warn')}
      title={`${job.time} · ${label}${code}${duration}`}
    >
      {label}
      {job.status === 'error' && code}
      <span>{duration}</span>
    </small>
  )
}

export function HistoryList({ d }: Props) {
  if (!d.jobs.length) {
    return (
      <small className='pad'>
        {d.tr('Проверок пока нет. Нажмите F5 для запуска', 'No checks yet. Press F5 to run a check')}
      </small>
    )
  }
  return (
    <div className='scroll checks'>
      {d.jobs.map((job) => (
        <div className='row' key={job.id}>
          <button
            type='button'
            className='flat grow'
            title={`${d.tr('Показать вывод', 'Show output')} · ${job.command}`}
            onClick={() => {
              d.check = job
              d.showOutput('output')
            }}
          >
            <small>{job.time}</small>
            <code className='ellipsis grow'>{job.command}</code>
            <Result job={job} d={d} />
          </button>
          <IconButton
            icon={RefreshCw}
            label={`${d.tr('Повторить', 'Run again')} · ${job.command}`}
            disabled={d.running}
            onClick={() => d.checkCommand(job.command)}
          />
        </div>
      ))}
    </div>
  )
}

function Log({ d, job }: Props & { job: Job }) {
  const scroll = useRef<HTMLDivElement>(null)
  const [following, follow] = useState(true)
  const files = useMemo(() => new Set(d.files), [d.files])
  const content = useMemo(() => {
    const text = job.output
    const parts: ReactNode[] = []
    let last = 0
    for (const { index, label, path, line, start } of outputLinks(text, d.project!.root, files)) {
      parts.push(
        text.slice(last, index),
        <button
          key={index}
          type='button'
          className='log-link'
          title={`${d.tr('Открыть', 'Open')} ${path}:${line}:${start + 1}`}
          onClick={() => d.open(path, true, { line, start, length: 0 })}
        >
          {label}
        </button>,
      )
      last = index + label.length
    }
    parts.push(text.slice(last))
    return parts
  }, [job.output, files, d.lang])
  useLayoutEffect(() => {
    const el = scroll.current!
    if (following) el.scrollTop = el.scrollHeight
  }, [following, job.output, d.bottomOpen, d.page, d.height])
  return (
    <div className='check-log grow'>
      <div
        ref={scroll}
        tabIndex={0}
        aria-label={d.tr('Вывод проверки', 'Check output')}
        className='scroll'
        onScroll={(e) => {
          const el = e.currentTarget
          follow(el.scrollHeight - el.scrollTop - el.clientHeight < 2)
        }}
      >
        <pre>{job.output ? content : job.status === 'running' ? d.tr('Выполняется…','Running…') : `${d.tr('Код выхода','Exit code')}: ${job.exit_code}`}</pre>
      </div>
      {!following && (
        <IconButton
          icon={ArrowDownToLine}
          label={d.tr('В конец вывода', 'Scroll to end')}
          onClick={() => follow(true)}
        />
      )}
    </div>
  )
}

export function Checks({ d }: Props) {
  const command = useRef<HTMLInputElement>(null)
  const history = useRef({ index: -1, draft: '' })
  const selected = d.check, active = d.jobs[0]
  const cancelling = d.cancelRequested || active?.cancel_requested
  const update = (value: string) => {
    d.command = value
    d.persist()
  }
  useLayoutEffect(() => {
    const field = command.current!
    if (field.value !== d.command) field.value = d.command
  }, [d.command])
  useLayoutEffect(() => {
    if (d.focusCommand) {
      d.focusCommand = false
      command.current?.focus()
    }
  })
  useLayoutEffect(() => {
    history.current.index = -1
  }, [active])
  return (
    <>
      <div className='row check-bar'>
        <input
          ref={command}
          className='command grow'
          aria-label={d.tr('Команда проверки', 'Check command')}
          title={d.tr(
            'Enter или F5 — запустить · ↑ ↓ — история команд',
            'Enter or F5 to run · ↑ ↓ for command history',
          )}
          placeholder={d.tr('Команда проверки, например cargo test', 'Check command, e.g. cargo test')}
          spellCheck={false}
          autoComplete='off'
          defaultValue={d.command}
          onChange={(e) => {
            history.current.index = -1
            update(e.target.value)
          }}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing) return
            if (e.key === 'Enter') d.checkCommand()
            if (e.key === 'Escape') d.editing.view?.focus()
            if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return
            e.preventDefault()
            const h = history.current
            if (h.index === -1) h.draft = e.currentTarget.value
            const step = e.key === 'ArrowUp' ? 1 : -1
            h.index = Math.min(d.jobs.length - 1, Math.max(-1, h.index + step))
            e.currentTarget.value = d.jobs[h.index]?.command ?? h.draft
            update(e.currentTarget.value)
          }}
        />
        {d.running
          ? (
            <button
              type='button'
              className='danger'
              aria-label={d.tr('Остановить проверку', 'Stop check')}
              title={`${d.tr('Остановить проверку', 'Stop check')} · ${active?.command ?? d.command}`}
              disabled={d.preparing || cancelling}
              onClick={() => {
                d.cancelRequested = true
                d.refresh()
              }}
            >
              <Square />
              {cancelling ? d.tr('Остановка…', 'Stopping…') : d.tr('Остановить', 'Stop')}
            </button>
          )
          : (
            <button
              type='button'
              className='outline'
              aria-label={d.tr('Запустить проверку', 'Run check')}
              title={d.tr('Запустить проверку (F5)', 'Run check (F5)')}
              disabled={!d.command.trim()}
              onClick={() => d.checkCommand()}
            >
              <Play />
              {d.tr('Запустить', 'Run')}
              <kbd>F5</kbd>
            </button>
          )}
      </div>
      {d.preparing
        ? <small className='check-info'>{d.tr('Подготовка проверки…', 'Preparing check…')}</small>
        : selected
        ? (
          <>
            <div className='row check-info'>
              <Result job={selected} d={d} />
              <span className='grow ellipsis'>
                {selected.command !== d.command && (
                  <code title={selected.command}>$ {selected.command}</code>
                )}
              </span>
              {d.running && selected !== active && (
                <button
                  type='button'
                  className='link'
                  onClick={() => d.checkCommand()}
                >
                  {d.tr('К запущенной', 'Show running check')}
                </button>
              )}
              {d.docs.some(dirty) && (
                <small className='warn'>
                  {d.tr('Проверка читает только диск', 'Checks only read files on disk')}
                </small>
              )}
            </div>
            <Log d={d} job={selected} key={selected.id} />
          </>
        )
        : (
          <small className='check-info ellipsis'>
            {d.docs.some(dirty)
              ? d.tr(
                'Есть несохранённые файлы. Проверка читает только диск.',
                'There are unsaved files. Checks only read files on disk.',
              )
              : `${d.tr('Рабочая папка', 'Working directory')} · ${d.project?.root}`}
          </small>
        )}
    </>
  )
}

export function Problems({ d }: Props) {
  const b = d.doc
  const reason = !b
    ? d.tr('Откройте файл', 'Open a file')
    : b.disk !== undefined
    ? d.tr('Разрешите конфликт версий', 'Resolve the version conflict')
    : dirty(b)
    ? d.tr('Сначала сохраните файл', 'Save the file first')
    : ''
  const report = d.problems, stale = d.problemsStale
  return (
    <>
      <div className='row check-bar'>
        <button
          type='button'
          disabled={!!reason || d.diagnosing && b?.path === report?.path}
          onClick={() => d.diagnose()}
        >
          <RefreshCw />
          {d.tr('Диагностика LSP', 'LSP diagnostics')}
          <kbd>F8</kbd>
        </button>
        <small className='ellipsis' title={b?.path}>{reason || b?.path}</small>
      </div>
      <div className='scroll diagnostics'>
        {report && (report.path !== b?.path || stale) && (
          <div className='row'>
            <b className='ellipsis' title={report.path}>{report.path}</b>
            {stale && <small className='warn'>{d.tr('Результат устарел', 'Outdated result')}</small>}
          </div>
        )}
        {d.diagnosing && (
          <small role='status'>{d.tr('Запрос к языковому серверу…', 'Querying language server…')}</small>
        )}
        {report?.error && <pre role='alert' className='error'>{report.error}</pre>}
        {report?.issues?.length === 0 && !stale && (
          <small className='ok'>{d.tr('Проблем не найдено', 'No problems found')}</small>
        )}
        {report?.issues?.map(({ range, severity, message, source, code }, i) => {
          const { line, character } = range.start
          const length = range.end.line === line ? range.end.character - character : 0
          const origin = [source, code].filter((v) => v != null).join(':')
          return (
            <button
              key={i}
              type='button'
              className='flat'
              disabled={stale}
              onClick={() => d.open(report.path, true, { line: line + 1, start: character, length })}
            >
              <CircleAlert className={severity === 1 ? 'error' : severity === 2 ? 'warn' : 'accent'} />
              <code>{line + 1}:{character + 1}</code>
              <span className='wrap grow'>{message}</span>
              {origin && <small className='ellipsis'>{origin}</small>}
            </button>
          )
        })}
      </div>
    </>
  )
}
