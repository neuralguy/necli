import type {
  Activity,
  ActivityLog,
  Event,
  Message,
  Run,
  Summary,
  Tool,
  Turn,
  Usage,
  Worker,
} from './types.ts'

import type { Translate } from './locale.ts'

export const label = (index: number) => `P${String(index + 1).padStart(2, '0')}`
export const role = (name: string | undefined, tr: Translate) =>
  ({
    implement: tr('Исполнитель', 'Implementer'),
    scout: tr('Исследователь', 'Scout'),
    verify: tr('Проверяющий', 'Verifier'),
    merge: tr('Интеграция', 'Integration'),
  } as Record<string, string>)[name || ''] || name || tr('Исполнитель', 'Worker')
export const workerName = (w: Worker, tr: Translate) => w.label || role(w.role, tr)
export const runsOf = (t: Turn) => t.log.flatMap((e) => e.kind === 'run' ? [e.run] : [])
export const callsOf = (t: Turn | Worker) =>
  t.log?.flatMap((e) => e.kind === 'call' ? [e.call] : []) ?? []
export function groupLookups<T extends Activity | Message>(entries: T[]) {
  const groups: (T | Tool[])[] = []
  for (const entry of entries) {
    if (
      'call' in entry && !('kind' in entry && entry.kind === 'job') &&
      (entry.call.name === 'read' || entry.call.name === 'grep')
    ) {
      const last = groups.at(-1)
      if (Array.isArray(last)) last.push(entry.call)
      else groups.push([entry.call])
    } else groups.push(entry)
  }
  return groups
}
export const finished = (w: Worker) =>
  ['done', 'ok', 'error', 'cancelled', 'skipped', 'failed'].includes(w.state || '')
export const currentCall = (agent: Turn | Worker) => {
  const entry = agent.log?.findLast((e) => e.kind === 'call' && !e.call.status)
  return entry?.kind === 'call' ? entry.call : undefined
}
export const elapsed = (agent: Turn | Worker) =>
  agent.elapsed ?? (agent.started ? (Date.now() - agent.started) / 1000 : 0)

export function sessionUsage(s: Summary) {
  const workers = {
    input: s.subagent_input_tokens ?? 0,
    output: s.subagent_output_tokens ?? 0,
    cache: s.subagent_cache_read_tokens ?? 0,
  }
  const total = {
    input: s.input_tokens + workers.input,
    output: s.output_tokens + workers.output,
    cache: (s.cache_read_tokens ?? 0) + workers.cache,
  }
  return { total, workers }
}

function account(agent: Partial<ActivityLog>, sample: Usage) {
  const usage = agent.usage ??= { input: 0, output: 0, cache: 0 }
  usage.input += sample.input
  usage.output += sample.output
  usage.cache += sample.cache
}

function recordCall(log: Activity[], call: Tool, job = false) {
  const kind = job ? 'job' : 'call'
  if (job || call.status) {
    const prior = log.findLast((e) =>
      e.kind === kind && e.call.id === call.id && (job || !e.call.status)
    )
    if (prior?.kind === kind) {
      Object.assign(prior.call, call)
      return prior.call
    }
  }
  log.push({ kind, call })
  return call
}

function commitPreview(agent: Worker) {
  if (agent.stream) {
    const log = agent.log ??= []
    log.push({ kind: 'message', text: agent.stream })
    agent.stream = ''
  }
}

function recordReasoning(turn: Turn, text: string) {
  const entry = turn.thinking
  if (!text.trim()) {
    if (entry) turn.log.splice(turn.log.indexOf(entry), 1)
    turn.thinking = undefined
  } else if (entry) {
    entry.text = text
  } else {
    turn.thinking = { kind: 'reasoning', text }
    const index = turn.streaming ? turn.log.indexOf(turn.streaming) : turn.log.length
    turn.log.splice(index, 0, turn.thinking)
  }
}

export function endActivity(agent: Turn | Worker) {
  if ('thinking' in agent) agent.thinking = undefined
  if ('streaming' in agent && agent.streaming) {
    agent.streaming.kind = 'message'
    agent.streaming = undefined
  }
  if (agent.started) agent.elapsed = elapsed(agent)
  for (const e of agent.log ?? []) {
    if (e.kind === 'call' && !e.call.status) e.call.status = 'cancelled'
    if (e.kind === 'job' && e.call.status === 'running') e.call.status = 'detached'
    if (e.kind === 'run' && !e.run.state) finishRun(e.run, 'cancelled')
  }
}

function finishRun(run: Run, state: string) {
  run.state = state
  run.phase = undefined
  for (const w of run.tasks) {
    if (!finished(w)) w.state = 'cancelled'
    if (!w.text && !w.error) w.text = w.stream
    w.stream = ''
    endActivity(w)
  }
}

function progress(w: Worker, e: Extract<Event, { kind: 'progress' }>) {
  if (e.model) w.model = e.model
  if (e.state === 'usage') {
    const seq = e.iteration ?? 0
    if (e.usage && seq > (w.usageSequence ?? -1)) {
      account(w, e.usage)
      w.usageSequence = seq
    }
    return
  }
  if (finished(w)) return
  if (['iteration', 'chunk', 'tool_started', 'tool_finished'].includes(e.state)) {
    const request = (e.iteration ?? 0) + 1
    if (request > (w.iterations ?? 0)) {
      commitPreview(w)
      w.iterations = request
    }
  }
  switch (e.state) {
    case 'chunk':
      w.stream = e.text || ''
      break
    case 'tool_started':
    case 'tool_finished':
      if (e.call) {
        commitPreview(w)
        return recordCall(w.log ??= [], e.call)
      }
      break
    case 'done':
    case 'error':
      w.state = e.state
      if (e.state === 'error') {
        w.error = e.text
        if (w.stream !== e.text) commitPreview(w)
      } else w.text = e.text || w.stream
      w.stream = ''
      if (e.elapsed) w.elapsed = e.elapsed
      endActivity(w)
      break
    case 'started':
    case 'resumed':
    case 'iteration':
      w.started ??= Date.now()
      w.state = 'running'
      w.waiting = undefined
      break
    case 'waiting':
    case 'queued':
      w.state = e.state
      w.waiting = e.text
      break
  }
}

export function applyEvent(turn: Turn, event: Event): { agent: Turn | Worker; call: Tool } | undefined {
  const log = turn.log
  switch (event.kind) {
    case 'reasoning':
      recordReasoning(turn, event.text)
      break
    case 'stream':
    case 'message': {
      if (event.resetReasoning) recordReasoning(turn, '')
      if (event.kind === 'message') {
        if (event.reasoning !== undefined) recordReasoning(turn, event.reasoning)
        turn.thinking = undefined
      }
      turn.preview = undefined
      turn.status = ''
      const entry = turn.streaming
      if (!event.text) {
        if (entry) log.splice(log.indexOf(entry), 1)
        turn.streaming = undefined
      } else if (entry) {
        entry.text = event.text
        if (event.kind === 'message') {
          entry.kind = 'message'
          turn.streaming = undefined
        }
      } else {
        const next = { kind: event.kind, text: event.text }
        if (event.kind === 'stream') turn.streaming = next
        log.push(next)
      }
      break
    }
    case 'model':
      turn.model = event.name
      if (event.provider) turn.provider = event.provider
      break
    case 'usage':
      turn.iterations = (turn.iterations ?? 0) + 1
      if (event.usage) account(turn, event.usage)
      break
    case 'preview':
      turn.preview = event.name
      break
    case 'status':
      turn.status = event.text
      break
    case 'notice':
      log.push({ kind: 'notice', text: event.text, level: event.level })
      break
    case 'plan':
      turn.plan = event.plan
      break
    case 'job':
      recordCall(log, event, true)
      break
    case 'tool':
    case 'result':
      turn.preview = undefined
      return { agent: turn, call: recordCall(log, event) }
    case 'run':
    case 'worker':
    case 'progress':
    case 'phase':
    case 'finished': {
      let run = runsOf(turn).find((r) => r.run === event.run)
      if (!run) {
        run = { run: event.run, name: '', tasks: [], canStop: false }
        log.push({ kind: 'run', run })
      }
      const tasks = run.tasks
      const task = (index: number) => {
        let worker = tasks.find((t) => t.index === index)
        if (!worker) {
          worker = { index }
          tasks.push(worker)
        }
        return worker
      }
      if (event.kind === 'run') {
        run.name = event.name
        run.canStop = event.canStop
        for (const w of event.tasks) Object.assign(task(w.index), w)
      } else if (event.kind === 'finished') {
        run.text = event.text
        for (const result of event.results) {
          const w = task(result.index)
          const text = result.text || w.text || w.stream
          const iterations = result.iterations || w.iterations
          const error = result.error || w.error
          Object.assign(w, result, { text, iterations, error })
        }
        finishRun(run, event.state)
      } else if (event.kind === 'phase') {
        if (event.active) run.phase = event.phase
        else if (run.phase === event.phase) run.phase = undefined
      } else if (event.kind === 'worker') {
        Object.assign(task(event.index), event)
      } else if (!run.state) {
        const agent = task(event.index)
        const call = progress(agent, event)
        if (call) return { agent, call }
      }
    }
  }
}
