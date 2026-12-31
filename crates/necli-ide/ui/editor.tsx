import { useLayoutEffect, useMemo, useRef } from 'react'
import { type ChangeSet, Compartment, EditorState } from '@codemirror/state'
import { EditorView, keymap } from '@codemirror/view'
import { basicSetup } from 'codemirror'
import { indentWithTab, redo, undo } from '@codemirror/commands'
import { closeSearchPanel, openSearchPanel, searchPanelOpen } from '@codemirror/search'
import { findLanguage, findPanel, replaceMode } from './find.tsx'
import { useTr } from './locale.ts'
import { HighlightStyle, LanguageDescription, syntaxHighlighting } from '@codemirror/language'
import { languages } from '@codemirror/language-data'
import { tags } from '@lezer/highlight'
import type { Buffer, Cursor } from './types.ts'

const highlight = HighlightStyle.define([
  {
    tag: [tags.keyword, tags.modifier, tags.controlKeyword, tags.bool, tags.null],
    color: 'var(--purple)',
  },
  {
    tag: [tags.function(tags.variableName), tags.function(tags.propertyName), tags.labelName],
    color: 'var(--mint)',
  },
  { tag: [tags.typeName, tags.className, tags.namespace], color: 'var(--blue)' },
  {
    tag: [tags.number, tags.literal, tags.string, tags.regexp, tags.attributeValue],
    color: 'var(--gold)',
  },
  { tag: [tags.comment, tags.docComment], fontStyle: 'italic', color: 'var(--dim)' },
  { tag: [tags.tagName, tags.attributeName, tags.special(tags.variableName)], color: 'var(--mint)' },
])

export const languageName = (path: string) => LanguageDescription.matchFilename(languages, path)?.name
const plainText = [] as const
const syntax = new Compartment()
const layout = new Compartment()
const cache = new WeakMap<Buffer, EditorState>()

export function editedText(text: string, before: EditorState, changes: ChangeSet) {
  const parts: string[] = []
  const offset = (pos: number) =>
    before.lineBreak === '\n' ? pos : pos + before.doc.lineAt(pos).number - 1
  let previous = 0
  changes.iterChanges((start, end, _from, _to, inserted) => {
    parts.push(text.slice(previous, offset(start)), inserted.sliceString(0, undefined, before.lineBreak))
    previous = offset(end)
  })
  return parts.join('') + text.slice(previous)
}

export class Editing {
  view?: EditorView
  jump?: { path: string; passive?: boolean } & ({} | { line: number; start: number; length: number })
  find(replace = false) {
    if (!this.view) return
    if (searchPanelOpen(this.view.state)) {
      this.view.dom.querySelector<HTMLInputElement>('[main-field]')?.select()
    } else openSearchPanel(this.view)
    this.view.dispatch({ effects: replaceMode.of(replace) })
  }
  undo() {
    if (this.view) undo(this.view)
  }
  redo() {
    if (this.view) redo(this.view)
  }
  move(path: string) {
    const v = this.view, j = this.jump
    if (!v || !j || j.path !== path) return
    this.jump = undefined
    if (!j.passive) v.focus()
    if (!('line' in j)) return
    const line = v.state.doc.line(Math.min(j.line, v.state.doc.lines))
    const anchor = Math.min(line.from + j.start, line.to)
    v.dispatch({
      selection: { anchor, head: Math.min(anchor + j.length, line.to) },
      effects: EditorView.scrollIntoView(anchor, { y: 'center' }),
    })
  }
}

export function Editor(
  { doc, tabs, editing, onUpdate, onLeave, wrapped, tabSize, readOnly }: {
    readOnly: boolean
    doc: Buffer
    tabs: Buffer[]
    editing: Editing
    onUpdate: (cursor: Cursor, changed: boolean, tabChanged: boolean) => void
    onLeave: (doc: Buffer) => void
    wrapped: boolean
    tabSize: number
  },
) {
  const tr = useTr()
  const host = useRef<HTMLDivElement>(null)
  const inactive = useRef(new Map<Buffer, EditorView>())
  const options = useMemo(() => [
    findLanguage.of(tr),
    EditorState.tabSize.of(tabSize),
    wrapped ? EditorView.lineWrapping : [],
  ], [tr, tabSize, wrapped])
  useLayoutEffect(() => {
    const update = (s: EditorState, changed: boolean, tabChanged: boolean) => {
      const pos = s.selection.main, line = s.doc.lineAt(pos.head)
      doc.position = pos.head
      const from = pos.from === pos.head ? line.number : s.doc.lineAt(pos.from).number
      const to = pos.to === pos.head ? line.number : s.doc.lineAt(pos.to).number
      onUpdate(
        {
          line: line.number,
          column: pos.head - line.from + 1,
          selected: pos.empty ? '' : s.sliceDoc(pos.from, pos.to),
          range: from === to ? `${from}` : `${from}–${to}`,
        },
        changed,
        tabChanged,
      )
    }
    const lang = LanguageDescription.matchFilename(languages, doc.path)
    const support = lang?.support ?? plainText
    const previous = inactive.current.get(doc)
    let state = previous?.state ?? cache.get(doc)
    if (!state) {
      const lines = doc.text.includes('\r\n') ? '\r\n' : '\n'
      state = EditorState.create({
        doc: doc.text,
        extensions: [
          EditorState.lineSeparator.of(lines),
          basicSetup,
          EditorState.readOnly.of(readOnly),
          EditorView.editable.of(!readOnly),
          EditorView.contentAttributes.of({ spellcheck: 'false' }),
          findPanel,
          keymap.of([indentWithTab]),
          syntaxHighlighting(highlight),
          syntax.of(support),
          layout.of(options),
          EditorView.updateListener.of((u) => {
            if (editing.view !== u.view || !u.docChanged && !u.selectionSet) return
            let tabChanged = false
            if (u.docChanged) {
              const clean = doc.text === doc.base
              doc.text = editedText(doc.text, u.startState, u.changes)
              tabChanged = doc.preview || clean !== (doc.text === doc.base)
              doc.preview = false
            }
            update(u.state, u.docChanged, tabChanged)
          }),
        ],
      })
      if (doc.position) {
        state = state.update({ selection: { anchor: Math.min(doc.position, state.doc.length) } }).state
      }
    } else {
      cache.delete(doc)
      inactive.current.delete(doc)
      const effects = []
      if (layout.get(state) !== options) effects.push(layout.reconfigure(options))
      if (syntax.get(state) !== support) effects.push(syntax.reconfigure(support))
      if (effects.length) {
        if (previous) previous.dispatch({ effects })
        else state = state.update({ effects }).state
      }
    }
    const view = previous ?? new EditorView({ state, parent: host.current! })
    editing.view = view
    if (previous) view.dom.inert = false
    else view.scrollDOM.scrollTop = doc.scroll
    update(view.state, false, false)
    if (!previous && doc.position && !doc.scroll) {
      view.dispatch({
        effects: EditorView.scrollIntoView(view.state.selection.main.head, { y: 'center' }),
      })
    }
    let closed = false
    if (lang && !lang.support) {
      lang.load().then((support) => {
        if (editing.view === view && !closed) view.dispatch({ effects: syntax.reconfigure(support) })
      })
    }
    const leave = () => onLeave(doc)
    window.addEventListener('blur', leave)
    return () => {
      closed = true
      window.removeEventListener('blur', leave)
      leave()
      doc.scroll = view.scrollDOM.scrollTop
      closeSearchPanel(view)
      editing.view = undefined
      view.dom.inert = true
      inactive.current.set(doc, view)
    }
  }, [doc, doc.path, editing, readOnly, onLeave])
  useLayoutEffect(() => () => {
    for (const [buffer, view] of inactive.current) {
      cache.set(buffer, view.state)
      view.destroy()
    }
    inactive.current.clear()
  }, [])
  useLayoutEffect(() => {
    for (const [buffer, view] of inactive.current) {
      if (inactive.current.size === 1 && tabs.includes(buffer)) break
      inactive.current.delete(buffer)
      cache.set(buffer, view.state)
      view.destroy()
    }
  })
  useLayoutEffect(() => {
    const view = editing.view
    if (view && layout.get(view.state) !== options) {
      view.dispatch({ effects: layout.reconfigure(options) })
    }
  }, [editing, options])
  useLayoutEffect(() => {
    editing.view?.contentDOM.setAttribute('aria-label', `${tr('Редактор', 'Editor')} ${doc.path}`)
  }, [doc, doc.path, editing, tr])
  useLayoutEffect(() => editing.move(doc.path))
  return (
    <div
      ref={host}
      className='editor'
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) onLeave(doc)
      }}
    />
  )
}
