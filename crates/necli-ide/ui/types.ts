export type Project = { root: string; name: string; trusted: boolean }
export type Page = 'code' | 'task' | 'review' | 'swarm' | 'studio' | 'settings'
export type Section = 'files' | 'search'
export type Side = 'left' | 'right'
export type PanelLayout = Record<'code' | 'task' | 'review', Record<Side, boolean>>
export type Inspector = 'chat' | 'plan' | 'stats' | 'checks'
export type TreeAction = 'new' | 'folder' | 'rename' | 'delete'
export type Modal =
  | 'files'
  | 'tabs'
  | 'line'
  | 'commands'
  | 'provider'
  | 'attach'
  | 'material'
  | TreeAction
  | 'close'
  | 'conflict'
  | 'quit'
  | 'pending'
  | 'preview'
  | null
export type Resource = {
  path: string
  version: string
  text: string
  kind: 'text' | 'document' | 'image'
  size: number
}
export type Buffer = Resource & {
  base: string
  disk?: Resource | null
  pinned: boolean
  preview: boolean
  position: number
  scroll: number
}
export type Cursor = { line: number; column: number; selected: string; range: string }
export type Hit = {
  line: number
  start: number
  length: number
  before: string
  matched: string
  after: string
}
export type SearchResults = {
  files: { path: string; buffer: boolean; hits: Hit[] }[]
  skipped: number
  truncated: boolean
}
export type Git = {
  branch: string
  staged: string[]
  files: { path: string; status: string; stats: { added: number; deleted: number; modified: number } }[]
}
export type Commit = { short_sha: string; subject: string; author: string; date: string }
export type Catalogue = {
  display?: { minimal: boolean; blocks: string[]; diff: string }
  statusline?: Record<string, boolean>
  language?: string
  variant?: string
  colors?: Record<string, string>
  updates?: boolean
  version?: string
  startup?: { api?: string; model?: string; resume?: string }
  connected?: boolean
  dictation?: boolean
  pinnedModels: [string, string][]
  providers: {
    id: string
    name: string
    defaultModel: string
    balance?: number
    models: { model_id: string; display_name: string; context_window: number }[]
  }[]
  provider: string
  model: string
  profile: string
  templates: { id: string; name: string; base: string }[]
  telegram: boolean
  silent: boolean
  silentTools: boolean
  efforts: string[]
  effort: string
  subagentLimit: number
  maxSubagents: number
}
export type Services = {
  tools: {
    name: string
    description: string
    enabled: boolean
    required?: boolean
    fixed?: boolean
    scope?: string
    rule: 'ask' | 'allow' | 'deny'
  }[]
  mcp: { id: string; status: string }[]
  lsp: { id: string; enabled: boolean }[]
}
export type Diagnostic = {
  range: {
    start: { line: number; character: number }
    end: { line: number; character: number }
  }
  severity: number | null
  message: string
  source: string | null
  code: number | string | null
}
export type Job = {
  id: string
  version: string | null
  command: string
  output: string
  status: string
  exit_code: number
  started_at: number
  finished_at: number
  cancel_requested?: boolean
  time: string
  turn?: string
}
export type Change = {
  path: string
  before: string | null
  after: string | null
  from: string | null
  to: string | null
  reviewed?: boolean
}
export type SessionInfo = { id: string; title: string; pinned?: boolean }
type SessionMetrics = SessionInfo & {
  messages: number
  updated_at: number
  cost_known?: boolean
}
export type SessionRow = SessionMetrics & {
  working_dir?: string
  cumulative_tokens: number
  cost: number
}
export type Summary = SessionMetrics & {
  context_tokens: number
  total_cost: number
  input_tokens: number
  output_tokens: number
  cache_read_tokens?: number
  subagent_input_tokens?: number
  subagent_output_tokens?: number
  subagent_cache_read_tokens?: number
}
export type Step = { title: string; status: 'pending' | 'in_progress' | 'done' | 'skipped' }
export type Plan = { goal: string; steps: Step[] }
export type Usage = { input: number; output: number; cache: number }
export type Activity =
  | { kind: 'message' | 'stream' | 'reasoning'; text: string }
  | { kind: 'decision'; text: string }
  | { kind: 'notice'; text: string; level?: string }
  | { kind: 'call' | 'job'; call: Tool }
  | { kind: 'run'; run: Run }
export type ActivityLog = {
  log: Activity[]
  usage?: Usage
  started?: number
  elapsed?: number
  iterations?: number
}
export type Worker = Partial<ActivityLog> & {
  index: number
  stream?: string
  label?: string
  role?: string
  phase?: string
  model?: string
  prompt?: string
  depends?: number[]
  state?: string
  verdict?: string
  text?: string
  error?: string
  files?: string[]
  tokens?: number
  branch?: string
  commit?: string
  diffStat?: string
  ranges?: Record<string, string[]>
  criteria?: Record<string, string>
  acceptance?: string[]
  effort?: string
  output?: string
  canStop?: boolean
  stopping?: boolean
  usageSequence?: number
  waiting?: string
}
export type Run = {
  run: string
  name: string
  tasks: Worker[]
  canStop: boolean
  stopping?: boolean
  archived?: boolean
  loading?: boolean
  loadError?: string
  phase?: string
  state?: string
  text?: string
}
export type Question = { question: string; options: string[]; multiple: boolean }
export type Permission = {
  operation: string
  resources: string[]
  risk: { level: string; facts: string[] }
  parameters: Record<string, unknown>
}
export type Decision = { id: string; kind: 'permission'; data: Permission } | {
  id: string
  kind: 'poll'
  data: { steps: Question[] }
  index?: number
  answers?: string[][]
  custom?: string
  deadline?: number
  timer?: number
}
export type Tool = {
  id: string
  name: string
  subtitle?: string
  path?: string
  line?: number
  end?: number
  command?: string
  args?: string
  diff?: string
  exitCode?: number
  isolated?: boolean
  text?: string
  elapsed?: number
  status?: string
  artifacts?: { path: string }[]
}
export type Event =
  | Decision
  | { kind: 'session'; id: string; title: string }
  | {
    kind: 'stream' | 'message' | 'notice' | 'status'
    text: string
    level?: string
    reasoning?: string
    resetReasoning?: boolean
    waiting?: boolean
  }
  | { kind: 'reasoning'; text: string }
  | { kind: 'usage'; usage?: Usage }
  | { kind: 'model'; name: string; provider: string }
  | { kind: 'preview'; name: string }
  | { kind: 'plan'; plan: Plan }
  | ({ kind: 'tool' | 'result' | 'job' } & Tool)
  | ({ kind: 'run' } & Run)
  | ({ kind: 'worker'; run: string } & Worker)
  | {
    kind: 'progress'
    run: string
    index: number
    state: string
    model?: string
    text?: string
    iteration?: number
    elapsed?: number
    usage?: Usage
    call?: Tool
  }
  | { kind: 'phase'; run: string; phase: string; active: boolean }
  | { kind: 'finished'; run: string; results: Worker[]; state: string; text: string }
export type Mode = 'agent' | 'planning' | 'swarm'
export type Turn = ActivityLog & {
  id: string
  prompt: string
  model: string
  mode: Mode
  state: string
  status: string
  provider?: string
  preview?: string
  streaming?: { kind: 'stream' | 'message'; text: string }
  thinking?: { kind: 'reasoning'; text: string }
  plan?: Plan
  changes: Change[]
  version?: string | null
  complete?: boolean
}
export type Outcome = {
  turn: { state: string; text?: string }
  summary: Summary
  version: string | null
  changes: Change[]
  complete: boolean
}
export type Attachment = { path: string; text: string; label: string; image?: string }
export type Draft = { text: string; attachments: Attachment[] }
export type Item = {
  reflect?: boolean
  source?: string
  remote?: string
  prompt: string
  images: [string, string][]
  provider: string
  model: string
  mode: Mode
}
export type Message =
  | { role: 'user'; text: string; model: string }
  | { role: 'assistant'; text: string; model: string; reasoning?: string }
  | { role: 'tool'; call: Tool }
  | { role: 'run'; run: Run }
export type Archive = { messages: Message[]; summary: Summary; plan?: Plan }
export type StudioPage = 'results' | 'stats'
export type SettingsPage = 'editor' | 'project' | 'models' | 'agent' | 'tools' | 'servers' | 'telegram'
export type Stored = {
  paths: string[]
  active: string
  page: Page
  session?: string
  left: number
  right: number
  height: number
  panels?: PanelLayout
  bottomOpen?: boolean
  command: string
  pins: string[]
  positions: Record<string, number>
}
