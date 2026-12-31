type Rule = (value: unknown) => boolean
const string: Rule = (v) => typeof v === 'string'
const number: Rule = (v) => typeof v === 'number' && Number.isFinite(v)
const boolean: Rule = (v) => typeof v === 'boolean'
const scalar: Rule = (v) => string(v) || number(v)
const nonnegative: Rule = (v) => number(v) && (v as number) >= 0
const count: Rule = (v) => Number.isSafeInteger(v) && nonnegative(v)
const positive: Rule = (v) => count(v) && v !== 0
const list = (rule: Rule, min = 1, max = 256): Rule => (v) =>
  Array.isArray(v) && v.length >= min && v.length <= max && v.every(rule)
const tuple = (...rules: Rule[]): Rule => (v) =>
  Array.isArray(v) && v.length === rules.length && rules.every((rule, i) => rule(v[i]))
const oneOf = (...choices: string[]): Rule => (v) => typeof v === 'string' && choices.includes(v)
const tree = (v: unknown, depth = 0): boolean =>
  depth <= 12 &&
  list((item) => string(item) || tuple(string, (items) => tree(items, depth + 1))(item), 0)(v)
const tone = oneOf('info', 'success', 'warning', 'error')
const metric = { label: string, value: scalar, 'delta?': scalar, 'type?': tone }
const chart = { 'width?': positive, 'labels?': list(string), 'bins?': positive }
const schemas: Record<string, Record<string, Rule>> = {
  Card: { 'width?': positive },
  Row: {},
  Column: {},
  Grid: { 'columns?': positive },
  Comparison: {},
  Divider: {},
  Spacer: {},
  Metric: metric,
  Stat: metric,
  KeyValue: metric,
  TestReport: { 'passed?': count, 'failed?': count, 'skipped?': count, 'failures?': list(string, 0) },
  Matrix: { rows: list(list(scalar, 1, 64)) },
  Chart: {
    ...chart,
    type: oneOf('line', 'area', 'scatter', 'bar', 'stacked-bar', 'histogram'),
    values: (v) => list(number)(v) || list(list(nonnegative, 1, 64))(v),
  },
  BarChart: { ...chart, values: list(nonnegative) },
  Progress: { 'width?': positive, 'label?': string, value: nonnegative, 'max?': number, 'type?': tone },
  Tree: { items: (v) => list(() => true)(v) && tree(v) },
  Timeline: { items: list(tuple(scalar, string)) },
  Checklist: { items: list(tuple(boolean, string)) },
  Flowchart: { edges: list(tuple(string, string)) },
  Sequence: { edges: list(tuple(string, string, string)) },
  Gantt: { items: list(tuple(string, number, number)) },
  Title: {},
  Text: {},
  Caption: {},
  Highlight: {},
  Badge: { 'type?': tone },
  Kbd: { 'keys?': string },
  Quote: {},
  Status: { 'type?': tone },
  Alert: { 'type?': tone },
  Callout: { 'type?': tone },
  Code: { 'language?': string },
  Diff: {},
  Log: {},
  Math: {},
  Icon: { name: oneOf('check', 'error', 'info', 'warning', 'terminal', 'file', 'folder', 'git') },
}
const containers = new Set(['Card', 'Row', 'Column', 'Grid', 'Comparison'])
const textTags = new Set(
  'Title Text Caption Highlight Badge Kbd Quote Status Alert Callout Code Diff Log Math'.split(' '),
)

export type VisualNode = {
  name: string
  props: Record<string, unknown>
  children: VisualNode[]
  text: string
}

function valid({ name, props: p, children }: VisualNode) {
  if (name === 'Comparison' && children.length !== 2) return false
  if (containers.has(name) && !children.length) return false
  if (name === 'TestReport') return ['passed', 'failed', 'skipped'].some((key) => key in p)
  if (name === 'Progress') {
    return (p.max ?? 100) as number > 0 && (p.value as number) <= ((p.max ?? 100) as number)
  }
  if (name === 'Matrix') {
    const rows = p.rows as unknown[][]
    return rows.every((row) => row.length === rows[0].length)
  }
  if (name === 'Gantt') {
    return (p.items as [string, number, number][]).every(([, start, end]) => start >= 0 && end > start)
  }
  if (name === 'Chart' || name === 'BarChart') {
    const values = p.values as unknown[]
    if (p.labels && (p.labels as string[]).length !== values.length) return false
    if (p.type === 'stacked-bar') {
      return list(list(nonnegative, 1, 64))(values) &&
        (values as number[][]).every((row) =>
          row.length === (values[0] as number[]).length &&
          Number.isFinite(row.reduce((total, x) => total + x, 0))
        )
    }
    if (!values.every(name === 'BarChart' || p.type === 'bar' ? nonnegative : number)) return false
    const data = values as number[]
    return Number.isFinite(Math.max(...data) - Math.min(...data))
  }
  return true
}

export function parseVisual(source: string): VisualNode[] | null {
  if (source.length > 32_768) return null
  let at = 0, nodes = 0
  const take = (pattern: RegExp) => {
    pattern.lastIndex = at
    const result = pattern.exec(source)?.[0]
    if (result !== undefined) at += result.length
    return result
  }
  const space = () => take(/\s*/y)
  const expect = (pattern: RegExp) => {
    const result = take(pattern)
    if (result === undefined) throw new Error()
    return result
  }
  const value = () => {
    if (source[at] === '"') return JSON.parse(expect(/"(?:[^"\\]|\\[\s\S])*"/y))
    expect(/\{/y)
    const start = at
    take(/(?:"(?:[^"\\]|\\[\s\S])*"|[^"}])*/y)
    const raw = source.slice(start, at).trim()
    expect(/\}/y)
    if (!/^[\[\d-]/.test(raw)) throw new Error()
    return JSON.parse(raw)
  }
  const read = (depth: number): VisualNode => {
    if (depth > 12 || ++nodes > 256) throw new Error()
    expect(/</y)
    const name = expect(/[A-Za-z][A-Za-z0-9]*/y)
    if (!Object.hasOwn(schemas, name)) throw new Error()
    const schema = schemas[name]
    const props: Record<string, unknown> = Object.create(null)
    const node: VisualNode = { name, props, children: [], text: '' }
    let selfClosing = false
    while (true) {
      const gap = space()
      if (take(/\/>/y)) {
        selfClosing = true
        break
      }
      if (take(/>/y)) break
      if (!gap) throw new Error()
      const key = expect(/[A-Za-z][A-Za-z0-9]*/y)
      const rule = key === 'title'
        ? string
        : Object.hasOwn(schema, key)
        ? schema[key]
        : schema[`${key}?`]
      if (!rule || key in props) throw new Error()
      space()
      expect(/=/y)
      space()
      const quoted = source[at] === '"'
      const prop: unknown = value()
      if ((quoted !== (typeof prop === 'string')) || !rule(prop)) throw new Error()
      props[key] = prop
    }
    if (Object.entries(schema).some(([key]) => !key.endsWith('?') && !(key in props))) throw new Error()
    if (!selfClosing) {
      if (containers.has(name)) {
        space()
        while (source[at] === '<' && !source.startsWith('</', at)) {
          node.children.push(read(depth + 1))
          space()
        }
      } else {
        const body = take(/[^<]*/y) ?? ''
        if (textTags.has(name)) {
          if (/^\s*\{[\s\S]*\}\s*$/.test(body) && name !== 'Code' && name !== 'Diff' && name !== 'Log') {
            throw new Error()
          }
          node.text = body.trim()
        } else if (body.trim()) throw new Error()
      }
      expect(/<\//y)
      if (expect(/[A-Za-z][A-Za-z0-9]*/y) !== name) throw new Error()
      space()
      expect(/>/y)
    }
    if (!valid(node)) throw new Error()
    return node
  }
  try {
    const result: VisualNode[] = []
    space()
    while (at < source.length) {
      result.push(read(0))
      space()
    }
    return result.length ? result : null
  } catch {
    return null
  }
}
