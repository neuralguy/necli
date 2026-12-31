import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowDown,
  ArrowRight,
  ArrowUp,
  BookOpen,
  Bot,
  Brain,
  Check,
  Eye,
  FileCheck2,
  GitFork,
  Link2,
  ListChecks,
  Maximize2,
  Paperclip,
  Plus,
  ScanSearch,
  Shield,
  Square,
  SquarePen,
  Workflow,
  X,
} from 'lucide-react'
import { IconButton, type Props, Prose } from './common.tsx'
import { Select } from './select.tsx'
import { ModelPicker } from './model_picker.tsx'
import { Comparison } from './diff.tsx'
import { Reasoning } from './response.tsx'
import { Dictation, usePrompt } from './composer.tsx'
import { SessionControls } from './session_controls.tsx'
import { CheckCard } from './workspace.tsx'
import { currentCall, groupLookups, runsOf } from './activity.ts'
import { Statistics } from './statistics.tsx'
import {
  callTitle,
  Feed,
  Follow,
  Lookups,
  RunCard,
  Stats,
  ToolRow,
  useTail,
  WorkerLog,
} from './feed.tsx'
import { basename } from './state.ts'
import { useTr } from './locale.ts'
import type { Decision, Mode, Turn } from './types.ts'

export function Sessions({ d }: Props) {
  const [query, setQuery] = useState('')
  const others = useMemo(() => d.history.filter((s) => s.id !== d.session?.id), [
    d.history,
    d.session?.id,
  ])
  const needle = query.trim().toLowerCase()
  const matches = useMemo(
    () =>
      needle
        ? others.filter((s) => `${s.title} ${s.working_dir ?? ''}`.toLowerCase().includes(needle))
        : others,
    [others, needle],
  )
  const date = useMemo(() => new Intl.DateTimeFormat(d.lang), [d.lang])
  return (
    <>
      <header className='bar'>
        <b>{d.tr('Сессии', 'Sessions')}</b>
        <span className='grow' />
        {d.session && (
          <IconButton
            icon={GitFork}
            label={d.tr('Ответвить сессию', 'Fork session')}
            disabled={d.busy || d.loading}
            onClick={() => d.switchSession(d.session?.id, true)}
          />
        )}
        <IconButton
          icon={SquarePen}
          label={d.tr('Новая сессия', 'New session')}
          disabled={d.busy && !d.waiting || d.loading}
          onClick={() => d.switchSession()}
        />
      </header>
      <div className='scroll stack sessions'>
        <label className='row'>
          <input
            type='checkbox'
            checked={d.allProjects}
            onChange={(e) => {
              d.allProjects = e.target.checked
              d.loadHistory()
            }}
          />
          {d.tr('Все проекты', 'All projects')}
        </label>
        {(d.session || d.turns.length > 0) && (
          <div className='selected-session active' title={d.heading}>
            {d.busy && <i className='dot live' />}
            <b className='ellipsis'>{d.heading}</b>
          </div>
        )}
        {d.session && (
          <SessionControls
            d={d}
            session={d.history.find((s) => s.id === d.session?.id) ?? d.session}
          />
        )}
        {!!d.turns.length && (
          <details open>
            <summary>{d.tr('Запросы', 'Requests')} · {d.turns.length}</summary>
            {d.turns.map((t, i) => (
              <button
                type='button'
                key={t.id}
                className='flat'
                title={t.prompt.slice(0, 150)}
                onClick={() => {
                  d.selectedTurn = t.id
                  d.backToChat()
                  if (d.drawer) d.panel('left', false)
                  d.redraw()
                  requestAnimationFrame(() => document.getElementById(t.id)?.scrollIntoView())
                }}
              >
                <small>{i + 1}</small>
                <span className='ellipsis'>{t.prompt}</span>
              </button>
            ))}
          </details>
        )}
        {others.length > 0 && <div className='label'>{d.tr('История', 'History')}</div>}
        {(others.length > 0 || query) && (
          <input
            aria-label={d.tr('Поиск сессий', 'Search sessions')}
            placeholder={d.tr('Найти сессию', 'Find a session')}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        )}
        {useMemo(() =>
          matches.map((s) => {
            const foreign = !!s.working_dir && s.working_dir !== d.project?.root
            return (
              <div key={s.id} className='session-entry'>
                <button
                  type='button'
                  disabled={d.busy && !d.waiting || d.loading}
                  className='history-item flat'
                  onClick={() => foreign ? d.sessionAction(s, 'open') : d.switchSession(s.id)}
                >
                  <div className='ellipsis' title={s.title}>
                    {s.pinned ? '★ ' : ''}
                    {s.title || d.tr('Без названия', 'Untitled')}
                  </div>
                  <small>
                    {date.format(s.updated_at * 1000)} · {s.messages}{' '}
                    {d.tr('сообщ.', s.messages === 1 ? 'message' : 'messages')}
                  </small>
                  {foreign && (
                    <small className='ellipsis' title={s.working_dir}>↗ {s.working_dir}</small>
                  )}
                </button>
                <SessionControls d={d} session={s} foreign={foreign} />
              </div>
            )
          }), [matches, date, d.busy, d.waiting, d.loading, d.project])}
        {!!query && !matches.length && <small>{d.tr('Совпадений нет', 'No matches')}</small>}
      </div>
    </>
  )
}

export function Decide(
  { d, q, answer }: Props & {
    q: Decision
    answer?: (value: boolean | string | string[][]) => Promise<void>
  },
) {
  const [now, tick] = useState(Date.now)
  const deadline = q.kind === 'poll' ? q.deadline : undefined
  useEffect(() => {
    if (!deadline) return
    const id = setInterval(() => tick(Date.now()), 500)
    return () => clearInterval(id)
  }, [deadline])
  const [sending, setSending] = useState(false)
  const send = async (a: boolean | string | string[][]) => {
    setSending(true)
    if (answer) await answer(a)
    else await d.respond(q, a)
    setSending(false)
  }
  return (
    <div className='decision stack'>
      <div className='row'>
        <Shield />
        <b>
          {q.kind === 'permission'
            ? d.tr('Нужно разрешение', 'Permission required')
            : d.tr('Уточнение', 'Question')}
        </b>
        {q.kind === 'permission' && (
          <>
            <span className='grow' />
            <small className={q.data.risk.level === 'destructive' ? 'error' : ''}>
              {q.data.risk.level === 'destructive'
                ? d.tr('Высокий риск', 'High risk')
                : q.data.risk.level === 'read_only'
                ? d.tr('Только чтение', 'Read only')
                : q.data.risk.level === 'tool'
                ? d.tr('Вызов инструмента', 'Tool call')
                : q.data.risk.level}
            </small>
          </>
        )}
      </div>
      {q.kind === 'permission'
        ? (
          <>
            <h3>
              {['create_file', 'patch_file'].includes(q.data.operation)
                ? d.tr('Записать в', 'Write to')
                : q.data.operation === 'shell'
                ? d.tr('Выполнить команду', 'Run command')
                : d.tr('Разрешить', 'Allow')} {q.data.resources.join(', ') || q.data.operation}?
            </h3>
            {!!q.data.risk.facts.length && <small>{q.data.risk.facts.join(' · ')}</small>}
            <details open>
              <summary>{d.tr('Подробности', 'Details')} · {q.data.operation}</summary>
              <Proposal data={q.data.parameters} operation={q.data.operation} />
            </details>
            <div className='row wrap'>
              <button type='button' className='allow' disabled={sending} onClick={() => send(true)}>
                <Check />
                {d.tr('Разрешить один раз', 'Allow once')}
              </button>
              <Select
                label={d.tr('Разрешать…', 'Allow…')}
                disabled={sending}
                value=''
                onChange={send}
                options={[
                  { value: 'session', label: d.tr('В этой сессии', 'For this session') },
                  { value: 'process', label: d.tr('В этом окне', 'For this window') },
                  { value: 'forever', label: d.tr('Всегда', 'Always') },
                ]}
              />
              <button type='button' disabled={sending} onClick={() => send(false)}>
                <X />
                {d.tr('Отказать', 'Deny')}
              </button>
            </div>
          </>
        )
        : (
          <>
            {q.data.steps.map((s, i) =>
              i === (q.index ?? 0) && (
                <div
                  className='stack'
                  key={i}
                  onKeyDown={() => d.pollActivity(q)}
                  onPointerDown={() => d.pollActivity(q)}
                >
                  <small>
                    {i + 1} / {q.data.steps.length} {deadline &&
                      ` · ${d.tr('пропуск через', 'skipping in')} ${
                        Math.max(0, Math.ceil((deadline - now) / 1000))
                      } ${d.tr('с', 's')}`}
                  </small>
                  <b>{s.question}</b>
                  {s.options.map((o, j) => (
                    <label className='row' key={j}>
                      <input
                        type={s.multiple ? 'checkbox' : 'radio'}
                        name={`${q.id}-${i}`}
                        checked={q.answers![i].includes(o)}
                        onChange={(e) => {
                          const next = q.answers!
                          next[i] = !s.multiple
                            ? [o]
                            : e.target.checked
                            ? [...next[i], o]
                            : next[i].filter((a) => a !== o)
                          if (!s.multiple) q.custom = ''
                          d.pollActivity(q)
                        }}
                      />
                      {o}
                    </label>
                  ))}
                  <input
                    placeholder={d.tr('Свой ответ', 'Your answer')}
                    aria-label={d.tr('Свой ответ', 'Your answer')}
                    value={q.custom ?? ''}
                    onChange={(e) => {
                      q.custom = e.target.value
                      if (!s.multiple && q.custom) q.answers![i] = []
                      d.pollActivity(q)
                    }}
                  />
                  <div className='row wrap'>
                    <button
                      type='button'
                      disabled={sending}
                      onClick={async () => {
                        setSending(true)
                        await d.stepPoll(q)
                        setSending(false)
                      }}
                    >
                      {i + 1 === q.data.steps.length
                        ? d.tr('Отправить ответы', 'Submit answers')
                        : d.tr('Дальше', 'Next')}
                    </button>
                    <button type='button' disabled={sending} onClick={() => d.stepPoll(q, true)}>
                      {d.tr('Пропустить', 'Skip')}
                    </button>
                    <button
                      type='button'
                      disabled={sending}
                      onClick={() => send(q.data.steps.map(() => []))}
                    >
                      {d.tr('Отменить опрос', 'Cancel poll')}
                    </button>
                  </div>
                </div>
              )
            )}
          </>
        )}
    </div>
  )
}

export function AgentMode({ d }: Props) {
  return (
    <Select
      label={d.tr('Режим', 'Mode')}
      value={d.mode}
      onChange={(value) => {
        d.mode = value as Mode
        d.redraw()
      }}
      options={[
        { value: 'agent', label: d.tr('Агент', 'Agent') },
        { value: 'planning', label: d.tr('План', 'Plan') },
        { value: 'swarm', label: 'Swarm' },
      ]}
    />
  )
}

export function Models({ d }: Props) {
  const provider = d.catalogue?.providers.find((p) => p.id === d.provider)
  return (
    <>
      <Select
        label={d.tr('Провайдер', 'Provider')}
        value={d.provider}
        onChange={(value) => {
          d.provider = value
          const p = d.catalogue?.providers.find((p) => p.id === d.provider)
          d.model = p?.defaultModel || p?.models[0]?.model_id || ''
          d.redraw()
        }}
        options={d.catalogue?.providers.map((p) => ({ value: p.id, label: p.name || p.id })) ?? []}
      />
      <Select
        label={d.tr('Модель', 'Model')}
        value={d.model}
        onChange={(value) => {
          d.model = value
          d.redraw()
        }}
        options={provider?.models.map((m) => ({
          value: m.model_id,
          label: m.display_name || m.model_id,
        })) ?? []}
      />
    </>
  )
}

function Composer({ d }: Props) {
  const draft = d.draft
  const input = useRef<HTMLTextAreaElement>(null)
  const { suggestions, handlers } = usePrompt(d, input)
  useLayoutEffect(() => {
    const el = input.current!
    if (el.value !== draft.text) el.value = draft.text
    if (el.scrollHeight <= el.clientHeight && el.scrollTop === 0 && !el.style.height) return
    el.style.height = 'auto'
    if (el.scrollHeight > el.clientHeight) el.style.height = `${el.scrollHeight}px`
  }, [draft, draft.text, d.page, !!d.workerView])
  return (
    <div className='composer'>
      <div className='compose'>
        <div className='extras scroll'>
          {!!d.queue.length && (
            <div className='stack'>
              <small>{d.tr('Очередь', 'Queue')} · {d.queue.length}</small>
              {d.queue.map((item, i) => (
                <div className='row' key={i}>
                  <span className='ellipsis'>{item.prompt}</span>
                  {!d.busy && (
                    <IconButton
                      icon={ArrowRight}
                      label={d.tr('Запустить', 'Run')}
                      onClick={() => {
                        d.queue.splice(i, 1)
                        d.start(item)
                      }}
                    />
                  )}
                  <IconButton
                    icon={X}
                    label={d.tr('Убрать из очереди', 'Remove from queue')}
                    onClick={() => {
                      d.queue.splice(i, 1)
                      d.refresh()
                    }}
                  />
                </div>
              ))}
            </div>
          )}
          {draft.attachments.map((a, i) => (
            <div className='row attachment' key={i}>
              <Link2 />
              <span className='ellipsis' title={a.label}>{a.label}</span>
              <span className='grow' />
              <IconButton
                icon={X}
                label={d.tr('Убрать вложение', 'Remove attachment')}
                onClick={() => {
                  draft.attachments.splice(i, 1)
                  d.refresh()
                }}
              />
            </div>
          ))}
        </div>
        {suggestions}
        <textarea
          ref={input}
          id='prompt'
          aria-label={d.tr('Запрос агенту', 'Message the agent')}
          placeholder={d.waiting
            ? d.tr('Дополнить текущий запрос…', 'Add to the current request…')
            : d.busy
            ? d.tr('Добавить в очередь…', 'Add to queue…')
            : d.tr('Запрос, @файл или !shell…', 'Ask, @file or !shell…')}
          rows={2}
          {...handlers}
        />
        <div className='row compose-controls'>
          <IconButton
            icon={Paperclip}
            label={d.tr('Прикрепить файл', 'Attach file')}
            onClick={() => d.openModal('attach')}
          />
          {(!!draft.text || !!draft.attachments.length) && (
            <IconButton
              icon={Eye}
              label={d.tr('Что будет отправлено', 'Preview request')}
              onClick={() => d.openModal('preview')}
            />
          )}
          <AgentMode d={d} />
          {!!d.catalogue?.providers.length && <ModelPicker d={d} />}
          {d.catalogue && (
            <Select
              icon={<Brain />}
              label={d.tr('Уровень мышления', 'Reasoning effort')}
              value={d.catalogue.effort}
              disabled={d.busy || !!d.configuring}
              onChange={(value) => d.configure('reasoning_effort', value)}
              options={d.catalogue.efforts.map((value) => ({
                value,
                label: value || d.tr('Авто', 'Auto'),
              }))}
            />
          )}
          <div className='row compose-actions'>
            <Dictation d={d} />
            {d.busy && !d.canSend
              ? (
                <button
                  type='button'
                  className='danger'
                  title={d.stopping ? d.tr('Прервать', 'Abort') : d.tr('Остановить', 'Stop')}
                  aria-label={d.stopping ? d.tr('Прервать', 'Abort') : d.tr('Остановить', 'Stop')}
                  onClick={() => d.stop()}
                >
                  <Square />
                </button>
              )
              : (
                <button
                  type='button'
                  className='primary send'
                  disabled={!d.canSend}
                  aria-label={d.busy ? d.tr('В очередь', 'Queue') : d.tr('Отправить', 'Send')}
                  title={d.busy
                    ? d.tr('В очередь (Enter)', 'Queue (Enter)')
                    : d.tr('Отправить (Enter)', 'Send (Enter)')}
                  onClick={() => d.send().catch(d.fail)}
                >
                  {d.busy ? <Plus /> : <ArrowUp />}
                </button>
              )}
          </div>
        </div>
      </div>
    </div>
  )
}

function Proposal({ data, operation }: { data: Record<string, unknown>; operation: string }) {
  const tr = useTr()
  if (operation === 'create_file' && typeof data.content === 'string') {
    return (
      <>
        <pre>{data.content}</pre>
        <small>
          {tr(
            'Содержимое файла после записи. Существующий файл будет заменён целиком.',
            'Proposed file contents. The existing file will be replaced in full.',
          )}
        </small>
      </>
    )
  }
  if (operation === 'patch_file' && Array.isArray(data.patches)) {
    return (
      <>
        {data.patches.map((p, i) => <Comparison key={i} a={p.find} b={p.replace} />)}
        <small>
          {tr(
            'Предлагаемые замены. На диск ещё не записано.',
            'Proposed replacements. Nothing has been written to disk yet.',
          )}
        </small>
      </>
    )
  }
  if (operation === 'shell' && typeof data.command === 'string') return <pre>{data.command}</pre>
  return <pre>{JSON.stringify(data,null,2)}</pre>
}

function TurnCard({ d, t }: Props & { t: Turn }) {
  const live = t.state === 'RUNNING'
  const pending = live && !!d.pending.length
  const call = currentCall(t)
  const status = pending
    ? d.tr('Нужен ответ', 'Response needed')
    : d.stopping && live
    ? d.tr('Остановка…', 'Stopping…')
    : d.stateLabel(t.state)
  const active = t.plan?.steps.find((s) => s.status === 'in_progress')
  return (
    <article className='turn' id={t.id}>
      <div className='request'>
        <p>{t.prompt.slice(0, 500)}</p>
        {t.prompt.length > 500 && (
          <details>
            <summary>{d.tr('Полный запрос', 'Full request')}</summary>
            <pre>{t.prompt}</pre>
          </details>
        )}
      </div>
      <div className='stack reply'>
        <header className='row'>
          <Bot />
          <b className='ellipsis' title={[t.provider, t.model].filter(Boolean).join(' / ')}>{t.model}</b>
          <small>
            {{ agent: d.tr('Агент', 'Agent'), planning: d.tr('План', 'Plan'), swarm: 'Swarm' }[t.mode]}
          </small>
          <span className='grow' />
          {!live && <small className={t.state === 'FAILED' ? 'error' : ''}>{status}</small>}
        </header>
        <Feed d={d} log={t.log} />
        {t.plan && (
          <details className='plan-summary'>
            <summary>
              <ListChecks />
              {t.plan.steps.filter((s) => s.status === 'done' || s.status === 'skipped').length}/{t.plan
                .steps.length}
              <span className='ellipsis'>{active?.title || t.plan.goal}</span>
            </summary>
            {t.plan.steps.map((step, i) => (
              <p key={i}>
                <small className={step.status === 'done' ? 'accent' : 'muted'}>
                  {d.stateLabel(step.status)}
                </small>{' '}
                · {step.title}
              </p>
            ))}
          </details>
        )}
        {live && !pending && !t.streaming && (
          <div className='row muted live-action'>
            <i className='dot live' />
            {d.stopping
              ? status
              : call
              ? callTitle(call, d.tr)
              : t.preview
              ? `${d.tr('Подготовка', 'Preparing')} · ${t.preview}`
              : t.status || status}
          </div>
        )}
        {!live && <Stats d={d} agent={t} live={false} />}
        {d.last === t && d.modal !== 'pending' &&
          d.pending.map((q) => <Decide d={d} q={q} key={q.id} />)}
        {(t.changes.length > 0 || t.complete === false) && (
          <button
            type='button'
            onClick={() => d.reviewTurn(t)}
          >
            <FileCheck2 />
            {d.tr('Ревью · файлов', 'Review · files')}: {t.changes.length}
            {t.complete === false ? d.tr(' · неполный снимок', ' · incomplete snapshot') : ''}
          </button>
        )}
      </div>
    </article>
  )
}

function Archive({ d }: Props) {
  return useMemo(
    () =>
      groupLookups(d.old).map((m, i) =>
        Array.isArray(m)
          ? <Lookups d={d} key={`${m[0].id}:${i}`} calls={m} />
          : m.role === 'tool'
          ? <ToolRow d={d} key={i} call={m.call} />
          : m.role === 'run'
          ? <RunCard d={d} run={m.run} key={i} />
          : m.role === 'user'
          ? (
            <div key={i} className='request'>
              <p>{m.text}</p>
            </div>
          )
          : (
            <div key={i} className='reply'>
              <header className='row'>
                <Bot />
                <b>{m.model || d.tr('Ассистент', 'Assistant')}</b>
              </header>
              {m.reasoning && <Reasoning text={m.reasoning} />}
              <Prose text={m.text} />
            </div>
          )
      ),
    [d.old, d.lang, d.catalogue?.display, d.folders],
  )
}

export function Chat({ d }: Props) {
  const compact = d.page === 'code'
  const empty = !d.old.length && !d.turns.length
  const { box, following, follow, onScroll } = useTail(
    `${d.sessionKey}:${d.turns.length}:${d.old.length}`,
  )
  const view = d.workerView
  const doc = d.doc
  const latest = d.last
  const previous = useMemo(() => d.turns.slice(0, -1).map((t) => <TurnCard key={t.id} d={d} t={t} />), [
    d.turns,
    latest,
    d.lang,
    d.catalogue?.display,
    d.folders,
  ])
  const run = latest && runsOf(latest).at(-1)
  return (
    <div className={'chat grow' + (compact ? ' compact' : empty ? ' start' : '')}>
      {view && (
        <WorkerLog
          d={d}
          {...view}
          back={() => d.backToChat()}
          select={(worker) => d.viewWorker(view.run, worker)}
        />
      )}
      {!view && !empty && !compact && !d.visible('left') && (
        <header className='bar'>
          <b className='ellipsis' title={d.heading}>{d.heading}</b>
        </header>
      )}
      <div
        className='transcript scroll grow'
        ref={box}
        hidden={!!view}
        onScroll={onScroll}
      >
        {empty
          ? (
            <div className='intro empty'>
              {(d.loading || !d.model || !compact) && (
                <h2>
                  {d.loading
                    ? d.tr('Открываем сессию…', 'Opening session…')
                    : d.model
                    ? d.tr('Что нужно сделать?', 'What needs to be done?')
                    : d.tr('Подключите модель', 'Connect a model')}
                </h2>
              )}
              {!d.loading && (!d.model
                ? (
                  <>
                    <p>
                      {d.tr(
                        'Черновик сохранится при переходе в настройки.',
                        'Your draft will be saved when you open settings.',
                      )}
                    </p>
                    <button type='button' className='primary' onClick={() => d.openSettings('models')}>
                      {d.tr('Настроить модель', 'Set up model')}
                      <ArrowRight />
                    </button>
                  </>
                )
                : doc && !d.draft.text && !d.draft.attachments.length
                ? (
                  <>
                    <small className='ellipsis' title={doc.path}>
                      {d.cursor.selected
                        ? `${d.tr('Выделение', 'Selection')} · ${d.cursor.range}`
                        : basename(doc.path)}
                    </small>
                    <div className='suggestions'>
                      {([[
                        d.tr('Объяснить', 'Explain'),
                        d.tr('Объясни, как работает этот код.', 'Explain how this code works.'),
                        BookOpen,
                      ], [
                        d.tr('Найти ошибки', 'Find bugs'),
                        d.tr(
                          'Найди ошибки в этом коде и предложи исправления.',
                          'Find bugs in this code and suggest fixes.',
                        ),
                        ScanSearch,
                      ]] as const).map(([label, prompt, Icon]) => (
                        <button
                          type='button'
                          key={label}
                          title={`${d.tr('Добавить в черновик', 'Add to draft')}: ${doc.path}`}
                          onClick={() => {
                            d.draft.text = prompt
                            d.attachEditor(!!d.cursor.selected)
                          }}
                        >
                          <Icon />
                          {label}
                        </button>
                      ))}
                    </div>
                  </>
                )
                : null)}
            </div>
          )
          : (
            <div className='conversation'>
              <Archive d={d} />
              {latest && [...previous, <TurnCard key={latest.id} d={d} t={latest} />]}
            </div>
          )}
      </div>
      {!view && !following && !empty && (
        <button
          className='jump'
          type='button'
          onClick={() => follow(true)}
        >
          <ArrowDown />
          {d.tr('К последнему ответу', 'Jump to latest reply')}
        </button>
      )}
      {!view && !empty && !d.model && (
        <button
          type='button'
          className='link jump'
          onClick={() => d.openSettings('models')}
        >
          {d.tr('Подключить модель', 'Connect a model')}
          <ArrowRight />
        </button>
      )}
      {!view && latest && d.busy && (
        <div className='live-bar row'>
          <Stats d={d} agent={latest} live />
          <span className='grow' />
          {run && (
            <button
              className='flat'
              type='button'
              title={d.tr('Открыть команду', 'Open team')}
              onClick={() => d.showSwarm(run)}
            >
              <Workflow />
              {run.tasks.length}
            </button>
          )}
          <Follow d={d} agent={latest} />
        </div>
      )}
      <div hidden={!!view}>
        <Composer d={d} />
      </div>
    </div>
  )
}

export function Inspector({ d }: Props) {
  const t = d.last
  const selected = d.inspector
  const tabs = d.page === 'code'
    ? ['chat', 'plan', 'stats'] as const
    : ['plan', 'stats', 'checks'] as const
  return (
    <>
      <div className='panel-tabs'>
        {tabs.map((id) => (
          (id !== 'plan' || d.plan || selected === id) && (
            <button
              type='button'
              className={selected === id ? 'active' : ''}
              key={id}
              aria-pressed={selected === id}
              onClick={() => id === 'chat' ? d.showChat() : d.inspect(id)}
            >
              {{
                chat: d.tr('Чат', 'Chat'),
                plan: d.tr('План', 'Plan'),
                stats: d.tr('Статистика', 'Statistics'),
                checks: d.tr('Проверки', 'Checks'),
              }[id]}
            </button>
          )
        ))}
        {d.page === 'code' && (
          <>
            <span className='grow' />
            {(d.session || t) && (
              <IconButton
                icon={SquarePen}
                label={d.tr('Новая сессия', 'New session')}
                disabled={d.busy || d.loading}
                onClick={() => d.switchSession()}
              />
            )}
            <IconButton
              icon={Maximize2}
              label={d.tr('Чат и сессии', 'Chat and sessions')}
              onClick={() => d.showChat(true)}
            />
          </>
        )}
      </div>
      {selected === 'chat' ? <Chat d={d} /> : (
        <div className='scroll inspector stack'>
          {selected === 'plan'
            ? (
              <>
                <div className='row'>
                  <ListChecks />
                  <h3>{d.plan?.goal || d.tr('Нет активного плана', 'No active plan')}</h3>
                </div>
                {d.plan?.steps.map((s, i) => (
                  <div key={i} className='step'>
                    <span className='pill'>{i + 1}</span>
                    <div>
                      {s.title}
                      <small>{d.stateLabel(s.status)}</small>
                    </div>
                  </div>
                ))}
                {t && !!runsOf(t).length && (
                  <button
                    type='button'
                    onClick={() => d.showSwarm(runsOf(t).at(-1))}
                  >
                    <Workflow />Swarm
                  </button>
                )}
              </>
            )
            : selected === 'checks'
            ? (
              <>
                {!d.jobs.length && <p className='muted'>{d.tr('Проверок пока нет', 'No checks yet')}</p>}
                {d.jobs.map((j) => <CheckCard job={j} d={d} key={j.id} />)}
                <button type='button' onClick={() => d.showOutput('output')}>
                  {d.tr('К команде проверки', 'Go to check command')}
                </button>
              </>
            )
            : <Statistics d={d} />}
        </div>
      )}
    </>
  )
}
