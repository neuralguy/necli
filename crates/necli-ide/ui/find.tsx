import { useLayoutEffect, useMemo, useRef } from 'react'
import { createRoot } from 'react-dom/client'
import { Facet, StateEffect } from '@codemirror/state'
import { EditorView, type Panel } from '@codemirror/view'
import {
  closeSearchPanel,
  findNext,
  findPrevious,
  getSearchQuery,
  replaceAll,
  replaceNext,
  search,
  SearchQuery,
  selectMatches,
  setSearchQuery,
} from '@codemirror/search'
import { ArrowDown, ArrowUp, ChevronDown, ChevronRight, ListChecks, X } from 'lucide-react'
import { IconButton } from './common.tsx'
import { type Translate, translator } from './locale.ts'

export const findLanguage = Facet.define<Translate, Translate>({
  combine: (values) => values[0] ?? translator(),
})

export const replaceMode = StateEffect.define<boolean>()

function FindBar({ view, replace }: { view: EditorView; replace: boolean }) {
  const tr = view.state.facet(findLanguage)
  const state = view.state, query = getSearchQuery(state)
  const field = useRef<HTMLInputElement>(null), replacement = useRef<HTMLInputElement>(null)
  const matches = useMemo(() => {
    const ranges: { from: number; to: number }[] = []
    if (query.valid) {
      const cursor = query.getCursor(state)
      while (ranges.length <= 1000) {
        const step = cursor.next()
        if (step.done) break
        ranges.push(step.value)
      }
    }
    return ranges
  }, [state.doc, query])
  const sel = state.selection.main
  const selected = matches.findIndex((r) => r.from === sel.from && r.to === sel.to)
  const total = matches.length > 1000 ? '1000+' : String(matches.length)
  const invalid = !!query.search && !query.valid
  const empty = !matches.length
  const update = (patch: Partial<SearchQuery>) => {
    const next = new SearchQuery({ ...query, ...patch })
    const effects = [setSearchQuery.of(next)]
    if (!next.valid || patch.replace !== undefined) {
      view.dispatch({ effects })
      return
    }
    const cursor = next.getCursor(state)
    let first
    for (let step = cursor.next(); !step.done; step = cursor.next()) {
      first ??= step.value
      if (step.value.from >= sel.from) {
        first = step.value
        break
      }
    }
    if (!first) {
      view.dispatch({ effects })
      return
    }
    view.dispatch({
      selection: { anchor: first.from, head: first.to },
      effects: [...effects, EditorView.scrollIntoView(first.from)],
      userEvent: 'select.search',
    })
  }
  useLayoutEffect(() => {
    field.current?.select()
  }, [])
  return (
    <div
      className='find-bar'
      onKeyDown={(e) => {
        if (e.nativeEvent.isComposing) return
        if (e.key === 'Escape') closeSearchPanel(view)
        else if (e.key === 'Tab' && replace && e.target === field.current && !e.shiftKey) {
          replacement.current?.select()
        } else if (e.key === 'Tab' && e.target === replacement.current && e.shiftKey) {
          field.current?.focus()
        } else if (e.key === 'F3' || e.key === 'Enter' && e.target === field.current) {
          if (!empty) (e.shiftKey ? findPrevious : findNext)(view)
        } else if (e.key === 'Enter' && e.target instanceof HTMLInputElement) {
          if (!empty) replaceNext(view)
        } else return
        e.preventDefault()
      }}
    >
      <div className='row'>
        <IconButton
          icon={replace ? ChevronDown : ChevronRight}
          label={tr('Замена (Ctrl+H)', 'Replace (Ctrl+H)')}
          active={replace}
          onClick={() => view.dispatch({ effects: replaceMode.of(!replace) })}
        />
        <div className='find-field grow row'>
          <input
            ref={field}
            main-field='true'
            className='grow'
            placeholder={tr('Найти', 'Find')}
            aria-label={tr('Найти в файле', 'Find in file')}
            autoComplete='off'
            spellCheck={false}
            aria-invalid={invalid}
            value={query.search}
            onChange={(e) => update({ search: e.target.value })}
          />
          {([['caseSensitive', tr('Учитывать регистр', 'Match case'), 'Aa'], [
            'wholeWord',
            tr('Слово целиком', 'Whole word'),
            'ab',
          ], [
            'regexp',
            tr('Регулярное выражение', 'Regular expression'),
            '.*',
          ]] as const)
            .map(([key, title, name]) => (
              <button
                type='button'
                key={key}
                title={title}
                aria-label={title}
                aria-pressed={query[key]}
                className={'flat toggle ' + (query[key] ? 'active' : '')}
                onClick={() => update({ [key]: !query[key] })}
              >
                {name}
              </button>
            ))}
        </div>
        <span className={empty && query.search ? 'error' : 'muted'} role='status'>
          {invalid
            ? tr('Ошибка', 'Error')
            : !query.search
            ? ''
            : empty
            ? tr('Нет', 'None')
            : selected < 0
            ? total
            : `${selected + 1} / ${total}`}
        </span>
        <IconButton
          icon={ArrowUp}
          label={tr('Назад (Shift+Enter)', 'Previous (Shift+Enter)')}
          disabled={empty}
          onClick={() => findPrevious(view)}
        />
        <IconButton
          icon={ArrowDown}
          label={tr('Далее (Enter)', 'Next (Enter)')}
          disabled={empty}
          onClick={() => findNext(view)}
        />
        <IconButton
          icon={ListChecks}
          label={tr('Выделить все совпадения', 'Select all matches')}
          disabled={empty || matches.length > 1000}
          onClick={() => {
            selectMatches(view)
            view.focus()
          }}
        />
        <IconButton
          icon={X}
          label={tr('Закрыть поиск (Esc)', 'Close search (Esc)')}
          onClick={() => closeSearchPanel(view)}
        />
      </div>
      {invalid && (
        <small className='error'>
          {tr('Некорректное регулярное выражение', 'Invalid regular expression')}
        </small>
      )}
      {replace && (
        <div className='row replace-row'>
          <input
            ref={replacement}
            placeholder={tr('Заменить на', 'Replace with')}
            aria-label={tr('Заменить на', 'Replace with')}
            className='grow'
            spellCheck={false}
            value={query.replace}
            onChange={(e) => update({ replace: e.target.value })}
          />
          <button
            type='button'
            disabled={empty}
            onClick={() => {
              replaceNext(view)
              replacement.current?.focus()
            }}
          >
            {tr('Заменить', 'Replace')}
          </button>
          <button
            type='button'
            disabled={empty}
            onClick={() => {
              replaceAll(view)
              replacement.current?.focus()
            }}
          >
            {tr('Заменить всё', 'Replace all')}
          </button>
        </div>
      )}
    </div>
  )
}

export const findPanel = search({
  top: true,
  createPanel(view): Panel {
    const dom = document.createElement('div')
    const root = createRoot(dom)
    let replace = false
    const render = () => root.render(<FindBar view={view} replace={replace} />)
    return {
      dom,
      top: true,
      mount: render,
      update(u) {
        for (const tr of u.transactions) {
          for (const effect of tr.effects) {
            if (effect.is(replaceMode)) replace = effect.value
          }
        }
        if (u.transactions.length) render()
      },
      destroy: () => queueMicrotask(() => root.unmount()),
    }
  },
})
