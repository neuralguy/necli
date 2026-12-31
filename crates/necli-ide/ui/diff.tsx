import { createContext, useContext, useMemo, useState } from 'react'
import { diffLines } from 'diff'
import { useTr } from './locale.ts'

export const SplitDiff = createContext(false)

type Block = { before: string[]; after: string[]; style?: string }

function patchBlocks(text: string, headers: boolean) {
  const blocks: Block[] = []
  const lines = text.replace(/\n$/, '').split('\n')
  let hunk = false
  for (const line of lines) {
    if (line.startsWith('diff ')) hunk = false
    if (line.startsWith('@@')) hunk = true
    const style = line.startsWith('@@')
      ? 'hunk'
      : headers && !hunk && /^(\+\+\+ |--- |diff |index )/.test(line)
      ? 'muted'
      : line.startsWith('-') || line.startsWith('+')
      ? undefined
      : 'same'
    let block = blocks.at(-1)
    if (!block || block.style !== style || (line.startsWith('-') && block.after.length)) {
      block = { before: [], after: [], style }
      blocks.push(block)
    }
    if (!style && line.startsWith('+')) block.after.push(line)
    else block.before.push(line)
  }
  return blocks
}

function BlockRows({ block, left, right }: { block: Block; left?: number; right?: number }) {
  const split = useContext(SplitDiff)
  const tr = useTr()
  const [expanded, setExpanded] = useState(false)
  const { before, after, style } = block
  const numbered = left !== undefined && right !== undefined
  const same = style === 'same'
  if (style && !same) return <div className={style}>{before.join('\n')}</div>
  const count = same
    ? before.length
    : split
    ? Math.max(before.length, after.length)
    : before.length + after.length
  const fold = numbered && same && count >= 20
  const limit = !expanded && numbered && !same && count > 2000
  const cell = (i: number, old: boolean, both = false) => {
    const line = (same || old ? before : after)[i]
    if (line === undefined) return <div />
    const prefix = !numbered || same ? '' : old ? '− ' : '+ '
    return (
      <div className={same ? 'same' : old ? 'removed' : 'added'}>
        {numbered && (old || both) && <span>{old || same ? left + i + 1 : ''}</span>}
        {numbered && (!old || both) && <span>{!old || same ? right + i + 1 : ''}</span>}
        <div>{prefix}{line}</div>
      </div>
    )
  }
  const row = (i: number) => (
    <div key={i} className='diff-line'>
      {split
        ? <>{cell(i, true)}{cell(i, false)}</>
        : i < before.length
        ? cell(i, true, true)
        : cell(i - before.length, false, true)}
    </div>
  )
  return (
    <>
      {Array.from({ length: fold ? 4 : limit ? 2000 : count }, (_, i) => row(i))}
      {(fold || limit) && (
        <button
          type='button'
          className='flat'
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
        >
          {fold ? tr('Без изменений', 'Unchanged') : tr('Показать ещё', 'Show more')} ·{' '}
          {count - (fold ? 8 : 2000)} {tr('строк', 'lines')}
        </button>
      )}
      {fold && expanded && Array.from({ length: count - 8 }, (_, i) => row(i + 4))}
      {fold && Array.from({ length: 4 }, (_, i) => row(count - 4 + i))}
    </>
  )
}

export function Patch({ text, headers = true }: { text: string; headers?: boolean }) {
  const blocks = useMemo(() => patchBlocks(text, headers), [text, headers])
  return (
    <div className='comparison'>
      {blocks.map((block, i) => <BlockRows block={block} key={i} />)}
    </div>
  )
}

export function Comparison({ a, b }: { a: string; b: string }) {
  const tr = useTr()
  const blocks = useMemo(() => {
    const chunks = diffLines(a, b, { timeout: 350, maxEditLength: 5000 })
    if (!chunks) return
    const blocks: Block[] = []
    for (const chunk of chunks) {
      const lines = chunk.value.replace(/\n$/, '').split('\n')
      const prev = blocks.at(-1)
      if (chunk.added && prev && !prev.style && !prev.after.length) prev.after = lines
      else if (chunk.added) blocks.push({ before: [], after: lines })
      else blocks.push({ before: lines, after: [], style: chunk.removed ? undefined : 'same' })
    }
    return blocks
  }, [a, b])
  if (!blocks) {
    return (
      <p className='pad'>
        {tr(
          'Слишком много изменений для построчного сравнения.',
          'Too many changes for a line-by-line comparison.',
        )}
      </p>
    )
  }
  let left = 0, right = 0
  return (
    <div className='comparison'>
      {blocks.map((block, i) => {
        const rows = <BlockRows key={i} block={block} left={left} right={right} />
        left += block.before.length
        right += block.style ? block.before.length : block.after.length
        return rows
      })}
    </div>
  )
}
