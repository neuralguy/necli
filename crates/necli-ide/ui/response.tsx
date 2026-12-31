import { invoke } from '@tauri-apps/api/core'
import { memo, type ReactNode, useState } from 'react'
import Markdown, { type Components } from 'react-markdown'
import { parseVisual } from './visual.ts'
import { Visual } from './visual_render.tsx'
import { Patch } from './diff.tsx'

import { type Translate, useTr } from './locale.ts'

function webUrl(url: string | undefined) {
  if (
    !url || url.length > 4096 || !/^https?:\/\/[^/]/i.test(url) || /[\s\\\x00-\x1f\x7f-\x9f]/.test(url)
  ) return
  try {
    const parsed = new URL(url)
    if (parsed.hostname && !parsed.username && !parsed.password && parsed.href.length <= 4096) {
      return parsed.href
    }
  } catch {
    return
  }
}

function projectImage(src: string | undefined) {
  if (!src || src.length > 4096) return
  try {
    const path = decodeURIComponent(src)
    if (
      !/^[^/]/.test(path) || /[:\\?#\x00-\x1f\x7f-\x9f]/.test(path) ||
      path.split('/').includes('..') || !/\.(?:png|jpe?g|gif|webp|bmp)$/i.test(path)
    ) return
    return path
  } catch {
    return
  }
}

function External({ url, children }: { url: string; children: ReactNode }) {
  const tr = useTr()
  const [failed, setFailed] = useState(false)
  return (
    <>
      <button
        type='button'
        className='response-link'
        title={url}
        onClick={() => {
          setFailed(false)
          invoke('open_response_link', { url }).catch(() => setFailed(true))
        }}
      >
        {children}
      </button>
      {failed && <small role='status'>{tr('Не удалось открыть ссылку', 'Could not open link')}</small>}
    </>
  )
}

function LocalImage({ path, alt }: { path: string; alt: string }) {
  const tr = useTr()
  const [preview, setPreview] = useState('')
  const [pending, setPending] = useState(false)
  const [failed, setFailed] = useState(false)
  if (preview) return <img className='response-image' src={preview} alt={alt} />
  async function load() {
    setPending(true)
    setFailed(false)
    try {
      const file = await invoke<{ kind: string; text: string }>('read_file', { path })
      if (
        file.kind !== 'image' || !/^data:image\/(?:png|jpeg|gif|webp|bmp);base64,[A-Za-z0-9+/]+={0,2}$/
          .test(file.text)
      ) throw new Error()
      setPreview(file.text)
    } catch {
      setFailed(true)
    } finally {
      setPending(false)
    }
  }
  return (
    <>
      <button type='button' className='response-link' title={path} disabled={pending} onClick={load}>
        {alt || path} · {tr('Предпросмотр', 'Preview')}
      </button>
      {failed && (
        <small role='status'>{tr('Не удалось загрузить изображение', 'Could not load image')}</small>
      )}
    </>
  )
}

function markdownComponents(text: string, tr: Translate): Components {
  const lines = text.split(/\r\n?|\n/)
  return {
    a({ href, children }) {
      const url = webUrl(href)
      return url ? <External url={url}>{children}</External> : <span>{children}</span>
    },
    img({ src, alt = '' }) {
      const url = webUrl(src)
      if (url) {
        return (
          <External url={url}>
            {alt || tr('Изображение', 'Image')} · {tr('Открыть в браузере', 'Open in browser')}
          </External>
        )
      }
      const path = projectImage(src)
      return path ? <LocalImage key={path} path={path} alt={alt} /> : <span>{alt}</span>
    },
    pre({ node, children }) {
      const code = node?.children[0]
      const pos = node?.position
      if (
        code?.type === 'element' && Array.isArray(code.properties.className) &&
        code.properties.className.some((c) => c === 'language-diff' || c === 'language-patch') &&
        code.children[0]?.type === 'text'
      ) return <Patch text={code.children[0].value} />
      if (
        pos && code?.type === 'element' && code.tagName === 'code' &&
        Array.isArray(code.properties.className) &&
        code.properties.className.includes('language-necli-ui')
      ) {
        const opening = lines[pos.start.line - 1]?.slice(pos.start.column - 1).match(
          /^(`{3,}|~{3,})\s*necli-ui\s*$/,
        )
        const closing = lines[pos.end.line - 1]?.trimEnd().match(/(?:^|[\s>])(`{3,}|~{3,})$/)
        if (
          opening && closing && pos.end.line > pos.start.line && closing[1][0] === opening[1][0] &&
          closing[1].length >= opening[1].length && code.children.every((child) => child.type === 'text')
        ) {
          const parsed = parseVisual(
            code.children.map((child) => child.type === 'text' ? child.value : '').join(''),
          )
          if (parsed) return <Visual nodes={parsed} />
        }
      }
      return <pre>{children}</pre>
    },
  }
}

export const ResponseMarkdown = memo(function ResponseMarkdown({ text }: { text: string }) {
  return <Markdown skipHtml components={markdownComponents(text, useTr())}>{text}</Markdown>
})

export function TextDetails({ label, text, className }: {
  label: string
  text: string
  className?: string
}) {
  const [open, setOpen] = useState(false)
  return (
    <details className={className} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>{label}</summary>
      {open && <pre>{text}</pre>}
    </details>
  )
}

export const Reasoning = memo(function Reasoning({ text }: { text: string }) {
  return (
    <TextDetails
      className='response-reasoning'
      label={useTr()('Рассуждение', 'Reasoning')}
      text={text}
    />
  )
})

export const ToolOutput = memo(function ToolOutput({ text }: { text: string }) {
  const tr = useTr()
  const lines = text.split('\n', 17)
  if (lines.length <= 16 && text.length <= 1200) return <pre className='response-output'>{text}</pre>
  const preview = Array.from(lines.slice(0, 16).join('\n').slice(0, 1201)).slice(0, 1200).join('')
    .trimEnd()
  return (
    <div className='response-output'>
      <TextDetails label={tr('Полный вывод', 'Full output')} text={text} />
      <pre className='response-preview'>{preview}…</pre>
    </div>
  )
})
