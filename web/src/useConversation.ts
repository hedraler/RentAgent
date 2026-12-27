import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { draftKey as tabDraftKey, readDraft, readTab, saveDraft, writeTab } from './unsent'
import {
  ask,
  client,
  matchesRecovery,
  message,
  RequestError,
  sameBase,
  stopTurn,
  turnOutcome,
  validReceipt,
  type TurnBase,
  type Booking,
  type CardRef,
  type ChatMessage,
  type Host,
  type LiveObservation,
  type Profile,
  type PreviewUnit,
  type Rule,
  type Turn,
  type TransitFrame,
  type Unit,
  type View,
} from './api'

export function useConversation(host: Host) {
  const integrated = !!host.transport
  const api = client(host.transport)
  const profile = ref<Profile>(
    integrated ? 'enjoyrent' : localStorage.getItem('ra-profile') === '乙' ? '乙' : '甲',
  )
  const view = shallowRef<View>()
  // Transient supplier results belong only to this rendered transcript.
  const transit = shallowRef<Record<string, TransitFrame>>({})
  const steps = ref<string[]>([])
  let incremental: boolean | 'live' = false
  let updates: BroadcastChannel | undefined
  let staleVersion = 0
  const restored = shallowRef(new Set<string>())
  const draft = ref('')
  const pending = ref('')
  const step = ref('')
  const delta = ref('')
  const previews = shallowRef<PreviewUnit[]>([])
  const stopping = ref(false)
  const resuming = ref(false)
  const notice = ref('')
  const liveTurn = shallowRef<{
    controller: AbortController
    id: string
    sid?: string
    runId?: string
    revoked?: Promise<unknown>
  }>()
  const error = ref('')
  const busy = ref(false)
  const loading = ref(true)
  const ready = ref(false)
  const online = ref(false)
  // A process-wide health flag does not authorize the current viewer.
  // The endpoint never returns the subject or a token. Recheck on focus and
  // when opening filters, and ignore late responses after a new request.
  const canCommute = ref(false)
  let permissionRead = 0
  async function refreshCapabilities() {
    if (!integrated || !ready.value || !incremental || document.hidden) return
    const seq = ++permissionRead
    const info = await api<{ commute?: boolean }>('/capabilities').catch(() => undefined)
    if (active && seq === permissionRead) canCommute.value = info?.commute === true
  }
  const sidebar = ref(false)
  const narrow = ref(false)
  const historyVersion = ref(0)
  const picked = ref<CardRef>()
  const detail = ref<Unit>()
  const rule = ref<Rule>()
  const panel = ref<'unit' | 'trace' | 'calendar' | 'rule' | 'preferences' | 'filters'>()
  const feed = ref<HTMLElement>()
  const entry = ref<HTMLTextAreaElement>()
  const follow = ref(true)
  const task = ref<'connect' | 'open' | 'send' | 'sync'>()
  const messages = computed(() => view.value?.messages ?? [])
  const home = computed(() => !messages.value.length && !pending.value)
  const key = () => 'ra:' + host.account + ':' + profile.value
  function tabDraft(sid?: string) {
    const owner = host.draftOwner?.()
    return owner && tabDraftKey(owner, profile.value, sid)
  }
  function restoreInput(sid?: string) {
    const slot = tabDraft(sid)
    return slot ? readDraft(slot)?.text : undefined
  }
  // Only the editor writes unsent text. Interrupted questions restored by
  // reconcile(), assistant content and card selections stay in memory.
  const editor = computed({
    get: () => draft.value,
    set(text: string) {
      draft.value = text
      const slot = tabDraft(view.value?.sessionId)
      if (slot) {
        saveDraft(slot, text.trim() ? text : '')
        if (text.trim() && view.value) writeTab(key(), view.value.sessionId)
      }
    },
  })
  const media = window.matchMedia('(max-width: 759px)')
  // Legacy clients can rejoin an active stream. Live turns are cancelled and
  // reconciled against their exact message ID before enabling a retry.
  type Attempt = { base: TurnBase; turn: Turn; observed?: LiveObservation }
  type Failed = Attempt & { conflict: boolean; detail?: string; stopped?: boolean }
  const drafts = new Map<string, { text: string; retry?: Failed }>()
  const draftKey = (sid: string) => key() + ':draft:' + sid
  const inFlight = new Map<string, Attempt & { response: ReturnType<typeof ask> }>()
  const interrupted = new Map<string, Failed>()
  const needsSync = computed(() =>
    task.value === 'open' ||
    (task.value === 'sync' && !!view.value && interrupted.has(view.value.sessionId)),
  )
  let retryBase: TurnBase | undefined
  let generation = 0
  let reads = new AbortController()
  let active = true
  let openId = ''
  let retryTurn: Turn | undefined
  let restoring = false
  let resizeObserver: ResizeObserver | undefined
  const valid = (g: number) => active && generation === g

  // Pending markers hold identifiers only. Unsent text has its own login-bound slot.
  const marker = (sid: string) => key() + ':pending:' + sid
  function clearMarker(sid: string, id: string) {
    if (readTab(marker(sid)) === id) writeTab(marker(sid), null)
  }
  function stopGeneration() {
    const request = liveTurn.value
    if (!request || stopping.value || request.controller.signal.aborted) return
    stopping.value = true
    previews.value = []
    delta.value = ''
    step.value = '正在核对是否已保存'
    if (request.sid && request.runId) {
      request.revoked = stopTurn(request.sid, request.id, request.runId, api).catch(() => undefined)
    }
    request.controller.abort()
  }
  // Read until the same message is committed or the server has released its lease.
  // A broken GET leaves the marker in place and blocks a blind resend.
  async function settled(sid: string, id: string, g: number, beforeFirstFrame = false) {
    const path = '/sessions/' + encodeURIComponent(sid) + '?pending=' + encodeURIComponent(id)
    const signal = AbortSignal.any([reads.signal, AbortSignal.timeout(28000)])
    // Before the first frame the initial claim may still be in progress. Avoid
    // treating a GET that overtakes the POST as evidence that it never committed.
    if (beforeFirstFrame) await new Promise((resolve) => setTimeout(resolve, 450))
    while (valid(g)) {
      signal.throwIfAborted()
      const next = await api<View>(path, undefined, 'GET', signal)
      if (!valid(g)) return
      if (next.sessionId !== sid || next.profile !== profile.value) throw new RequestError('请重新登录。', 401)
      if (next.pendingRun === false) {
        const attempt = interrupted.get(sid) ?? inFlight.get(sid)
        const original = attempt?.turn.id === id ? attempt : undefined
        if (!matchesRecovery(next, id, original?.base, original?.observed))
          throw new RequestError('本轮记录与已收到的回复不符，请刷新会话。', 409)
        return next
      }
      if (next.pendingRun !== true)
        throw new RequestError('还没确认本轮结果，请刷新会话。', 409)
      await new Promise((resolve) => setTimeout(resolve, 450))
    }
  }

  function savePosition() {
    const el = feed.value,
      sid = view.value?.sessionId
    if (!el || !sid || restoring || !messages.value.length) return
    const top = el.getBoundingClientRect().top
    const row = [...el.querySelectorAll<HTMLElement>('[data-msg]')].find(
      (n) => n.getBoundingClientRect().bottom > top,
    )
    writeTab(
      key() + ':read:' + sid,
      JSON.stringify({
        atEnd: follow.value,
        top: el.scrollTop,
        anchor: row?.dataset.msg,
        offset: row ? row.getBoundingClientRect().top - top : 0,
      }),
    )
  }
  function onScroll() {
    if (!feed.value || restoring) return
    const el = feed.value
    follow.value = el.scrollHeight - el.scrollTop - el.clientHeight < 35
    savePosition()
  }
  async function bottom(force = false) {
    const g = generation
    if (force) follow.value = true
    await nextTick()
    const el = feed.value
    if (!valid(g) || !el || !follow.value || restoring) return
    el.scrollTop = el.scrollHeight
    // On a short phone the preview may occupy the whole viewport. Keep the
    // trusted sentence in view instead of scrolling past it to the last price.
    if (!force && delta.value && previews.value.length) {
      const prose = el.querySelector('.ra-answer:not([data-msg]) .ra-prose')
      if (prose) el.scrollTop += Math.min(0, prose.getBoundingClientRect().top - el.getBoundingClientRect().top - 8)
    }
  }
  async function revealTurn(g: number, id: string) {
    await nextTick()
    const el = feed.value
    if (!valid(g) || !el || !follow.value || restoring) return
    // Keep the question and the first card visible when a long reply arrives.
    const question = [...el.querySelectorAll<HTMLElement>('.ra-bubble')].find(
      (node) => node.dataset.msg === id,
    )
    if (!question) return
    const top = question.getBoundingClientRect().top - el.getBoundingClientRect().top + el.scrollTop
    el.scrollTop = messages.value[0]?.id === id ? 0 : Math.max(0, top - 16)
    onScroll()
  }
  async function restore() {
    const g = generation
    restoring = true
    await nextTick()
    await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()))
    if (!valid(g)) return
    const el = feed.value
    if (el && view.value) {
      let pos
      try {
        pos = JSON.parse(readTab(key() + ':read:' + view.value.sessionId) ?? 'null')
      } catch {
        /* Ignore expired local positions. */
      }
      const anchor =
        pos?.anchor &&
        [...el.querySelectorAll<HTMLElement>('[data-msg]')].find((n) => n.dataset.msg === pos.anchor)
      if (!pos || pos.atEnd) el.scrollTop = el.scrollHeight
      else if (anchor)
        el.scrollTop += anchor.getBoundingClientRect().top - el.getBoundingClientRect().top - pos.offset
      else el.scrollTop = pos.top || 0
    }
    restoring = false
    onScroll()
  }
  function reset() {
    savePosition()
    stopGeneration()
    reads.abort()
    reads = new AbortController()
    liveTurn.value = undefined
    previews.value = []
    stopping.value = resuming.value = false
    if (view.value) {
      // Only an unchanged, plain-text retry can rejoin after navigation. Do
      // not retain card selections, live evidence or the request controller.
      const retry = task.value === 'send' && retryBase && retryTurn &&
        !retryTurn.refs.length && draft.value.trim() === retryTurn.text
        ? { base: retryBase, turn: retryTurn, conflict: false, stopped: !!notice.value }
        : undefined
      if (draft.value) drafts.set(draftKey(view.value.sessionId), { text: draft.value, retry })
      else drafts.delete(draftKey(view.value.sessionId))
    }
    generation++
    busy.value = loading.value = restoring = false
    follow.value = true
    notice.value = error.value = draft.value = pending.value = delta.value = step.value = ''
    view.value = picked.value = panel.value = task.value = retryTurn = retryBase = undefined
    restored.value = new Set()
    transit.value = {}
    staleVersion = 0
    steps.value = []
    rule.value = detail.value = undefined
    openId = ''
    sidebar.value = false
  }
  function fresh() {
    reset()
    writeTab(key(), null)
    editor.value = ''
    if (!ready.value) void connect()
    else if (!narrow.value) void nextTick(() => entry.value?.focus())
  }
  function adopt(next: View) {
    const previous = view.value
    if (
      next.profile !== profile.value ||
      !Number.isSafeInteger(next.version) || next.version < 0 ||
      !Number.isSafeInteger(next.listVersion) || next.listVersion < 0 ||
      !Array.isArray(next.messages) || next.messages.some((m) => !m?.id) ||
      new Set(next.messages.map((m) => m.id)).size !== next.messages.length ||
      (previous && (
        next.sessionId !== previous.sessionId || next.version < previous.version ||
        next.listVersion < previous.listVersion
      ))
    )
      return false
    // Legacy and booking entries do not carry a live response mode.
    let latest = true
    for (let i = next.messages.length - 1; i >= 0; i--) {
      const m = next.messages[i]
      if (m.role === 'user') latest = false
      else if (m.responseMode && !validReceipt(m, next, latest)) return false
    }
    if (previous?.listVersion !== next.listVersion) picked.value = undefined
    if (task.value === 'send' && retryBase && retryTurn && !sameBase(retryBase, next)) {
      error.value = ''
      task.value = undefined
      reconcile({ base: retryBase, turn: retryTurn, conflict: true }, next)
    }
    view.value = next
    if (next.messages.length) writeTab(key(), next.sessionId)
    return true
  }
  function accept(result: Awaited<ReturnType<typeof ask>>) {
    if (!adopt(result.view)) throw new RequestError('会话已变化，请重新读取。', 409)
    if (result.frame) transit.value = { ...transit.value, [result.frame.messageId]: result.frame }
    announce(result.view)
  }
  function announce(next: View) {
    updates?.postMessage({ sessionId: next.sessionId, version: next.version })
  }
  async function updateFromTab() {
    const current = view.value
    if (!current || busy.value || loading.value || needsSync.value || staleVersion <= current.version) return
    const g = generation
    const latest = await sync(current, true).catch(() => undefined)
    if (valid(g) && latest && latest.version > current.version) {
      const missed = interrupted.get(current.sessionId)
      if (missed) {
        error.value = ''
        task.value = undefined
        reconcile(missed, latest)
      }
      picked.value = undefined
      historyVersion.value++
      if (draft.value.trim()) error.value = '另一页面更新了会话，请核对当前房源序号再发送。'
    }
  }
  function remember(failed: Failed) {
    interrupted.set(failed.base.sessionId, failed)
    if (interrupted.size > 8) interrupted.delete(interrupted.keys().next().value!)
  }
  // Both the sender and the reader rejoining a running turn use the same
  // recovery rules. A failed GET proves nothing about a possible commit.
  function reconcile(failed: Failed, latest?: View) {
    const { base, turn, conflict } = failed
    if (latest && interrupted.get(base.sessionId)?.turn === turn) interrupted.delete(base.sessionId)
    if (!latest) remember(failed)
    const outcome = turnOutcome(base, latest, turn.id, conflict || staleVersion > base.version)
    retryTurn = retryBase = undefined
    if (outcome === 'committed') {
      if (latest) announce(latest)
      if (failed.stopped) notice.value = '停止前已保存完整回复。'
      if (!turn.refs.length && draft.value === turn.text) editor.value = ''
      return
    }
    if (!turn.refs.length && !draft.value && latest) draft.value = turn.text
    task.value = outcome
    if (outcome === 'send') {
      retryTurn = turn
      retryBase = base
      if (failed.stopped) notice.value = '已停止生成，本轮未保存。'
      else error.value = failed.detail || '未找到本轮回复，可按原消息重试。'
    } else {
      picked.value = undefined
      error.value = latest
        ? '会话已有变化，请核对条件与房源序号再发送。'
        : '暂时无法确认本轮是否已完成，请先刷新会话。'
    }
  }
  async function open(sid: string) {
    reset()
    const g = generation
    const waiting = incremental === 'live' ? undefined : inFlight.get(sid)
    openId = sid
    loading.value = true
    try {
      const pendingId = incremental === 'live' ? readTab(marker(sid)) : null
      resuming.value = !!pendingId
      const next = pendingId
        ? await settled(sid, pendingId, g)
        : await api<View>('/sessions/' + encodeURIComponent(sid), undefined, 'GET', reads.signal)
      if (!valid(g) || !next) return
      if (next.sessionId !== sid || !adopt(next))
        throw new RequestError('会话身份已经变更，请重新载入。', 409)
      if (pendingId) clearMarker(sid, pendingId)
      resuming.value = false
      restored.value = new Set(next.messages.map((m) => m.id))
      const saved = drafts.get(draftKey(sid))
      drafts.delete(draftKey(sid))
      draft.value = saved?.text ?? restoreInput(sid) ?? ''
      loading.value = false
      if (
        waiting &&
        waiting.base.profile === next.profile &&
        turnOutcome(waiting.base, next, waiting.turn.id, false) !== 'committed'
      ) {
        busy.value = true
        pending.value = waiting.turn.text
        step.value = '正在接收回复'
        await restore()
        if (!valid(g)) return
        try {
          const result = await waiting.response
          if (!valid(g)) return
          accept(result)
        } catch (e) {
          if (!valid(g)) return
          const latest = await sync(next).catch(() => undefined)
          if (!valid(g)) return
          reconcile(
            {
              base: waiting.base,
              turn: waiting.turn,
              conflict: e instanceof RequestError && e.status === 409,
            },
            latest,
          )
        } finally {
          if (valid(g)) {
            busy.value = false
            pending.value = ''
            void revealTurn(g, waiting.turn.id)
            void updateFromTab()
          }
        }
        return
      }
      const missed = interrupted.get(sid)
      if (missed && missed.base.profile === next.profile) reconcile(missed, next)
      else if (!pendingId && saved?.retry) reconcile(saved.retry, next)
      else if (pendingId && !next.messages.some((m) => m.role === 'user' && m.id === pendingId))
        notice.value = '上次生成已中断，未保存本轮回复。'
      await restore()
    } catch (e) {
      if (!valid(g)) return
      if (e instanceof RequestError && e.status === 404) writeTab(key(), null)
      error.value = resuming.value ? '暂时无法确认上一条消息是否已保存，请刷新会话。' : message(e)
      task.value = 'open'
    } finally {
      if (valid(g)) {
        loading.value = resuming.value = false
        void updateFromTab()
      }
    }
  }
  async function connect(person: Profile = profile.value) {
    reset()
    const g = generation
    ready.value = false
    canCommute.value = false
    permissionRead++
    loading.value = true
    try {
      const info = await api<{ parser: string; mode: string; orchestration?: { enabled: boolean; streamFormat?: string } }>(
        '/health',
      )
      if (!valid(g)) return
      if (info.mode !== (integrated ? 'enjoyrent' : 'demo'))
        throw new RequestError('数据源不匹配，请检查助手服务。', 503)
      incremental = integrated && info.orchestration?.streamFormat === 'live' ? 'live' : integrated && !!info.orchestration
      online.value = info.parser === 'qwen' || !!info.orchestration?.enabled
      if (!integrated) {
        await api('/profiles/activate', { profile: person })
        if (!valid(g)) return
        profile.value = person
        localStorage.setItem('ra-profile', person)
      }
      ready.value = true
      void refreshCapabilities()
      historyVersion.value++
      let sid = readTab(key())
      if (!integrated && !sid && localStorage.getItem('ra-session-' + person)) {
        sid = localStorage.getItem('ra-session-' + person)
        localStorage.removeItem('ra-session-' + person)
      }
      if (sid) await open(sid)
      else draft.value = restoreInput() ?? ''
    } catch (e) {
      if (!valid(g)) return
      task.value = 'connect'
      error.value = message(e)
    } finally {
      if (valid(g)) loading.value = false
    }
  }
  async function ensureView(g: number, signal?: AbortSignal) {
    if (!view.value) {
      const next = await api<View>('/sessions', integrated ? {} : { profile: profile.value }, 'POST', signal)
      signal?.throwIfAborted()
      if (!valid(g)) return
      if (!adopt(next)) throw new RequestError('身份已变化，请重新登录。', 409)
      // A different draft may have been typed while the first session was
      // being created, or while a suggestion was sent from an empty page.
      const blank = tabDraft()
      if (blank && draft.value && readDraft(blank)?.text === draft.value) {
        writeTab(blank, null)
        editor.value = draft.value
      }
    }
    return view.value
  }
  async function sync(current: View, idleOnly = false) {
    const g = generation
    const fresh = await api<View>('/sessions/' + encodeURIComponent(current.sessionId), undefined, 'GET', reads.signal)
    if (idleOnly && (busy.value || loading.value || needsSync.value)) return
    if (valid(g) && adopt(fresh)) return fresh
  }
  async function send(text: string, refs: CardRef[] = [], retry?: Turn) {
    text = text.trim()
    if (!text || busy.value || loading.value || !ready.value || needsSync.value) return
    if (text.length > 500) {
      error.value = '请把需求缩短到 500 个字以内。'
      return
    }
    const g = generation
    if (view.value && interrupted.has(view.value.sessionId)) {
      task.value = 'sync'
      error.value = '请先刷新会话，核对上一条消息是否已完成。'
      return
    }
    // Sending the restored draft verbatim has the same semantics as pressing Retry.
    if (
      !retry &&
      !refs.length &&
      task.value === 'send' &&
      retryTurn &&
      !retryTurn.refs.length &&
      text === retryTurn.text
    )
      retry = retryTurn
    if (retry && retryBase && (!sameBase(retryBase, view.value) || staleVersion > retryBase.version)) {
      retryTurn = retryBase = undefined
      task.value = 'sync'
      error.value = '会话已更新，请核对当前条件与房源序号再发送。'
      return
    }
    const turn = retry ?? { id: crypto.randomUUID(), text, refs }
    const request = incremental === 'live' ? { controller: new AbortController(), id: turn.id } as NonNullable<typeof liveTurn.value> : undefined
    const observed: LiveObservation | undefined = request ? { prefix: '' } : undefined
    liveTurn.value = request
    previews.value = []
    stopping.value = false
    retryBase = undefined
    retryTurn = turn
    notice.value = error.value = delta.value = ''
    task.value = panel.value = undefined
    if (text === draft.value.trim()) editor.value = ''
    picked.value = undefined
    busy.value = true
    pending.value = text
    step.value = '正在整理需求'
    steps.value = []
    if (narrow.value) entry.value?.blur()
    void bottom(true)
    let current: View | undefined
    let base: TurnBase | undefined
    try {
      current = await ensureView(g, request?.controller.signal)
      if (!current || !valid(g)) return
      base = {
        sessionId: current.sessionId,
        profile: current.profile,
        version: current.version,
        listVersion: current.listVersion,
      }
      interrupted.delete(current.sessionId)
      if (request) {
        request.sid = current.sessionId
        request.controller.signal.throwIfAborted()
        writeTab(key(), current.sessionId)
        writeTab(marker(current.sessionId), turn.id)
      }
      const response = ask(
        current,
        turn,
        (name, data) => {
          if (!valid(g) || request?.controller.signal.aborted) return
          if (request && observed && data.runId) request.runId = observed.runId = data.runId
          if (observed && name === 'preview' && data.units) {
            previews.value = observed.preview = data.units
            step.value = '正在核对回复'
          }
          if (name === 'progress' && data.message) {
            step.value = data.message
            if (!steps.value.includes(data.message)) steps.value.push(data.message)
          }
          if (name === 'answer_delta' && data.text) {
            delta.value += data.text
            if (observed) {
              observed.prefix = delta.value
              observed.degraded = data.degraded === true
            }
          }
          void bottom()
        },
        host.transport,
        incremental,
        request?.controller.signal,
      )
      inFlight.set(current.sessionId, { turn, response, base, observed })
      const result = await response
      if (!valid(g)) return
      accept(result)
      if (request) clearMarker(current.sessionId, turn.id)
      retryTurn = undefined
    } catch (e) {
      if (current && base) {
        const failed = {
          base,
          turn,
          observed,
          conflict: e instanceof RequestError && e.status === 409,
          stopped: request?.controller.signal.aborted,
          detail: message(e),
        }
        if (!active) return
        // If the user left before the POST settled, offer recovery only after
        // reading the exact session again. Retain no responses or map frames.
        remember(failed)
        if (!valid(g)) return
        previews.value = []
        delta.value = ''
        step.value = '正在核对是否已保存'
        if (request) stopping.value = true
        if (request?.revoked) await request.revoked
        if (!valid(g)) return
        let latest = request
          ? await settled(current.sessionId, turn.id, g, !request.runId).catch(() => undefined)
          : await sync(current).catch(() => undefined)
        if (valid(g)) {
          if (request && latest) {
            if (adopt(latest)) clearMarker(current.sessionId, turn.id)
            else latest = undefined
          }
          reconcile(failed, latest)
        }
        return
      }
      if (!valid(g)) return
      if (request?.controller.signal.aborted) notice.value = '已停止生成，消息尚未发出。'
      else error.value = message(e)
      if (!turn.refs.length && !draft.value) draft.value = text
      task.value = 'send'
    } finally {
      if (current && inFlight.get(current.sessionId)?.turn === turn) inFlight.delete(current.sessionId)
      if (active) historyVersion.value++
      if (valid(g)) {
        busy.value = false
        pending.value = delta.value = ''
        liveTurn.value = undefined
        previews.value = []
        stopping.value = false
        void revealTurn(g, turn.id)
        void updateFromTab()
      }
    }
  }
  async function action(row: ChatMessage, unit: Unit, kind: 'detail' | 'compare' | 'visit' | 'route') {
    if (host.laboratory && kind === 'visit') return
    if (busy.value || needsSync.value || !view.value) return
    const ref = { messageId: row.id, unitId: unit.unitId }
    const g = generation
    if (kind === 'route') {
      await send('这套具体怎么走？', [ref])
      return
    }
    if (kind === 'compare' && picked.value?.unitId === ref.unitId) {
      picked.value = undefined
      return
    }
    try {
      busy.value = true
      error.value = ''
      task.value = undefined
      const checked = await api<Unit>('/sessions/' + view.value.sessionId + '/check', ref)
      if (!valid(g)) return
      busy.value = false
      if (kind === 'detail') {
        if (host.openUnit) {
          savePosition()
          host.openUnit(Number(checked.propertyId), Number(checked.unitId))
        } else {
          detail.value = checked
          panel.value = 'unit'
        }
      } else if (kind === 'visit') {
        await send('预约看房', [ref])
      } else if (picked.value) {
        const pair = [picked.value, ref]
        if (pair[0].messageId === ref.messageId) {
          const ids = row.unitIds ?? row.comparisonIds ?? []
          pair.sort((a, b) => ids.indexOf(a.unitId) - ids.indexOf(b.unitId))
        }
        await send('比较这两套', pair)
      } else picked.value = ref
    } catch (e) {
      if (valid(g)) {
        error.value = message(e)
        busy.value = false
      }
    }
  }
  async function showPanel(name: typeof panel.value) {
    if (host.laboratory && (name === 'calendar' || name === 'preferences')) return
    if (narrow.value) sidebar.value = false
    if (name === 'filters') {
      void refreshCapabilities()
      panel.value = name
      return
    }
    if (busy.value || loading.value || needsSync.value || !ready.value) return
    const g = generation
    busy.value = true
    try {
      if ((await ensureView(g)) && valid(g)) panel.value = name
    } catch (e) {
      if (valid(g)) error.value = message(e)
    } finally {
      if (valid(g)) busy.value = false
    }
  }
  function updateBooking(sid: string, booking?: Booking, fresh?: View) {
    if (view.value?.sessionId !== sid || (fresh && !adopt(fresh))) return
    if (booking && view.value.booking?.id === booking.id) view.value = { ...view.value, booking }
  }
  function updated(next: View, scroll = true) {
    if (view.value?.sessionId !== next.sessionId || !adopt(next)) return
    historyVersion.value++
    announce(next)
    if (scroll) void bottom(true)
  }
  function retry() {
    if (task.value === 'connect') {
      const unsent = draft.value
      void connect().then(() => {
        if (active && !draft.value && !view.value) draft.value = unsent
      })
    } else if (task.value === 'open') void open(openId)
    else if (task.value === 'send' && retryTurn) void send(retryTurn.text, retryTurn.refs, retryTurn)
    else if (view.value) void open(view.value.sessionId)
    else void connect()
  }
  function storage(event: StorageEvent) {
    if (!integrated && event.key === 'ra-profile' && event.newValue !== profile.value) {
      reset()
      ready.value = false
      error.value = '其他页面已切换租客。请重新选择身份。'
      task.value = 'connect'
    }
  }
  function resize() {
    narrow.value = media.matches
  }
  function leave() {
    savePosition()
    stopGeneration()
  }
  onMounted(() => {
    resize()
    if (integrated && typeof BroadcastChannel !== 'undefined') {
      updates = new BroadcastChannel('ra-view-' + host.account)
      updates.onmessage = ({ data }) => {
        if (data?.sessionId === view.value?.sessionId && Number.isSafeInteger(data.version)) {
          staleVersion = Math.max(staleVersion, data.version)
          void updateFromTab()
        }
      }
    }
    media.addEventListener('change', resize)
    window.addEventListener('storage', storage)
    window.addEventListener('pagehide', leave)
    document.addEventListener('visibilitychange', refreshCapabilities)
    resizeObserver = new ResizeObserver(() => {
      if (follow.value && !restoring) void bottom()
    })
    if (feed.value) resizeObserver.observe(feed.value)
    void connect()
  })
  onBeforeUnmount(() => {
    leave()
    reads.abort()
    active = false
    updates?.close()
    resizeObserver?.disconnect()
    window.removeEventListener('storage', storage)
    window.removeEventListener('pagehide', leave)
    document.removeEventListener('visibilitychange', refreshCapabilities)
    media.removeEventListener('change', resize)
  })
  return {
    api,
    integrated,
    online,
    canCommute,
    profile,
    view,
    restored,
    transit,
    steps,
    draft: editor,
    pending,
    step,
    delta,
    previews,
    liveTurn,
    stopping,
    resuming,
    needsSync,
    notice,
    stopGeneration,
    error,
    busy,
    loading,
    ready,
    sidebar,
    narrow,
    historyVersion,
    picked,
    detail,
    rule,
    panel,
    feed,
    entry,
    follow,
    task,
    messages,
    home,
    onScroll,
    bottom,
    fresh,
    open,
    connect,
    send,
    action,
    showPanel,
    updateBooking,
    updated,
    retry,
  }
}
