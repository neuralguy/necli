export function treeRows(tree: Map<string, string[]>, expanded: Set<string>) {
  const rows: {
    path: string
    parent: number
    level: number
    opened?: boolean
    pos: number
    size: number
  }[] = []
  function visit(folder: string, parent: number, level: number) {
    tree.get(folder)?.forEach((path, i, entries) => {
      const opened = tree.has(path) ? expanded.has(path) : undefined
      rows.push({ path, parent, level, opened, pos: i + 1, size: entries.length })
      if (opened) visit(path, rows.length - 1, level + 1)
    })
  }
  visit('', -1, 1)
  return rows
}

export function parseLocation(input: string) {
  const match = /^(.*?):([1-9]\d*)(?::([1-9]\d*))?$/.exec(input.trim())
  if (!match) return { query: input.trim() }
  return {
    query: match[1].trim(),
    target: { line: Number(match[2]), start: Number(match[3] || 1) - 1, length: 0 },
  }
}

export function outputLinks(text: string, root: string, files: Set<string>) {
  const links: { index: number; label: string; path: string; line: number; start: number }[] = []
  const prefix = root.replaceAll('\\', '/').replace(/\/$/, '') + '/'
  const location =
    /(?:^|[\s("'`])(((?:[a-zA-Z]:[\\/])?[^\s"'`():]+)(?::([1-9]\d*)(?::([1-9]\d*))?|\(([1-9]\d*),\s*([1-9]\d*)\)))(?=$|:(?!\d)|[\s),"'`])/g
  for (const match of text.matchAll(location)) {
    const [full, label, name, line, column, row, col] = match
    const normalized = name.replaceAll('\\', '/')
    const path = normalized.startsWith(prefix)
      ? normalized.slice(prefix.length)
      : normalized.replace(/^\.\//, '')
    if (!files.has(path)) continue
    links.push({
      index: match.index + full.length - label.length,
      label,
      path,
      line: Number(line || row),
      start: Number(column || col || 1) - 1,
    })
  }
  return links
}

export function rankFiles(files: string[], query: string, open: string[]) {
  const text = query.trim().toLowerCase().replaceAll('\\', '/')
  if (!text) {
    const opened = new Set(open)
    return [...open, ...files.slice(0, 100).filter((path) => !opened.has(path))].slice(0, 100)
  }
  const terms = text.split(/\s+/)
  const ranked: { path: string; rank: number }[] = []
  for (const path of files) {
    const full = path.toLowerCase()
    const name = full.slice(full.lastIndexOf('/') + 1)
    let rank = 0
    for (const term of terms) {
      if (full === term || name === term) continue
      if (name.startsWith(term)) rank += 1
      else if (name.includes(term)) rank += 2
      else if (full.includes(term)) rank += 3
      else {
        let at = -1
        for (const ch of term) {
          at = full.indexOf(ch, at + 1)
          if (at < 0) break
        }
        if (at < 0) {
          rank = -1
          break
        }
        rank += 4
      }
    }
    if (rank !== -1) ranked.push({ path, rank })
  }
  return ranked.sort((a, b) => a.rank - b.rank || a.path.length - b.path.length).slice(0, 100).map((f) =>
    f.path
  )
}
