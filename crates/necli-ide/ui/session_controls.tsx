import { useState } from 'react'
import { Pencil, Pin, PinOff, Trash2 } from 'lucide-react'
import { IconButton, type Props } from './common.tsx'
import type { SessionInfo } from './types.ts'

export function SessionControls(
  { d, session: s, foreign }: Props & { session: SessionInfo; foreign?: boolean },
) {
  const [action, edit] = useState<'rename' | 'delete'>(), [title, set] = useState(s.title)
  const locked = d.busy || d.loading
  if (action) {
    return (
      <form
        className='stack'
        onSubmit={async (e) => {
          e.preventDefault()
          await d.sessionAction(s, action, title)
          edit(undefined)
        }}
        onKeyDown={(e) => {
          if (e.key === 'Escape') edit(undefined)
        }}
      >
        {action === 'rename'
          ? (
            <input
              aria-label={d.tr('Название сессии', 'Session name')}
              autoFocus
              required
              value={title}
              onChange={(e) => set(e.target.value)}
            />
          )
          : (
            <span>
              {d.tr(`Удалить «${s.title}» вместе с историей?`, `Delete “${s.title}” and its history?`)}
            </span>
          )}
        <div className='row'>
          <button
            type='submit'
            disabled={locked || action === 'rename' && !title.trim()}
            className={action === 'delete' ? 'danger' : 'primary'}
          >
            {action === 'delete' ? d.tr('Удалить', 'Delete') : d.tr('Сохранить', 'Save')}
          </button>
          <button type='button' onClick={() => edit(undefined)}>{d.tr('Отмена', 'Cancel')}</button>
        </div>
      </form>
    )
  }
  return (
    <div className='row session-actions'>
      <IconButton
        icon={s.pinned ? PinOff : Pin}
        label={s.pinned ? d.tr('Открепить', 'Unpin') : d.tr('Закрепить', 'Pin')}
        disabled={locked}
        onClick={() => d.sessionAction(s, 'pin')}
      />
      {!foreign && (
        <>
          <IconButton
            icon={Pencil}
            label={d.tr('Переименовать', 'Rename')}
            disabled={locked}
            onClick={() => {
              set(s.title)
              edit('rename')
            }}
          />
          <IconButton
            icon={Trash2}
            label={d.tr('Удалить сессию', 'Delete session')}
            disabled={locked}
            onClick={() => edit('delete')}
          />
        </>
      )}
    </div>
  )
}
