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
export interface TripCriteria {
  name: string
  district: string
  day: string
  departure: string
  metro: boolean
  strategy: 'walk' | 'changes' | 'subway' | 'fast'
  limit?: number
  maxTransfers?: number
  maxWalkMeters?: number
  maxWalkSeconds?: number
  metroLine?: number
  weekday?: boolean
  order?: 'route'
}
export interface Leg {
  mode: 'walk' | 'bus' | 'metro'
  line?: string
  direction?: string
  meters?: number
  seconds?: number
  board?: string
  alight?: string
  stops?: number
}
export interface Trip {
  unitId: string
  revision: number
  name: string
  status:
    | 'OK'
    | 'OVER_LIMIT'
    | 'NO_ENTRANCE'
    | 'UNAVAILABLE'
    | 'NO_VERIFIED_ROUTE'
    | 'BUSY'
    | 'DESTINATION_CHANGED'
  legs?: Leg[]
  seconds?: number
  meters?: number
  transfers?: number
}
export interface TransitFrame {
  kind: 'summary' | 'directions' | 'comparison' | 'choices'
  messageId: string
  version: number
  listVersion: number
  checkedAt?: string
  items?: Trip[]
  choices?: { name: string; district: string }[]
  source?: string
  verified?: number
  examined?: number
  latest?: boolean
  conditions?: TripCriteria
}
export interface ChatMessage {
  responseMode?: 'model' | 'degraded'
  commute?: TripCriteria
  routeUnitId?: string
  routeCard?: Unit
  differences?: {
    deltaFen: number
    deltaAreaM2: number
    larger: 'h1' | 'h2' | 'equal'
    cheaper: 'h1' | 'h2' | 'equal'
  }
  id: string
  role: 'user' | 'assistant'
  text: string
  createdAt?: string
  citations?: Rule[]
  units?: Unit[]
  unitIds?: string[]
  listVersion?: number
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
  laboratory?: boolean
  account: string
  draftOwner?: () => string | undefined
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
  agents?: { role: string; kind: string; name: string; status: string; ms: number }[]
  stages?: Record<string, number>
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
  }
}
export interface View {
  pendingRun?: boolean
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
  signal?: AbortSignal,
) {
  const res = await (transport ?? fetch)('/api/agent/v1' + path, {
    cache: 'no-store',
    signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(35000)]) : AbortSignal.timeout(35000),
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
  return async function request<T>(path: string, payload?: unknown, method?: string, signal?: AbortSignal): Promise<T> {
    return (await checked(path, payload, method, transport, signal)).json()
  }
}
export const api = client()

// The deployed gateway exposes the exact POST /runs path. The command has
// no message text, card references or model options and cannot start a turn.
export async function stopTurn(sid: string, clientMessageId: string, runId: string, request = api) {
  if (!/^[0-9a-f]{32}$/.test(runId) || !clientMessageId || !sid)
    throw new RequestError('本轮标识无效，请刷新会话。', 409)
  return request<{ stopped: boolean }>(
    '/sessions/' + encodeURIComponent(sid) + '/runs',
    { command: 'stop', runId, clientMessageId },
    'POST',
    AbortSignal.timeout(4000),
  )
}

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

export type PreviewUnit = Pick<Unit, 'unitId' | 'revision' | 'monthlyRentFen' | 'area' | 'rentalMode' | 'district' | 'facing'>

export interface EventData {
  plan?: string[]
  message?: string
  text?: string
  runId?: string
  units?: PreviewUnit[]
  degraded?: boolean
}
// Per network attempt, never persisted. A deliberate retry may reuse the
// client message ID but must start without the previous attempt's evidence.
export interface LiveObservation {
  runId?: string
  prefix: string
  degraded?: boolean
  preview?: PreviewUnit[]
}
export interface Turn {
  id: string
  text: string
  refs: CardRef[]
}
// Keep only a version marker when a request finishes off screen. Drafts,
// card selections and retries must never be rebound to another history entry.
export type TurnBase = Pick<View, 'sessionId' | 'profile' | 'version' | 'listVersion'>

export function sameBase(a: TurnBase, b?: TurnBase): boolean {
  return (
    !!b &&
    a.profile === b.profile &&
    a.sessionId === b.sessionId &&
    a.version === b.version &&
    a.listVersion === b.listVersion
  )
}

export function turnOutcome(base: TurnBase, latest: View | undefined, id: string, conflict: boolean) {
  if (
    !latest || latest.pendingRun || latest.profile !== base.profile || latest.sessionId !== base.sessionId ||
    !Number.isSafeInteger(latest.version) || !Number.isSafeInteger(latest.listVersion) ||
    !Array.isArray(latest.messages)
  ) return 'sync'
  const offset = latest.messages.findIndex((m) => m.id === id)
  if (offset >= 0) {
    const reply = latest.messages[offset + 1]
    return latest.version > base.version &&
      latest.listVersion >= base.listVersion &&
      latest.messages[offset]?.role === 'user' &&
      reply?.role === 'assistant' && !!reply.id && reply.id !== id &&
      latest.messages.filter((m) => m.id === id || m.id === reply.id).length === 2
      ? 'committed'
      : 'sync'
  }
  if (conflict || !sameBase(base, latest)) return 'sync'
  return 'send'
}

function onlyFields(data: unknown, keys: readonly string[]) {
  return (
    !!data &&
    typeof data === 'object' &&
    !Array.isArray(data) &&
    Object.keys(data).every((k) => keys.includes(k))
  )
}

function publicTransitText(v: unknown) {
  return (
    typeof v === 'string' &&
    v.trim().length > 0 &&
    v.length <= 90 &&
    !/[\x00-\x1f<>]|https?:|www\.|\d{1,3}\.\d+\s*[,，/ ]\s*\d{1,3}\.\d+|\d{7,}/i.test(v)
  )
}

// Map evidence is transient. A committed answer remains valid if the optional
// frame is incomplete, mismatched, duplicated or for another trip.
function attachedTrip(reply: ChatMessage, frame: TransitFrame): boolean {
  const envelope = ['kind', 'messageId', 'version', 'listVersion']
  if (frame.kind === 'choices') {
    return (
      !reply.routeUnitId &&
      !reply.units?.length &&
      Array.isArray(frame.choices) &&
      frame.choices.length > 0 &&
      frame.choices.length <= 6 &&
      onlyFields(frame, [...envelope, 'choices']) &&
      frame.choices.every(
        (c) =>
          onlyFields(c, ['name', 'district']) &&
          publicTransitText(c.name) &&
          /^[一-龥a-zA-Z0-9()（）·-]{2,26}$/.test(c.name) &&
          typeof c.district === 'string' &&
          /^[一-龥]{1,6}区$/.test(c.district),
      ) &&
      new Set(frame.choices.map((c) => c.district + c.name)).size === frame.choices.length
    )
  }
  if (
    !onlyFields(frame, [
      ...envelope,
      'conditions',
      'items',
      'examined',
      'verified',
      'source',
      'checkedAt',
      'latest',
    ])
  )
    return false
  const paired = frame.kind === 'comparison'
  if (!paired && frame.kind !== 'summary' && frame.kind !== 'directions') return false
  if (paired && (reply.units?.length || reply.comparison?.length !== 2)) return false
  if (!paired && frame.kind === 'summary' && !reply.units?.length && reply.comparison?.length) return false
  const trip = reply.commute
  const details = frame.kind === 'directions'
  if (!trip || !frame.conditions || !Array.isArray(frame.items) || frame.items.length > 3) return false
  const keys = [
    'name',
    'district',
    'day',
    'departure',
    'strategy',
    'metro',
    'limit',
    'maxTransfers',
    'maxWalkMeters',
    'maxWalkSeconds',
    'metroLine',
    'weekday',
    'order',
  ] as const
  if (!onlyFields(frame.conditions, keys) || !keys.every((k) => trip[k] === frame.conditions![k]))
    return false
  if (details !== !!reply.routeCard || (details && reply.routeCard?.unitId !== reply.routeUnitId))
    return false
  const cards = paired ? reply.comparison! : reply.routeCard ? [reply.routeCard] : (reply.units ?? [])
  if (new Set(cards.map((u) => u.unitId)).size !== cards.length) return false
  if (cards.length !== frame.items.length || new Set(frame.items.map((i) => i?.unitId)).size !== cards.length)
    return false
  return frame.items.every((item) => {
    if (!onlyFields(item, ['unitId', 'revision', 'status', 'name', 'seconds', 'meters', 'transfers', 'legs']))
      return false
    if (!item || !cards.some((u) => u.unitId === item.unitId && u.revision === item.revision)) return false
    if (item.status !== 'OK' && item.status !== 'OVER_LIMIT')
      return (
        ['NO_ENTRANCE', 'UNAVAILABLE', 'NO_VERIFIED_ROUTE', 'BUSY', 'DESTINATION_CHANGED'].includes(
          item.status,
        ) &&
        item.seconds == null &&
        item.legs == null &&
        item.meters == null &&
        item.transfers == null
      )
    if (
      !Number.isSafeInteger(item.seconds) ||
      item.seconds! <= 0 ||
      item.seconds! > 86400 ||
      !frame.checkedAt ||
      !Number.isFinite(Date.parse(frame.checkedAt))
    )
      return false
    const over = trip.limit != null && item.seconds! > trip.limit
    if (over !== (item.status === 'OVER_LIMIT')) return false
    if (!details)
      return (paired || !over) && item.legs == null && item.transfers == null && item.meters == null
    if (
      !Array.isArray(item.legs) ||
      !item.legs.length ||
      item.legs.length > 24 ||
      !Number.isInteger(item.transfers) ||
      item.transfers! < 0
    )
      return false
    if (trip.maxTransfers != null && item.transfers! > trip.maxTransfers) return false
    if (trip.maxWalkMeters != null && (item.meters == null || item.meters > trip.maxWalkMeters)) return false
    if (
      item.meters != null &&
      (!Number.isSafeInteger(item.meters) || item.meters < 0 || item.meters > 999999)
    )
      return false
    for (const leg of item.legs) {
      if (!onlyFields(leg, ['mode', 'seconds', 'meters', 'line', 'direction', 'board', 'alight', 'stops']))
        return false
      if (
        leg.seconds != null &&
        (!Number.isSafeInteger(leg.seconds) || leg.seconds < 0 || leg.seconds > 86400)
      )
        return false
      if (leg.meters != null && (!Number.isSafeInteger(leg.meters) || leg.meters < 0 || leg.meters > 999999))
        return false
      if (leg.stops != null && (!Number.isSafeInteger(leg.stops) || leg.stops < 1 || leg.stops > 999))
        return false
      if (leg.direction != null && !publicTransitText(leg.direction)) return false
      if (leg.mode === 'walk') {
        if (leg.seconds == null && leg.meters == null) return false
        if ([leg.line, leg.direction, leg.board, leg.alight, leg.stops].some((v) => v != null)) return false
      }
    }
    if (trip.maxWalkSeconds != null) {
      const walks = item.legs.filter((leg) => leg.mode === 'walk')
      if (!walks.length && item.meters !== 0) return false
      if (walks.some((leg) => leg.seconds == null)) return false
      if (walks.reduce((sum, leg) => sum + leg.seconds!, 0) > trip.maxWalkSeconds) return false
    }
    if (trip.metroLine != null) {
      if (!trip.metro || !Number.isSafeInteger(trip.metroLine) || trip.metroLine < 1 || trip.metroLine > 99)
        return false
      const line = new RegExp('^(?:(?:杭州)?(?:地铁|轨道交通))?' + trip.metroLine + '号线(?:[（(].*[）)])?$')
      if (!item.legs.some((leg) => leg.mode === 'metro' && line.test(leg.line || ''))) return false
    }
    const rides = item.legs.filter((leg) => leg?.mode === 'metro' || leg?.mode === 'bus')
    return (
      rides.length === item.transfers! + 1 &&
      item.legs.every((leg) => leg && (leg.mode === 'walk' || leg.mode === 'metro' || leg.mode === 'bus')) &&
      rides.every((leg) => [leg.line, leg.board, leg.alight].every(publicTransitText)) &&
      (!trip.metro || rides.some((leg) => leg.mode === 'metro'))
    )
  })
}

export function mergeTurn(
  current: View,
  turn: Turn,
  data: { view: View; action: string; baseVersion?: number; baseMessages?: number },
  frame?: TransitFrame,
) {
  let next = data.view
  const invalid = () => new RequestError('会话内容有更新，请核对最新记录。', 409)
  if (
    !next ||
    next.sessionId !== current.sessionId ||
    next.profile !== current.profile ||
    !Number.isSafeInteger(next.version) ||
    !Number.isSafeInteger(next.listVersion) ||
    next.listVersion < current.listVersion ||
    next.version < current.version ||
    !Array.isArray(next.messages)
  )
    throw invalid()
  if (data.baseVersion != null || data.baseMessages != null) {
    if (
      data.baseVersion !== current.version ||
      data.baseMessages !== current.messages.length ||
      next.version !== current.version + 1 ||
      next.listVersion < current.listVersion ||
      next.listVersion > current.listVersion + 1 ||
      next.messages.length !== 2 ||
      next.messages[0]?.id !== turn.id ||
      next.messages[0]?.role !== 'user' ||
      next.messages[1]?.role !== 'assistant' ||
      next.messages[1]?.id !== next.lastRun?.runId
    )
      throw invalid()
    const ids = new Set(current.messages.map((m) => m.id))
    for (const m of next.messages) {
      if (typeof m.id !== 'string' || !m.id || ids.has(m.id)) throw invalid()
      ids.add(m.id)
    }
    next = { ...next, messages: [...current.messages, ...next.messages] }
  }
  const reply = next.messages.find((m) => m.id === frame?.messageId && m.role === 'assistant')
  if (
    frame &&
    reply &&
    frame.version === next.version &&
    frame.listVersion === next.listVersion &&
    frame.messageId === next.lastRun?.runId
  ) {
    if (attachedTrip(reply, frame)) return { view: next, action: data.action, frame }
  }
  return { view: next, action: data.action, frame: undefined }
}

const previewKeys = ['unitId', 'revision', 'monthlyRentFen', 'area', 'rentalMode', 'district', 'facing'] as const
const binding = ['clientMessageId', 'version', 'listVersion']

function validPreview(rows: PreviewUnit[]) {
  return (
    Array.isArray(rows) && rows.length >= 1 && rows.length <= 3 &&
    rows.every((u) =>
      onlyFields(u, previewKeys) && typeof u.unitId === 'string' && !!u.unitId.trim() &&
      Number.isSafeInteger(u.revision) && u.revision >= 0 &&
      Number.isSafeInteger(u.monthlyRentFen) && u.monthlyRentFen > 0 &&
      Number.isFinite(u.area) && u.area > 0 && ['WHOLE', 'ROOM'].includes(u.rentalMode) &&
      (u.facing === '' || publicTransitText(u.facing)) && publicTransitText(u.district),
    ) &&
    new Set(rows.map((u) => u.unitId)).size === rows.length
  )
}

function matchesPreview(preview: PreviewUnit[], reply: ChatMessage, view: View, version = view.listVersion) {
  return (
    reply.listVersion === version && view.listVersion >= version &&
    reply.units?.length === preview.length &&
    reply.unitIds?.length === preview.length &&
    preview.every((unit, i) =>
      unit.unitId === reply.unitIds?.[i] &&
      previewKeys.every((key) =>
        unit[key] === reply.units?.[i]?.[key] &&
        (view.listVersion > version || unit[key] === view.units?.[i]?.[key]),
      ),
    )
  )
}

// A hard reload keeps only identifiers. Check each saved card against its
// ordered references, and the current list only while its version still applies.
const receiptFields = [...previewKeys, 'propertyId', 'name'] as const
function boundCards(rows?: Unit[], ids?: string[]) {
  if (rows == null && ids == null) return true
  return Array.isArray(rows) && Array.isArray(ids) && rows.length === ids.length &&
    rows.length >= 1 && rows.length <= 3 && new Set(ids).size === ids.length &&
    rows.every((u, i) => typeof u?.unitId === 'string' && !!u.unitId.trim() && u.unitId === ids[i] &&
      Number.isSafeInteger(u.revision) && u.revision >= 0 &&
      Number.isSafeInteger(u.monthlyRentFen) && u.monthlyRentFen > 0 &&
      Number.isFinite(u.area) && u.area > 0)
}

export function validReceipt(reply: ChatMessage, view: View, latest: boolean) {
  if (reply.responseMode && (reply.after || !['model', 'degraded'].includes(reply.responseMode))) return false
  if (!boundCards(reply.units, reply.unitIds) || !boundCards(reply.comparison, reply.comparisonIds) ||
    (reply.comparison && reply.comparison.length !== 2)) return false
  if (!reply.units) return true
  const version = reply.listVersion
  if (version == null || !Number.isSafeInteger(version) || version < 0 || version > view.listVersion) return false
  if (version < view.listVersion) return !latest
  return reply.units.every((unit, i) => receiptFields.every(key => unit[key] === view.units?.[i]?.[key]))
}

// A GET may include later turns. Match the original pair and its immutable
// cards, not the most recent run/list if another tab has moved on.
export function matchesRecovery(next: View, id: string, base?: TurnBase, observed?: LiveObservation) {
  if (!Array.isArray(next.messages) || next.pendingRun) return false
  if (base && (
    next.profile !== base.profile || next.sessionId !== base.sessionId ||
    next.version < base.version || next.listVersion < base.listVersion
  )) return false
  const index = next.messages.findIndex(m => m.id === id)
  if (index === -1) {
    // An orphaned answer from this run is not proof that the turn was absent.
    return !observed?.runId || (next.lastRun?.runId !== observed.runId &&
      !next.messages.some(m => m.id === observed.runId))
  }
  const reply = next.messages[index + 1]
  if (
    next.messages[index].role !== 'user' || reply?.role !== 'assistant' ||
    !reply.id || reply.id === id || typeof reply.text !== 'string' || !reply.text.trim() ||
    (base && turnOutcome(base, next, id, false) !== 'committed')
  ) return false
  const laterTurn = next.messages.slice(index + 2).some(m => m.role === 'user')
  if (next.messages.filter(m => m.id === id || m.id === reply.id).length !== 2 ||
    !validReceipt(reply, next, !laterTurn)) return false
  if (!laterTurn && next.lastRun?.runId && next.lastRun.runId !== reply.id) return false
  if (observed?.runId && reply.id !== observed.runId) return false
  if (observed?.prefix && (
    reply.after || reply.responseMode !== (observed.degraded ? 'degraded' : 'model') ||
    (observed.degraded ? reply.text !== observed.prefix : !reply.text.startsWith(observed.prefix))
  )) return false
  if (observed?.preview) {
    if (!base || (!laterTurn && next.listVersion !== base.listVersion + 1)) return false
    if (!matchesPreview(observed.preview, reply, next, base.listVersion + 1)) return false
  }
  return true
}

export async function ask(
  current: View,
  turn: Turn,
  onEvent: (name: string, data: EventData) => void,
  transport?: Transport,
  incremental: boolean | 'live' = false,
  signal?: AbortSignal,
): Promise<ReturnType<typeof mergeTurn>> {
  const res = await checked(
    '/sessions/' + current.sessionId + '/runs',
    {
      clientMessageId: turn.id,
      text: turn.text,
      cardRefs: turn.refs,
      ...(incremental ? { streamFormat: incremental === 'live' ? 'live' : 'delta' } : {}),
      version: current.version,
      listVersion: current.listVersion,
    },
    'POST',
    transport,
    signal,
  )
  if (res.headers.get('Content-Type')?.split(';')[0]?.trim().toLowerCase() !== 'text/event-stream' || !res.body) {
    void res.body?.cancel().catch(() => undefined)
    throw new RequestError('对话连接已中断，请重新读取会话。', 0)
  }
  const reader = res.body.pipeThrough(new TextDecoderStream('utf-8', { fatal: true }), { signal }).getReader()
  let buffer = ''
  const seen = new Map<number, string>()
  const disrupted = () => new RequestError('接收不完整，正在核对会话。', 0)
  let run: string | undefined
  let sequence = 0
  let frame: TransitFrame | undefined
  let preview: PreviewUnit[] | undefined
  let visible = ''
  let degraded = false
  const live = incremental === 'live'
  try {
    while (true) {
      const { value, done } = await reader.read()
      signal?.throwIfAborted()
      if (done) break
      buffer += value
      if (buffer.length > 8_000_000) throw new RequestError('会话过长，请重新读取。', 0)
      const events = buffer.split(/\r\n\r\n|\n\n|\r\r/)
      buffer = events.pop()!
      for (const event of events) {
        signal?.throwIfAborted()
        const lines = event.split(/\r\n|\n|\r/)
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
        if (live && (
          !onlyFields(packet, ['type', 'runId', 'seq', 'data']) ||
          typeof packet.runId !== 'string' || !/^[0-9a-f]{32}$/.test(packet.runId) ||
          typeof packet.type !== 'string' || !packet.data || typeof packet.data !== 'object' ||
          Array.isArray(packet.data)
        )) throw disrupted()
        // Legacy clients can still consume an unnumbered stream. Once it is
        // numbered, every frame must be from this run and duplicates must agree.
        if (incremental || run || packet.runId != null || packet.seq != null) {
          if (
            typeof packet.runId !== 'string' ||
            !packet.runId ||
            !Number.isSafeInteger(packet.seq) ||
            packet.seq < 1 ||
            (run && run !== packet.runId) ||
            lines.some(
              (s) =>
                (s.startsWith('event:') && s.slice(6).trim() !== name) ||
                (s.startsWith('id:') && s.slice(3).trim() !== String(packet.seq)),
            )
          )
            throw disrupted()
          if (seen.has(packet.seq)) {
            if (seen.get(packet.seq) !== json) throw disrupted()
            continue
          }
          if (packet.seq !== sequence + 1) throw disrupted()
          run = packet.runId
          sequence = packet.seq
          seen.set(sequence, json)
          if (seen.size > 512) throw disrupted()
        }
        if (live && name === 'progress' && (
          !onlyFields(data, ['message', 'plan']) ||
          typeof data.message !== 'string' || !data.message.trim() || data.message.length > 180
        )) throw disrupted()
        if (name === 'preview') {
          if (
            !live || preview || visible || data.readOnly !== true ||
            !onlyFields(data, [...binding, 'readOnly', 'units']) ||
            data.clientMessageId !== turn.id || data.version !== current.version ||
            data.listVersion !== current.listVersion + 1 || !validPreview(data.units)
          ) throw disrupted()
          preview = data.units
        }
        if (live && name === 'answer_delta') {
          if (
            !onlyFields(data, [...binding, 'text', 'degraded']) ||
            data.clientMessageId !== turn.id || data.version !== current.version ||
            data.listVersion !== current.listVersion ||
            degraded || ('degraded' in data && (data.degraded !== true || visible)) ||
            typeof data.text !== 'string' || !data.text.trim() ||
            /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]/u.test(data.text) ||
            visible.length + data.text.length > 2200
          ) throw disrupted()
          degraded = data.degraded === true
          visible += data.text
        }
        if (name === 'failed')
          throw new RequestError(data.message || '本轮暂时无法完成。', data.httpStatus || 0)
        if (name === 'commute') {
          if (frame) throw disrupted()
          if (run && data.messageId === run) frame = data as TransitFrame
          continue
        }
        if (name === 'completed') {
          const delta = data.baseVersion != null || data.baseMessages != null
          if (delta && run && data.view?.lastRun?.runId !== run) throw disrupted()
          // Only a full replay can have a different event run ID. Prove that
          // this client message was committed and never revive its old map.
          if (incremental && !delta) {
            if (turnOutcome(current, data.view, turn.id, false) !== 'committed')
              throw disrupted()
            if (live && (sequence !== 1 || !matchesRecovery(data.view, turn.id))) throw disrupted()
            frame = undefined
          }
          const result = mergeTurn(current, turn, data, frame)
          if (live && delta) {
            const reply = result.view.messages.at(-1)
            if (
              !visible || visible !== reply?.text || reply.after || !validReceipt(reply, result.view, true) ||
              reply.responseMode !== (degraded ? 'degraded' : 'model')
            ) throw disrupted()
            if (preview && (
              result.view.listVersion !== current.listVersion + 1 ||
              !matchesPreview(preview, reply, result.view)
            )) throw disrupted()
          } else if (live && (preview || visible)) throw disrupted()
          return result
        }
        // Keep committed controls and transient routes private to mergeTurn.
        if (!live || name === 'preview' || name === 'answer_delta' || name === 'progress')
          onEvent(name, { ...data, runId: packet.runId })
      }
    }
    throw new RequestError('连接已中断。', 0)
  } finally {
    void reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}
