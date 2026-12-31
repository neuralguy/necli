import { useContext, useState } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { diffWords } from 'diff'
import {
  ArrowLeftRight,
  ChartNoAxesCombined,
  ChevronRight,
  Download,
  Folder,
  Layers,
  MessageSquare,
} from 'lucide-react'
import { FileIcon, type Props, Prose } from './common.tsx'
import { Select } from './select.tsx'
import { SplitDiff } from './diff.tsx'
import { basename } from './state.ts'
import type { Resource } from './types.ts'

const fileKind = (name: string) => name.split('.').at(-1)?.toUpperCase()

function Results({ d }: Props) {
  const [query, setQuery] = useState('')
  const options = [
    ...new Set([
      ...d.materials.keys(),
      ...d.files.filter((p) =>
        /\.(docx|pptx|pdf|ipynb|xlsx?|xlsm|png|jpe?g|gif|webp|md|html|log)$/i.test(p)
      ),
    ]),
  ]
  return (
    <>
      <hr />
      <div className='label'>{d.tr('Материалы', 'Artifacts')} · {options.length}</div>
      {options.length > 6 && (
        <input
          aria-label={d.tr('Поиск материалов', 'Search artifacts')}
          placeholder={d.tr('Имя или путь', 'Name or path')}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      )}
      {options.filter((p) => p.toLowerCase().includes(query.toLowerCase())).map((p) => (
        <button
          type='button'
          key={p}
          className={'studio-item flat ' + (p === d.material ? 'active' : '')}
          title={p}
          onClick={() => d.showMaterial(p)}
        >
          <FileIcon path={p} />
          <div className='ellipsis'>
            <b>{basename(p)}</b>
            <small className='ellipsis'>
              {p.includes('/') ? p.slice(0, p.lastIndexOf('/')) : fileKind(p) || d.tr('Текст', 'Text')}
              {d.materials.has(p) ? d.tr(' · Снимок', ' · Snapshot') : ''}
            </small>
          </div>
        </button>
      ))}
    </>
  )
}

function CompareBlocks({ d, list }: Props & { list: Resource[] }) {
  const [left, setLeft] = useState(Math.max(0, list.length - 2)),
    [right, setRight] = useState(list.length - 1)
  const [a, setA] = useState(0), [b, setB] = useState(0)
  const blocks = (r: Resource) => r.text.split(/\r?\n/).filter((s) => s.trim()).slice(0, 5000)
  const l = blocks(list[left]), r = blocks(list[right]), x = l[a] || '', y = r[b] || ''
  const words = diffWords(x, y, { timeout: 200 })
  const side = (first: boolean) => {
    const v = first ? left : right, n = first ? a : b, vals = first ? l : r
    return (
      <div className='stack'>
        <div className='block-view'>
          <div className='label'>
            {d.tr('Версия', 'Version')} {v + 1} · {d.tr('Фрагмент', 'Block')} {n + 1}
          </div>
          <p>
            {words
              ? words.filter((w) => first ? !w.added : !w.removed).map((w, i) =>
                w.added || w.removed
                  ? <mark key={i} className={first ? 'removed' : 'added'}>{w.value}</mark>
                  : w.value
              )
              : first
              ? x
              : y}
          </p>
          <button
            type='button'
            onClick={() => {
              d.attach({
                label: `${d.material} · v${v + 1} · ${d.tr('блок', 'block')} ${n + 1}`,
                text: vals[n] || '',
                path: d.material,
              })
            }}
          >
            <MessageSquare />
            {d.tr('Обсудить фрагмент', 'Discuss block')}
          </button>
        </div>
        <label>
          {first ? d.tr('Левая версия', 'Left version') : d.tr('Правая версия', 'Right version')}
          <Select
            label={first ? d.tr('Левая версия', 'Left version') : d.tr('Правая версия', 'Right version')}
            value={String(v)}
            onChange={(value) => {
              ;(first ? setLeft : setRight)(+value)
              ;(first ? setA : setB)(0)
            }}
            options={list.map((o, i) => ({
              value: String(i),
              label: `v${i + 1} · ${o.version.slice(0, 9)}`,
            }))}
          />
        </label>
        <label>
          {d.tr('Фрагмент', 'Block')}
          <Select
            label={d.tr('Фрагмент', 'Block')}
            value={String(n)}
            onChange={(value) => (first ? setA : setB)(+value)}
            options={vals.map((val, i) => ({
              value: String(i),
              label: `${i + 1} · ${val.slice(0, 54)}`,
            }))}
          />
        </label>
      </div>
    )
  }
  return (
    <div className='pane pad stack'>
      <h2>
        {x === y
          ? d.tr('Фрагменты совпадают', 'Blocks match')
          : d.tr('Различия в тексте', 'Text differences')}
      </h2>
      <div className={useContext(SplitDiff) ? 'two' : 'stack'}>
        {side(true)}
        {side(false)}
      </div>
      <button
        type='button'
        onClick={() => {
          setLeft(right)
          setRight(left)
          setA(b)
          setB(a)
        }}
      >
        <ArrowLeftRight />
        {d.tr('Поменять стороны', 'Swap sides')}
      </button>
    </div>
  )
}

function Artifact({ d, list }: Props & { list: Resource[] }) {
  const [index, setIndex] = useState(list.length - 1),
    [compare, setCompare] = useState(list.length > 1),
    [preview, setPreview] = useState(true)
  const item = list[index]
  const md = item.path.toLowerCase().endsWith('.md')
  return (
    <>
      <div className='row wrap'>
        <FileIcon path={item.path} />
        <b className='ellipsis grow' title={item.path}>{item.path}</b>
        {item.kind !== 'image' && list.length > 1 && (
          <button
            type='button'
            onClick={() => setCompare(!compare)}
          >
            {compare
              ? d.tr('К документу', 'Back to document')
              : d.tr('Сравнить версии', 'Compare versions')}
          </button>
        )}
      </div>
      {compare && item.kind !== 'image' ? <CompareBlocks d={d} list={list} /> : (
        <div className='pane'>
          {(md || list.length > 1) && (
            <div className='bar'>
              {md && (
                <button type='button' onClick={() => setPreview(!preview)}>
                  {preview ? d.tr('Исходник', 'Source') : d.tr('Просмотр', 'Preview')}
                </button>
              )}
              <span className='grow' />
              {list.length > 1 && (
                <Select
                  label={d.tr('Версия материала', 'Artifact version')}
                  value={String(index)}
                  onChange={(value) => setIndex(+value)}
                  options={list.map((o, i) => ({
                    value: String(i),
                    label: `v${i + 1} · ${o.version.slice(0, 8)}`,
                  }))}
                />
              )}
            </div>
          )}
          <div className='pad artifact'>
            {item.kind === 'image'
              ? <img src={item.text} alt={item.path} />
              : md && preview
              ? <Prose text={item.text} />
              : <pre>{item.text}</pre>}
          </div>
          <div className='bar'>
            <button
              type='button'
              onClick={() =>
                d.attach({
                  label: `${item.path} · v${index + 1}`,
                  text: item.kind === 'image' ? '' : item.text,
                  path: item.path,
                  image: item.kind === 'image' ? item.version : undefined,
                })}
            >
              <MessageSquare />
              {d.tr('Обсудить', 'Discuss')}
            </button>
            <span className='grow' />
            <button
              type='button'
              onClick={() =>
                invoke('save_copy', { path: item.path, version: item.version }).catch(d.fail)}
            >
              <Download />
              {d.tr('Сохранить копию…', 'Save a copy…')}
            </button>
          </div>
        </div>
      )}
    </>
  )
}

export function Studio({ d }: Props) {
  const panels = [
    ['results', d.tr('Результаты', 'Results'), Folder],
    ['stats', d.tr('Расходы', 'Costs'), ChartNoAxesCombined],
    ['tools', d.tr('Инструменты', 'Tools'), Layers],
    ['telegram', 'Telegram', MessageSquare],
  ] as const
  const page = d.studio,
    items = d.materials.get(d.material),
    item = items?.at(-1),
    origin = d.turns.find((t) => t.changes.some((c) => c.path === item?.path && c.to === item?.version))
  return (
    <div className='studio grow'>
      <aside className='scroll stack'>
        {panels.map(([id, name, Icon]) => (
          <button
            type='button'
            className={'flat studio-item ' + (page === id ? 'active' : '')}
            key={id}
            onClick={() => {
              if (id === 'tools' || id === 'telegram') d.openSettings(id)
              else {
                d.studio = id
                d.refresh()
              }
            }}
          >
            <Icon />
            {name}
            {(id === 'tools' || id === 'telegram') && <ChevronRight className='muted' />}
          </button>
        ))}
        {page === 'results' && <Results d={d} />}
      </aside>
      <div className='full scroll stack' key={page}>
        {page === 'stats'
          ? (
            <>
              <h1>{d.tr('Расходы по сессиям', 'Costs by session')}</h1>
              {!d.history.length
                ? (
                  <small>
                    {d.tr(
                      'Здесь появятся данные об использовании моделей в этом проекте.',
                      'Model usage for this project will appear here.',
                    )}
                  </small>
                )
                : (
                  <table>
                    <thead>
                      <tr>
                        <th>{d.tr('Сессия', 'Session')}</th>
                        <th>{d.tr('Токены', 'Tokens')}</th>
                        <th>{d.tr('Расход', 'Cost')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {d.history.map((s) => (
                        <tr key={s.id}>
                          <td>{s.title}</td>
                          <td>{d.pretty(s.cumulative_tokens)}</td>
                          <td>{d.cost(s.cost, s.cost_known)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
            </>
          )
          : (
            <>
              {items
                ? <Artifact key={d.material + items.at(-1)?.version} d={d} list={items} />
                : (
                  <div className='empty'>
                    <button type='button' className='primary' onClick={() => d.openModal('material')}>
                      <Folder />
                      {d.tr('Открыть файл', 'Open file')}
                    </button>
                  </div>
                )}
            </>
          )}
        {item && page === 'results' && (
          <details className='material-info' key={item.path}>
            <summary>{d.tr('Сведения о последней версии', 'Latest version details')}</summary>
            <div className='stack'>
              <small>
                {origin
                  ? `${d.tr('Ход', 'Turn')} ${d.turns.indexOf(origin) + 1}`
                  : d.tr('Проект', 'Project')} · {fileKind(item.path) || d.tr('Текст', 'Text')} ·{' '}
                {d.pretty(item.size)} {d.tr('Б', 'B')} · {d.tr('Снимок', 'Snapshot')}{' '}
                {item.version.slice(0, 12)} · {d.tr('Версий', 'Versions')}: {items?.length}
              </small>
              <small>
                {d.tr(
                  'Версии хранятся до смены сессии или закрытия окна.',
                  'Versions are kept until you switch sessions or close the window.',
                )}
              </small>
              <div className='row'>
                {origin && (
                  <button type='button' onClick={() => d.reviewTurn(origin)}>
                    {d.tr('К ревью хода', 'Review turn')}
                  </button>
                )}
                <button type='button' className='link' onClick={() => d.showOutput('history')}>
                  {d.tr('История проверок', 'Check history')}
                </button>
              </div>
            </div>
          </details>
        )}
      </div>
    </div>
  )
}
