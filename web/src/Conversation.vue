<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowDown, ArrowUp, BookOpen, PanelLeft, PencilLine, Plus, Route, Square, X } from 'lucide-vue-next'
import { rent } from './format'
import type { ChatMessage, Host, Rule, Run, TransitFrame } from './api'
import { journeyRequirements, minutes } from './transit'
import { useConversation } from './useConversation'
import AssistantMark from './AssistantMark.vue'
import HistorySidebar from './HistorySidebar.vue'
import UnitCards from './UnitCards.vue'
import TransitPlan from './TransitPlan.vue'
import Appointment from './Appointment.vue'
import QuickFilters from './QuickFilters.vue'
import Preferences from './Preferences.vue'
import Inspect from './Inspect.vue'
import './conversation.css'

const props = defineProps<{ host: Host }>()
const {
  api,
  integrated,
  online,
  canCommute,
  profile,
  view,
  restored,
  transit,
  steps,
  draft,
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
} = useConversation(props.host)
const suggestions = props.host.laboratory
  ? [
      '滨江整租，月租 3200 以内，最好安静',
      '明天 08:00 出发到杭州东站，滨江整租，公共交通 90 分钟内',
      '杭州整租，优先有书桌',
    ]
  : ['月租 3500 元以内，想找一套整租', '我养猫，有哪些房源适合我？', '帮我找带独卫的房间']
const toggle = ref<HTMLButtonElement>()
const composing = ref(false)
let lastComposed = -100
function endComposition() {
  composing.value = false
  lastComposed = performance.now()
}
function estimates(row: ChatMessage, frame?: TransitFrame) {
  if (frame?.kind !== 'summary' || !frame.checkedAt) return ''
  return (row.units ?? [])
    .flatMap((unit, index) => {
      const item = frame.items?.find((t) => t.unitId === unit.unitId && t.revision === unit.revision)
      return item?.status === 'OK' && item.seconds
        ? ['第' + (index + 1) + '套约 ' + minutes(item.seconds) + ' 分钟']
        : []
    })
    .join('，')
}
function audit(run: Run) {
  const tools = run.agents?.filter((r) => r.kind === 'tool' && r.status === 'ok') ?? []
  const notes: string[] = []
  if (run.retrieval?.keywordBackend === 'enjoy-search/elasticsearch') {
    const sources = ['关键词']
    if (run.retrieval.vectorBackend?.startsWith('pgvector/')) sources.push('语义检索')
    if (run.retrieval.reranker?.startsWith('cloud/')) sources.push('相关性重排')
    if (run.retrieval.reranker === 'price_order') sources.push('月租升序')
    notes.push('检索依据为' + sources.join('、'))
  }
  if (tools.some((t) => t.name === 'compare_homes')) notes.push('用平台月租与面积计算差额')
  if (tools.some((t) => t.name === 'read_window')) notes.push('仅查询可申请的时间范围')
  if (run.replans > 0) notes.push('按原条件补查了候选房源')
  return notes.join('。')
}
function greeting() {
  const hour = new Date().getHours()
  return hour < 5 ? '夜深了' : hour < 11 ? '早上好' : hour < 14 ? '中午好' : hour < 18 ? '下午好' : '晚上好'
}
const now = ref(greeting())
const stamp = new Intl.DateTimeFormat('zh-CN', {
  month: 'long',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
})
function timeFor(row: ChatMessage, i: number) {
  if (!row.createdAt) return ''
  const time = new Date(row.createdAt)
  const previous = messages.value[i - 1]?.createdAt
  if (previous && time.getTime() - new Date(previous).getTime() < 5 * 60 * 1000) return ''
  return stamp.format(time)
}
const travelOpen = ref(false)
function filterSheet(travel = false) {
  travelOpen.value = travel
  void showPanel('filters')
}
function insert(text: string, replace = false) {
  const next = replace || !draft.value.trim() ? text : draft.value.trimEnd() + '，' + text
  if (next.length > 500) {
    error.value = '合并后的条件超过 500 个字，请先精简草稿。'
    return
  }
  draft.value = next
  panel.value = undefined
  void nextTick(() => entry.value?.focus())
}
function keydown(e: KeyboardEvent) {
  if (
    e.key !== 'Enter' ||
    e.shiftKey ||
    e.isComposing ||
    composing.value ||
    e.keyCode === 229 ||
    performance.now() - lastComposed < 35
  )
    return
  e.preventDefault()
  void send(draft.value)
}
function openRule(item: Rule) {
  rule.value = item
  panel.value = 'rule'
}
function close() {
  sidebar.value = false
  void nextTick(() => toggle.value?.focus())
}
function escape(e: KeyboardEvent) {
  if (e.key === 'Escape' && sidebar.value && !panel.value && !e.isComposing) close()
}
function refreshClock() {
  now.value = greeting()
}
function grow() {
  const field = entry.value
  if (!field) return
  field.style.height = 'auto'
  field.style.height = Math.min(field.scrollHeight, 156) + 'px'
}
watch([draft, home], () => {
  void nextTick(grow)
  refreshClock()
})
onMounted(() => {
  window.addEventListener('keydown', escape)
  document.addEventListener('visibilitychange', refreshClock)
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', escape)
  document.removeEventListener('visibilitychange', refreshClock)
})
</script>

<template>
  <div class="ra-app" :class="{ 'ra-expanded': sidebar, 'ra-home': home, 'ra-demo': !integrated }">
    <div v-if="sidebar && narrow" class="ra-scrim" aria-hidden="true" @click="close"></div>
    <HistorySidebar
      v-if="sidebar"
      :key="profile"
      :api="api"
      :host="host"
      :profile="profile"
      :mobile="narrow"
      :version="historyVersion"
      :sid="view?.sessionId"
      @tools="showPanel"
      @select="open"
      @close="close"
      @fresh="fresh"
      @switch="connect"
    />
    <main
      id="main"
      class="ra-main"
      aria-label="AI 找房"
      :inert="sidebar && narrow"
      :aria-hidden="(sidebar && narrow) || undefined"
    >
      <div v-show="!(sidebar && narrow)" class="ra-top">
        <button
          ref="toggle"
          class="ra-tool"
          :aria-label="sidebar ? '收起侧边栏' : '展开侧边栏'"
          :title="sidebar ? '收起侧边栏' : '展开侧边栏'"
          :aria-expanded="sidebar"
          :aria-controls="sidebar ? 'ra-sidebar' : undefined"
          @click="sidebar = !sidebar"
        >
          <PanelLeft :size="24" :stroke-width="1.6" />
        </button>
        <button class="ra-tool" aria-label="新对话" title="新对话" @click="fresh">
          <PencilLine :size="20" :stroke-width="1.8" />
        </button>
        <span v-if="host.laboratory" class="ra-demo-label">隔离演示 · 合成房源 · 真实地图 · 仅限查询</span>
        <span v-if="!integrated" class="ra-demo-label"
          >模拟房源与预约 · 租客{{ profile }}<span v-if="online"> · 已启用云模型</span></span
        >
        <button
          v-if="!home && !follow"
          class="ra-jump"
          aria-label="回到最新消息"
          title="回到最新消息"
          @click="bottom(true)"
        >
          <ArrowDown :size="18" />
        </button>
      </div>
      <div
        v-show="!home"
        ref="feed"
        class="ra-feed"
        tabindex="0"
        aria-label="对话消息"
        @scroll.passive="onScroll"
      >
        <div class="ra-stream" :key="view?.sessionId">
          <template v-for="(row, i) in messages" :key="row.id">
            <time v-if="timeFor(row, i)" class="ra-time" :datetime="row.createdAt">{{
              timeFor(row, i)
            }}</time>
            <div v-if="row.role === 'user'" :data-msg="row.id" class="ra-bubble">{{ row.text }}</div>
            <section v-else class="ra-answer" :data-msg="row.id" aria-label="找房助手回复">
              <p class="ra-prose">{{ row.text }}</p>
              <p v-if="row.commute && journeyRequirements(row.commute)" class="ra-evidence ra-trip-bounds">
                <b>通勤要求</b> {{ journeyRequirements(row.commute) }}
              </p>
              <p v-if="row.units?.length && estimates(row, transit[row.id])" class="ra-trip-summary">
                {{ estimates(row, transit[row.id]) }}
              </p>
              <UnitCards
                v-if="row.units?.length || row.comparison?.length"
                :row="row"
                :picked="picked"
                :laboratory="host.laboratory"
                :can-commute="canCommute"
                :frame="transit[row.id]"
                :busy="busy || needsSync"
                @act="action"
                @ask="send"
              />
              <TransitPlan
                v-if="row.routeUnitId || transit[row.id]?.kind === 'choices'"
                :row="row"
                :busy="busy || needsSync"
                :frame="transit[row.id]"
                :latest="i === messages.length - 1"
                :enabled="canCommute"
                @ask="send"
              />
              <p v-if="row.commute && row.units?.length" class="ra-evidence">
                {{
                  !canCommute
                    ? '当前通勤查询未开放，可继续查看房源。'
                    : estimates(row, transit[row.id])
                      ? '高德地图估算 · 含步行与换乘，点击卡片中的通勤时间查看路线'
                      : transit[row.id]
                        ? '未核实到可用路线，点击卡片可重新查询'
                        : '未保留地图路线，可在卡片上重新查询'
                }}
              </p>
              <p v-if="row.after" class="ra-prose ra-after">{{ row.after }}</p>
              <details
                v-if="view?.lastRun?.runId === row.id && view.lastRun.agents?.length"
                class="ra-evidence"
              >
                <summary>查看本轮核验记录</summary>
                <p>{{ view.lastRun.plan.join('、') || '理解问题与确认条件' }}</p>
                <p v-if="audit(view.lastRun)">{{ audit(view.lastRun) }}。</p>
                <p v-if="view.lastRun.evidence?.pricesMatch">
                  房源价格已与平台核对。房源描述由发布者提供，实际体验请看房确认。
                </p>
                <p v-if="view.lastRun.degraded.length">部分信息未能核实，已在答复中注明可用范围。</p>
                <p v-else-if="!row.units && !row.comparison && !row.commute">
                  仅根据当前会话与可核实的平台信息回答。
                </p>
              </details>
              <button
                v-for="item in row.citations"
                :key="item.id"
                class="ra-link ra-cite"
                @click="openRule(item)"
              >
                <BookOpen :size="16" />{{ item.title }} · 查看规则
              </button>
              <Appointment
                v-if="!host.laboratory && view && (row.visit || row.preview || row.receipt)"
                :view="view"
                :row="row"
                :busy="busy || needsSync"
                :host="host"
                :api="api"
                :last="i === messages.length - 1"
                :restored="restored.has(row.id)"
                @lock="busy = $event"
                @update="updated"
                @calendar="showPanel('calendar')"
                @again="(source, target) => action(source, target, 'visit')"
              />
            </section>
          </template>
          <template v-if="pending">
            <time v-if="!messages.length" class="ra-time ra-pending-time">{{ stamp.format(new Date()) }}</time>
            <div class="ra-bubble ra-pending-question">{{ pending }}</div>
            <div class="ra-answer" role="status" aria-live="polite" aria-atomic="false">
              <p v-if="delta" class="ra-prose">{{ delta }}</p>
              <p v-else class="ra-working"><i />{{ step }}…</p>
              <div v-if="previews.length" class="ra-preview" data-preview>
                <p class="ra-preview-caption">房源预览 · 复核后可查看详情</p>
                <div class="ra-preview-list" role="list" aria-label="只读房源预览">
                  <article v-for="(unit, i) in previews" :key="unit.unitId" role="listitem" data-readonly-card>
                    <p>第{{ ['一', '二', '三'][i] }}套 · {{ unit.district }}{{ unit.rentalMode === 'WHOLE' ? '整租' : '分间' }}</p>
                    <p class="ra-preview-rent"><strong>{{ rent(unit.monthlyRentFen) }}</strong> 元/月</p>
                    <p>{{ unit.area }} ㎡<span v-if="unit.facing"> · 朝向{{ unit.facing }}</span></p>
                  </article>
                </div>
              </div>
              <p v-else-if="!liveTurn && steps.length > 2 && !delta" class="ra-evidence" aria-live="off">
                本轮已开始 · {{ steps.slice(1).join('、') }}
              </p>
            </div>
          </template>
        </div>
      </div>
      <div class="ra-dock">
        <div v-if="home" class="ra-greeting">
          <AssistantMark />
          <h1>{{ now }}，想找什么样的房子？</h1>
        </div>
        <h1 v-else class="ra-sr">享租客 AI 找房</h1>
        <div v-if="resuming" class="ra-status" role="status">正在核对上一条消息是否已保存…</div>
        <div v-else-if="notice && !error" class="ra-status" role="status">
          <span>{{ notice }}</span>
          <button v-if="task === 'send'" :disabled="busy" @click="retry">重新发送</button>
          <button aria-label="关闭提示" @click="notice = ''"><X :size="16" /></button>
        </div>
        <div v-if="error" class="ra-error" role="alert">
          <span>{{ error }}</span>
          <button v-if="task" :disabled="busy" @click="retry">
            {{ task === 'send' ? '重试本轮' : task === 'connect' ? '重新连接' : '刷新会话' }}
          </button>
          <button v-if="host.back" @click="host.back()">返回找房</button>
          <button v-if="ready && !needsSync" aria-label="关闭提示" @click="error = ''"><X :size="16" /></button>
        </div>
        <div v-if="picked" class="ra-picked" role="status">
          已选 1 套，再选一套即可对比
          <button aria-label="取消对比" @click="picked = undefined"><X :size="16" /></button>
        </div>
        <form class="ra-composer" @submit.prevent="send(draft)">
          <textarea
            v-model="draft"
            ref="entry"
            maxlength="500"
            rows="1"
            aria-label="找房条件"
            :disabled="loading || task === 'open'"
            :placeholder="
              home ? '想在杭州找一套整租，月租 3500 元以内，最好有阳台' : '继续追问，或补充你的找房需求…'
            "
            @keydown="keydown"
            @compositionstart="composing = true"
            @compositionend="endComposition"
          />
          <div class="ra-composer-tools">
            <button
              class="ra-tool ra-plus"
              type="button"
              title="补充找房条件"
              aria-label="补充找房条件"
              :disabled="loading || task === 'open'"
              @click="filterSheet()"
            >
              <Plus :size="26" :stroke-width="1.65" />
            </button>
            <button
              v-if="home && canCommute && !loading && task !== 'open'"
              class="ra-travel-launch"
              type="button"
              aria-haspopup="dialog"
              @click="filterSheet(true)"
            >
              <Route :size="17" aria-hidden="true" />通勤找房
            </button>
            <button
              v-if="liveTurn"
              class="ra-send ra-stop"
              type="button"
              :disabled="stopping"
              aria-label="停止生成"
              @click="stopGeneration"
            >
              <Square :size="13" fill="currentColor" aria-hidden="true" /><span>{{ stopping ? '核对中' : '停止生成' }}</span>
            </button>
            <button
              v-else
              class="ra-send"
              type="submit"
              :disabled="!ready || busy || loading || needsSync || !draft.trim()"
              title="发送"
              aria-label="发送"
            >
              <ArrowUp :size="19" :stroke-width="2.2" /><span>发送</span>
            </button>
          </div>
        </form>
        <div v-if="home && !loading && task !== 'open'" class="ra-ideas" aria-label="建议问题">
          <button v-for="item in suggestions" :key="item" @click="insert(item, true)">{{ item }}</button>
        </div>
      </div>
    </main>
    <QuickFilters
      v-if="panel === 'filters'"
      :filters="view?.filters"
      :integrated="integrated"
      :laboratory="host.laboratory"
      :can-commute="canCommute"
      :start-travel="travelOpen"
      :draft="draft"
      @close="panel = undefined"
      @prefs="showPanel('preferences')"
      @insert="insert"
    />
    <Preferences
      v-if="!host.laboratory && view && panel === 'preferences'"
      :view="view"
      :request="api"
      @close="panel = undefined"
    />
    <Inspect
      v-if="view && panel && panel !== 'filters' && panel !== 'preferences'"
      :panel="panel"
      :view="view"
      :unit="detail"
      :rule="rule"
      @close="panel = undefined"
      @booking="updateBooking"
    />
  </div>
</template>

<style scoped>
.ra-app .ra-travel-launch {
  padding: 0 12px;
  margin-inline: 4px auto;
  border-radius: 20px;
  font-size: 14px;
  min-height: 40px;
  color: var(--ra-action);
  background: var(--ra-faint);
}
.ra-app .ra-travel-launch:hover {
  box-shadow: inset 0 0 0 1px var(--ra-action);
}
.ra-trip-summary {
  color: var(--ra-action);
  font-variant-numeric: tabular-nums;
  font-size: 15px;
  line-height: 1.75;
  margin-top: 6px;
}
.ra-evidence {
  font-size: 13px;
  color: var(--ra-secondary);
  margin-top: 10px;
  line-height: 1.75;
  max-width: 660px;
}
.ra-evidence summary {
  cursor: pointer;
  min-height: 28px;
  width: fit-content;
}
.ra-evidence summary:focus-visible {
  outline: 2px solid var(--ra-action);
  outline-offset: 3px;
}
</style>
