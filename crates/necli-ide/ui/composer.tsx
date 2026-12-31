import { type RefObject, useEffect, useRef, useState } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { Mic, Square } from 'lucide-react'
import { IconButton, type Props } from './common.tsx'
import type { Desk } from './state.ts'
import type { Translate } from './locale.ts'

export function completions(prefix: string, paths: string[], tr: Translate) {
  const match = prefix.match(/(?:^|\s)@([^\s@]*)$/)
  if (!match) return []
  const needle = match[1].toLowerCase(), items = new Set<string>()
  const rows = []
  if ('all'.startsWith(needle)) {
    rows.push({ value: '@all', label: '@all', hint: tr('Обзор проекта', 'Project overview') })
  }
  for (const path of paths) {
    const offset = path.toLowerCase().indexOf(needle)
    if (offset === -1) continue
    const slash = path.indexOf('/', offset + needle.length)
    const key = slash < 0 ? path : path.slice(0, slash + 1)
    if (items.has(key) || key.includes('"')) continue
    items.add(key)
    rows.push({
      value: /\s/.test(key) || key === 'all' ? `@"${key}"` : `@${key}`,
      label: key,
      hint: slash < 0 ? tr('Файл', 'File') : tr('Папка', 'Folder'),
    })
    if (rows.length >= 12) break
  }
  return rows
}

export function usePrompt(d: Desk, input: RefObject<HTMLTextAreaElement | null>) {
  const [{ caret }, move] = useState({ caret: -1 }), [cursor, select] = useState(0)
  const history = useRef<{ entries: string[]; index: number; session: string } | null>(null)
  const draft = d.draft
  const prefix = caret < 0 ? '' : draft.text.slice(0, caret)
  const rows = completions(prefix, d.files, d.tr)
  const active = cursor < rows.length ? cursor : 0
  const update = (text: string, caret: number) => {
    if (Boolean(draft.text) !== Boolean(text)) d.refresh()
    draft.text = text
    move({ caret })
    select(0)
  }
  const change = (text: string, position: number, suggest = false) => {
    const el = input.current!
    el.value = text
    el.focus()
    el.setSelectionRange(position, position)
    update(text, suggest ? position : -1)
  }
  const choose = (value: string) => {
    const start = prefix.lastIndexOf('@')
    const insert = value + (value.endsWith('/') ? '' : ' ')
    const text = prefix.slice(0, start) + insert + draft.text.slice(caret)
    change(text, start + insert.length, value.endsWith('/'))
  }
  const list = useRef<HTMLDivElement>(null)
  useEffect(() => {
    list.current?.children[active]?.scrollIntoView({ block: 'nearest' })
  }, [active, prefix])
  const suggestions = !!rows.length && (
    <div className='suggestions scroll' role='listbox' ref={list}>
      {rows.map((r, i) => (
        <button
          type='button'
          key={r.value}
          role='option'
          aria-selected={i === active}
          className='row flat'
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => choose(r.value)}
        >
          <code>{r.label}</code>
          <small className='ellipsis'>{r.hint}</small>
        </button>
      ))}
    </div>
  )
  const handlers = {
    onPaste: (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
      const files = Array.from(e.clipboardData.files).filter((f) => f.type.startsWith('image/'))
      if (!files.length) return
      e.preventDefault()
      for (const file of files) {
        if (
          file.size > 32 * 1024 * 1024 || !['image/png', 'image/jpeg', 'image/webp'].includes(file.type)
        ) {
          d.fail(
            d.tr('Поддерживаются PNG, JPEG, WebP до 32 МБ', 'Use a PNG, JPEG or WebP image up to 32 MB'),
          )
          continue
        }
        const reader = new FileReader()
        reader.onerror = () => d.fail(reader.error)
        reader.onload = () => {
          if (d.draft === draft) {
            d.attach({
              path: file.name,
              text: '',
              image: String(reader.result),
              label: `${file.name} · ${d.tr('буфер обмена', 'clipboard')}`,
            })
          }
        }
        reader.readAsDataURL(file)
      }
    },
    onChange: (e: React.ChangeEvent<HTMLTextAreaElement>) => {
      history.current = null
      update(e.target.value, e.target.selectionStart)
    },
    onKeyDown: (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
      if (e.nativeEvent.isComposing) return
      const el = e.currentTarget
      if (e.shiftKey || e.altKey) return
      const suggesting = rows.length > 0 && caret === el.selectionStart
      if (e.key === 'Enter' && (!suggesting || e.ctrlKey || e.metaKey)) {
        e.preventDefault()
        history.current = null
        move({ caret: -1 })
        d.send().catch(d.fail)
        return
      }
      if (e.ctrlKey || e.metaKey) return
      if (suggesting) {
        if (e.key === 'Escape') {
          e.preventDefault()
          move({ caret: -1 })
          return
        }
        if (e.key === 'Tab' || e.key === 'Enter') {
          e.preventDefault()
          choose(rows[active].value)
          return
        }
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          e.preventDefault()
          select((active + rows.length + (e.key === 'ArrowDown' ? 1 : -1)) % rows.length)
          return
        }
      }
      if (el.selectionStart !== el.selectionEnd) return
      const back = e.key === 'ArrowUp'
      if (!back && e.key !== 'ArrowDown') return
      if (
        back
          ? draft.text.slice(0, el.selectionStart).includes('\n')
          : draft.text.slice(el.selectionEnd).includes('\n')
      ) return
      if (!history.current || history.current.session !== d.sessionKey) {
        if (!back) return
        const entries = [
          ...d.old.flatMap((m) => m.role === 'user' ? [m.text] : []),
          ...d.turns.map((t) => t.prompt),
        ]
        if (!entries.length) return
        history.current = {
          entries: [...entries, draft.text],
          index: entries.length,
          session: d.sessionKey,
        }
      }
      const h = history.current
      e.preventDefault()
      h.index = Math.max(0, Math.min(h.entries.length - 1, h.index + (back ? -1 : 1)))
      change(h.entries[h.index], back ? 0 : h.entries[h.index].length)
    },
  }
  return { suggestions, handlers }
}

export function Dictation({ d }: Props) {
  const recorder = useRef<MediaRecorder | null>(null)
  const mounted = useRef(true)
  const [state, set] = useState<'idle' | 'recording' | 'waiting'>('idle')
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      const r = recorder.current
      if (r) {
        r.onstop = null
        r.stream.getTracks().forEach((t) => t.stop())
      }
    }
  }, [])
  const start = async () => {
    if (state === 'recording') {
      recorder.current?.stop()
      return
    }
    if (!d.catalogue?.dictation) {
      await d.profileAction('helpers', d.tr('Диктовка', 'Dictation'))
      return
    }
    if (!await d.trust() || !mounted.current) return
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      throw Error(
        d.tr(
          'Эта версия WebView не поддерживает микрофон',
          'This WebView version does not support microphone input',
        ),
      )
    }
    const draft = d.draft
    set('waiting')
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true }).catch((e) => {
      if (e.name === 'NotAllowedError') {
        throw Error(d.tr(
          'Нет доступа к микрофону. Разрешите запись в настройках системы и повторите попытку.',
          'Microphone access denied. Allow recording in system settings and try again.',
        ))
      }
      if (e.name === 'NotFoundError') {
        throw Error(d.tr('Микрофон не найден', 'No microphone found'))
      }
      throw e
    })
    if (!mounted.current || d.draft !== draft) {
      stream.getTracks().forEach((t) => t.stop())
      if (mounted.current) set('idle')
      return
    }
    try {
      const mimeType = ['audio/webm;codecs=opus', 'audio/ogg;codecs=opus', 'audio/mp4'].find(
        (type) => MediaRecorder.isTypeSupported(type),
      )
      const r = new MediaRecorder(stream, { mimeType })
      recorder.current = r
      const parts: Blob[] = []
      r.ondataavailable = (event) => parts.push(event.data)
      r.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop())
        recorder.current = null
        set('waiting')
        try {
          const blob = new Blob(parts)
          if (!blob.size || blob.size > 25 * 1024 * 1024) {
            throw Error(
              d.tr('Запись пуста или превышает 25 МБ', 'The recording is empty or exceeds 25 MB'),
            )
          }
          const format = (parts[0]?.type || r.mimeType || mimeType || 'audio/webm').split(';')[0]
            .split('/')[1]
          const text = await invoke<string>('transcribe', {
            audio: Array.from(new Uint8Array(await blob.arrayBuffer())),
            format,
          })
          if (d.draft === draft) {
            draft.text = [draft.text, text].filter(Boolean).join(' ')
            d.refresh()
          }
        } catch (e) {
          d.fail(e)
        } finally {
          set('idle')
        }
      }
      r.start()
      set('recording')
    } catch (e) {
      stream.getTracks().forEach((t) => t.stop())
      throw e
    }
  }
  return (
    <IconButton
      icon={state === 'recording' ? Square : Mic}
      label={state === 'recording'
        ? d.tr('Закончить запись', 'Stop recording')
        : !d.catalogue?.dictation
        ? d.tr('Настроить диктовку через Groq', 'Set up dictation with Groq')
        : d.tr('Диктовать через Groq', 'Dictate with Groq')}
      active={state === 'recording'}
      disabled={state === 'waiting'}
      onClick={() =>
        start().catch((e) => {
          set('idle')
          d.fail(e)
        })}
    />
  )
}
