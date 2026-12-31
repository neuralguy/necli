import { type ReactNode, useId, useLayoutEffect, useRef, useState } from 'react'
import { Check, ChevronDown } from 'lucide-react'

export function Popup({ anchor, point, close, children, className = '', id, role }: {
  anchor: HTMLElement
  point?: { x: number; y: number }
  close: () => void
  children: ReactNode
  className?: string
  id?: string
  role?: string
}) {
  const ref = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const popup = ref.current!
    popup.showPopover()
    const place = () => {
      const rect = point ? new DOMRect(point.x, point.y) : anchor.getBoundingClientRect()
      const above = rect.top - 12, below = innerHeight - rect.bottom - 12
      const up = below < popup.scrollHeight && above > below
      Object.assign(popup.style, {
        minWidth: `${rect.width}px`,
        maxHeight: `min(360px, ${up ? above : below}px)`,
        top: up ? 'auto' : `${rect.bottom + 5}px`,
        bottom: up ? `${innerHeight - rect.top + 5}px` : 'auto',
      })
      popup.style.left = `${Math.max(7, Math.min(rect.left, innerWidth - popup.offsetWidth - 7))}px`
    }
    place()
    if (role === 'menu') popup.querySelector<HTMLButtonElement>('button')?.focus()
    addEventListener('resize', place)
    addEventListener('scroll', place, true)
    const dismiss = (e: Event) => {
      const node = e.target as Node
      if (!popup.contains(node) && (point || !anchor.contains(node))) close()
    }
    document.addEventListener('pointerdown', dismiss, true)
    document.addEventListener('focusin', dismiss, true)
    return () => {
      removeEventListener('resize', place)
      removeEventListener('scroll', place, true)
      document.removeEventListener('pointerdown', dismiss, true)
      document.removeEventListener('focusin', dismiss, true)
      popup.hidePopover()
    }
  }, [anchor, point])
  return (
    <div
      ref={ref}
      popover='manual'
      role={role}
      id={id}
      className={'popup ' + className}
      onKeyDown={(e) => {
        if (role === 'menu' && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) {
          e.preventDefault()
          const items = [...e.currentTarget.querySelectorAll('button')]
          const index = items.indexOf(e.target as HTMLButtonElement)
          items[(index + (e.key === 'ArrowUp' ? -1 : 1) + items.length) % items.length]?.focus()
        }
        if (e.key === 'Escape') {
          e.preventDefault()
          e.stopPropagation()
          close()
          anchor.focus()
        }
      }}
    >
      {children}
    </div>
  )
}

type Choice = { value: string; label: string }
export function Select({ label, value, options, onChange, disabled, icon, className = '' }: {
  icon?: ReactNode
  label: string
  value: string
  options: Choice[]
  onChange: (value: string) => void
  disabled?: boolean
  className?: string
}) {
  const trigger = useRef<HTMLButtonElement>(null)
  const id = useId()
  const [cursor, set] = useState(-1)
  const selected = options.findIndex((o) => o.value === value)
  const caption = options[selected]?.label || value || label
  const active = options[cursor]
  const close = () => set(-1)
  const choose = (option: Choice) => {
    close()
    trigger.current?.focus()
    if (option.value !== value) onChange(option.value)
  }
  useLayoutEffect(() => {
    if (active) document.getElementById(`${id}-${cursor}`)?.scrollIntoView({ block: 'nearest' })
  }, [cursor, id])
  return (
    <>
      <button
        type='button'
        ref={trigger}
        role='combobox'
        aria-label={label}
        title={`${label}: ${caption}`}
        aria-expanded={!!active}
        aria-controls={active ? id : undefined}
        aria-activedescendant={active ? `${id}-${cursor}` : undefined}
        disabled={disabled || !options.length}
        className={'choice ' + className}
        onClick={() => set(active ? -1 : Math.max(0, selected))}
        onKeyDown={(e) => {
          if (e.altKey || e.ctrlKey || e.metaKey) return
          if (e.key === 'Tab') return close()
          if (e.key === 'Escape' && active) close()
          else if ((e.key === 'Enter' || e.key === ' ') && active) choose(active)
          else if (e.key === 'Home') set(0)
          else if (e.key === 'End') set(options.length - 1)
          else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
            set(
              active
                ? (cursor + options.length + (e.key === 'ArrowUp' ? -1 : 1)) % options.length
                : Math.max(0, selected),
            )
          } else if (e.key.length === 1 && e.key !== ' ') {
            const index = options.findIndex((o) => o.label.toLowerCase().startsWith(e.key.toLowerCase()))
            if (index >= 0) set(index)
          } else return
          e.preventDefault()
          e.stopPropagation()
        }}
      >
        {icon}
        <span className='ellipsis'>{caption}</span>
        <ChevronDown />
      </button>
      {active && (
        <Popup anchor={trigger.current!} close={close} id={id} role='listbox'>
          {options.map((o, i) => (
            <div
              role='option'
              key={o.value}
              id={`${id}-${i}`}
              className={'row' + (i === cursor ? ' current' : '')}
              aria-selected={value === o.value}
              onPointerMove={() => set(i)}
              onMouseDown={(e) => e.preventDefault()}
              onClick={(e) => {
                e.preventDefault()
                choose(o)
              }}
            >
              <span className='grow'>{o.label}</span>
              {value === o.value && <Check />}
            </div>
          ))}
        </Popup>
      )}
    </>
  )
}
