import type { ReactNode } from 'react'
import type { VisualNode } from './visual.ts'

import { useTr } from './locale.ts'
import { Patch } from './diff.tsx'

function tree(items: unknown[]): ReactNode {
  return (
    <ul className='visual-list'>
      {items.map((entry, i) => (
        <li key={i}>{Array.isArray(entry) ? <>{entry[0]}{tree(entry[1])}</> : String(entry)}</li>
      ))}
    </ul>
  )
}

function chart(p: VisualNode['props']) {
  const values = p.values as (number | number[])[]
  const labels = p.labels as string[] | undefined
  const kind = p.type ?? 'bar'
  if (kind === 'bar' || kind === 'stacked-bar' || kind === 'histogram') {
    let rows = values.map((v) => Array.isArray(v) ? v : [v])
    let names = labels
    if (kind === 'histogram') {
      const numbers = values as number[]
      const from = Math.min(...numbers), to = Math.max(...numbers)
      const count = from === to ? 1 : Math.min(64, Number(p.bins ?? Math.ceil(Math.sqrt(rows.length))))
      const size = (to - from) / count || 1
      rows = Array.from({ length: count }, () => [0])
      for (const n of numbers) rows[Math.min(count - 1, Math.floor((n - from) / size))][0]++
      names = rows.map((_, i) =>
        `${+(from + size * i).toPrecision(4)}…${+Math.min(to, from + size * (i + 1)).toPrecision(4)}`
      )
    }
    const max = Math.max(...rows.map((row) => row.reduce((a, b) => a + b, 0))) || 1
    return (
      <div className='visual-bars'>
        {rows.map((row, i) => (
          <div key={i} className='visual-bar-row'>
            <small>{names?.[i]} {row.join(' + ')}</small>
            <div className='visual-track'>
              {row.map((v, j) => (
                <span
                  key={j}
                  className='visual-segment'
                  title={String(v)}
                  style={{ width: `${v / max * 100}%` }}
                />
              ))}
            </div>
          </div>
        ))}
      </div>
    )
  }
  const numbers = values as number[], min = Math.min(...numbers), max = Math.max(...numbers)
  const points = numbers.map((
    n,
    i,
  ) => [
    numbers.length > 1 ? 8 + i * 384 / (numbers.length - 1) : 200,
    max === min ? 60 : 110 - (n - min) / (max - min) * 100,
  ])
  const path = points.map(([x, y]) => `${x},${y}`).join(' ')
  return (
    <>
      <svg viewBox='0 0 400 120' role='img' aria-label={String(kind)}>
        {kind === 'area' && (
          <polygon points={`8,114 ${path} 392,114`} fill='currentColor' opacity='.18' />
        )}
        {kind !== 'scatter' && (
          <polyline points={path} fill='none' stroke='currentColor' strokeWidth='2' />
        )}
        {points.map(([x, y], i) => (
          <circle key={i} cx={x} cy={y} r='3' fill='currentColor'>
            <title>{labels?.[i] ?? i + 1}: {numbers[i]}</title>
          </circle>
        ))}
      </svg>
      <small>
        {labels?.[0]} {numbers[0]} → {labels?.at(-1)} {numbers.at(-1)} · min {min} · max {max}
      </small>
    </>
  )
}

function TestReport({ p }: { p: VisualNode['props'] }) {
  const tr = useTr()
  return (
    <div className='visual-card'>
      <span className='accent'>{tr('Пройдено', 'Passed')}: {Number(p.passed ?? 0)}</span> ·{' '}
      <span className={p.failed ? 'error' : ''}>{tr('Ошибок', 'Failed')}: {Number(p.failed ?? 0)}</span>
      {' '}
      · {tr('Пропущено', 'Skipped')}: {Number(p.skipped ?? 0)}
      {(p.failures as string[] | undefined)?.map((f, i) => <div key={i}>{f}</div>)}
    </div>
  )
}

function content({ name, props: p, children, text }: VisualNode): ReactNode {
  const nodes = children.map(render)
  const items = p.items as unknown[][]
  switch (name) {
    case 'Grid':
      return (
        <div
          className='visual-group'
          style={{ gridTemplateColumns: `repeat(${Math.min(8, Number(p.columns ?? 2))},minmax(0,1fr))` }}
        >
          {nodes}
        </div>
      )
    case 'Row':
    case 'Comparison':
      return <div className='visual-row'>{nodes}</div>
    case 'Column':
    case 'Card':
      return <div className={`visual-group ${name === 'Card' ? 'visual-card' : ''}`}>{nodes}</div>
    case 'Divider':
      return <hr />
    case 'Spacer':
      return <div className='visual-spacer' />
    case 'KeyValue':
    case 'Stat':
    case 'Metric':
      return (
        <div className='visual-metric'>
          <small>{String(p.label)}</small>
          <div>
            <b>{String(p.value)}</b> <span className='visual-tone'>{String(p.delta ?? '')}</span>
          </div>
        </div>
      )
    case 'TestReport':
      return <TestReport p={p} />
    case 'Progress':
      return (
        <>
          {String(p.label ?? '')} {Number(p.value)} / {Number(p.max ?? 100)}
          <progress value={Number(p.value)} max={Number(p.max ?? 100)} />
        </>
      )
    case 'Chart':
    case 'BarChart':
      return chart(p)
    case 'Tree':
      return tree(items)
    case 'Matrix':
      return (
        <div className='visual-scroll'>
          <table>
            <tbody>
              {(p.rows as unknown[][]).map((row, i) => (
                <tr key={i}>{row.map((v, j) => <td key={j}>{String(v)}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>
      )
    case 'Checklist':
    case 'Timeline':
      return items.map(([a, b], i) => (
        <div key={i}>
          <b>{name === 'Checklist' ? a ? '✓' : '□' : String(a)}</b> {String(b)}
        </div>
      ))
    case 'Sequence':
    case 'Flowchart':
      return (p.edges as string[][]).map(([a, b, msg], i) => (
        <div key={i}>
          <span className='visual-edge'>{a}</span>
          <span>→</span>
          <span className='visual-edge'>{b}</span> {msg}
        </div>
      ))
    case 'Gantt': {
      const max = Math.max(...items.map((r) => Number(r[2])))
      return items.map(([task, from, to], i) => (
        <div key={i}>
          {String(task)} · {Number(from)}–{Number(to)}
          <div className='visual-track'>
            <span
              className='visual-segment'
              style={{
                marginLeft: `${Number(from) / max * 100}%`,
                width: `${(Number(to) - Number(from)) / max * 100}%`,
              }}
            />
          </div>
        </div>
      ))
    }
    case 'Title':
      return <strong>{text}</strong>
    case 'Caption':
      return <small>{text}</small>
    case 'Highlight':
      return <mark>{text}</mark>
    case 'Kbd':
      return <kbd>{text || String(p.keys ?? '')}</kbd>
    case 'Diff':
      return <Patch text={text} />
    case 'Code':
    case 'Math':
    case 'Log':
      return <pre>{text}</pre>
    case 'Quote':
      return <blockquote>{text}</blockquote>
    case 'Status':
    case 'Badge':
      return <span className='visual-badge visual-tone'>{text}</span>
    case 'Alert':
    case 'Callout':
      return <div className='visual-callout visual-tone'>{text}</div>
    case 'Icon':
      return String(p.name)
    default:
      return text
  }
}
function render(node: VisualNode, i: number) {
  return (
    <div key={i} className='visual-node' data-tone={node.props.type}>
      {!!node.props.title && <strong className='visual-heading'>{String(node.props.title)}</strong>}
      {content(node)}
    </div>
  )
}
export function Visual({ nodes }: { nodes: VisualNode[] }) {
  return <div className='response-visual'>{nodes.map(render)}</div>
}
