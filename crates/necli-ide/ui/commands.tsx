import { type ReactNode, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Channel, invoke } from '@tauri-apps/api/core'
import { Pin, PinOff } from 'lucide-react'
import { type Props, Prose } from './common.tsx'
import type { Desk } from './state.ts'
import { useTr } from './locale.ts'
import type { Decision } from './types.ts'

type Row = {
  label: string
  hint: string
  value: string
  separator: boolean
  model?: { input: string; output: string; context: string; pinned: boolean }
}
type Choice = {
  filter?: string
  title: string
  subtitle: string
  items: Row[]
  selected: number
  search: boolean
  checked: number[]
  checkable: number
  status: string
  facts: string[]
}
type Input = { label: string; initial: string; error?: string; password: boolean; multiline: boolean }
type Query =
  | { kind: 'choice'; id: string; data: Choice }
  | { kind: 'input'; id: string; data: Input }
  | Extract<Decision, { kind: 'permission' }>
type Update = Query | { kind: 'notice' | 'status'; text: string } | {
  kind: 'language'
  language: string
} | {
  kind: 'replace'
  items: Row[]
  title: string
  subtitle: string
  remap: (number | null)[]
}
type Result = {
  selected?: boolean
  reflect?: boolean
  reload?: boolean
}
export type CommandState = {
  action: string
  label: string
  busy: boolean
  messages: string[]
  error?: string
  status?: string
  query?: Query
  answering?: string
}
export async function executeAction(d: Desk, action: string, label: string) {
  if (d.commandView || d.loading) return
  d.openModal(null)
  if (action === 'keybinds') {
    d.commandView = { action, label, busy: false, messages: [] }
    d.redraw()
    return
  }
  if (d.busy) return d.fail(d.tr('Сначала завершите текущий ход', 'Finish the current turn first'))
  if (!await d.trust()) return
  const view: CommandState = { action, label, busy: true, messages: [] }
  d.commandView = view
  d.redraw()
  const output = new Channel<Update>()
  output.onmessage = (e) => {
    if (d.commandView !== view) return
    if (e.kind === 'input' || e.kind === 'choice' || e.kind === 'permission') {
      view.query = e
      view.answering = undefined
    } else if (e.kind === 'language') {
      if (d.catalogue) d.catalogue = { ...d.catalogue, language: e.language }
    } else if (e.kind === 'notice') { if (e.text.trim()) view.messages.push(e.text) }
    else if (e.kind === 'status') view.status = e.text
    else if (e.kind === 'replace' && view.query?.kind === 'choice') {
      const data = view.query.data
      data.items = e.items
      data.title = e.title || data.title
      data.subtitle = e.subtitle || data.subtitle
      data.selected = e.remap[data.selected] ?? data.selected
    }
    d.refresh()
  }
  let result: Result | undefined
  try {
    result = await invoke<Result>('profile_action', {
      action,
      session: d.session?.id ?? null,
      provider: d.provider,
      model: d.model,
      output,
    })
  } catch (e) {
    view.error = String(e)
  } finally {
    view.query = undefined
    view.busy = false
    view.status = ''
    if (!view.messages.length && !view.error) d.commandView = undefined
    const previous = d.catalogue
    await d.loadModels(result?.selected)
    if (
      action === 'ui' && d.catalogue?.variant && (
        previous?.variant !== d.catalogue.variant ||
        JSON.stringify(previous.colors) !== JSON.stringify(d.catalogue.colors)
      )
    ) {
      d.theme = d.catalogue.variant
      localStorage.setItem('theme', d.theme)
      localStorage.setItem('profile-colors', 'true')
      d.profileColors = true
    }
    if (d.services || ['lsp', 'mcp', 'plugin'].includes(action)) {
      await d.loadTools()
    }
    d.redraw()
  }
  if (!result) return
  if (result.reload) await d.switchSession(d.session?.id)
  if (result.reflect) {
    if (!d.model) return d.fail(d.tr('Выберите модель', 'Choose a model'))
    d.showChat()
    await d.start({
      mode: d.mode,
      provider: d.provider,
      model: d.model,
      prompt: label,
      reflect: result.reflect,
      images: [],
    })
  }
}
function InputBox({ data, answer }: { data: Input; answer: (value: unknown) => void }) {
  const tr = useTr()
  const [text, set] = useState(data.initial)
  return (
    <form
      className='stack'
      onSubmit={(e) => {
        e.preventDefault()
        answer(text)
      }}
    >
      <label htmlFor='command-text'>{data.label}</label>
      {data.multiline
        ? (
          <textarea
            id='command-text'
            autoFocus
            rows={18}
            spellCheck={false}
            value={text}
            onChange={(e) => set(e.target.value)}
          />
        )
        : (
          <input
            id='command-text'
            autoFocus
            autoComplete='off'
            spellCheck={false}
            type={data.password ? 'password' : 'text'}
            value={text}
            onChange={(e) => set(e.target.value)}
          />
        )}
      {!!data.error && <span className='error' role='alert'>{data.error}</span>}
      <div className='row'>
        <button className='primary' type='submit'>
          {data.multiline ? tr('Сохранить', 'Save') : tr('Готово', 'Done')}
        </button>
        <button type='button' onClick={() => answer(null)}>{tr('Отмена', 'Cancel')}</button>
      </div>
    </form>
  )
}
function List({ data, answer }: { data: Choice; answer: (value: unknown) => void }) {
  const tr = useTr()
  const [text, set] = useState(data.filter ?? ''),
    [cursor, select] = useState(data.selected),
    [checked, mark] = useState(data.checked)
  const list = useRef<HTMLDivElement>(null)
  const searchable = data.search || data.items.length > 9
  useLayoutEffect(() => {
    if (!searchable) list.current?.focus()
  }, [searchable])
  const words = text.toLowerCase().split(/\s+/).filter(Boolean)
  const entries = data.items.map((row, index) => ({ ...row, index })).filter((row) => {
    if (!words.length) return true
    const name = `${row.label} ${row.hint} ${row.value}`.toLowerCase()
    return !row.separator && words.every((word) => name.includes(word))
  })
  const ids = entries.filter((e) => !e.separator).map((e) => e.index)
  const active = ids.includes(cursor) ? cursor : ids[0]
  useLayoutEffect(() => {
    list.current?.querySelector('[data-active=true]')?.scrollIntoView({ block: 'nearest' })
  }, [active, text])
  useEffect(() => {
    select(data.selected)
  }, [data.items])
  const highlight = (index: number) => {
    data.selected = index
    select(index)
  }
  const toggle = (id: number) =>
    mark(checked.includes(id) ? checked.filter((n) => n !== id) : [...checked, id])
  const choose = (index: number) => answer({ index, checked })
  const pin = (index: number) => answer({ index, pin: true, filter: text })
  return (
    <div
      className='stack'
      onKeyDown={(e) => {
        if (e.nativeEvent.isComposing || active === undefined) return
        if ((e.ctrlKey || e.metaKey) && e.code === 'KeyP' && data.items[active].model) {
          e.preventDefault()
          pin(active)
          return
        }
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          e.preventDefault()
          if (!(e.target instanceof HTMLInputElement) || e.target.type === 'checkbox') {
            list.current?.focus()
          }
          highlight(
            ids[(ids.indexOf(active) + (e.key === 'ArrowDown' ? 1 : -1) + ids.length) % ids.length],
          )
        }
        if (e.key === 'Enter' && !(e.target instanceof HTMLButtonElement)) {
          e.preventDefault()
          choose(active)
        }
        if (
          e.key === ' ' && active < data.checkable &&
          !(e.target instanceof HTMLInputElement)
        ) {
          e.preventDefault()
          toggle(active)
        }
      }}
    >
      <h3>{data.title}</h3>
      {data.subtitle && <small>{data.subtitle}</small>}
      {data.status && <b>{data.status}</b>}
      {data.facts.map((f, i) => <small key={i}>{f}</small>)}
      {searchable && (
        <input
          autoFocus
          aria-label={tr('Поиск', 'Search')}
          placeholder={tr('Поиск…', 'Search…')}
          value={text}
          onChange={(e) => set(e.target.value)}
        />
      )}
      <div
        ref={list}
        role='list'
        aria-label={data.title}
        className='scroll command-list'
        tabIndex={0}
      >
        {entries.map(({ label, hint, value, separator, index, model }) =>
          separator ? <hr key={index} /> : (
            <div
              key={index}
              className='row'
              role='listitem'
              data-active={index === active}
              onMouseMove={() => highlight(index)}
            >
              {index < data.checkable && (
                <input
                  type='checkbox'
                  checked={checked.includes(index)}
                  aria-label={label}
                  onChange={() => toggle(index)}
                />
              )}
              <button
                className='flat grow'
                type='button'
                aria-current={index === active}
                onFocus={() => highlight(index)}
                onClick={() => choose(index)}
              >
                <span>{label}{hint && hint !== label && <small>· {hint}</small>}</span>
                {model
                  ? (
                    <small>
                      {value !== label && `${value} · `}
                      {tr('Вход', 'Input')} {model.input} · {tr('Выход', 'Output')} {model.output} ·{' '}
                      {tr('Контекст', 'Context')} {model.context}
                    </small>
                  )
                  : value && value !== label && <small>{value}</small>}
              </button>
              {model && (
                <button
                  className='flat'
                  type='button'
                  aria-label={(model.pinned ? tr('Открепить', 'Unpin') : tr('Закрепить', 'Pin')) + ' ' +
                    label}
                  title={(model.pinned ? tr('Открепить', 'Unpin') : tr('Закрепить', 'Pin')) +
                    ' (Ctrl+P)'}
                  onFocus={() => highlight(index)}
                  onClick={() => pin(index)}
                >
                  {model.pinned ? <PinOff /> : <Pin />}
                </button>
              )}
            </div>
          )
        )}
        {!ids.length && <small>{tr('Ничего не найдено', 'No results')}</small>}
      </div>
      <small>
        {tr('↑ ↓ выбор · Enter открыть', '↑ ↓ select · Enter open')}
        {data.checkable > 0 && tr(' · Пробел отметить', ' · Space toggle')}
        {tr(' · Esc назад', ' · Esc back')}
      </small>
    </div>
  )
}
export function CommandWindow({ d, keys, permission }: {
  d: Desk
  keys: readonly (readonly [string, string])[]
  permission: (
    q: Extract<Decision, { kind: 'permission' }>,
    answer: (value: unknown) => Promise<void>,
  ) => ReactNode
}) {
  const ref = useRef<HTMLDialogElement>(null), view = d.commandView!, q = view.query
  useLayoutEffect(() => {
    const el = ref.current!
    el.showModal()
    return () => el.close()
  }, [])
  const answer = async (value: unknown) => {
    if (!q || view.answering === q.id) return
    view.answering = q.id
    view.error = ''
    d.refresh()
    try {
      await invoke('respond', { id: q.id, answer: value })
      if (view.query === q) {
        view.query = undefined
        d.refresh()
      }
    } catch (e) {
      view.answering = undefined
      view.error = String(e)
      d.refresh()
    }
  }
  const close = () => {
    if (q) return answer(null)
    if (view.busy) return invoke('stop', { force: true }).catch(d.fail)
    d.commandView = undefined
    d.redraw()
  }
  return (
    <dialog
      ref={ref}
      className='command-window'
      onCancel={(e) => {
        e.preventDefault()
        close()
      }}
    >
      <header className='row'>
        <strong className='grow'>{view.label}</strong>
        <button type='button' onClick={close}>
          {q ? d.tr('Назад', 'Back') : view.busy ? d.tr('Остановить', 'Stop') : d.tr('Закрыть', 'Close')}
        </button>
      </header>
      <div className='stack scroll'>
        {view.action === 'keybinds' && (
          <>
            <h3>{d.tr('Сочетания IDE', 'IDE shortcuts')}</h3>
            {keys.map(([name, original]) => (
              <label className='row' key={original}>
                <span className='grow'>{name}</span>
                <input
                  aria-label={name}
                  value={d.shortcuts[original] ?? original}
                  readOnly
                  onKeyDown={(e) => {
                    if (e.key === 'Tab' || e.key === 'Escape') return
                    e.preventDefault()
                    if (e.key === 'Backspace') return d.bindKey(original, '', keys)
                    if (e.ctrlKey || e.metaKey || e.altKey || /^F\d+$/.test(e.key)) {
                      if (!['Control', 'Meta', 'Shift', 'Alt'].includes(e.key)) {
                        d.bindKey(original, keyString(e.nativeEvent), keys)
                      }
                    }
                  }}
                />
              </label>
            ))}
            <button
              type='button'
              onClick={() => d.bindKey('', '', keys)}
            >
              {d.tr('Сбросить сочетания', 'Reset shortcuts')}
            </button>
          </>
        )}
        {view.messages.length > 0 && (
          <div className='command-messages scroll'>
            {view.messages.map((text, i) => <Prose key={i} text={text} />)}
          </div>
        )}
        {view.error && <span role='alert' className='error'>{view.error}</span>}
        {view.busy && !q && <p role='status'>{view.status || d.tr('Выполнение…', 'Running…')}</p>}
        {q?.kind === 'permission'
          ? permission(q, answer)
          : q?.kind === 'input'
          ? <InputBox key={q.id} data={q.data} answer={answer} />
          : q && <List key={q.id} data={q.data} answer={answer} />}
      </div>
    </dialog>
  )
}
export function keyString(e: KeyboardEvent) {
  return [
    e.ctrlKey || e.metaKey ? 'Ctrl' : '',
    e.shiftKey ? 'Shift' : '',
    e.altKey ? 'Alt' : '',
    e.code === 'Backquote'
      ? '`'
      : e.code === 'Comma'
      ? ','
      : e.code.startsWith('Key')
      ? e.code.slice(-1)
      : e.key.length === 1
      ? e.key.toUpperCase()
      : e.key,
  ].filter(Boolean).join(' ')
}
