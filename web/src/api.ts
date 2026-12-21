export interface Unit {
  unitId: string
  propertyId: string
  name: string
  layout: string
  area: number
  facing: string
  bath: boolean | null
  city: string
  photoFileId?: number | null
  reason?: string
  monthlyRentFen: number
  minutes?: number | null
  petPolicy: string
  publicDescription: string
  district: string
  rentalMode: 'WHOLE' | 'ROOM'
  revision: number
  sourceRef: string
  route?: { source: string; checkedAt: string; origin: string; condition: string }
}
export interface Rule {
  id: string
  title: string
  version: number
  text: string
  source?: string
  validFrom?: string
  validTo?: string
  scope?: string
}
export interface Booking {
  id: string
  name: string
  status: string
  slot: string
  unitId: string
  propertyId?: string
  requestId?: string | null
  simulated?: boolean
}
export type Profile = '甲' | '乙' | 'enjoyrent'
export interface CardRef {
  messageId: string
  unitId: string
}
export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  text: string
  createdAt?: string
  citations?: Rule[]
  units?: Unit[]
  unitIds?: string[]
  comparison?: Unit[]
  comparisonIds?: string[]
  after?: string
  actions?: string[]
  visit?: Unit
  preview?: Omit<NonNullable<View['draft']>, 'confirmationToken' | 'draftVersion'>
  receipt?: Booking
}
export interface HistoryPage {
  items: { sessionId: string; title: string; updatedAt: number }[]
  more: boolean
}
export interface TimeWindow {
  simulated: boolean
  slots?: string[]
  earliest?: string
  latest?: string
  feeFen?: number
  feeNote?: string
}
export type Transport = (path: string, options: RequestInit) => Promise<Response>
export interface Host {
  account: string
  transport?: Transport
  openUnit?: (propertyId: number, unitId: number) => void
  orders?: (id?: string) => void
  back?: () => void
  theme?: () => void
}
export type TourTarget = Pick<Unit, 'name' | 'unitId' | 'monthlyRentFen'>
export interface Operation {
  operationId: string
  status: 'WAITING' | 'DISMISSED' | 'SUPERSEDED' | 'SUBMITTING' | 'VERIFYING' | 'COMPLETED' | 'REJECTED'
  booking: Booking | null
  message: string
  retryable?: boolean
  slots?: string[]
}
export interface Run {
  runId: string
  status: string
  ms: number
  steps: { name: string; ms: number }[]
  tools: { name: string; ms: number; status: string; ids?: string[] }[]
  plan: string[]
  degraded: string[]
  transport: string
  replans: number
  rejected: Record<string, string>
  routeReuse?: { session: string[]; redis: string[] }
  evidence?: {
    kind: string
    shownIds: string[]
    comparisonIds: string[]
    rules: { id: string; version: number }[]
    pricesMatch: boolean | null
  }
  retrieval?: {
    vectorIds?: string[]
    keywordIds?: string[]
    fusedIds?: string[]
    rankedIds?: string[]
    vectorBackend?: string
    keywordBackend?: string
    reranker?: string
    indexVersion?: string
    candidateCache?: 'hit' | 'miss'
    timingsMs?: { total?: number }
  }
  usage: {
    calls: number
    inputTokens: number
    outputTokens: number
    costCny: number | null
    unsettledCny: number | null
  }
}
export interface View {
  sessionId: string
  version: number
  listVersion: number
  profile: Profile
  parser: string
  filters: {
    city?: string | null
    district: string | null
    mode: string | null
    budget: number | null
    minimum: number | null
    minimumExclusive: boolean
    budgetExclusive: boolean
    rooms: number | null
    halls: number | null
    minArea: number | null
    maxArea: number | null
    facing: string | null
    balcony: boolean
    quietRequired: boolean
    preferBath: boolean
    preferCat: boolean
    station: string | null
    minutes: number | null
    commuteMode: '地铁' | '公交' | '骑行' | '步行' | '驾车'
    condition: string
    cat: boolean
    quiet: boolean
    bathroom: boolean
    order: 'match' | 'rent' | 'route'
  }
  units: Unit[]
  messages: ChatMessage[]
  decisions?: Record<string, { status: string; message?: string }>
  draft: null | {
    name: string
    unitId: string
    slot: string
    monthlyRentFen: number
    draftId: string
    confirmationToken: string
    draftVersion: number
    operationId: string
    requestId: string
    expiresAt: string
    feeFen: number
    feeNote: string
  }
  booking: Booking | null
  bookingOperation?: Operation | null
  lastRun?: Run
  lastAction?: string
}

export class RequestError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly operation?: Operation,
  ) {
    super(message)
  }
}

export function message(e: unknown) {
  if (e instanceof RequestError) return e.message
  return '连接已中断，请检查网络后重试。'
}

async function checked(
  path: string,
  payload?: unknown,
  method = payload === undefined ? 'GET' : 'POST',
  transport?: Transport,
) {
  const res = await (transport ?? fetch)('/api/agent/v1' + path, {
    cache: 'no-store',
    signal: AbortSignal.timeout(35000),
    method,
    redirect: 'error',
    headers: {
      'X-Rent-Source': transport ? 'enjoyrent' : 'demo',
      ...(payload === undefined ? {} : { 'Content-Type': 'application/json' }),
    },
    ...(payload === undefined ? {} : { body: JSON.stringify(payload) }),
  })
  if (!res.ok) {
    const error = await res.json().catch(() => ({}))
    throw new RequestError(
      typeof error.detail === 'string'
        ? error.detail
        : res.status >= 500
          ? 'AI 找房暂时无法连接，请稍后重试。'
          : '请求没有完成，请检查输入后重试。',
      res.status,
      error.operation,
    )
  }
  return res
}
export function client(transport?: Transport) {
  return async function request<T>(path: string, payload?: unknown, method?: string): Promise<T> {
    return (await checked(path, payload, method, transport)).json()
  }
}
export const api = client()

// A lookup never issues a new application. A second tab may have replaced the
// draft while the first request was in flight, so also read the active session.
export async function readOperation(current: View, id: string, confirmed?: Operation, api = client()) {
  const op = confirmed ?? (await api<Operation>('/booking-operations/' + id))
  const fresh = await api<View>('/sessions/' + current.sessionId)
  if (op.operationId !== id || fresh.sessionId !== current.sessionId || fresh.profile !== current.profile)
    throw new RequestError('会话已变化，请重新载入。', 409)
  const active = fresh.draft?.operationId ?? fresh.bookingOperation?.operationId
  if (active !== id) return { view: fresh, operation: null }
  const operation =
    fresh.version > current.version && fresh.bookingOperation?.operationId === id
      ? fresh.bookingOperation
      : op
  const view = { ...fresh, bookingOperation: operation }
  if (operation.status === 'COMPLETED' && operation.booking) {
    view.booking = operation.booking
    view.draft = null
  }
  return { view, operation }
}

export interface EventData {
  message?: string
  text?: string
  runId?: string
  units?: Unit[]
}
export interface Turn {
  id: string
  text: string
  refs: CardRef[]
}
export async function ask(
  current: View,
  turn: Turn,
  onEvent: (name: string, data: EventData) => void,
  transport?: Transport,
): Promise<{ view: View; action: string }> {
  const res = await checked(
    '/sessions/' + current.sessionId + '/runs',
    {
      clientMessageId: turn.id,
      text: turn.text,
      cardRefs: turn.refs,
      version: current.version,
      listVersion: current.listVersion,
    },
    'POST',
    transport,
  )
  if (!res.headers.get('Content-Type')?.includes('text/event-stream') || !res.body)
    throw new RequestError('对话连接已中断，请重新读取会话。', 0)
  const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''
  const seen = new Set<string>()
  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += value
      const events = buffer.split(/\r?\n\r?\n/)
      buffer = events.pop()!
      for (const event of events) {
        const lines = event.split(/\r?\n/)
        const json = lines
          .filter((s) => s.startsWith('data:'))
          .map((s) => s.slice(5).trimStart())
          .join('\n')
        if (!json) continue
        const packet = JSON.parse(json)
        const name =
          packet.type ??
          lines
            .find((s) => s.startsWith('event:'))
            ?.slice(6)
            .trim()
        const data = packet.data ?? packet
        if (packet.runId && packet.seq != null) {
          const key = packet.runId + ':' + packet.seq
          if (seen.has(key)) continue
          seen.add(key)
        }
        if (name === 'failed') throw new RequestError(data.message || '本轮暂时无法完成。', 0)
        if (name === 'completed') return data
        onEvent(name, { ...data, runId: packet.runId })
      }
    }
    throw new RequestError('连接已中断。', 0)
  } finally {
    reader.releaseLock()
  }
}
