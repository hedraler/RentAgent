<script lang="ts">
// Sibling cards share a conversation client. A lost confirmation and failed
// lookup must also protect the other cards, without changing server state.
const unknownByClient = new WeakMap<object, Set<string>>()
</script>
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { CalendarDays, CheckCircle2 } from 'lucide-vue-next'
import {
  message,
  readOperation,
  type Booking,
  type ChatMessage,
  type Host,
  type TimeWindow,
  type Unit,
  type View,
  type client,
} from './api'
import { pendingOperation, rent, status, when } from './format'

const props = defineProps<{
  view: View
  row: ChatMessage
  host: Host
  api: ReturnType<typeof client>
  busy: boolean
  last: boolean
  restored: boolean
}>()
const emit = defineEmits<{
  update: [view: View, scroll?: boolean]
  lock: [value: boolean]
  calendar: []
  again: [source: ChatMessage, unit: Unit]
}>()
const path = '/sessions/' + props.view.sessionId
const unit = props.row.visit
const preview = props.row.preview
const draft = computed(() =>
  preview && props.view.draft?.draftId === preview.draftId ? props.view.draft : undefined,
)
const operation = computed(() =>
  props.view.bookingOperation?.operationId === preview?.operationId ? props.view.bookingOperation : null,
)
const waiting = computed(() => pendingOperation(operation.value?.status))
const unknown = unknownByClient.get(props.api) ?? reactive(new Set<string>())
unknownByClient.set(props.api, unknown)
const uncertain = computed(() => !!preview && unknown.has(preview.operationId))
const previewBlocked = computed(() =>
  pendingOperation(props.view.bookingOperation?.status) ||
  (!!props.view.draft && unknown.has(props.view.draft.operationId)),
)
const limits = ref<TimeWindow>()
const slot = ref('')
const result = ref<Booking>()
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const expired = ref(false)
let deadline: ReturnType<typeof setTimeout> | undefined
function checkExpiry() {
  clearTimeout(deadline)
  if (!draft.value || !preview) return
  const left = Date.parse(preview.expiresAt) - Date.now()
  expired.value = !(left > 0)
  if (left > 0) deadline = setTimeout(checkExpiry, Math.min(left, 2147483647))
}
const decision = computed(() => preview && (props.view.decisions?.[preview.draftId] || operation.value))
const originalVisit = computed(() => {
  if (!preview) return
  const index = props.view.messages.findIndex((m) => m.id === props.row.id)
  return props.view.messages
    .slice(0, index)
    .reverse()
    .find((m) => m.visit?.unitId === preview.unitId)
})
function reselect() {
  const original = originalVisit.value
  if (original?.visit && !props.busy && !previewBlocked.value) emit('again', original, original.visit)
}
let alive = true
const displayed = computed(() => result.value ?? props.row.receipt)
const localMinute = (iso: string, roundUp = false) => {
  const value = new Date(iso).getTime()
  const minute = (roundUp ? Math.ceil(value / 60000) : Math.floor(value / 60000)) * 60000
  return new Date(minute + 8 * 3600000).toISOString().slice(0, 16)
}
const ended = computed(() => {
  if (!preview || draft.value) return ''
  if (props.view.messages.some((m) => m.receipt?.requestId === preview.requestId)) return '已提交，见下方回执'
  if (decision.value?.status === 'REJECTED') return decision.value.message || '未能提交，请重新选时'
  if (decision.value?.status === 'DISMISSED') return '已放弃，未提交'
  return '此确认卡已失效'
})
async function choose() {
  if (loading.value || !unit) return
  loading.value = true
  error.value = ''
  limits.value = undefined
  slot.value = ''
  try {
    const value = await props.api<TimeWindow>(
      path + '/slots/' + unit.unitId + '?messageId=' + encodeURIComponent(props.row.id),
    )
    if (value.simulated !== !props.host.transport) throw new Error()
    limits.value = value
  } catch (e) {
    error.value = message(e)
  } finally {
    loading.value = false
  }
}
async function readReceipt() {
  const original = props.row.receipt
  if (!original?.requestId || loading.value) return
  const operationId = props.view.messages.find((m) => m.preview?.requestId === original.requestId)?.preview
    ?.operationId
  if (!props.host.transport && !operationId) return
  error.value = ''
  loading.value = true
  try {
    if (props.host.transport) {
      const latest = await props.api<Booking>(path + '/bookings/' + encodeURIComponent(original.requestId))
      if (latest.id !== original.id || latest.requestId !== original.requestId || latest.simulated !== false)
        throw new Error()
      result.value = latest
    } else if (operationId) {
      const latest = await readOperation(props.view, operationId, undefined, props.api)
      if (!alive) return
      emit('update', latest.view, false)
      const receipt = latest.operation?.booking
      if (receipt?.id === original.id && receipt.requestId === original.requestId) result.value = receipt
    }
  } catch {
    error.value = props.host.transport
      ? '暂时查不到最新状态，当前显示上次回执。请在订单中核对。'
      : '连接已中断，当前显示上次回执。'
  } finally {
    loading.value = false
  }
}
async function write(kind: 'preview' | 'confirm' | 'dismiss' | 'query') {
  if (saving.value || props.busy) return
  const current = props.view
  const d = draft.value
  if (kind === 'preview' && previewBlocked.value) return
  if (kind !== 'preview' && !d) return
  if (kind === 'confirm') {
    checkExpiry()
    if (expired.value || uncertain.value || (waiting.value && !operation.value?.retryable)) return
  }
  saving.value = true
  error.value = ''
  emit('lock', true)
  try {
    if (kind === 'preview' && unit && slot.value) {
      const next = await props.api<View>(path + '/drafts', {
        unitId: unit.unitId,
        messageId: props.row.id,
        version: current.version,
        slot: props.host.transport ? slot.value + ':00+08:00' : slot.value,
      })
      if (alive) {
        limits.value = undefined
        emit('update', next)
      }
    } else if (d && kind === 'query') {
      const latest = await readOperation(current, d.operationId, undefined, props.api)
      if (alive) {
        unknown.delete(d.operationId)
        emit('update', latest.view, !!latest.operation?.booking)
        if (!latest.operation) error.value = '确认卡已更新，请核对最新申请。'
      }
    } else if (d && kind !== 'preview') {
      const fresh = await props.api<View>('/booking-drafts/' + d.draftId + '/' + kind, {
        draftVersion: d.draftVersion,
        confirmationToken: d.confirmationToken,
      })
      if (alive) {
        unknown.delete(d.operationId)
        if (fresh.draft && fresh.draft.operationId !== d.operationId) {
          error.value = '确认卡已更新，请核对最新申请。'
          emit('update', await props.api<View>(path), false)
        } else emit('update', fresh, kind === 'confirm')
      }
    }
  } catch (e) {
    if (!alive) return
    error.value = message(e)
    if (d && kind === 'confirm') {
      // Never automatically replay a write after a lost response. Read through the operation UUID.
      unknown.add(d.operationId)
      try {
        const latest = await readOperation(current, d.operationId, undefined, props.api)
        if (alive) {
          unknown.delete(d.operationId)
          if (latest.operation?.booking || latest.operation?.status === 'REJECTED') error.value = ''
          emit('update', latest.view, !!latest.operation?.booking)
        }
      } catch {
        error.value = '未收到确认结果。请先查询进度，避免重复申请。'
      }
    } else if (kind === 'preview' || kind === 'dismiss') {
      const fresh = await props.api<View>(path).catch(() => undefined)
      if (alive && fresh && fresh.version > current.version) {
        if (
          (kind === 'preview' && fresh.draft?.unitId === unit?.unitId) ||
          (kind === 'dismiss' && !fresh.draft)
        )
          error.value = ''
        emit('update', fresh)
      }
    }
  } finally {
    saving.value = false
    if (alive) emit('lock', false)
  }
}
watch(
  () => props.last,
  (last) => {
    if (!last) limits.value = undefined
  },
)
watch(
  () => props.view.booking,
  (b) => {
    if (b && b.id === props.row.receipt?.id && !props.host.transport) result.value = b
  },
  { immediate: true },
)
onMounted(() => {
  if (unit && props.last) void choose()
  if (preview && draft.value) checkExpiry()
  if (props.row.receipt && (props.host.transport || props.restored)) void readReceipt()
})
onBeforeUnmount(() => {
  alive = false
  clearTimeout(deadline)
})
</script>
<template>
  <section
    class="ra-appointment"
    :aria-label="unit ? '选择看房时间' : preview ? '核对预约信息' : '看房申请回执'"
  >
    <template v-if="unit">
      <h3><CalendarDays :size="19" />{{ unit.name }}{{ host.transport ? '' : ' · ' + unit.unitId }}</h3>
      <p v-if="loading" role="status">正在核对可租状态和预约时间…</p>
      <form v-else-if="limits" @submit.prevent="write('preview')">
        <template v-if="limits.simulated">
          <p>请选择模拟时段（北京时间）</p>
          <div class="ra-slots">
            <button
              v-for="value in limits.slots"
              type="button"
              :key="value"
              :aria-pressed="value === slot"
              @click="slot = value"
            >
              {{ when(value) }}
            </button>
          </div>
          <p v-if="!limits.slots?.length">
            暂无可选时段，请稍后重试。 <button type="button" class="ra-link" @click="choose">重新查询</button>
          </p>
        </template>
        <template v-else-if="limits.earliest && limits.latest">
          <p>可申请 15 分钟后至 60 天内的时间，以房东回复为准。</p>
          <label
            >看房时间（北京时间）
            <input
              aria-label="看房时间（北京时间）"
              type="datetime-local"
              required
              v-model="slot"
              :min="localMinute(limits.earliest, true)"
              :max="localMinute(limits.latest)"
            />
          </label>
        </template>
        <div v-if="!limits.simulated || limits.slots?.length" class="ra-decisions">
          <button class="ra-primary" :disabled="!slot || busy || previewBlocked">预览申请</button>
          <span v-if="previewBlocked" role="status">上次申请的结果还在核对中，请先在原确认卡上查询进度。</span>
          <span v-else-if="view.draft" role="status">继续预览会替换上一张确认卡，不会提交申请。</span>
          <span v-else>这一步不会提交</span>
        </div>
      </form>
      <button v-else class="ra-link" :disabled="busy" @click="choose">
        {{ error ? '重新查询' : '选择看房时间' }}
      </button>
    </template>
    <template v-else-if="preview">
      <h3><CalendarDays :size="19" />核对预约信息</h3>
      <strong>{{ preview.name }}{{ host.transport ? '' : ' · ' + preview.unitId }}</strong>
      <p>{{ when(preview.slot) }}（北京时间）</p>
      <p>月租 ¥{{ rent(preview.monthlyRentFen) }}　预约款 ¥{{ rent(preview.feeFen) }}</p>
      <p>{{ preview.feeNote }}</p>
      <p v-if="ended" :class="decision?.status === 'REJECTED' ? 'ra-inline-error' : 'ra-finished'">
        {{ ended }}
      </p>
      <p v-else-if="expired && !waiting && !uncertain" class="ra-inline-error">确认卡已过期，未提交申请。</p>
      <template v-else-if="draft">
        <p v-if="waiting || uncertain" role="status">{{ operation?.message || '正在核对申请状态' }}</p>
        <p v-else>请在 {{ when(preview.expiresAt) }} 前确认。</p>
        <div class="ra-decisions">
          <button v-if="uncertain || waiting" class="ra-link" :disabled="busy" @click="write('query')">
            查询进度
          </button>
          <button
            v-if="!uncertain && !expired && (!waiting || operation?.retryable)"
            class="ra-primary"
            :disabled="busy"
            @click="write('confirm')"
          >
            {{ operation?.retryable ? '按原号重试' : '确认申请' }}
          </button>
          <button v-if="!waiting && !uncertain" :disabled="busy" @click="write('dismiss')">放弃申请</button>
        </div>
      </template>
      <button
        v-if="
          originalVisit &&
          !previewBlocked &&
          !uncertain &&
          ((draft && expired) || (decision?.status === 'REJECTED' && !host.transport))
        "
        :disabled="busy"
        class="ra-link"
        @click="reselect"
      >
        重选时段
      </button>
    </template>
    <template v-else-if="displayed">
      <h3 role="status"><CheckCircle2 :size="19" />{{ status(displayed.status) }}</h3>
      <strong>{{ displayed.name }}</strong>
      <p>{{ when(displayed.slot) }}（北京时间）</p>
      <p>{{ displayed.simulated ? '模拟申请编号' : '订单编号' }}　{{ displayed.id }}</p>
      <div class="ra-decisions">
        <button v-if="host.orders" class="ra-link" @click="host.orders(displayed.id)">查看我的订单</button>
        <button v-else class="ra-link" @click="emit('calendar')">看房日历</button>
        <button :disabled="loading" @click="readReceipt">{{ loading ? '核对中…' : '更新状态' }}</button>
      </div>
    </template>
    <p v-if="error" class="ra-inline-error" role="alert">{{ error }}</p>
  </section>
</template>
