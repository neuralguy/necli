import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowDown,
  ArrowLeft,
  ArrowUpRight,
  Check,
  ChevronDown,
  ChevronRight,
  CircleAlert,
  Crosshair,
  FileCode2,
  FilePenLine,
  Maximize2,
  Search,
  Square,
  Terminal,
  Workflow,
  Wrench,
} from 'lucide-react'
import { invoke } from '@tauri-apps/api/core'
import {
  callsOf,
  currentCall,
  elapsed,
  finished,
  groupLookups,
  label,
  role,
  workerName,
} from './activity.ts'
import { IconButton, type Props, Prose } from './common.tsx'
import { Select } from './select.tsx'
import { Patch } from './diff.tsx'
import type { Desk } from './state.ts'
import { type Translate, useTr } from './locale.ts'
import type { Activity, Run, Tool, Turn, Worker } from './types.ts'
import { Reasoning, TextDetails, ToolOutput } from './response.tsx'

const duration = (s: number, tr: Translate) =>
  s > 0 && s < 0.1
    ? `${Math.max(1, Math.round(s * 1000))} ${tr('мс', 'ms')}`
    : s < 60
    ? `${s.toFixed(s < 10 ? 1 : 0).replace('.', tr(',', '.'))} ${tr('с', 's')}`
    : `${Math.floor(s / 60)} ${tr('мин', 'min')} ${Math.floor(s % 60)} ${tr('с', 's')}`
const toolLabel = (t: Tool, tr: Translate) =>
  ({
    read: tr('Чтение', 'Read'),
    grep: tr('Поиск', 'Search'),
    patch_file: tr('Правка', 'Edit'),
    create_file: tr('Запись', 'Write'),
    shell: tr('Команда', 'Command'),
    subagent: tr('Делегирование', 'Delegate'),
    workflow: tr('Сценарий', 'Workflow'),
    plan: tr('План', 'Plan'),
    web_search: tr('Поиск в сети', 'Web search'),
    web_fetch: tr('Загрузка', 'Fetch'),
  } as Record<string, string>)[t.name] || t.name
const location = (t: Tool) =>
  t.path && `${t.path}${t.line ? ':' + t.line + (t.end && t.end > t.line ? '–' + t.end : '') : ''}`
const hintFor = (t: Tool) => t.command || location(t) || t.subtitle
export const callTitle = (t: Tool, tr: Translate) =>
  [toolLabel(t, tr), hintFor(t)].filter(Boolean).join(' · ')
export const workerStatus = (w: Worker, d: Desk) => {
  if (!finished(w)) {
    if (w.stopping) return d.tr('Остановка…', 'Stopping…')
    const call = currentCall(w)
    if (call) return callTitle(call, d.tr)
    if (w.waiting) return w.waiting
    if (w.stream) return d.tr('Пишет ответ', 'Writing a reply')
  }
  return d.stateLabel(w.state || 'queued')
}

export function useTail(key: string) {
  const box = useRef<HTMLDivElement>(null)
  const [following, follow] = useState(true)
  const onScroll = () => {
    const el = box.current
    if (el?.clientHeight) follow(el.scrollHeight - el.scrollTop - el.clientHeight < 48)
  }
  useLayoutEffect(() => follow(true), [key])
  useLayoutEffect(() => {
    const element = box.current
    if (!element) return
    let expanding = 0
    const tail = () => {
      if (!element.clientHeight || expanding) return
      if (!following) return onScroll()
      const attention = element.querySelector('.decision')
      if (attention) attention.scrollIntoView({ block: 'nearest' })
      else element.scrollTop = element.scrollHeight
    }
    tail()
    const expand = (e: MouseEvent) => {
      if (
        !(e.target instanceof Element &&
          e.target.closest('.tool-toggle[aria-expanded="false"], details:not([open]) > summary'))
      ) return
      cancelAnimationFrame(expanding)
      expanding = requestAnimationFrame(() => {
        expanding = 0
        onScroll()
      })
    }
    element.addEventListener('click', expand, true)
    const observer = new ResizeObserver(tail)
    if (element.firstElementChild) observer.observe(element.firstElementChild)
    observer.observe(element)
    return () => {
      cancelAnimationFrame(expanding)
      observer.disconnect()
      element.removeEventListener('click', expand, true)
    }
  }, [following, key])
  return { box, following, follow, onScroll }
}

export function Stats({ agent, live, d }: Props & { agent: Turn | Worker; live: boolean }) {
  const [_, tick] = useState(0)
  useEffect(() => {
    if (!live || !agent.started) return
    const timer = setInterval(() => tick((n) => n + 1), 1000)
    return () => clearInterval(timer)
  }, [live, agent.started])
  const u = agent.usage
  const total = ('index' in agent && agent.tokens) || (u && u.input + u.output)
  const count = callsOf(agent).length
  const detail = [
    agent.iterations && `${d.tr('Запросов', 'Requests')}: ${agent.iterations}`,
    count && `${d.tr('Инструментов', 'Tools')}: ${count}`,
    u &&
    `${d.tr('Вход', 'Input')}: ${d.pretty(u.input)} · ${d.tr('Кэш', 'Cache')}: ${d.pretty(u.cache)} · ${
      d.tr('Выход', 'Output')
    }: ${d.pretty(u.output)}`,
  ].filter(Boolean).join('\n')
  return (
    <small className='agent-stats' title={detail}>
      {[
        agent.started || agent.elapsed ? duration(elapsed(agent), d.tr) : '',
        agent.iterations && `${d.tr('Шаг', 'Step')} ${agent.iterations}`,
        count && `${d.tr('Вызовов', 'Calls')}: ${count}`,
        total && `${d.pretty(total)} ${d.tr('ток.', 'tokens')}`,
      ].filter(Boolean).join(' · ')}
    </small>
  )
}

export function Follow({ d, agent, run }: Props & { agent: Turn | Worker; run?: Run }) {
  const active = d.following === agent
  const name = 'index' in agent ? workerName(agent, d.tr) : d.tr('агент', 'agent')
  return (
    <button
      type='button'
      className={'flat follow' + (active ? ' active' : '')}
      aria-pressed={active}
      title={`${
        active
          ? d.tr('Перестать следить', 'Stop following')
          : d.tr('Открывать файлы в редакторе', 'Open files in editor')
      } · ${name}`}
      onClick={() => active ? d.unfollow() : d.follow(agent, run)}
    >
      <Crosshair />
      {active ? d.tr('Не следить', 'Unfollow') : d.tr('Следить', 'Follow')}
    </button>
  )
}

function JobOutput({ id }: { id: string }) {
  const tr = useTr()
  const [text, setText] = useState('')
  useEffect(() => {
    let closed = false
    let timer: ReturnType<typeof setTimeout>
    const update = async () => {
      try {
        const output = await invoke<string | null>('job_output', { id })
        if (closed || output == null) return
        setText(output)
        timer = setTimeout(update, 500)
      } catch (e) {
        if (!closed) setText(String(e))
      }
    }
    update()
    return () => {
      closed = true
      clearTimeout(timer)
    }
  }, [id])
  return text ? <pre>{text}</pre> : <small>{tr('Ожидание вывода…', 'Waiting for output…')}</small>
}

const busyCall = (call: Tool) => !call.status || call.status === 'running'
export const failedCall = (call: Tool) => ['error', 'failed', 'timeout'].includes(call.status || '')

export function ToolRow(
  { d, call, job, run, worker }: Props & { call: Tool; job?: boolean; run?: Run; worker?: Worker },
) {
  const display = d.catalogue?.display
  const [expanded, setOpen] = useState<boolean>()
  const open = expanded ??
    (!!display && !display.minimal &&
      (display.blocks.includes('*') || display.blocks.includes(call.name)))
  const [stopping, setStopping] = useState(false)
  const stopJob = async () => {
    setStopping(true)
    try {
      if (await invoke<boolean | void>('cancel_job', { id: call.id }) === false) {
        setStopping(false)
        d.fail(d.tr('Не удалось запросить остановку задачи', 'Could not request task cancellation'))
      }
    } catch (e) {
      setStopping(false)
      d.fail(e)
    }
  }
  const busy = busyCall(call)
  const failed = failedCall(call)
  const Icon = call.name === 'shell'
    ? Terminal
    : call.name === 'read'
    ? FileCode2
    : call.name === 'grep'
    ? Search
    : call.name === 'patch_file' || call.name === 'create_file'
    ? FilePenLine
    : Wrench
  const path = useMemo(() => d.toolPath(call), [d.folders, call.path])
  const title = job ? `${d.tr('Фон', 'Background')} · ${call.id}` : toolLabel(call, d.tr)
  const hint = hintFor(call)
  const status = d.stateLabel(call.status || 'running')
  return (
    <div className={'tool' + (failed ? ' failed' : '')}>
      <div className='row'>
        <button
          type='button'
          className='flat tool-toggle grow'
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          title={[call.name, hint, status].filter(Boolean).join(' · ')}
        >
          <Icon />
          <span>{title}</span>
          <span className='ellipsis grow'>{hint}</span>
          {busy
            ? <i className='dot live' aria-label={d.tr('В работе', 'Running')} />
            : failed
            ? <CircleAlert className='error' aria-label={status} />
            : call.status === 'cancelled' || call.status === 'detached'
            ? <small>{status}</small>
            : <Check className='accent' aria-label={status} />}
          {!display?.minimal && !!call.elapsed && <small>{duration(call.elapsed, d.tr)}</small>}
          {open ? <ChevronDown /> : <ChevronRight />}
        </button>
        {job && call.name === 'shell' && call.status === 'running' && (
          <button type='button' className='flat job-stop' disabled={stopping} onClick={stopJob}>
            <Square />
            {stopping ? d.tr('Остановка…', 'Stopping…') : d.tr('Остановить', 'Stop')}
          </button>
        )}
        {path && (
          <IconButton
            icon={ArrowUpRight}
            label={`${d.tr('Открыть', 'Open')} ${path}${
              call.isolated && run?.state ? d.tr(' в проекте', ' in project') : ''
            }`}
            onClick={() => d.openCall(call, run, worker)}
          />
        )}
      </div>
      {open && (
        <div className='tool-body stack'>
          <small>
            {[
              call.name,
              call.subtitle,
              status,
              call.exitCode != null && !busy && `${d.tr('Код', 'Exit code')}: ${call.exitCode}`,
              call.isolated && d.tr('Рабочая копия', 'Working copy'),
            ].filter(Boolean).join(' · ')}
          </small>
          {call.path && <code>{location(call)}</code>}
          {call.command && <pre>{call.command}</pre>}
          {call.args && call.args !== '{}' && (
            <TextDetails label={d.tr('Аргументы', 'Arguments')} text={call.args} />
          )}
          {call.diff && <Patch text={call.diff} headers={false} />}
          {job && busy ? <JobOutput id={call.id} /> : call.text && <ToolOutput text={call.text} />}
          {call.artifacts?.map((a) => (
            <button
              type='button'
              className='link wrap'
              key={a.path}
              onClick={() => d.showMaterial(a.path)}
            >
              {a.path}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

export function Lookups(
  { calls, ...props }: Props & { calls: Tool[]; run?: Run; worker?: Worker },
) {
  const [open, setOpen] = useState(false)
  if (calls.length === 1) return <ToolRow {...props} call={calls[0]} />
  const { tr } = props.d
  const reads = calls.filter((c) => c.name === 'read').length
  const searches = calls.length - reads
  const failed = calls.filter(failedCall).length
  const active = calls.find(busyCall)
  return (
    <div className='tool lookups'>
      <button
        type='button'
        className='flat tool-toggle'
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <Search />
        <span className='grow ellipsis'>
          {[
            reads && `${tr('Чтений', 'Reads')}: ${reads}`,
            searches && `${tr('Поисков', 'Searches')}: ${searches}`,
          ].filter(Boolean).join(' · ')}
        </span>
        {!!failed && <span className='error'>{tr('Ошибок', 'Errors')}: {failed}</span>}
        {active && <i className='dot live' aria-label={tr('В работе', 'Running')} />}
        {open ? <ChevronDown /> : <ChevronRight />}
      </button>
      {open && (
        <div className='tool-body'>
          {calls.map((call, i) => <ToolRow {...props} key={`${call.id}:${i}`} call={call} />)}
        </div>
      )}
    </div>
  )
}

export function RunCard({ d, run }: Props & { run: Run }) {
  const count = run.tasks.filter(finished).length
  return (
    <section className='run-card'>
      <button
        type='button'
        className='flat'
        onClick={() => d.showSwarm(run)}
        title={d.tr('Открыть Swarm', 'Open Swarm')}
      >
        <Workflow />
        <b className='ellipsis grow'>{run.name || d.tr('Субагенты', 'Subagents')}</b>
        <small>
          {run.phase || (run.state ? d.stateLabel(run.state) : d.tr('В работе', 'Running'))}
          {!!run.tasks.length && ` · ${count}/${run.tasks.length}`}
        </small>
        <ChevronRight />
      </button>
      {run.tasks.map((w) => (
        <button
          type='button'
          className='flat worker-link'
          key={w.index}
          onClick={() => d.viewWorker(run, w)}
          title={`${workerName(w, d.tr)} · ${workerStatus(w, d)}`}
        >
          <span className='mono'>{label(w.index)}</span>
          <span className='grow ellipsis'>
            {workerName(w, d.tr)}
            <small className='ellipsis'>{workerStatus(w, d)}</small>
          </span>
          <WorkerMark d={d} worker={w} />
          <ChevronRight />
        </button>
      ))}
      {run.text && <small className='error'>{run.text}</small>}
    </section>
  )
}

export function WorkerMark({ worker: w, d }: Props & { worker: Worker }) {
  if (w.error || w.verdict === 'fail' || w.state === 'error') {
    return <CircleAlert className='error' aria-label={d.stateLabel(w.verdict || 'error')} />
  }
  if (w.state === 'ok' || w.state === 'done') {
    return <Check className='accent' aria-label={d.tr('Готово', 'Done')} />
  }
  if (w.state === 'running') return <i className='dot live' aria-label={d.tr('В работе', 'Running')} />
  return null
}

export function Feed({ d, log, run, worker }: Props & { log: Activity[]; run?: Run; worker?: Worker }) {
  return (
    <div className='activity-log'>
      {groupLookups(log).map((entry, i) => {
        if (Array.isArray(entry)) {
          return <Lookups key={`${entry[0].id}:${i}`} d={d} calls={entry} run={run} worker={worker} />
        }
        switch (entry.kind) {
          case 'call':
          case 'job':
            return (
              <ToolRow
                key={`${entry.kind}:${entry.call.id}:${i}`}
                d={d}
                call={entry.call}
                job={entry.kind === 'job'}
                run={run}
                worker={worker}
              />
            )
          case 'stream':
          case 'message':
            return <Prose key={i} text={entry.text} />
          case 'reasoning':
            return <Reasoning key={i} text={entry.text} />
          case 'run':
            return <RunCard key={entry.run.run} d={d} run={entry.run} />
          case 'notice':
          case 'decision':
            return (
              <small
                key={i}
                className={entry.kind === 'decision' || entry.level === 'info'
                  ? 'muted'
                  : entry.level === 'error'
                  ? 'error'
                  : 'warn'}
              >
                {entry.text}
              </small>
            )
        }
      })}
    </div>
  )
}

export async function cancel({ d, run, worker }: Props & { run: Run; worker?: Worker }) {
  const target = worker || run
  target.stopping = true
  d.refresh()
  try {
    const accepted = await invoke<boolean>('cancel_worker', { run: run.run, index: worker?.index ?? -1 })
    if (!accepted) d.fail(d.tr('Остановка уже запрошена', 'Cancellation already requested'))
  } catch (e) {
    target.stopping = false
    d.fail(e)
  }
}

export function WorkerLog(
  { d, run, worker: w, select, back }: Props & {
    run: Run
    worker: Worker
    select: (w: Worker) => void
    back?: () => void
  },
) {
  const live = !run.state && !finished(w)
  const { box, following, follow, onScroll } = useTail(`${run.run}:${w.index}`)
  return (
    <section className='worker-log grow' aria-label={`${d.tr('Журнал', 'Log')} ${workerName(w, d.tr)}`}>
      <header className='worker-head'>
        <div className='row'>
          {back && (
            <IconButton
              icon={ArrowLeft}
              label={d.tr('Вернуться в чат', 'Back to chat')}
              onClick={back}
            />
          )}
          {run.tasks.length > 1 && back
            ? (
              <Select
                label={d.tr('Исполнитель', 'Worker')}
                className='grow'
                value={String(w.index)}
                onChange={(value) =>
                  select(run.tasks.find((t) => t.index === Number(value))!)}
                options={run.tasks.map((t) => ({
                  value: String(t.index),
                  label: `${label(t.index)} · ${workerName(t, d.tr)}`,
                }))}
              />
            )
            : (
              <h3 className='grow ellipsis' title={workerName(w, d.tr)}>
                {label(w.index)} · {workerName(w, d.tr)}
              </h3>
            )}
          {back && (
            <IconButton
              icon={Maximize2}
              label={d.tr('Открыть в Swarm', 'Open in Swarm')}
              onClick={() => d.showSwarm(run, w)}
            />
          )}
          {live && w.canStop && (
            <IconButton
              icon={Square}
              label={d.tr('Остановить исполнителя', 'Stop worker')}
              disabled={w.stopping || run.stopping}
              onClick={() => cancel({ d, run, worker: w })}
            />
          )}
        </div>
        <div className='row'>
          <small className='grow ellipsis' title={w.model}>
            {[role(w.role, d.tr), w.model, w.effort && w.effort !== 'default' && w.effort].filter(
              Boolean,
            )
              .join(' · ')}
          </small>
          {live && <Follow d={d} agent={w} run={run} />}
        </div>
        <div className='row wrap'>
          <WorkerMark d={d} worker={w} />
          <small className='ellipsis' title={workerStatus(w, d)}>{workerStatus(w, d)}</small>
          {w.verdict && (
            <b className={w.verdict === 'pass' ? 'accent' : 'error'}>{d.stateLabel(w.verdict)}</b>
          )}
          <Stats d={d} agent={w} live={live} />
        </div>
      </header>
      <div className='scroll grow' ref={box} onScroll={onScroll}>
        <div className='worker-content' key={`${run.run}:${w.index}`}>
          {(w.prompt || w.acceptance?.length || w.depends?.length)
            ? (
              <details className='brief'>
                <summary>{d.tr('Задание', 'Task')}{w.phase && ` · ${w.phase}`}</summary>
                <p>{w.prompt}</p>
                {!!w.acceptance?.length && (
                  <ul>{w.acceptance.map((text, i) => <li key={i}>{text}</li>)}</ul>
                )}
                {w.depends?.map((i) => {
                  const other = run.tasks.find((t) => t.index === i)
                  return other && (
                    <button
                      type='button'
                      className='link'
                      key={i}
                      onClick={() => select(other)}
                    >
                      {d.tr('Вход от', 'Input from')} {label(i)} · {workerName(other, d.tr)}
                    </button>
                  )
                })}
              </details>
            )
            : null}
          <Feed d={d} log={w.log || []} run={run} worker={w} />
          {w.stream && <Prose text={w.stream} />}
          {live && !w.log?.length && !w.stream && (
            <p className='muted waiting-text'>
              {w.prompt || d.tr('Ожидание запуска…', 'Waiting to start…')}
            </p>
          )}
          {w.error && <pre className='error'>{w.error}</pre>}
          {w.text && w.text !== w.error && <Prose text={w.text} />}
          {w.output && w.output !== w.text && (
            <details>
              <summary>{d.tr('Структурированный результат', 'Structured result')}</summary>
              <pre>{w.output}</pre>
            </details>
          )}
          {Object.entries(w.criteria || {}).map(([criterion, status]) => (
            <p key={criterion}>
              <b className={status === 'pass' ? 'accent' : 'warn'}>{d.stateLabel(status)}</b> ·{' '}
              {criterion}
            </p>
          ))}
          {(w.branch || w.commit) && (
            <code>{[w.branch, w.commit?.slice(0, 10)].filter(Boolean).join(' · ')}</code>
          )}
          {w.diffStat && (
            <details>
              <summary>{d.tr('Сводка изменений', 'Change summary')}</summary>
              <pre>{w.diffStat}</pre>
            </details>
          )}
          {!!w.files?.length && (
            <div>
              <small>{d.tr('Изменения · открыть в проекте', 'Changes · open in project')}</small>
              {w.files.map((path) => (
                <button
                  key={path}
                  type='button'
                  className='link wrap'
                  onClick={() => d.openProjectFile(path)}
                >
                  {path}
                  {w.ranges?.[path]?.length ? ` · ${w.ranges[path].join(', ')}` : ''}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
      {!following && (
        <button
          type='button'
          className='jump'
          onClick={() => follow(true)}
        >
          <ArrowDown />
          {d.tr('К последнему действию', 'Jump to latest action')}
        </button>
      )}
    </section>
  )
}
