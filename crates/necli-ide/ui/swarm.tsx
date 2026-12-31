import { useEffect, useState } from 'react'
import { ArrowRight, Check, List, Network, Search, Square, Workflow } from 'lucide-react'
import { IconButton, type Props } from './common.tsx'
import { Select } from './select.tsx'
import { finished, label, role, workerName } from './activity.ts'
import { cancel, WorkerLog, WorkerMark, workerStatus } from './feed.tsx'
import type { Run, Worker } from './types.ts'

function Start({ d }: Props) {
  const workflows = d.files.filter((f) => f.startsWith('.necli/workflow/') && /\.(rs|workflow)$/.test(f))
  const compose = (file?: string) => {
    d.mode = 'swarm'
    if (file) {
      d.draft.text = [d.draft.text, `${d.tr('Запусти workflow', 'Run workflow')} ${file}`].filter(
        Boolean,
      ).join('\n')
    }
    d.showChat(true)
  }
  return (
    <div className='empty grow'>
      <Workflow />
      <h1>Swarm</h1>
      <p>
        {d.busy && d.last?.mode === 'swarm'
          ? d.tr('Агент готовит запуск команды…', 'The agent is preparing to launch the team…')
          : d.tr(
            'Запустите задачу из чата или выберите сценарий проекта.',
            'Start a task in chat or select a project workflow.',
          )}
      </p>
      <button type='button' className='primary' onClick={() => compose()}>
        {d.busy ? d.tr('К чату', 'Go to chat') : d.tr('Создать задачу', 'Create task')}
        <ArrowRight />
      </button>
      {workflows.map((file) => (
        <button
          key={file}
          type='button'
          className='flat wrap'
          onClick={() => compose(file)}
        >
          {file}
        </button>
      ))}
    </div>
  )
}

function Team({ d, run }: Props & { run: Run }) {
  const [filter, setFilter] = useState('')
  const [graph, setGraph] = useState(false)
  const tasks = run.tasks
  const rows = tasks.filter((w) =>
    [
      workerName(w, d.tr),
      role(w.role, d.tr),
      w.phase,
      w.state,
      workerStatus(w, d),
      label(w.index),
      w.model,
      w.verdict,
    ]
      .join(' ').toLowerCase().includes(filter.trim().toLowerCase())
  )
  const selected = rows.find((w) => w.index === d.swarmIndex) || rows[0]
  const phases = [...new Set(rows.map((w) => w.phase || ''))]
  const select = (worker: Worker) => {
    if (!rows.includes(worker)) setFilter('')
    d.swarmIndex = worker.index
    d.redraw()
    requestAnimationFrame(() =>
      document.getElementById(`worker-${worker.index}`)?.scrollIntoView({
        block: 'nearest',
        inline: 'nearest',
      })
    )
  }
  useEffect(() => {
    d.loadRun(run)
    document.querySelector('.team .chosen')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [run, graph])
  if (run.loadError) {
    return (
      <div className='empty'>
        <p className='error'>{run.loadError}</p>
        <button type='button' onClick={() => d.loadRun(run)}>{d.tr('Повторить', 'Retry')}</button>
      </div>
    )
  }
  if (!tasks.length) {
    return (
      <div className='empty muted'>
        {run.archived
          ? d.tr('Открываем запуск…', 'Opening run…')
          : run.state
          ? d.tr('Нет исполнителей', 'No workers')
          : d.tr('Ожидание исполнителей…', 'Waiting for workers…')}
      </div>
    )
  }
  return (
    <div className={'swarm-body grow' + (graph ? ' map' : '')}>
      <aside className='team'>
        <div className='team-controls row'>
          {tasks.length > 1 && (
            <>
              <Search />
              <input
                className='grow'
                aria-label={d.tr('Фильтр задач', 'Filter tasks')}
                type='search'
                placeholder={d.tr('Найти исполнителя', 'Find worker')}
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              />
              <IconButton
                label={graph
                  ? d.tr('К списку', 'Show list')
                  : d.tr('Граф зависимостей', 'Dependency graph')}
                active={graph}
                icon={graph ? List : Network}
                onClick={() => setGraph(!graph)}
              />
            </>
          )}
        </div>
        <div className='scroll grow'>
          {!rows.length && <p className='pad muted'>{d.tr('Нет совпадений', 'No matches')}</p>}
          <div className={graph ? 'graph-canvas' : 'roster'}>
            {phases.map((phase) => {
              const group = rows.filter((t) => (t.phase || '') === phase)
              const done = group.filter(finished).length
              return (
                <section className='phase' key={phase}>
                  {(phases.length > 1 || group[0].phase) && (
                    <div className={'phase-name row' + (phase === run.phase ? ' accent' : '')}>
                      {phase === run.phase
                        ? <i className='dot live' />
                        : done === group.length && <Check />}
                      <b className='ellipsis grow' title={phase}>{phase || d.tr('Задачи', 'Tasks')}</b>
                      <small>{done}/{group.length}</small>
                    </div>
                  )}
                  {group.map((w) => (
                    <div key={w.index} className='node-row'>
                      {graph && !!w.depends?.length && (
                        <div className='edges'>
                          {w.depends.map((index) => {
                            const dep = tasks.find((t) => t.index === index)
                            return dep && (
                              <button
                                type='button'
                                className='link'
                                key={index}
                                onClick={() => select(dep)}
                              >
                                {label(index)}
                                <ArrowRight />
                              </button>
                            )
                          })}
                        </div>
                      )}
                      <button
                        type='button'
                        className={'flat node' + (selected === w ? ' chosen' : '')}
                        id={`worker-${w.index}`}
                        aria-pressed={selected === w}
                        onClick={() => select(w)}
                      >
                        <span className='row'>
                          <span className='mono'>{label(w.index)}</span>
                          <b className='ellipsis grow' title={workerName(w, d.tr)}>
                            {workerName(w, d.tr)}
                          </b>
                          <WorkerMark d={d} worker={w} />
                        </span>
                        <small className='ellipsis' title={workerStatus(w, d)}>
                          {workerStatus(w, d)}
                        </small>
                        <small className='ellipsis'>
                          {[
                            role(w.role, d.tr),
                            w.verdict && d.stateLabel(w.verdict),
                            !!w.files?.length && `${d.tr('Файлов', 'Files')}: ${w.files.length}`,
                          ].filter(Boolean).join(' · ')}
                        </small>
                      </button>
                    </div>
                  ))}
                </section>
              )
            })}
          </div>
        </div>
      </aside>
      {selected
        ? <WorkerLog d={d} run={run} worker={selected} select={select} />
        : (
          <div className='empty'>
            <button type='button' onClick={() => setFilter('')}>
              {d.tr('Сбросить фильтр', 'Clear filter')}
            </button>
          </div>
        )}
    </div>
  )
}

export function Swarm({ d }: Props) {
  const runs = d.runs
  const run = d.swarmRun ?? runs.at(-1)
  if (!run) return <Start d={d} />
  const done = run.tasks.filter(finished).length
  const tokens = run.tasks.reduce(
    (n, w) => n + (w.tokens || (w.usage ? w.usage.input + w.usage.output : 0)),
    0,
  )
  const failures = run.tasks.filter((w) => w.state === 'error' || w.verdict === 'fail').length
  return (
    <div className='swarm grow'>
      <header className='swarm-head row'>
        <Workflow />
        <div className='grow'>
          <h2 className='ellipsis' title={run.name}>{run.name || 'Swarm'}</h2>
          <div className='row wrap'>
            <small>
              {[
                d.stateLabel(run.state || 'running'),
                run.phase,
                run.tasks.length && `${d.tr('Задач', 'Tasks')}: ${done}/${run.tasks.length}`,
                tokens && `${d.pretty(tokens)} ${d.tr('ток.', 'tokens')}`,
              ].filter(Boolean).join(' · ')}
            </small>
            {!!failures && (
              <small className='error'>{d.tr('С замечаниями', 'With issues')}: {failures}</small>
            )}
          </div>
        </div>
        {runs.length > 1 && (
          <Select
            label={d.tr('Запуск Swarm', 'Swarm run')}
            value={run.run}
            onChange={(value) => d.showSwarm(runs.find((r) => r.run === value))}
            options={runs.map((r, i) => ({
              value: r.run,
              label: `${i + 1} · ${r.name || d.tr('Субагенты', 'Subagents')} · ${
                d.stateLabel(r.state || 'running')
              }`,
            }))}
          />
        )}
        {!run.state && run.canStop && (
          <button
            type='button'
            className='danger'
            disabled={run.stopping}
            onClick={() => cancel({ d, run })}
          >
            <Square />
            {run.stopping ? d.tr('Остановка…', 'Stopping…') : d.tr('Остановить запуск', 'Stop run')}
          </button>
        )}
      </header>
      {!!run.tasks.length && (
        <progress
          className='run-progress'
          aria-label={d.tr('Завершено задач', 'Tasks completed')}
          value={done}
          max={run.tasks.length}
        />
      )}
      {run.text && (
        <details className='run-report'>
          <summary>{d.tr('Итог запуска', 'Run summary')}</summary>
          <pre>{run.text}</pre>
        </details>
      )}
      <Team key={run.run} d={d} run={run} />
    </div>
  )
}
