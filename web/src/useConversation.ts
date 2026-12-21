import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import {
  ask,
  client,
  message,
  RequestError,
  type Booking,
  type CardRef,
  type ChatMessage,
  type Host,
  type Profile,
  type Rule,
  type Turn,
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
  const restored = shallowRef(new Set<string>())
  const draft = ref('')
  const pending = ref('')
  const step = ref('')
  const delta = ref('')
  const error = ref('')
  const busy = ref(false)
  const loading = ref(true)
  const ready = ref(false)
  const online = ref(false)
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
  const media = window.matchMedia('(max-width: 759px)')
  const drafts = new Map<string, string>()
  // If a reader switches away and comes back before a POST commits, the GET may
  // still contain the previous version. Join that exact stream, never resend it.
  const inFlight = new Map<string, { turn: Turn; response: ReturnType<typeof ask> }>()
  let generation = 0
  let active = true
  let openId = ''
  let retryTurn: Turn | undefined
  let restoring = false
  let resizeObserver: ResizeObserver | undefined
  const valid = (g: number) => active && generation === g

  function savePosition() {
    const el = feed.value,
      sid = view.value?.sessionId
    if (!el || !sid || restoring || !messages.value.length) return
    const top = el.getBoundingClientRect().top
    const row = [...el.querySelectorAll<HTMLElement>('[data-msg]')].find(
      (n) => n.getBoundingClientRect().bottom > top,
    )
    sessionStorage.setItem(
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
    if (valid(g) && el && follow.value && !restoring) el.scrollTop = el.scrollHeight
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
        pos = JSON.parse(sessionStorage.getItem(key() + ':read:' + view.value.sessionId) ?? 'null')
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
    if (view.value) drafts.set(view.value.sessionId, draft.value)
    generation++
    busy.value = loading.value = restoring = false
    follow.value = true
    error.value = draft.value = pending.value = delta.value = step.value = ''
    view.value = picked.value = panel.value = task.value = retryTurn = undefined
    restored.value = new Set()
    rule.value = detail.value = undefined
    openId = ''
    sidebar.value = false
  }
  function fresh() {
    reset()
    sessionStorage.removeItem(key())
    if (!ready.value) void connect()
    else if (!narrow.value) void nextTick(() => entry.value?.focus())
  }
  function adopt(next: View) {
    const previous = view.value
    if (
      next.profile !== profile.value ||
      (previous && (next.sessionId !== previous.sessionId || next.version < previous.version))
    )
      return false
    if (previous?.listVersion !== next.listVersion) picked.value = undefined
    view.value = next
    if (next.messages.length) sessionStorage.setItem(key(), next.sessionId)
    return true
  }
  async function open(sid: string) {
    reset()
    const g = generation
    const waiting = inFlight.get(sid)
    openId = sid
    loading.value = true
    try {
      const next = await api<View>('/sessions/' + encodeURIComponent(sid))
      if (!valid(g)) return
      if (next.sessionId !== sid || !adopt(next))
        throw new RequestError('会话身份已经变更，请重新载入。', 409)
      restored.value = new Set(next.messages.map((m) => m.id))
      draft.value = drafts.get(sid) || ''
      loading.value = false
      if (waiting && !next.messages.some((m) => m.id === waiting.turn.id)) {
        busy.value = true
        pending.value = waiting.turn.text
        step.value = '正在接收回复'
        await restore()
        if (!valid(g)) return
        try {
          const result = await waiting.response
          if (!valid(g)) return
          if (!adopt(result.view)) throw new RequestError('会话已变化，请重新读取。', 409)
        } catch (e) {
          if (!valid(g)) return
          const latest = await sync(next).catch(() => undefined)
          if (!valid(g)) return
          if (!latest?.messages.some((m) => m.id === waiting.turn.id)) {
            error.value = message(e)
            task.value = 'send'
            retryTurn = waiting.turn
            if (!waiting.turn.refs.length && !draft.value) draft.value = waiting.turn.text
          }
        } finally {
          if (valid(g)) {
            busy.value = false
            pending.value = ''
            void revealTurn(g, waiting.turn.id)
          }
        }
        return
      }
      await restore()
    } catch (e) {
      if (!valid(g)) return
      if (e instanceof RequestError && e.status === 404) sessionStorage.removeItem(key())
      error.value = message(e)
      task.value = 'open'
    } finally {
      if (valid(g)) loading.value = false
    }
  }
  async function connect(person: Profile = profile.value) {
    reset()
    const g = generation
    ready.value = false
    loading.value = true
    try {
      const info = await api<{ parser: string; mode: string }>('/health')
      if (!valid(g)) return
      if (info.mode !== (integrated ? 'enjoyrent' : 'demo'))
        throw new RequestError('数据源不匹配，请检查助手服务。', 503)
      online.value = info.parser === 'qwen'
      if (!integrated) {
        await api('/profiles/activate', { profile: person })
        if (!valid(g)) return
        profile.value = person
        localStorage.setItem('ra-profile', person)
      }
      ready.value = true
      historyVersion.value++
      let sid = sessionStorage.getItem(key())
      if (!integrated && !sid && localStorage.getItem('ra-session-' + person)) {
        sid = localStorage.getItem('ra-session-' + person)
        localStorage.removeItem('ra-session-' + person)
      }
      if (sid) await open(sid)
    } catch (e) {
      if (!valid(g)) return
      task.value = 'connect'
      error.value = message(e)
    } finally {
      if (valid(g)) loading.value = false
    }
  }
  async function ensureView(g: number) {
    if (!view.value) {
      const next = await api<View>('/sessions', integrated ? {} : { profile: profile.value })
      if (!valid(g)) return
      if (!adopt(next)) throw new RequestError('身份已变化，请重新登录。', 409)
    }
    return view.value
  }
  async function sync(current: View) {
    const g = generation
    const fresh = await api<View>('/sessions/' + current.sessionId)
    if (valid(g) && adopt(fresh)) return fresh
  }
  async function send(text: string, refs: CardRef[] = [], retry?: Turn) {
    text = text.trim()
    if (!text || busy.value || loading.value || !ready.value) return
    if (text.length > 500) {
      error.value = '请把需求缩短到 500 个字以内。'
      return
    }
    const g = generation
    const turn = retry ?? { id: crypto.randomUUID(), text, refs }
    retryTurn = turn
    error.value = delta.value = ''
    task.value = panel.value = undefined
    if (text === draft.value.trim()) draft.value = ''
    picked.value = undefined
    busy.value = true
    pending.value = text
    step.value = '正在整理需求'
    if (narrow.value) entry.value?.blur()
    void bottom(true)
    let current: View | undefined
    try {
      current = await ensureView(g)
      if (!current || !valid(g)) return
      const response = ask(
        current,
        turn,
        (name, data) => {
          if (!valid(g)) return
          if (name === 'progress' && data.message) step.value = data.message
          if (name === 'answer_delta' && data.text) delta.value += data.text
          void bottom()
        },
        host.transport,
      )
      inFlight.set(current.sessionId, { turn, response })
      const result = await response
      if (!valid(g)) return
      if (!adopt(result.view)) throw new RequestError('会话已变化，请重新读取。', 409)
      retryTurn = undefined
    } catch (e) {
      if (!valid(g)) return
      // A dropped last SSE frame is not a failed turn. Recover by the exact client message ID.
      if (current) {
        const latest = await sync(current).catch(() => undefined)
        if (!valid(g)) return
        if (latest?.messages.some((m) => m.id === turn.id)) {
          retryTurn = undefined
          return
        }
      }
      error.value = message(e)
      if (!turn.refs.length && !draft.value) draft.value = text
      task.value = 'send'
    } finally {
      if (current && inFlight.get(current.sessionId)?.turn === turn) inFlight.delete(current.sessionId)
      if (active) historyVersion.value++
      if (valid(g)) {
        busy.value = false
        pending.value = delta.value = ''
        void revealTurn(g, turn.id)
      }
    }
  }
  async function action(row: ChatMessage, unit: Unit, kind: 'detail' | 'compare' | 'visit') {
    if (busy.value || !view.value) return
    const ref = { messageId: row.id, unitId: unit.unitId }
    const g = generation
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
    if (narrow.value) sidebar.value = false
    if (name === 'filters') {
      panel.value = name
      return
    }
    if (busy.value || !ready.value) return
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
  onMounted(() => {
    resize()
    media.addEventListener('change', resize)
    window.addEventListener('storage', storage)
    window.addEventListener('pagehide', savePosition)
    resizeObserver = new ResizeObserver(() => {
      if (follow.value && !restoring) void bottom()
    })
    if (feed.value) resizeObserver.observe(feed.value)
    void connect()
  })
  onBeforeUnmount(() => {
    savePosition()
    active = false
    resizeObserver?.disconnect()
    window.removeEventListener('storage', storage)
    window.removeEventListener('pagehide', savePosition)
    media.removeEventListener('change', resize)
  })
  return {
    api,
    integrated,
    online,
    profile,
    view,
    restored,
    draft,
    pending,
    step,
    delta,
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
