import { ArrowRight, ChartNoAxesCombined, Clock3, Eye, MessagesSquare, Paperclip } from 'lucide-react'
import { callsOf, sessionUsage } from './activity.ts'
import type { Props } from './common.tsx'
import { failedCall, Stats } from './feed.tsx'
import type { Summary, Usage } from './types.ts'

function ContextMeter({ d, used }: Props & { used?: number }) {
  const { tr } = d
  const provider = d.catalogue?.providers.find((p) => p.id === d.provider)
  const model = provider?.models.find((m) => m.model_id === d.model)
  const limit = model?.context_window ?? 0
  const ratio = limit > 0 && used != null ? used / limit : undefined
  const remaining = limit - (used ?? 0)
  return (
    <section className='context-meter row'>
      {ratio != null && (
        <div
          className={'context-ring' + (ratio >= 1 ? ' at-limit' : ratio >= 0.8 ? ' high' : '')}
          style={{
            backgroundImage: `conic-gradient(var(--fill) ${Math.min(1, ratio) * 100}%, var(--rule) 0)`,
          }}
        >
          <b>{ratio > 0 && ratio < 0.01 ? '<1' : Math.floor(ratio * 100)}%</b>
        </div>
      )}
      <div className='grow'>
        <div className='label'>{tr('Окно контекста', 'Context window')}</div>
        <strong className='ellipsis' title={[provider?.name, d.model].filter(Boolean).join(' / ')}>
          {model?.display_name || d.model || tr('Модель не выбрана', 'No model selected')}
        </strong>
        <div>{d.pretty(used)} / {d.pretty(limit > 0 ? limit : undefined)} {tr('ток.', 'tokens')}</div>
        {ratio != null && (
          <small className={remaining < 0 ? 'error' : ''}>
            {remaining < 0 ? tr('Сверх лимита', 'Over limit') : tr('Свободно', 'Available')}{' '}
            {d.pretty(Math.abs(remaining))}
          </small>
        )}
      </div>
    </section>
  )
}

function TokenSplit({ d, usage }: Props & { usage: Usage }) {
  const { input, output } = usage
  const cache = Math.min(input, usage.cache)
  const parts = [
    [d.tr('Вход без кэша', 'Uncached input'), input - cache, 'var(--blue)'],
    [d.tr('Из кэша', 'Cache reads'), cache, 'var(--mint)'],
    [d.tr('Выход', 'Output'), output, 'var(--purple)'],
  ] as const
  return (
    <>
      <div className='token-bar' aria-hidden='true'>
        {parts.map(([name, value, color]) => (
          <span key={name} style={{ flexGrow: value, background: color }} />
        ))}
      </div>
      <dl>
        {parts.map(([name, value, color]) => (
          <div className='row' key={name}>
            <dt className='row grow'>
              <i className='dot' style={{ background: color }} />
              {name}
            </dt>
            <dd>{d.pretty(value)}</dd>
          </div>
        ))}
        {input > 0 && (
          <div className='row'>
            <dt className='grow'>{d.tr('Доля кэша на входе', 'Input cache hit rate')}</dt>
            <dd>
              {(cache / input).toLocaleString(d.lang, { style: 'percent', maximumFractionDigits: 1 })}
            </dd>
          </div>
        )}
      </dl>
    </>
  )
}

function SessionTotals({ d, session: s }: Props & { session: Summary }) {
  const { tr } = d
  const { total, workers } = sessionUsage(s)
  const updated = new Date(s.updated_at * 1000)
  return (
    <section className='session-totals'>
      <div className='row'>
        <span className='label grow'>{tr('За сессию', 'Session totals')}</span>
        <small className='row' title={tr('Запросы пользователя', 'User requests')}>
          <MessagesSquare />
          {d.pretty(s.messages)}
        </small>
        {s.updated_at > 0 && (
          <small
            className='row'
            title={`${tr('Последняя активность', 'Last activity')}: ${updated.toLocaleString(d.lang)}`}
          >
            <Clock3 />
            {updated.toLocaleTimeString(d.lang, { hour: '2-digit', minute: '2-digit', hour12: false })}
          </small>
        )}
      </div>
      <div className='session-numbers'>
        <div>
          <small>{tr('Всего токенов', 'Total tokens')}</small>
          <strong>{d.pretty(total.input + total.output)}</strong>
        </div>
        <div>
          <small>{tr('Оценка затрат', 'Estimated cost')}</small>
          <strong>{d.cost(s.total_cost, s.cost_known)}</strong>
        </div>
      </div>
      <TokenSplit d={d} usage={total} />
      {workers.input + workers.output > 0 && (
        <details>
          <summary>
            {tr('Из них у субагентов', 'Subagent share')} · {d.pretty(workers.input + workers.output)}
          </summary>
          <TokenSplit d={d} usage={workers} />
        </details>
      )}
    </section>
  )
}

export function Statistics({ d }: Props) {
  const { tr, session, last, busy } = d
  const summary = session && 'context_tokens' in session ? session : undefined
  const errors = last && callsOf(last).filter(failedCall).length
  return (
    <div className='statistics stack'>
      {!!d.pending.length && (
        <button
          type='button'
          className='attention'
          onClick={() => d.openModal('pending')}
        >
          {tr('Нужен ответ', 'Response needed')} · {d.pending.length}
        </button>
      )}
      <ContextMeter d={d} used={summary?.context_tokens} />
      {summary ? <SessionTotals d={d} session={summary} /> : !busy && (
        <small>
          {tr(
            'После первого ответа здесь появятся расход токенов и стоимость сессии.',
            'Token usage and estimated session cost will appear after the first reply.',
          )}
        </small>
      )}
      {last && (
        <section className='request-stats'>
          <div className='row'>
            <span className='label grow'>
              {busy ? tr('Текущий запрос', 'Current request') : tr('Последний запрос', 'Latest request')}
            </span>
            <small className={last.state === 'FAILED' ? 'error' : busy ? 'accent' : ''}>
              {d.stateLabel(last.state)}
            </small>
          </div>
          <b>{last.model}</b>
          <Stats d={d} agent={last} live={busy} />
          <small>
            {tr('Решений', 'Decisions')}: {last.log.filter((e) => e.kind === 'decision').length}
            {!!errors && (
              <span className='error'>{' · '}{tr('Ошибок инструментов', 'Tool errors')}: {errors}</span>
            )}
          </small>
          {last.usage && (
            <details>
              <summary>{tr('Токены запроса', 'Request tokens')}</summary>
              <TokenSplit d={d} usage={last.usage} />
            </details>
          )}
          <button type='button' className='link' onClick={() => d.reviewTurn(last)}>
            {tr('Изменения', 'Changes')} · {last.changes.length}
            <ArrowRight />
          </button>
        </section>
      )}
      <section>
        <div className='label'>{tr('Проект', 'Project')}</div>
        <dl>
          <div className='row'>
            <dt className='grow'>{tr('Файлов', 'Files')}</dt>
            <dd>{d.pretty(d.files.length)}</dd>
          </div>
          {d.current && (
            <div className='row'>
              <dt className='grow'>{tr('Снимок', 'Snapshot')}</dt>
              <dd className='mono'>{d.current.slice(0, 12)}</dd>
            </div>
          )}
        </dl>
        <button
          type='button'
          className='link'
          onClick={() => {
            d.studio = 'stats'
            d.navigate('studio')
          }}
        >
          <ChartNoAxesCombined />
          {tr('Расходы по сессиям', 'Costs by session')}
          <ArrowRight />
        </button>
      </section>
      <section>
        <div className='label'>{tr('Вложения', 'Attachments')} · {d.draft.attachments.length}</div>
        {d.draft.attachments.map((a, i) => <code key={i}>{a.label}</code>)}
        <button type='button' className='link' onClick={() => d.openModal('attach')}>
          <Paperclip />
          {tr('Прикрепить файл', 'Attach file')}
        </button>
        {(!!d.draft.text || d.draft.attachments.some((a) => !a.image)) && (
          <button
            type='button'
            className='link'
            onClick={() => d.openModal('preview')}
          >
            <Eye />
            {tr('Что будет отправлено', 'Preview request')}
          </button>
        )}
      </section>
    </div>
  )
}
