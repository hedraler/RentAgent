<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowRight, Bus, Footprints, TrainFront, RefreshCw, Clock3, MapPin } from 'lucide-vue-next'
import type { CardRef, ChatMessage, TransitFrame } from './api'
import { when } from './format'
import { minutes, tripStatus } from './transit'
import { travelDates, checkDeparture, checkPlace, publicName, preferences as strategies } from './travelInput'
const props = defineProps<{
  row: ChatMessage
  frame?: TransitFrame
  busy: boolean
  latest: boolean
  enabled: boolean
}>()
const emit = defineEmits<{ ask: [text: string, refs: CardRef[]] }>()
const route = computed(() => props.frame?.items?.[0])
const changing = ref<'time' | 'destination'>()
const destination = ref('')
const day = ref(props.row.commute?.day || '')
const time = ref(props.row.commute?.departure || '')
const clock = ref(Date.now())
const dates = computed(() => travelDates(clock.value))
const timeProblem = computed(() => checkDeparture(day.value, time.value, clock.value))
const placeProblem = computed(() => checkPlace(destination.value))
const originalExpired = computed(
  () =>
    !!props.row.commute && !!checkDeparture(props.row.commute.day, props.row.commute.departure, clock.value),
)
function edit(mode: 'time' | 'destination') {
  clock.value = Date.now()
  changing.value = changing.value === mode ? undefined : mode
}
function keepTime(text: string) {
  clock.value = Date.now()
  if (originalExpired.value) {
    changing.value = 'time'
    return
  }
  replan(text)
}
function replan(text: string) {
  if (!props.row.routeUnitId || props.busy || !props.enabled) return
  emit('ask', text, [{ messageId: props.row.id, unitId: props.row.routeUnitId }])
  changing.value = undefined
}
function submitPlace() {
  if (placeProblem.value) return
  keepTime('这套目的地改成' + publicName(destination.value) + '，重新规划路线')
  if (!originalExpired.value) destination.value = ''
}
function submitTime() {
  clock.value = Date.now()
  if (timeProblem.value) return
  replan('这套改成' + day.value + ' ' + time.value + '出发，重新规划路线')
}
</script>

<template>
  <section v-if="frame?.kind === 'choices' && latest && enabled" class="ra-travel" aria-label="确认目的地">
    <div class="ra-options">
      <button
        v-for="(choice, index) in frame.choices"
        :key="index"
        type="button"
        :disabled="busy"
        @click="emit('ask', '目的地是' + choice.district + choice.name, [])"
      >
        {{ choice.district }} · {{ choice.name }}
      </button>
    </div>
  </section>
  <section v-else-if="row.routeUnitId && row.commute" class="ra-travel" aria-label="通勤路线">
    <header>
      <span
        >{{ row.routeCard?.name || route?.name }} <ArrowRight :size="14" aria-hidden="true" />
        {{ row.commute.name }}</span
      >
      <strong v-if="route?.seconds">约 {{ minutes(route.seconds) }} 分钟</strong>
    </header>
    <template v-if="route?.legs?.length">
      <div class="ra-trip-meta">
        <span>{{ row.commute.day }} {{ row.commute.departure }} 出发</span
        ><span>{{ strategies[row.commute.strategy] }}</span>
        <span v-if="route.transfers != null">{{
          route.transfers ? '换乘 ' + route.transfers + ' 次' : '无需换乘'
        }}</span>
        <span v-if="route.meters != null">步行 {{ route.meters }} 米</span>
      </div>
      <p v-if="route.status === 'OVER_LIMIT'" class="ra-route-warning">本次估算超过原通勤上限。</p>
      <ol class="ra-legs">
        <li v-for="(leg, index) in route.legs" :key="index" :class="{ 'ra-walking': leg.mode === 'walk' }">
          <span class="ra-leg-marker" aria-hidden="true">
            <Footprints v-if="leg.mode === 'walk'" :size="16" /><TrainFront
              v-else-if="leg.mode === 'metro'"
              :size="16"
            /><Bus v-else :size="16" />
          </span>
          <div>
            <template v-if="leg.mode === 'walk'">
              <span
                >步行<span v-if="leg.meters != null"> {{ leg.meters }} 米</span></span
              >
            </template>
            <template v-else>
              <b>{{ leg.line }}</b
              ><span v-if="leg.direction" class="ra-way"> 往{{ leg.direction }}方向</span>
              <p>
                {{ leg.board }} 上车 <ArrowRight :size="13" aria-hidden="true" /> {{ leg.alight }} 下车<span
                  v-if="leg.stops"
                >
                  · {{ leg.stops }} 站</span
                >
              </p>
            </template>
          </div>
          <time v-if="leg.seconds != null">{{ minutes(leg.seconds) }} 分钟</time>
        </li>
      </ol>
      <p class="ra-route-source">
        高德地图估算 · 小区公共入口出发<span v-if="frame?.checkedAt">
          · {{ when(frame.checkedAt) }} 查询</span
        >
      </p>
    </template>
    <p v-else class="ra-route-source">
      {{ !frame ? '只保存了出发条件。重新查询可查看最新班次和换乘。' : tripStatus(route) }}
    </p>
    <p v-if="!enabled" class="ra-route-source">通勤查询暂时不可用。已保存的出发条件仍可查看。</p>
    <p v-else-if="originalExpired" class="ra-route-warning" role="status">原出发时间已过期，请先改时间。</p>
    <div v-if="row.routeCard && enabled" class="ra-options">
      <button type="button" :disabled="busy" @click="keepTime('这套重新查询具体路线')">
        <RefreshCw :size="14" />重新查询
      </button>
      <button
        v-for="strategy in ['walk', 'changes', 'fast', 'subway'] as const"
        :key="strategy"
        type="button"
        :disabled="busy"
        :aria-pressed="row.commute.strategy === strategy"
        @click="keepTime('这套' + strategies[strategy] + '，重新规划路线')"
      >
        {{ strategies[strategy] }}
      </button>
      <button type="button" :disabled="busy" :aria-expanded="changing === 'time'" @click="edit('time')">
        <Clock3 :size="15" />改时间
      </button>
      <button
        type="button"
        :disabled="busy"
        :aria-expanded="changing === 'destination'"
        @click="originalExpired ? edit('time') : edit('destination')"
      >
        <MapPin :size="15" />改终点
      </button>
    </div>
    <form v-if="enabled && changing === 'destination'" @submit.prevent="submitPlace" class="ra-time-change">
      <label
        >杭州公共地点
        <input
          v-model.trim="destination"
          :aria-invalid="!!destination && !!placeProblem"
          type="text"
          autocomplete="off"
          placeholder="例如杭州东站"
          maxlength="26"
          minlength="2"
          required
        />
      </label>
      <button type="submit" :disabled="busy || !!placeProblem">按新终点查询</button>
      <p class="ra-route-source" role="status">
        {{ destination && placeProblem ? placeProblem : '仅输入公开地点名称，请勿填写住址和门牌号。' }}
      </p>
    </form>
    <form v-if="enabled && changing === 'time'" @submit.prevent="submitTime" class="ra-time-change">
      <label
        >出发日期<input
          v-model="day"
          type="date"
          :min="dates.today"
          :max="dates.last"
          @focus="clock = Date.now()"
          required
      /></label>
      <label>北京时间<input v-model="time" type="time" @focus="clock = Date.now()" required /></label>
      <button type="submit" :disabled="busy || !!timeProblem">按新时间查询</button>
      <p v-if="timeProblem" role="alert" class="ra-route-warning">{{ timeProblem }}</p>
    </form>
  </section>
</template>
<style scoped>
.ra-travel {
  border-block: 1px solid var(--ra-line);
  margin-block: 16px;
  padding: 16px 0;
  max-width: 690px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}
.ra-travel header,
.ra-trip-meta,
.ra-options,
.ra-time-change {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 14px;
}
.ra-travel header {
  justify-content: space-between;
  font-weight: 600;
}
.ra-travel header strong {
  font-size: 21px;
  font-variant-numeric: tabular-nums;
  color: var(--ra-action);
}
.ra-travel svg {
  vertical-align: middle;
  flex: none;
}
.ra-trip-meta,
.ra-route-source,
.ra-way,
.ra-legs time,
.ra-walking {
  font-size: 14px;
  color: var(--ra-secondary);
}
.ra-trip-meta {
  margin-top: 4px;
}
.ra-travel .ra-route-warning {
  margin-top: 8px;
  font-size: 14px;
  font-weight: 600;
}
.ra-travel .ra-legs {
  margin: 16px 0 10px;
  padding: 0;
  list-style: none;
}
.ra-legs li {
  display: grid;
  grid-template-columns: 30px minmax(0, 1fr) auto;
  column-gap: 12px;
  align-items: start;
  position: relative;
  padding: 0 0 14px;
}
.ra-legs li:not(:last-child)::before {
  content: '';
  position: absolute;
  inset: 20px auto -4px 14px;
  border-left: 2px solid var(--ra-action);
}
.ra-legs li.ra-walking::before {
  border-left-style: dashed;
  border-color: var(--ra-muted);
}
.ra-legs li:last-child {
  padding-bottom: 0;
}
.ra-legs li div,
.ra-legs time {
  padding-top: 2px;
}
.ra-legs time {
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.ra-legs p {
  color: var(--ra-secondary);
  font-size: 14px;
}
.ra-leg-marker {
  position: relative;
  background: var(--ra-action);
  border-radius: 50%;
  width: 30px;
  height: 30px;
  color: var(--ra-bg);
  display: grid;
  place-items: center;
}
.ra-walking .ra-leg-marker {
  background: var(--ra-hover);
  color: var(--ra-secondary);
}
.ra-route-source {
  margin-top: 12px;
  font-size: 13px;
}
.ra-options {
  margin-top: 14px;
  gap: 8px;
}
.ra-travel .ra-options button,
.ra-time-change button,
.ra-time-change input {
  border: 1px solid var(--ra-edge);
  border-radius: 10px;
  min-height: 38px;
  padding: 6px 12px;
  font-size: 14px;
  gap: 6px;
  color: var(--ra-text);
  background: var(--ra-bg);
}
.ra-travel .ra-options button:is(:hover, [aria-pressed='true']),
.ra-time-change button {
  color: var(--ra-action);
  background: var(--ra-faint);
  border-color: var(--ra-action);
}
.ra-time-change {
  margin-top: 14px;
  align-items: end;
}
.ra-time-change input {
  box-sizing: border-box;
  min-width: 0;
  max-width: 100%;
}
.ra-time-change label {
  max-width: 100%;
  display: grid;
  font-size: 13px;
  gap: 4px;
  color: var(--ra-secondary);
}
@media (max-width: 550px) {
  .ra-legs li {
    column-gap: 8px;
  }
  .ra-legs time {
    font-size: 12px;
  }
  .ra-way {
    display: block;
  }
  .ra-travel .ra-options button {
    min-height: 42px;
  }
}
</style>
