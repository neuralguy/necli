import { memo, type ReactNode, useLayoutEffect, useRef } from 'react'
import {
  File,
  FileCode2,
  FileImage,
  FileSliders,
  FileSpreadsheet,
  FileText,
  Layers,
  LockKeyhole,
  type LucideIcon,
  X,
} from 'lucide-react'
import { ResponseMarkdown } from './response.tsx'
import { type Desk, sizes } from './state.ts'

export type Props = { d: Desk }
export function IconButton(
  { icon: Icon, label, active, onClick, disabled }: {
    icon: LucideIcon
    label: string
    active?: boolean
    onClick: () => void
    disabled?: boolean
  },
) {
  return (
    <button
      type='button'
      title={label}
      aria-label={label}
      aria-pressed={active}
      className={'icon ' + (active ? 'active' : '')}
      disabled={disabled}
      onClick={onClick}
    >
      <Icon />
    </button>
  )
}
export function FileIcon({ path }: { path: string }) {
  const ext = path.split('.').pop()?.toLowerCase() || ''
  const Icon = ['xlsx', 'xls', 'csv'].includes(ext)
    ? FileSpreadsheet
    : ['md', 'txt', 'docx', 'pdf'].includes(ext)
    ? FileText
    : ['html', 'tsx', 'py', 'ts', 'js', 'rs', 'go', 'css'].includes(ext)
    ? FileCode2
    : ['json', 'toml', 'yaml'].includes(ext)
    ? FileSliders
    : ['png', 'webp', 'jpg', 'svg', 'gif', 'jpeg'].includes(ext)
    ? FileImage
    : ['pptx', 'ipynb'].includes(ext)
    ? Layers
    : File
  return <Icon className={`file-icon ext-${ext}`} />
}
export function Trust({ d }: Props) {
  return (
    <div className='empty'>
      <LockKeyhole />
      <h3>{d.tr('Git требует доверия к папке', 'Git requires a trusted folder')}</h3>
      <p>
        {d.tr(
          `Разрешите запуск команд в проекте «${d.project?.name}», чтобы просматривать изменения и создавать коммиты.`,
          `Allow commands in “${d.project?.name}” to view changes and create commits.`,
        )}
      </p>
      <button type='button' className='primary' onClick={() => d.trust().catch(d.fail)}>
        {d.tr('Доверять проекту', 'Trust project')}
      </button>
    </div>
  )
}
export const Prose = memo(function Prose({ text }: { text: string }) {
  return (
    <div className='prose'>
      <ResponseMarkdown text={text} />
    </div>
  )
})
export function Dialog(
  { d, title, children, wide = false }: Props & { title: string; children: ReactNode; wide?: boolean },
) {
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    dialog.querySelector('input')?.focus()
    return () => dialog.close()
  }, [])
  return (
    <dialog
      ref={ref}
      aria-label={title}
      className={wide ? 'wide' : ''}
      onCancel={() => d.openModal(null)}
      onMouseDown={(e) => {
        if (e.target === ref.current) d.openModal(null)
      }}
    >
      <div>
        <header className='bar'>
          <h3>{title}</h3>
          <span className='grow' />
          <IconButton icon={X} label={d.tr('Закрыть', 'Close')} onClick={() => d.openModal(null)} />
        </header>
        <div className='dialog-body stack'>
          {children}
          {d.notice && (
            <button
              type='button'
              className='error wrap'
              onClick={() => {
                d.notice = ''
                d.refresh()
              }}
            >
              {d.notice}
              <X />
            </button>
          )}
        </div>
      </div>
    </dialog>
  )
}
export function Resize({ d, axis }: Props & { axis: 'left' | 'right' | 'height' }) {
  const vertical = axis === 'height'
  const adjust = (value: number) => {
    d[axis] = Math.min(
      vertical ? innerHeight * .55 : innerWidth * (axis === 'left' ? .26 : .33),
      Math.max(axis === 'left' ? 202 : vertical ? 160 : 310, value),
    )
    d.persist()
  }
  return (
    <div
      className={'splitter ' + axis}
      role='separator'
      aria-label={d.tr('Размер панели', 'Resize panel')}
      aria-orientation={vertical ? 'horizontal' : 'vertical'}
      tabIndex={0}
      onDoubleClick={() => adjust(sizes[axis])}
      onKeyDown={(e) => {
        if (e.key.startsWith('Arrow')) {
          adjust(
            d[axis] +
              (['ArrowRight', 'ArrowDown'].includes(e.key) ? 1 : -1) * (axis === 'left' ? 12 : -12),
          )
        }
      }}
      onPointerDown={(e) => {
        e.preventDefault()
        const node = e.currentTarget, parent = node.parentElement!
        const initial = vertical ? parent.offsetHeight : parent.offsetWidth
        node.setPointerCapture(e.pointerId)
        node.onpointermove = (ev) =>
          adjust(
            initial + (vertical
              ? e.clientY - ev.clientY
              : axis === 'left'
              ? ev.clientX - e.clientX
              : e.clientX - ev.clientX),
          )
        node.onlostpointercapture = () => {
          node.onpointermove = null
        }
      }}
    />
  )
}
