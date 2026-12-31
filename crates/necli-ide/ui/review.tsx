import { Comparison } from './diff.tsx'
import { ArrowRight, Check, Code2 } from 'lucide-react'
import { FileIcon, type Props, Trust } from './common.tsx'
import { Select } from './select.tsx'
import { GitPane } from './workspace.tsx'
import { GitReview } from './git.tsx'

export function Changes({ d }: Props) {
  const t = d.turn
  return (
    <>
      {t && (
        <nav className='panel-tabs' aria-label={d.tr('Источник изменений', 'Change source')}>
          <button
            type='button'
            className={d.review === 'turn' ? 'active' : ''}
            onClick={() => {
              d.review = 'turn'
              d.refresh()
            }}
          >
            {d.tr('За ход', 'By turn')}
          </button>
          <button
            type='button'
            className={d.review === 'git' ? 'active' : ''}
            onClick={() => {
              d.review = 'git'
              d.loadGit()
              d.refresh()
            }}
          >
            Git
          </button>
        </nav>
      )}
      {d.review === 'git'
        ? d.trusted ? <GitPane d={d} /> : (
          <small className='pad'>
            {d.tr('Git недоступен в ограниченном режиме', 'Git is unavailable in restricted mode')}
          </small>
        )
        : (
          <div className='stack pad scroll'>
            {t && d.turns.length > 1 && (
              <Select
                label={d.tr('Выбрать ход', 'Select turn')}
                value={t.id}
                onChange={(value) => {
                  d.selectedTurn = value
                  d.changePath = ''
                  d.refresh()
                }}
                options={d.turns.map((t, i) => ({
                  value: t.id,
                  label: `${d.tr('Ход', 'Turn')} ${i + 1} · ${d.stateLabel(t.state)}`,
                }))}
              />
            )}
            {t?.complete === false && (
              <small className='warn'>
                {d.tr('Неполный снимок проекта', 'Incomplete project snapshot')}
              </small>
            )}
            {t && !!t.changes.length && (
              <div className='label'>
                {d.tr('Просмотрено', 'Reviewed')} {t.changes.filter((c) => c.reviewed).length}{' '}
                {d.tr('из', 'of')} {t.changes.length}
              </div>
            )}
            {t?.changes.map((c) => (
              <button
                type='button'
                key={c.path}
                className={'flat wrap ' + (c === d.change ? 'active' : '')}
                onClick={() => {
                  d.changePath = c.path
                  if (d.drawer) d.panel('left', false)
                  d.refresh()
                }}
              >
                <FileIcon path={c.path} />
                <span className='ellipsis' title={c.path}>{c.path}</span>
                {c.reviewed && <Check />}
              </button>
            ))}
          </div>
        )}
    </>
  )
}

export function Review({ d }: Props) {
  const t = d.turn, c = d.change, path = c?.path
  if (d.review === 'git') return d.trusted ? <GitReview d={d} /> : <Trust d={d} />
  return (
    <div className='review grow'>
      {path
        ? (
          <>
            <header className='bar'>
              <FileIcon path={path} />
              <b className='ellipsis' title={path}>{path}</b>
              <span className='grow' />
              <span
                className='pill'
                title={d.tr(
                  'Сравниваются файлы на диске до и после хода, включая параллельные правки.',
                  'Compares files on disk before and after the turn, including concurrent edits.',
                )}
              >
                {`${d.tr('Ход', 'Turn')} ${d.turns.indexOf(t!) + 1}`}
              </span>
              {d.files.includes(path) && (
                <button
                  type='button'
                  className='flat'
                  onClick={() => d.open(path)}
                >
                  <Code2 />
                  {d.tr('Открыть', 'Open')}
                </button>
              )}
            </header>
            <div className='scroll grow' key={`${path}:${t?.id}`}>
              {c && (c.from && c.before === null || c.to && c.after === null
                ? (
                  <p className='pad'>
                    {d.tr(
                      'Изменение двоичного или большого файла. Текст снимка недоступен.',
                      'A large or binary file changed. Snapshot text is unavailable.',
                    )}
                  </p>
                )
                : <Comparison a={c.before || ''} b={c.after || ''} />)}
            </div>
            {c && (
              <div className='bar'>
                <small>
                  {!c.from
                    ? d.tr('Новый файл', 'New file')
                    : !c.to
                    ? d.tr('Файл удалён', 'File deleted')
                    : d.tr('До и после хода', 'Before and after the turn')}
                </small>
                <span className='grow' />
                <button
                  type='button'
                  className={c.reviewed ? 'active' : ''}
                  onClick={() => {
                    c.reviewed = !c.reviewed
                    d.refresh()
                  }}
                >
                  <Check />
                  {c.reviewed
                    ? d.tr('Просмотрено', 'Reviewed')
                    : d.tr('Отметить просмотренным', 'Mark as reviewed')}
                </button>
              </div>
            )}
          </>
        )
        : (
          <div className='empty'>
            <h3>
              {t?.state === 'RUNNING'
                ? d.tr('Задача выполняется', 'Task in progress')
                : d.tr('За этот ход файлы не изменились', 'No files changed during this turn')}
            </h3>
            <button type='button' onClick={() => d.showChat(true)}>
              {d.tr('К чату', 'Go to chat')}
              <ArrowRight />
            </button>
          </div>
        )}
    </div>
  )
}
