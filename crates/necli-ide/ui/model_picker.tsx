import { useLayoutEffect, useRef, useState } from 'react'
import { Check, ChevronDown, ChevronRight, Pin, PinOff, Search, Settings2 } from 'lucide-react'
import { IconButton, type Props } from './common.tsx'
import { Popup } from './select.tsx'
import type { Catalogue } from './types.ts'

type Provider = Catalogue['providers'][number]

function ModelList({ d, anchor, close }: Props & { anchor: HTMLButtonElement; close: () => void }) {
  const { tr } = d
  const { providers, pinnedModels } = d.catalogue!
  const search = useRef<HTMLInputElement>(null)
  const list = useRef<HTMLDivElement>(null)
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState([d.provider])
  const words = query.toLowerCase().trim().split(/\s+/).filter(Boolean)
  const groups = providers.map((p) => ({
    provider: p,
    models: p.models.filter((m) => {
      const text = `${p.id} ${p.name} ${m.model_id} ${m.display_name}`.toLowerCase()
      return words.every((word) => text.includes(word))
    }),
  })).filter((g) => g.models.length)
  useLayoutEffect(() => search.current!.focus(), [])

  function row(p: Provider, m: Provider['models'][number], shortcut = false) {
    const id = m.model_id, label = m.display_name || id
    const title = `${p.id} / ${id}`
    const selected = p.id === d.provider && id === d.model
    const pinned = pinnedModels.some(([provider, model]) => provider === p.id && model === id)
    return (
      <div className='row model-row' key={JSON.stringify([p.id, id])}>
        <button
          type='button'
          className='flat grow'
          aria-current={selected}
          title={title}
          onClick={() => {
            d.provider = p.id
            d.model = id
            close()
            d.redraw()
            document.getElementById('prompt')?.focus()
          }}
        >
          <span className='ellipsis grow'>
            {label}
            {shortcut && <small>{` · ${p.id}`}</small>}
          </span>
          {m.context_window > 0 && <small>{d.pretty(m.context_window)}</small>}
          {selected && <Check />}
        </button>
        <IconButton
          icon={pinned ? PinOff : Pin}
          label={`${pinned ? tr('Открепить', 'Unpin') : tr('Закрепить', 'Pin')} ${title} (Ctrl+P)`}
          active={pinned}
          disabled={d.busy || !!d.configuring}
          onClick={() => d.configure('model_pin', [p.id, id])}
        />
      </div>
    )
  }
  const pins = words.length ? [] : pinnedModels.flatMap(([provider, model]) => {
    const p = providers.find((p) => p.id === provider)
    const m = p?.models.find((m) => m.model_id === model)
    return p && m ? [row(p, m, true)] : []
  })
  const placeholder = tr('Поиск по провайдерам и моделям', 'Search providers and models')
  return (
    <Popup anchor={anchor} close={close} className='model-popup' role='dialog'>
      <div
        className='model-browser'
        onKeyDown={(e) => {
          if (e.nativeEvent.isComposing) return
          const target = e.target as HTMLElement
          const current = target === search.current
            ? e.currentTarget.querySelector('.model-row')
            : target.closest('.model-row')
          if (e.ctrlKey && e.code === 'KeyP') {
            e.preventDefault()
            current?.querySelector<HTMLButtonElement>('.icon')?.click()
          } else if (e.key === 'Enter' && target === search.current) {
            e.preventDefault()
            current?.querySelector<HTMLButtonElement>('.flat')?.click()
          } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault()
            const items = [...e.currentTarget.querySelectorAll<HTMLElement>('input, button.flat')]
            const i = items.indexOf(target.closest('.model-row')?.querySelector('.flat') || target)
            items[(i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length].focus()
          }
        }}
      >
        <div className='row model-search'>
          <Search />
          <input
            ref={search}
            type='search'
            className='grow'
            value={query}
            placeholder={placeholder}
            aria-label={placeholder}
            onChange={(e) => {
              const value = e.target.value
              setQuery(value)
              setOpen(value.trim() ? providers.map((p) => p.id) : [d.provider])
              list.current!.scrollTop = 0
            }}
          />
        </div>
        <div className='scroll grow' ref={list}>
          {!!pins.length && (
            <section>
              <b className='row'>
                <Pin />
                {tr('Закреплённые', 'Pinned')}
              </b>
              {pins}
            </section>
          )}
          {groups.map(({ provider: p, models }) => {
            const expanded = open.includes(p.id)
            return (
              <section key={p.id}>
                <button
                  type='button'
                  className='flat provider-toggle'
                  aria-expanded={expanded}
                  title={p.id}
                  onClick={() => setOpen(expanded ? open.filter((id) => id !== p.id) : [...open, p.id])}
                >
                  <ChevronRight />
                  <b className='ellipsis grow'>{p.name || p.id}</b>
                  {p.id === d.provider && <Check />}
                  <small>{models.length}</small>
                </button>
                {expanded && models.map((m) => row(p, m))}
              </section>
            )
          })}
          {!groups.length && <p className='muted pad'>{tr('Модели не найдены', 'No models found')}</p>}
        </div>
        <button
          type='button'
          className='flat'
          onClick={() => {
            close()
            d.openSettings('models')
          }}
        >
          <Settings2 />
          {tr('Настроить провайдеров', 'Configure providers')}
        </button>
      </div>
    </Popup>
  )
}

export function ModelPicker({ d }: Props) {
  const [anchor, setAnchor] = useState<HTMLButtonElement | null>(null)
  const provider = d.catalogue!.providers.find((p) => p.id === d.provider)
  const model = provider?.models.find((m) => m.model_id === d.model)
  const label = d.tr('Выбрать модель', 'Select model')
  return (
    <>
      <button
        type='button'
        className='flat model'
        title={d.model ? `${d.provider} / ${d.model}` : label}
        aria-haspopup='dialog'
        aria-expanded={!!anchor}
        onClick={(e) => setAnchor(anchor ? null : e.currentTarget)}
      >
        <span className='ellipsis'>{model?.display_name || d.model || label}</span>
        <ChevronDown />
      </button>
      {anchor && <ModelList d={d} anchor={anchor} close={() => setAnchor(null)} />}
    </>
  )
}
