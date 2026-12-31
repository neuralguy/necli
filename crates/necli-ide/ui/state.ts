import { Channel, invoke } from '@tauri-apps/api/core'
import { type CommandState, executeAction } from './commands.tsx'
import { Editing } from './editor.tsx'
import { translator } from './locale.ts'
import { applyEvent, callsOf, endActivity, finished, label, runsOf } from './activity.ts'
import type {
  Archive,
  Attachment,
  Buffer,
  Catalogue,
  Cursor,
  Decision,
  Diagnostic,
  Draft,
  Event,
  Git,
  Hit,
  Inspector,
  Item,
  Job,
  Message,
  Modal,
  Mode,
  Outcome,
  Page,
  PanelLayout,
  Project,
  Resource,
  Run,
  SearchResults,
  Section,
  Services,
  SessionInfo,
  SessionRow,
  SettingsPage,
  Side,
  Stored,
  StudioPage,
  Summary,
  Tool,
  TreeAction,
  Turn,
  Worker,
} from './types.ts'

export const basename = (path: string) => path.split('/').pop() || path
export const dirty = (b: Buffer) => b.text !== b.base
const samePaths = (a: string[], b: string[]) =>
  a.length === b.length && a.every((path, i) => path === b[i])
const states: Record<string, [string, string]> = {
  RUNNING: ['В работе', 'In progress'],
  COMPLETED: ['Завершён', 'Completed'],
  FAILED: ['Ошибка', 'Failed'],
  INTERRUPTED: ['Остановлен', 'Interrupted'],
  running: ['Выполняется', 'Running'],
  ok: ['Выполнено', 'Completed'],
  done: ['Готово', 'Done'],
  error: ['Ошибка', 'Error'],
  cancelled: ['Остановлено', 'Cancelled'],
  detached: ['Отсоединено', 'Detached'],
  finished: ['Завершён', 'Finished'],
  failed: ['Ошибка', 'Failed'],
  completed: ['Завершено', 'Completed'],
  timeout: ['Время истекло', 'Timed out'],
  stopping: ['Остановка…', 'Stopping…'],
  waiting: ['Ожидает', 'Waiting'],
  queued: ['В очереди', 'Queued'],
  skipped: ['Пропущено', 'Skipped'],
  in_progress: ['В работе', 'In progress'],
  pending: ['Ожидает', 'Pending'],
  pass: ['Принято', 'Accepted'],
  fail: ['Замечания', 'Issues found'],
  unverified: ['Версия не подтверждена', 'Unverified version'],
  stale: ['Устарела', 'Out of date'],
  passed: ['Пройдена', 'Passed'],
}
export const asBuffer = (r: Resource, preview = false): Buffer => ({
  ...r,
  base: r.text,
  position: 0,
  scroll: 0,
  pinned: false,
  preview,
})
export const blankCursor = (): Cursor => ({ line: 1, column: 1, selected: '', range: '' })
export function checkState(job: Job, current: string | null) {
  if (job.status === 'running' || job.status === 'cancelled' || job.status === 'timeout') {
    return job.status
  }
  if (!job.version || !current) return 'unverified'
  if (job.version !== current) return 'stale'
  return job.exit_code === 0 ? 'passed' : 'error'
}
export const buildPrompt = (draft: Draft) =>
  [draft.text, ...draft.attachments.filter((a) => !a.image).map((a) => `${a.label}\n${a.text}`)].join(
    '\n\n',
  )

export const sizes = { left: 242, right: 354, height: 224 }
const defaultPanels = (): PanelLayout => ({
  code: { left: true, right: false },
  task: { left: true, right: false },
  review: { left: true, right: false },
})

export class Desk {
  private listeners = new Set<() => void>()
  private frame = 0
  private version = 0
  subscribe = (fn: () => void) => {
    this.listeners.add(fn)
    return () => {
      this.listeners.delete(fn)
    }
  }
  getVersion = () => this.version
  redraw = () => {
    if (this.frame) cancelAnimationFrame(this.frame)
    this.frame = 0
    this.version++
    this.listeners.forEach((fn) => fn())
  }
  refresh = () => {
    if (!this.frame) this.frame = requestAnimationFrame(this.redraw)
  }
  private storeTimer = 0
  persist = (redraw = true) => {
    if (redraw) this.refresh()
    clearTimeout(this.storeTimer)
    this.storeTimer = setTimeout(() => this.store(), 240)
  }
  private store() {
    if (!this.project || !this.ready) return
    const data: Stored = {
      paths: this.docs.map((d) => d.path),
      active: this.path,
      page: this.page,
      session: this.session?.id,
      left: this.left,
      right: this.right,
      height: this.height,
      panels: this.panels,
      bottomOpen: this.bottomOpen,
      command: this.command,
      pins: this.docs.filter((d) => d.pinned).map((d) => d.path),
      positions: Object.fromEntries(this.docs.map((d) => [d.path, d.position])),
    }
    localStorage.setItem(this.key, JSON.stringify(data))
  }
  get key() {
    return `necli:${this.catalogue?.profile}:${this.project?.root}`
  }
  notice = ''
  fail = (e: unknown) => {
    this.notice = String(e)
    this.refresh()
  }
  project?: Project
  ready = false
  trusted = false
  page: Page = 'code'
  section: Section = 'files'
  private codeTab: Inspector = 'chat'
  private taskTab: Inspector = 'stats'
  get inspector() {
    return this.page === 'task' ? this.taskTab : this.codeTab
  }
  focusPrompt = false
  focusExplorer = false
  studio: StudioPage = 'results'
  private settingsFrom: Page | 'chat' = 'code'
  settingsPage?: SettingsPage
  modal: Modal = null
  theme = localStorage.getItem('theme') || 'dark'
  get lang() {
    return this.catalogue?.language === 'ru' ? 'ru' : 'en'
  }
  get tr() {
    return translator(this.lang)
  }
  pretty(n: number | undefined) {
    return n?.toLocaleString(this.lang) ?? '—'
  }
  cost(estimate: number, known?: boolean) {
    if (known === false) return '—'
    return estimate.toLocaleString(this.lang, {
      style: 'currency',
      currency: 'USD',
      maximumFractionDigits: 8,
    })
  }
  stateLabel(state: string) {
    return Object.hasOwn(states, state) ? this.tr(...states[state]) : state
  }
  profileColors = localStorage.getItem('profile-colors') === 'true'
  get themeStyle() {
    const c = this.catalogue?.colors
    if (!this.profileColors || !c || this.catalogue?.variant !== this.theme) return {}
    return Object.fromEntries(
      Object.entries({
        '--mint': c.accent,
        '--text': c.fg_primary,
        '--dim': c.dim_text,
        '--muted': c.dim_alt,
        '--blue': c.info,
        '--purple': c.subagent,
        '--red': c.error,
        '--gold': c.warning,
        '--bg': c.bg_output,
        '--panel': c.bg_code,
        '--raised': c.bg_input,
        '--tint': c.bg_select,
        '--soft': c.bg_code_highlight,
        '--border': c.muted,
      }).filter(([, v]) => /^#[a-fA-F0-9]{6}$/.test(v)),
    )
  }
  font = Number(localStorage.getItem('font')) || 14
  wrapped = localStorage.getItem('wrap') === 'true'
  tabSize = Number(localStorage.getItem('tabSize')) || 4
  left = sizes.left
  right = sizes.right
  height = sizes.height
  private panels = defaultPanels()
  bottomOpen = false
  drawer?: Side
  get workspace() {
    const page = this.page
    return page === 'code' || page === 'task' || page === 'review' ? page : undefined
  }
  get hasInspector() {
    return this.page === 'code' || this.page === 'task'
  }
  get hasSidebar() {
    if (this.page === 'task') {
      return !!(this.session || this.turns.length || this.history.length || this.allProjects ||
        this.sessionBrowser)
    }
    if (this.page === 'review') return !!this.turn || this.trusted && !this.gitError
    return this.page === 'code'
  }
  private docked(side: Side) {
    return innerWidth >= (side === 'left' ? 940 : 1180)
  }
  resize() {
    if (this.drawer && this.docked(this.drawer)) this.drawer = undefined
    this.refresh()
  }
  private layout(side: Side) {
    if (side === 'left' ? !this.hasSidebar : !this.hasInspector) return
    return this.workspace && this.panels[this.workspace]
  }
  visible(side: Side) {
    const layout = this.layout(side)
    return !!layout && (this.docked(side) ? layout[side] : this.drawer === side)
  }
  panel(side: Side, open = !this.visible(side)) {
    const layout = this.layout(side)
    if (!layout) return
    this.drawer = undefined
    if (this.docked(side)) layout[side] = open
    else if (open) this.drawer = side
    if (!open) this.editing.view?.focus()
    this.persist()
  }
  resetPanels() {
    this.panels = defaultPanels()
    if (this.settingsFrom === 'chat') this.settingsFrom = 'code'
    this.codeTab = 'chat'
    this.taskTab = 'stats'
    Object.assign(this, sizes)
    this.bottomOpen = false
    this.drawer = undefined
    this.persist()
  }
  menu = ''
  catalogue?: Catalogue
  commandView?: CommandState
  shortcuts: Record<string, string> = JSON.parse(localStorage.getItem('ide-shortcuts') || '{}')
  bindKey(original: string, key: string, keys: readonly (readonly [string, string])[]) {
    const next = { ...this.shortcuts }
    if (!original) this.shortcuts = {}
    else {
      if (key === original) delete next[original]
      else next[original] = key
      if (
        key === 'Ctrl R' || key && keys.some(([, id]) => id !== original && (next[id] ?? id) === key)
      ) {
        if (this.commandView) {
          this.commandView.error = this.tr('Сочетание занято', 'Shortcut already in use')
        }
        this.refresh()
        return
      }
      this.shortcuts = next
    }
    if (this.commandView) this.commandView.error = ''
    localStorage.setItem('ide-shortcuts', JSON.stringify(this.shortcuts))
    this.refresh()
  }
  profileAction(action: string, label: string) {
    return executeAction(this, action, label).catch(this.fail)
  }
  savedPlan?: Archive['plan']
  update?: string
  async checkUpdate(manual = false) {
    if (!manual && !this.catalogue?.updates) return
    try {
      this.update = await invoke<string | undefined>('check_update')
      if (manual && !this.update) this.fail(this.tr('Новых релизов нет', 'No new releases'))
      this.refresh()
    } catch (e) {
      if (manual) this.fail(e)
    }
  }
  allProjects = false
  sessionBrowser = false
  waiting = false
  private readingInbox = false
  private continuing = false
  private pendingSwitch?: { id?: string; branch: boolean }
  private bridgeSession?: string
  async inbox() {
    if (
      this.readingInbox || this.busy || this.sending || this.loading || this.commandView ||
      !this.trusted || !this.catalogue?.connected
    ) return
    this.readingInbox = true
    try {
      const msg = await invoke<
        {
          connected: boolean
          session?: string
          provider: string
          model: string
          mode: Mode
          message?: { id: string; text: string }
        } | null
      >('telegram_inbox')
      if (!msg || this.busy || this.loading || this.commandView) return
      this.catalogue.connected = msg.connected
      if (!msg.connected) {
        this.refresh()
        return
      }
      const target = msg.session ?? undefined
      if (target !== this.bridgeSession && target !== this.session?.id) await this.switchSession(target)
      if (target !== this.session?.id) return
      this.bridgeSession = target
      if (!msg.message || !msg.model || this.busy || this.loading || this.commandView) return
      this.showChat()
      await this.start({
        remote: msg.message.id,
        prompt: msg.message.text,
        provider: msg.provider,
        model: msg.model,
        mode: msg.mode,
        images: [],
      })
    } catch (e) {
      this.fail(e)
    } finally {
      this.readingInbox = false
    }
  }
  async sendSupplement() {
    const item = this.queue[0], turn = this.last
    if (
      !this.waiting || this.continuing || !turn || !item || item.images.length || item.remote ||
      item.prompt.includes('@') || item.provider !== turn.provider || item.model !== turn.model ||
      item.mode !== turn.mode
    ) return
    this.continuing = true
    try {
      if (await invoke<boolean>('supplement', { text: item.prompt })) {
        const i = this.queue.indexOf(item)
        if (i !== -1) this.queue.splice(i, 1)
        turn.log.push({ kind: 'decision', text: this.tr('Дополнение · ', 'Follow-up · ') + item.prompt })
        this.refresh()
      }
    } catch (e) {
      this.fail(e)
    } finally {
      this.continuing = false
    }
  }
  get plan() {
    return this.turns.findLast((t) => t.plan)?.plan ?? this.savedPlan
  }
  get localInput() {
    return this.draft.text.trimStart().startsWith('!')
  }
  provider = ''
  model = ''
  mode: Mode = 'agent'
  services?: Services
  loadingTools = false
  toolsError = ''
  configuring = ''
  files: string[] = []
  folders: string[] = []
  treePath = ''
  editingTree = false
  private truncated = false
  private skipped = 0
  get fileNote() {
    return [
      this.truncated ? this.tr('Первые 50 000 файлов', 'First 50,000 files') : '',
      this.skipped ? `${this.tr('Недоступно', 'Unavailable')}: ${this.skipped}` : '',
    ].filter(Boolean).join(' · ')
  }
  expanded = new Set(['src'])
  docs: Buffer[] = []
  path = ''
  private opening = 0
  following?: Turn | Worker
  private followRun?: Run
  workerDoc?: Buffer & { owner: string }
  editing = new Editing()
  cursor = blankCursor()
  target?: Buffer
  searchText = ''
  searchFilter = ''
  searchError = ''
  matches?: SearchResults
  sensitive = false
  regexp = false
  searching = false
  private searchSeq = 0
  private searchTimer = 0
  git?: Git
  gitError = ''
  gitPath = ''
  stagedDiff = false
  commitMessage = ''
  history: SessionRow[] = []
  session?: SessionInfo | Summary
  old: Message[] = []
  turns: Turn[] = []
  swarmRun?: Run
  swarmIndex?: number
  workerView?: { run: Run; worker: Worker }
  get runs() {
    return [...this.old.flatMap((m) => m.role === 'run' ? [m.run] : []), ...this.turns.flatMap(runsOf)]
  }
  async loadRun(run: Run) {
    if (!run.archived || run.loading || run.tasks.length) return
    run.loading = true
    run.loadError = undefined
    this.refresh()
    try {
      run.tasks = await invoke<Worker[]>('archived_run', { id: this.session?.id, run: run.run })
      run.archived = false
      if (this.old.some((m) => m.role === 'run' && m.run === run)) this.old = this.old.slice()
    } catch (e) {
      run.loadError = String(e)
    } finally {
      run.loading = false
      this.refresh()
    }
  }
  showSwarm(run?: Run, worker?: Worker) {
    this.swarmRun = run
    this.swarmIndex = worker?.index
    this.navigate('swarm')
  }
  viewWorker(run: Run, worker: Worker) {
    if (this.following !== worker) this.unfollow()
    this.workerView = { run, worker }
    this.refresh()
  }
  backToChat() {
    this.workerView = undefined
    this.refresh()
  }
  selectedTurn = ''
  changePath = ''
  review: 'turn' | 'git' = 'turn'
  pending: Decision[] = []
  queue: Item[] = []
  stopping = false
  private sending = false
  loading = false
  draft: Draft = { text: '', attachments: [] }
  private drafts = new Map<string, { draft: Draft; queue: Item[] }>()
  check?: Job
  jobs: Job[] = []
  current: string | null = null
  command = ''
  focusCommand = false
  preparing = false
  output: 'output' | 'history' | 'terminal' | 'problems' = 'terminal'
  terminals: { id: number; done: boolean }[] = []
  terminalId = 0
  private terminalNumber = 0
  focusTerminal = false
  problems?: { path: string; version: string; issues?: Diagnostic[]; error?: string }
  get problemsStale() {
    if (!this.problems) return false
    const { path, version } = this.problems
    const source = this.docs.find((b) => b.path === path)
    return !source || dirty(source) || source.disk !== undefined || source.version !== version
  }
  get diagnosing() {
    return this.problems && !this.problems.issues && !this.problems.error
  }
  materials = new Map<string, Resource[]>()
  material = ''
  get doc() {
    return this.workerDoc || this.docs.find((d) => d.path === this.path)
  }
  get last() {
    return this.turns.at(-1)
  }
  get turn() {
    return this.turns.find((t) => t.id === this.selectedTurn) ?? this.last
  }
  get change() {
    return this.turn?.changes.find((c) => c.path === this.changePath) ?? this.turn?.changes[0]
  }
  get busy() {
    return this.last?.state === 'RUNNING'
  }
  get running() {
    return this.preparing || this.jobs[0]?.status === 'running'
  }
  get heading() {
    return this.session?.title || this.last?.prompt.split('\n')[0].slice(0, 55) ||
      this.tr('Новая сессия', 'New session')
  }
  get canSend() {
    return !this.commandView && !!this.draft.text.trim() && !this.loading &&
      (this.localInput || !!this.model && !!this.provider)
  }
  get outgoing() {
    return buildPrompt(this.draft)
  }
  get sessionKey() {
    return this.session?.id ?? 'new'
  }
  get requests() {
    return this.pending.length + this.docs.filter((d) => d.disk !== undefined).length
  }
  openModal(m: Modal, path = '') {
    this.treePath = path
    this.opening++
    this.modal = m
    this.menu = ''
    this.refresh()
  }
  themeToggle() {
    this.theme = this.theme === 'dark' ? 'light' : 'dark'
    this.profileColors = false
    localStorage.setItem('profile-colors', 'false')
    localStorage.setItem('theme', this.theme)
    this.refresh()
  }
  navigate(next: Page) {
    this.opening++
    if (next !== 'code') this.unfollow()
    if (next === 'settings' && this.page !== 'settings') {
      this.settingsPage ??= this.model ? 'editor' : 'models'
      this.settingsFrom = this.page === 'code' && this.inspector === 'chat' && this.visible('right')
        ? 'chat'
        : this.page
    }
    this.menu = ''
    this.drawer = undefined
    this.page = next
    if (next === 'review') {
      if (!this.turn) this.review = 'git'
      if (this.review === 'git') this.loadGit()
    }
    this.persist()
  }
  showCode() {
    this.navigate('code')
    if (this.doc) this.editing.jump = { path: this.doc.path }
  }
  openSettings(section: SettingsPage) {
    this.settingsPage = section
    this.navigate('settings')
  }
  closeSettings() {
    if (this.settingsFrom === 'code') this.showCode()
    else if (this.settingsFrom === 'chat') {
      this.navigate('code')
      this.showChat()
    } else if (this.settingsFrom === 'task') this.showChat(true)
    else this.navigate(this.settingsFrom)
  }
  explore(section: Section) {
    this.navigate('code')
    this.section = section
    this.panel('left', true)
    if (section === 'files') this.revealPath()
    else if (!this.searchText && !this.regexp && this.editing.view?.hasFocus) {
      const text = this.cursor.selected
      if (text && !text.includes('\n')) {
        this.searchText = text
        this.search()
      }
    }
    this.focusExplorer = true
  }
  inspect(tab: Inspector) {
    if (this.page === 'task') this.taskTab = tab
    else this.codeTab = tab
    this.panel('right', true)
  }
  showChat(full = false) {
    this.workerView = undefined
    if (!full && this.page === 'code') this.inspect('chat')
    else if (this.page !== 'task') this.navigate('task')
    else this.drawer = undefined
    this.focusPrompt = true
    this.refresh()
  }
  async init() {
    this.project = await invoke<Project>('project')
    this.trusted = this.project.trusted
    await Promise.all([this.index(), this.loadModels(), this.loadHistory()])
    const stored = localStorage.getItem(this.key)
    if (stored) {
      const s: Stored = JSON.parse(stored)
      this.left = s.left
      this.right = s.right
      this.height = s.height
      if (s.panels) this.panels = s.panels
      this.bottomOpen = !!s.bottomOpen
      this.command = s.command
      for (const path of s.paths) {
        if (!this.files.includes(path)) continue
        try {
          const b = asBuffer(await invoke<Resource>('read_file', { path }))
          b.pinned = s.pins.includes(path)
          b.position = s.positions[path] || 0
          this.docs.push(b)
        } catch (e) {
          this.fail(e)
        }
      }
      this.path = this.docs.find((d) => d.path === s.active)?.path || this.docs[0]?.path || ''
      this.revealPath()
      if (
        !this.catalogue?.startup?.resume && s.session && this.history.some((h) => h.id === s.session)
      ) await this.switchSession(s.session)
      this.navigate(s.page)
      if (s.page === 'code' && this.path) this.editing.jump = { path: this.path }
    } else {
      const path = [
        'src/main.rs',
        'src/lib.rs',
        'src/main.ts',
        'src/index.ts',
        'src/search.rs',
        'main.py',
        'index.html',
        'README.md',
      ].find((f) => this.files.includes(f))
      if (path) await this.open(path)
    }
    if (this.catalogue?.variant && (!localStorage.getItem('theme') || this.profileColors)) {
      this.theme = this.catalogue.variant
      this.profileColors = true
    }
    const startup = this.catalogue?.startup
    if (startup?.api || startup?.model) {
      const p = this.catalogue?.providers.find((x) => x.id === (startup.api || this.provider))
      const model = startup.model || p?.defaultModel || p?.models[0]?.model_id
      if (p && model && p.models.some((m) => m.model_id === model)) {
        this.provider = p.id
        this.model = model
      } else this.fail(this.tr('Запрошенная модель недоступна', 'Requested model is unavailable'))
    }
    if (startup?.resume) {
      await this.switchSession(startup.resume)
      this.showChat(true)
    } else if (!this.session && this.trusted && this.catalogue?.telegram) await this.activate()
    if (!this.model && this.catalogue && !stored) this.openSettings('models')
    this.ready = true
    this.checkUpdate()
    this.persist()
  }
  async activate(session?: string) {
    if (this.trusted && this.catalogue) {
      this.catalogue.connected = await invoke<boolean>('activate', {
        session: session ?? null,
        provider: this.provider,
        model: this.model,
      })
    }
  }
  async trust() {
    if (!this.trusted) {
      this.trusted = await invoke<boolean>('trust')
      if (this.trusted) {
        this.loadGit()
        await this.activate(this.session?.id)
      }
      this.refresh()
    }
    return this.trusted
  }
  choose = () => invoke('choose_folder').catch(this.fail)
  async index() {
    const { paths, folders, truncated, skipped } = await invoke<
      { paths: string[]; folders: string[]; truncated: boolean; skipped: number }
    >('list_files')
    const sameFiles = samePaths(this.files, paths), sameFolders = samePaths(this.folders, folders)
    if (
      this.ready && sameFiles && sameFolders && this.truncated === truncated && this.skipped === skipped
    ) return
    if (!sameFiles) this.files = paths
    if (!sameFolders) this.folders = folders
    this.truncated = truncated
    this.skipped = skipped
    if (!this.ready) {
      this.command = paths.includes('Cargo.toml')
        ? 'cargo test'
        : paths.includes('package.json')
        ? 'npm test'
        : paths.includes('pyproject.toml')
        ? 'python -m pytest'
        : ''
    }
    this.refresh()
  }
  toggleFolder(path: string) {
    const expanded = new Set(this.expanded)
    if (!expanded.delete(path)) expanded.add(path)
    this.expanded = expanded
    this.redraw()
  }
  private revealPath() {
    const path = this.workerDoc?.path ?? this.path
    let expanded = this.expanded
    for (let i = path.indexOf('/'); i >= 0; i = path.indexOf('/', i + 1)) {
      const folder = path.slice(0, i)
      if (expanded.has(folder)) continue
      if (expanded === this.expanded) expanded = new Set(expanded)
      expanded.add(folder)
    }
    this.expanded = expanded
  }
  private projectPath(name: string) {
    const normalized = name.replaceAll('\\', '/')
    const root = this.project?.root.replaceAll('\\', '/').replace(/\/$/, '')
    const path = root != null && normalized.startsWith(root + '/')
      ? normalized.slice(root.length + 1)
      : normalized
    if (
      !path || path.startsWith('/') || /^[a-z]:/i.test(path) || path.includes('\0') || path.endsWith('/')
    ) return
    const parts = path.split('/').filter((s) => s && s !== '.')
    if (!parts.length || parts.some((s) => s === '..' || ['.git', '.data'].includes(s.toLowerCase()))) {
      return
    }
    return parts.join('/')
  }
  toolPath(call: Tool) {
    if (!call.path) return
    const path = this.projectPath(call.path)
    if (!path || this.folders.includes(path)) return
    return path
  }
  openProjectFile(name: string) {
    const path = this.projectPath(name)
    if (!path) {
      return this.fail(this.tr('Файл недоступен в этом проекте', 'File unavailable in this project'))
    }
    return this.open(path, true)
  }
  unfollow() {
    if (!this.following) return
    this.opening++
    this.following = undefined
    this.followRun = undefined
    this.refresh()
  }
  follow(agent: Turn | Worker, run?: Run) {
    if (!this.busy || this.stopping || run?.state || ('index' in agent && finished(agent))) return
    this.navigate('code')
    this.following = agent
    this.followRun = run
    this.workerView = run && 'index' in agent ? { run, worker: agent } : undefined
    this.codeTab = 'chat'
    if (this.docked('right')) this.panel('right', true)
    const call = callsOf(agent).findLast((c) => c.status !== 'error' && this.toolPath(c))
    if (call) return this.openCall(call, run, 'index' in agent ? agent : undefined, true)
  }
  async openCall(call: Tool, run?: Run, worker?: Worker, automatic = false) {
    const path = this.toolPath(call)
    if (!path) return
    if (
      automatic &&
      (this.modal || this.menu || this.drawer || this.page !== 'code' || call.status === 'error')
    ) return
    const hit = call.line && call.line > 0 ? { line: call.line, start: 0, length: 0 } : undefined
    if (!automatic && run && worker && this.page === 'swarm') {
      this.workerView = { run, worker }
      this.codeTab = 'chat'
      if (this.docked('right')) this.panels.code.right = true
    }
    if (call.isolated && run && worker && !run.state) {
      if (!automatic) this.unfollow()
      const request = ++this.opening
      try {
        const r = await invoke<Resource>('worker_file', { run: run.run, index: worker.index, path })
        if (request !== this.opening) return
        if (!automatic) this.navigate('code')
        this.workerDoc = { ...asBuffer(r, true), owner: label(worker.index) }
        this.revealPath()
        this.editing.jump = { path, ...hit, passive: automatic }
        this.refresh()
      } catch (e) {
        if (request === this.opening && !automatic) this.fail(e)
      }
      return
    }
    if (automatic && call.isolated) return
    return this.open(path, true, hit, this.fail, automatic)
  }
  async open(
    path: string,
    preview = false,
    hit?: Pick<Hit, 'line' | 'start' | 'length'>,
    onError = this.fail,
    automatic = false,
  ) {
    if (!automatic) this.unfollow()
    const request = ++this.opening
    try {
      let b = this.docs.find((d) => d.path === path)
      if (automatic && b && !dirty(b)) {
        await this.syncDoc(b)
        if (request !== this.opening) return
        b = this.docs.find((d) => d.path === path)
      }
      if (!b) {
        const r = await invoke<Resource>('read_file', { path, textOnly: automatic })
        if (request !== this.opening) return
        if (r.kind !== 'text') {
          if (automatic) return
          this.record(r)
          this.material = path
          this.studio = 'results'
          this.openModal(null)
          this.navigate('studio')
          return
        }
        const slot = preview
          ? this.docs.findIndex((d) => d.preview && !d.pinned && !dirty(d) && d.disk === undefined)
          : -1
        b = asBuffer(r, preview)
        if (slot < 0) this.docs.push(b)
        else this.docs.splice(slot, 1, b)
      }
      if (!preview) b.preview = false
      this.workerDoc = undefined
      this.path = path
      this.revealPath()
      if (!automatic) {
        this.openModal(null)
        this.navigate('code')
      } else this.persist()
      this.editing.jump = hit ? { path, line: hit.line, start: hit.start, length: hit.length } : { path }
      if (automatic) this.editing.jump.passive = true
    } catch (e) {
      if (!automatic && request === this.opening) onError(e)
    }
  }
  cycleTab(delta: number) {
    const index = this.docs.findIndex((b) => b.path === this.path)
    const next = this.docs[(index + delta + this.docs.length) % this.docs.length]
    return this.open(next.path, next.preview)
  }
  onEdit = (cursor: Cursor, changed: boolean, tabChanged = changed) => {
    const previous = this.cursor, hit = this.matches && this.activeHit
    this.cursor = cursor
    if (changed) {
      this.unfollow()
      this.refreshMatches()
    }
    const selection = !!previous.selected !== !!cursor.selected ||
      !!cursor.selected && previous.range !== cursor.range
    this.persist(tabChanged || selection || hit !== (this.matches && this.activeHit))
    if (previous.line !== cursor.line || previous.column !== cursor.column) {
      this.listeners.forEach((fn) => fn())
    }
  }
  close(b: Buffer, discard = false) {
    this.unfollow()
    if (b === this.workerDoc) {
      this.workerDoc = undefined
      this.revealPath()
      this.opening++
      this.refresh()
      return
    }
    if (!discard && this.saving.has(b)) {
      this.save(b).then((saved) => {
        if (saved && !dirty(b)) this.close(b)
      })
      return
    }
    if (!discard && dirty(b)) {
      this.target = b
      this.openModal('close')
      return
    }
    const i = this.docs.indexOf(b)
    if (i < 0) return
    this.docs.splice(i, 1)
    if (dirty(b)) this.refreshMatches()
    if (this.path === b.path) {
      this.path = this.docs[Math.min(i, this.docs.length - 1)]?.path || ''
      this.revealPath()
      if (this.path && this.page === 'code') this.editing.jump = { path: this.path }
    }
    this.openModal(null)
    this.persist()
  }
  private saving = new WeakMap<Buffer, Promise<boolean>>()
  autosave = (b: Buffer) => {
    if (this.docs.includes(b) && b.disk === undefined && (dirty(b) || this.saving.has(b))) {
      return this.save(b)
    }
  }
  async saveAll() {
    for (const b of this.docs.filter(dirty)) if (!await this.save(b)) return false
    return !this.docs.some(dirty)
  }
  async save(b = this.doc, overwrite = false): Promise<boolean> {
    if (!b || b === this.workerDoc) return false
    const pending = this.saving.get(b)
    if (pending) {
      if (!await pending) return false
      return !dirty(b) || this.save(b, overwrite)
    }
    if (!overwrite && b.disk !== undefined) {
      this.target = b
      this.openModal('conflict')
      return false
    }
    const write = this.write(b, overwrite)
    this.saving.set(b, write)
    try {
      return await write
    } finally {
      this.saving.delete(b)
    }
  }
  private async write(b: Buffer, overwrite: boolean) {
    const text = b.text
    try {
      const version = await invoke<string>('save_file', {
        path: b.path,
        text,
        version: overwrite ? b.disk?.version ?? null : b.version,
      })
      b.version = version
      b.base = text
      b.disk = undefined
      b.preview = false
      this.current = null
      this.refreshMatches()
      this.persist()
      this.syncSnapshot()
      if (this.git) this.loadGit()
      return true
    } catch (e) {
      await this.syncDoc(b)
      if (b.disk !== undefined) {
        this.target = b
        this.openModal('conflict')
      } else this.fail(e)
      return false
    }
  }
  async editTree(action: TreeAction, input: string) {
    if (this.editingTree) return
    const path = this.treePath
    const parent = action === 'rename' ? path.slice(0, path.lastIndexOf('/') + 1) : path && path + '/'
    const name = input.replaceAll('\\', '/')
    const target = parent + name
    if (action !== 'delete' && (!name.trim() || this.projectPath(target) !== target)) {
      return this.fail(this.tr('Укажите путь внутри проекта', 'Enter a path inside the project'))
    }
    this.notice = ''
    this.editingTree = true
    this.refresh()
    try {
      if (action === 'new') {
        await invoke('save_file', { path: target, version: null, text: '' })
      } else if (action === 'folder') {
        await invoke('edit_tree', { path: target, edit: { action } })
        if (path) this.expanded = new Set(this.expanded).add(path)
      } else {
        const inside = (p: string) => p === path || p.startsWith(path + '/')
        const affected = this.docs.filter((b) => inside(b.path))
        for (const b of affected) {
          if ((dirty(b) || this.saving.has(b)) && !await this.save(b)) return
        }
        if (action === 'rename') {
          await invoke('edit_tree', { path, edit: { action, target } })
          const move = (p: string) => inside(p) ? target + p.slice(path.length) : p
          for (const b of affected) {
            b.path = move(b.path)
            if (b.disk) b.disk.path = b.path
          }
          this.path = move(this.path)
          this.expanded = new Set([...this.expanded].map(move))
        } else {
          await invoke('edit_tree', { path, edit: { action, folder: this.folders.includes(path) } })
          this.docs = this.docs.filter((b) => !inside(b.path))
          if (inside(this.path)) this.path = this.docs[0]?.path ?? ''
          this.expanded = new Set([...this.expanded].filter((p) => !inside(p)))
        }
        this.revealPath()
      }
      this.openModal(null)
      this.persist()
      this.refreshMatches()
      this.syncSnapshot()
      if (this.git) this.loadGit()
      await this.index()
      if (action === 'new') await this.open(target)
    } catch (e) {
      this.fail(e)
    } finally {
      this.editingTree = false
      this.refresh()
    }
  }
  reload(b: Buffer) {
    if (b.disk) {
      const i = this.docs.indexOf(b)
      this.docs[i] = { ...asBuffer(b.disk), pinned: b.pinned, position: b.position }
      this.refreshMatches()
      this.openModal(null)
      this.persist()
    } else this.close(b, true)
  }
  async syncDoc(b: Buffer) {
    const { path, version } = b
    const outdated = () => path !== b.path || version !== b.version || !this.docs.includes(b)
    try {
      const disk = await invoke<Resource | null>('read_file', { path, knownVersion: version })
      if (outdated()) return
      if (!disk) {
        if (b.disk === undefined) return
        b.disk = undefined
      } else if (dirty(b) || disk.kind !== 'text') {
        if (b.disk?.version === disk.version) return
        b.disk = disk
      } else {
        const i = this.docs.indexOf(b)
        this.docs[i] = {
          ...asBuffer(disk, b.preview),
          position: b.position,
          scroll: b.scroll,
          pinned: b.pinned,
        }
        this.refreshMatches()
      }
    } catch (e) {
      if (outdated()) return
      if (this.files.includes(path)) return this.fail(e)
      if (b.disk === null) return
      b.disk = null
    }
    this.refresh()
  }
  private syncing = false
  async sync() {
    if (this.syncing || !this.ready) return
    this.syncing = true
    try {
      await this.index()
      await Promise.all(this.docs.map((b) => this.syncDoc(b)))
      if (this.git) this.loadGit()
      await this.syncSnapshot()
    } catch (e) {
      this.fail(e)
    } finally {
      this.syncing = false
    }
  }
  private snapshotSeq = 0
  async syncSnapshot() {
    const n = ++this.snapshotSeq
    if (!this.jobs.length && !this.turn) return
    try {
      const version = await invoke<string | null>('snapshot')
      if (n !== this.snapshotSeq || this.current === version) return
      this.current = version
      this.refresh()
    } catch (e) {
      if (n !== this.snapshotSeq) return
      this.current = null
      this.fail(e)
    }
  }
  get activeHit() {
    const group = this.matches?.files.find((f) => f.path === this.path)
    const { line, column, selected } = this.cursor
    return group?.hits.find((h) =>
      h.line === line && h.start + h.length + 1 === column && h.length === selected.length
    )
  }
  stepMatch(delta: 1 | -1) {
    if (!this.matches?.files.length) return
    const hits = this.matches.files.flatMap(({ path, hits }) => hits.map((hit) => ({ path, hit })))
    const active = this.activeHit
    const index = active ? hits.findIndex(({ hit }) => hit === active) : delta > 0 ? -1 : 0
    const next = hits[(index + delta + hits.length) % hits.length]
    return this.open(next.path, true, next.hit)
  }
  private refreshMatches() {
    if (!this.searchText) return
    if (this.page === 'code' && this.section === 'search' && this.visible('left')) this.search(true)
    else this.clearMatches()
  }
  private clearMatches() {
    clearTimeout(this.searchTimer)
    this.searchSeq++
    this.searching = false
    this.matches = undefined
    this.searchError = ''
  }
  search(delayed = false) {
    this.clearMatches()
    const seq = this.searchSeq
    this.searching = !!this.searchText
    this.refresh()
    if (!this.searching) return
    if (!delayed) return this.runSearch(seq)
    this.searchTimer = setTimeout(() => this.runSearch(seq), 190)
  }
  private async runSearch(seq: number) {
    const buffers = Object.fromEntries(this.docs.filter(dirty).map((b) => [b.path, b.text]))
    try {
      const r = await invoke<SearchResults>('search', {
        query: this.searchText,
        filter: this.searchFilter,
        regexp: this.regexp,
        sensitive: this.sensitive,
        buffers,
      })
      if (seq !== this.searchSeq) return
      this.matches = r
      return r
    } catch (e) {
      if (seq === this.searchSeq) this.searchError = String(e)
    } finally {
      if (seq === this.searchSeq) this.searching = false
      this.refresh()
    }
  }
  async loadGit() {
    if (!this.trusted) return
    try {
      this.git = await invoke<Git>('repository', { action: 'status' })
      this.gitError = ''
      if (!this.git.files.some((f) => f.path === this.gitPath)) {
        this.gitPath = this.git.files[0]?.path || ''
      }
      if (!this.git.staged.includes(this.gitPath)) this.stagedDiff = false
    } catch (e) {
      this.gitError = String(e)
      this.git = undefined
      this.gitPath = ''
      if (this.drawer === 'left' && !this.hasSidebar) this.drawer = undefined
    }
    this.refresh()
  }
  async gitAction(action: string, path?: string, message?: string) {
    try {
      const result = await invoke<string>('repository', { action, path, message })
      if (result) this.fail(result)
      await this.loadGit()
      this.refresh()
      return true
    } catch (e) {
      this.fail(e)
      return false
    }
  }
  toggleOutput() {
    if (this.page !== 'code' || !this.bottomOpen) {
      if (this.output === 'terminal') return this.showTerminal()
      this.showOutput(this.output)
    } else {
      this.bottomOpen = false
      this.editing.view?.focus()
      this.persist()
    }
  }
  showOutput(tab: Desk['output']) {
    this.focusTerminal = tab === 'terminal'
    this.output = tab
    this.bottomOpen = true
    this.navigate('code')
  }
  async checkCommand(cmd = this.command) {
    if (this.running || !cmd.trim()) {
      if (this.running) this.check = this.jobs[0]
      else this.focusCommand = true
      this.showOutput('output')
      return
    }
    this.preparing = true
    this.refresh()
    try {
      if (!await this.trust()) return
      this.command = cmd
      this.showOutput('output')
      const start = await invoke<{ id: string; version: string | null }>('run_check', { command: cmd })
      const job: Job = {
        ...start,
        turn: this.turn?.id,
        command: cmd,
        time: new Date().toLocaleTimeString(this.lang),
        started_at: 0,
        finished_at: 0,
        status: 'running',
        exit_code: -1,
        output: '',
      }
      this.current = start.version
      this.check = job
      this.jobs.unshift(job)
      this.persist()
      const tick = async () => {
        try {
          const cancel = this.cancelRequested
          Object.assign(job, await invoke('check_output', { id: job.id, cancel }))
          if (cancel || job.status !== 'running') this.cancelRequested = false
          this.refresh()
          if (job.status === 'running') setTimeout(tick, 180)
          else await this.sync()
        } catch (e) {
          this.cancelRequested = false
          job.status = 'error'
          this.fail(e)
        }
      }
      return tick()
    } catch (e) {
      this.fail(e)
    } finally {
      this.preparing = false
      this.refresh()
    }
  }
  cancelRequested = false
  showTerminal() {
    if (!this.terminalId) return this.newTerminal()
    this.showOutput('terminal')
  }
  async newTerminal() {
    if (!this.trusted && !await this.trust()) return
    this.terminalId = ++this.terminalNumber
    this.terminals.push({ id: this.terminalId, done: false })
    this.showOutput('terminal')
    this.height = Math.max(this.height, 245)
  }
  closeTerminal(id: number) {
    const index = this.terminals.findIndex((t) => t.id === id)
    this.terminals.splice(index, 1)
    if (this.terminalId === id) {
      this.terminalId = this.terminals[Math.min(index, this.terminals.length - 1)]?.id ?? 0
    }
    if (this.terminalId) this.showOutput('terminal')
    else {
      this.toggleOutput()
    }
  }
  async diagnose() {
    const b = this.doc
    this.showOutput('problems')
    if (
      !b || b === this.workerDoc || dirty(b) || b.disk !== undefined ||
      (this.diagnosing && this.problems?.path === b.path)
    ) {
      return
    }
    if (!await this.trust()) return
    const { path, version } = b
    const request: NonNullable<Desk['problems']> = { path, version }
    this.problems = request
    this.refresh()
    try {
      request.issues = await invoke<Diagnostic[]>('diagnostics', { path, version })
    } catch (e) {
      request.error = String(e)
    }
    this.refresh()
  }
  async loadModels(useDefault = false) {
    try {
      const c = await invoke<Catalogue>('models')
      this.catalogue = c
      if (useDefault) {
        this.provider = c.provider
        this.model = c.model
      }
      const p = c.providers.find((p) => p.id === (this.provider || c.provider)) ||
        c.providers.find((p) => p.models.length)
      this.provider = p?.id || ''
      this.model = p?.models.find((m) => m.model_id === (this.model || c.model))?.model_id ||
        p?.defaultModel || p?.models[0]?.model_id || ''
      this.refresh()
    } catch (e) {
      this.fail(e)
    }
  }
  async loadTools(start = false) {
    if (this.loadingTools) return
    this.loadingTools = true
    this.toolsError = ''
    this.refresh()
    try {
      if (start && !await this.trust()) return
      this.services = await invoke<Services>('integrations', { start })
    } catch (e) {
      this.toolsError = String(e)
    } finally {
      this.loadingTools = false
      this.refresh()
    }
  }
  async configure(name: string, value: string | boolean | number | [string, string], scope?: string) {
    if (this.configuring || this.busy) return
    this.configuring = name
    this.refresh()
    try {
      if (scope === 'session' && !await this.trust()) return
      await invoke('configure', scope ? { name, value, scope } : { name, value })
      if (this.services?.tools.some((t) => t.name === name)) await this.loadTools()
      else await this.loadModels()
    } catch (e) {
      this.fail(e)
    } finally {
      this.configuring = ''
      this.refresh()
    }
  }
  async loadHistory() {
    try {
      this.history = await invoke<SessionRow[]>('sessions', { all: this.allProjects })
      this.refresh()
    } catch (e) {
      this.fail(e)
    }
  }
  async sessionAction(s: SessionInfo, action: 'rename' | 'delete' | 'pin' | 'open', title?: string) {
    if (this.busy || this.loading) return
    try {
      await invoke('session_action', { action, id: s.id, title })
      if (action === 'delete') {
        if (this.session?.id === s.id) await this.switchSession()
        this.drafts.delete(s.id)
      }
      if (action === 'rename' && title && this.session?.id === s.id) this.session.title = title.trim()
      await this.loadHistory()
      this.persist()
    } catch (e) {
      this.fail(e)
    }
  }
  async switchSession(id?: string, branch = false) {
    if (this.busy && this.waiting) {
      this.pendingSwitch = { id, branch }
      await this.stop()
      return
    }
    if (this.busy || this.loading || this.sending) return
    this.loading = true
    this.refresh()
    try {
      const archive = id ? await invoke<Archive>('history', { id, branch }) : undefined
      await this.activate(archive?.summary.id)
      if (this.services) await this.loadTools()
      if (this.draft.text || this.draft.attachments.length || this.queue.length) {
        this.drafts.set(this.sessionKey, { draft: this.draft, queue: this.queue })
      }
      this.session = archive?.summary
      this.bridgeSession = this.session?.id
      this.old = archive?.messages || []
      this.savedPlan = archive?.plan
      this.turns = []
      this.unfollow()
      this.workerDoc = undefined
      this.swarmRun = undefined
      this.swarmIndex = undefined
      this.workerView = undefined
      const saved = this.drafts.get(this.sessionKey)
      this.drafts.delete(this.sessionKey)
      this.draft = saved?.draft ?? { text: '', attachments: [] }
      this.queue = saved?.queue ?? []
      this.pending = []
      this.materials.clear()
      this.material = ''
      this.selectedTurn = ''
      this.changePath = ''
      this.review = 'turn'
      this.taskTab = 'stats'
      this.codeTab = 'chat'
      if (this.ready) this.showChat()
      this.openModal(null)
      await this.loadHistory()
    } catch (e) {
      this.fail(e)
    } finally {
      this.loading = false
      this.refresh()
    }
  }
  attach(a: Attachment) {
    this.draft.attachments.push(a)
    this.showChat()
  }
  attachEditor(selection: boolean) {
    const b = this.doc
    if (!b) return
    this.attach({
      path: b.path,
      text: selection ? this.cursor.selected : b.text,
      label: `${b.path}${selection ? ':' + this.cursor.range : ''} · ${
        b === this.workerDoc
          ? this.tr('рабочая копия', 'working copy')
          : dirty(b)
          ? this.tr('буфер', 'buffer')
          : this.tr('диск', 'disk')
      }`,
    })
  }
  async attachFile(path: string) {
    const doc = this.docs.find((b) => b.path === path) ?? await invoke<Resource>('read_file', { path })
    this.attach({
      path,
      text: doc.kind === 'image' ? '' : doc.text,
      label: `${path} · ${'base' in doc ? this.tr('буфер', 'buffer') : this.tr('диск', 'disk')}`,
      image: doc.kind === 'image' ? doc.version : undefined,
    })
  }
  async send() {
    if (!this.canSend || this.sending) return
    if (this.localInput) {
      const line = this.draft.text.trim()
      if (this.draft.attachments.length) {
        return this.fail(
          this.tr(
            'Уберите вложения перед локальной командой',
            'Remove attachments before running a local command',
          ),
        )
      }
      if (this.running) return this.fail(this.tr('Проверка уже запущена', 'A check is already running'))
      this.draft = { text: '', attachments: [] }
      this.refresh()
      return this.checkCommand(line.slice(1).trim())
    }
    this.sending = true
    try {
      if (!await this.trust()) return
    } finally {
      this.sending = false
    }
    const item: Item = {
      mode: this.mode,
      model: this.model,
      provider: this.provider,
      prompt: this.outgoing,
      source: this.draft.text,
      images: this.draft.attachments.flatMap((a) =>
        a.image ? [[a.path, a.image] as [string, string]] : []
      ),
    }
    this.draft = { text: '', attachments: [] }
    this.openModal(null)
    if (this.busy) {
      this.queue.push(item)
      await this.sendSupplement()
      this.refresh()
      return
    }
    await this.start(item)
  }
  receive(turn: Turn, event: Event) {
    const change = applyEvent(turn, event)
    const agent = this.following
    if (!agent) return
    if ('index' in agent && (finished(agent) || this.followRun?.state)) return this.unfollow()
    if (change?.agent !== agent) return
    const call = change.call
    if (call.status && callsOf(agent).findLast((c) => this.toolPath(c)) !== call) return
    return this.openCall(call, this.followRun, 'index' in agent ? agent : undefined, true)
  }
  async start(item: Item) {
    const turn: Turn = {
      id: crypto.randomUUID(),
      prompt: item.prompt,
      model: item.model,
      mode: item.mode,
      state: 'RUNNING',
      status: this.tr('Ожидание ответа', 'Waiting for a response'),
      provider: item.provider,
      started: Date.now(),
      log: [],
      changes: [],
    }
    this.turns.push(turn)
    this.selectedTurn = turn.id
    this.changePath = ''
    this.review = 'turn'
    this.stopping = false
    this.refresh()
    const output = new Channel<Event>()
    output.onmessage = (event) => {
      if (turn.state !== 'RUNNING') return
      if (event.kind === 'status' && event.waiting !== undefined) {
        this.waiting = event.waiting
        if (this.waiting) this.sendSupplement()
      }
      if (event.kind === 'permission' || event.kind === 'poll') {
        this.pending.push(event)
        if (event.kind === 'poll') {
          event.answers = event.data.steps.map(() => [])
          this.pollTimer(event)
        }
      } else if (event.kind === 'session') {
        this.session ??= { id: event.id, title: event.title }
      } else this.receive(turn, event)
      this.refresh()
    }
    try {
      const r = await invoke<Outcome>('submit', {
        request: {
          provider: item.provider,
          model: item.model,
          mode: item.mode,
          images: item.images,
          text: item.prompt,
          source: item.source,
          reflect: item.reflect,
          remote: item.remote,
          session: this.session?.id ?? null,
        },
        output,
      })
      this.session = r.summary
      this.bridgeSession = r.summary.id
      if (this.catalogue?.telegram && !this.catalogue.connected) await this.loadModels()
      turn.changes = r.changes
      turn.complete = r.complete
      turn.version = r.version
      this.current = r.version
      turn.state = r.turn.state
      this.unfollow()
      const final = r.turn.text
      const prior = turn.log.findLast((e) => e.kind === 'message')
      if (final && (turn.streaming || prior?.kind !== 'message' || prior.text !== final)) {
        applyEvent(turn, { kind: 'message', text: final })
      }
      endActivity(turn)
      this.persist()
      for (const c of turn.changes) {
        if (c.to && c.after !== null) {
          this.record({
            path: c.path,
            text: c.after,
            version: c.to,
            kind: 'text',
            size: new TextEncoder().encode(c.after).length,
          })
        }
      }
      await this.loadHistory()
    } catch (e) {
      turn.state = 'FAILED'
      this.unfollow()
      endActivity(turn)
      turn.log.push({ kind: 'notice', text: String(e) })
    } finally {
      this.waiting = false
      for (const q of this.pending) if (q.kind === 'poll') clearTimeout(q.timer)
      this.pending = []
      this.stopping = false
      this.persist()
      await this.sync()
    }
    if (this.pendingSwitch) {
      const { id, branch } = this.pendingSwitch
      this.pendingSwitch = undefined
      return this.switchSession(id, branch)
    }
    if (turn.state === 'COMPLETED' && this.last === turn && !this.loading && this.queue.length) {
      await this.start(this.queue.shift()!)
    }
  }
  async stop() {
    try {
      await invoke('stop', { force: this.stopping })
      this.pending = []
      this.stopping = true
      this.unfollow()
      this.refresh()
    } catch (e) {
      this.fail(e)
    }
  }
  pollTimer(q: Extract<Decision, { kind: 'poll' }>) {
    clearTimeout(q.timer)
    q.deadline = Date.now() + 30000
    q.timer = setTimeout(() => {
      if (this.pending.includes(q)) this.stepPoll(q, true)
    }, 30000)
  }
  pollActivity(q: Extract<Decision, { kind: 'poll' }>) {
    clearTimeout(q.timer)
    q.deadline = undefined
    this.refresh()
  }
  async stepPoll(q: Extract<Decision, { kind: 'poll' }>, skip = false) {
    this.pollActivity(q)
    const i = q.index ?? 0, answers = q.answers!, custom = q.custom?.trim()
    if (skip) answers[i] = []
    else if (custom && !answers[i].includes(custom)) {
      answers[i] = q.data.steps[i].multiple ? [...answers[i], custom] : [custom]
    }
    q.custom = ''
    if (i + 1 === answers.length) return this.respond(q, answers)
    q.index = i + 1
    this.pollTimer(q)
    this.refresh()
  }
  async respond(q: Decision, answer: boolean | string | string[][]) {
    if (q.kind === 'poll') this.pollActivity(q)
    try {
      await invoke('respond', { id: q.id, answer })
      this.pending = this.pending.filter((p) => p !== q)
      this.last?.log.push({
        kind: 'decision',
        text: q.kind === 'poll' && Array.isArray(answer)
          ? q.data.steps.map((s, i) =>
            `${s.question} · ${answer[i].join(', ') || this.tr('Пропущено', 'Skipped')}`
          ).join(
            '\n',
          )
          : q.kind === 'permission'
          ? `${q.data.operation} · ${
            typeof answer === 'string'
              ? ({
                session: this.tr('разрешено на сессию', 'allowed for this session'),
                process: this.tr('разрешено в окне', 'allowed in this window'),
                forever: this.tr('разрешено всегда', 'always allowed'),
              } as Record<string, string>)[answer]
              : answer
              ? this.tr('разрешено один раз', 'allowed once')
              : this.tr('отказано', 'denied')
          }`
          : '',
      })
      if (!this.requests) this.openModal(null)
      this.refresh()
    } catch (e) {
      this.fail(e)
    }
  }
  record(r: Resource) {
    let list = this.materials.get(r.path)
    if (!list) {
      list = []
      this.materials.set(r.path, list)
    }
    if (list.at(-1)?.version !== r.version) {
      list.push(r)
      if (list.length > 8) list.shift()
    }
    this.refresh()
  }
  async showMaterial(path: string) {
    try {
      const r = await invoke<Resource>('read_file', { path })
      this.record(r)
      this.material = path
      this.studio = 'results'
      this.navigate('studio')
    } catch (e) {
      this.fail(e)
    }
  }
  reviewTurn(t: Turn) {
    this.selectedTurn = t.id
    this.review = 'turn'
    this.changePath = ''
    this.navigate('review')
  }
  requestClose() {
    if (
      this.docs.some(dirty) || this.busy || this.running || this.terminals.some((t) => !t.done) ||
      this.draft.text || this.draft.attachments.length || this.queue.length || this.drafts.size ||
      this.commitMessage.trim()
    ) this.openModal('quit')
    else this.quit()
  }
  quit() {
    this.store()
    invoke('quit').catch(this.fail)
  }
}
