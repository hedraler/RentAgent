<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { ChevronDown, Route } from 'lucide-vue-next'
import {
  preferences,
  travelDates,
  travelDraft,
  travelRequest,
  checkPlace,
  checkDeparture,
} from './travelInput'
import type { View } from './api'
import Sheet from './Sheet.vue'

const props = defineProps<{
  filters?: View['filters']
  integrated: boolean
  laboratory?: boolean
  canCommute: boolean
  startTravel: boolean
  draft: string
}>()
const enabled = ref(props.canCommute && props.startTravel)
const travel = ref(travelDraft())
const clock = ref(Date.now())
const dates = computed(() => travelDates(clock.value))
const problem = ref('')
const tried = ref(false)
const place = ref<HTMLInputElement>()
const dateField = ref<HTMLInputElement>()
const limitField = ref<HTMLInputElement>()
const alertBox = ref<HTMLElement>()
const issue = computed(() => {
  if (problem.value) return problem.value
  if (!enabled.value) return ''
  if (!props.canCommute) return '通勤查询暂时不可用，请关闭通勤条件后继续。'
  if (!tried.value && !travel.value.destination.trim()) return ''
  return travelRequest(travel.value, clock.value).error
})
watch(
  [travel, enabled],
  () => {
    problem.value = ''
  },
  { deep: true },
)
async function toggle() {
  clock.value = Date.now()
  enabled.value = !enabled.value
  tried.value = false
  if (enabled.value) {
    await nextTick()
    place.value?.focus()
  }
}
const emit = defineEmits<{ close: []; insert: [text: string]; prefs: [] }>()
const district = ref('')
const budget = ref<number>()
const rentalMode = ref('')
const order = ref('')
const choices = ref<string[]>([])
const orderOptions = props.integrated
  ? ['综合排序', '租金从低到高']
  : ['综合排序', '租金从低到高', '通勤最短']
const f = props.filters
const facts = !f
  ? []
  : [
      f.city,
      f.district,
      f.mode === 'WHOLE' ? '整租' : f.mode === 'ROOM' ? '分间' : '',
      f.minimum != null ? (f.minimumExclusive ? '高于' : '不低于') + f.minimum + ' 元' : '',
      f.budget != null ? (f.budgetExclusive ? '低于' : '不超过') + f.budget + ' 元' : '',
      (f.rooms ? f.rooms + ' 室' : '') + (f.halls != null ? f.halls + ' 厅' : ''),
      f.minArea ? '至少 ' + f.minArea + ' ㎡' : '',
      f.maxArea ? '至多 ' + f.maxArea + ' ㎡' : '',
      f.facing ? '朝' + f.facing : '',
      f.balcony ? '带阳台' : '',
      f.station || f.minutes
        ? [f.commuteMode, f.station, f.minutes ? f.minutes + ' 分钟内' : '', f.condition]
            .filter(Boolean)
            .join(' ')
        : '',
      f.bathroom ? '独卫' : f.preferBath ? '优先独卫' : '',
      f.cat ? '可养猫' : f.preferCat ? '优先可养猫' : '',
      f.quietRequired ? '需安静依据' : f.quiet ? '偏好安静' : '',
      f.order === 'rent' ? '租金从低到高' : f.order === 'route' ? '通勤最短' : '',
    ].filter(Boolean)
function apply() {
  tried.value = true
  clock.value = Date.now()
  problem.value = ''
  const trip = travelRequest(travel.value, clock.value)
  if (enabled.value && (!props.canCommute || trip.error)) {
    const field = !props.canCommute
      ? alertBox
      : checkPlace(travel.value.destination)
        ? place
        : checkDeparture(travel.value.day, travel.value.time, clock.value)
          ? dateField
          : limitField
    void nextTick(() => field.value?.focus())
    return
  }
  const text = [
    district.value.trim(),
    budget.value != null && String(budget.value) ? '月租 ' + budget.value + ' 元以内' : '',
    rentalMode.value,
    ...choices.value,
    order.value,
    enabled.value ? trip.text : '',
  ]
    .filter(Boolean)
    .join('，')
  if (!text) return emit('close')
  if ((props.draft.trim() ? props.draft.trimEnd().length + 1 : 0) + text.length > 500) {
    problem.value = '合并后的条件超过 500 个字，原草稿已保留。请减少条件或先精简草稿。'
    void nextTick(() => alertBox.value?.focus())
    return
  }
  emit('insert', text)
}
</script>
<template>
  <Sheet title="补充找房条件" @close="emit('close')">
    <p v-if="facts.length" class="ra-active-filters">当前条件　{{ facts.join('、') }}</p>
    <form class="ra-filter-form" @submit.prevent="apply">
      <label>区域<input v-model="district" placeholder="例如，杭州滨江区" maxlength="32" /></label>
      <label
        >月租上限（元）<input
          v-model.number="budget"
          type="number"
          inputmode="numeric"
          min="1"
          max="1000000"
          placeholder="3500"
      /></label>
      <label
        >出租方式<select v-model="rentalMode">
          <option value="">不修改</option>
          <option>整租</option>
          <option>分间</option>
          <option>租法不限</option>
        </select></label
      >
      <label
        >排序<select v-model="order">
          <option value="">不修改</option>
          <option v-for="label in orderOptions" :key="label">{{ label }}</option>
        </select></label
      >
      <div class="ra-filter-toggles">
        <label v-for="choice in ['带独卫', '允许养猫', '安静优先', '带阳台']" :key="choice">
          <input type="checkbox" :value="choice" v-model="choices" />{{ choice }}
        </label>
      </div>
      <section class="ra-trip-filter" v-if="canCommute || enabled">
        <button type="button" class="ra-trip-toggle" @click="toggle" :aria-expanded="enabled">
          <Route :size="17" aria-hidden="true" />
          <span>通勤条件</span>
          <span class="ra-small">{{ enabled ? '移除' : '添加' }}</span>
          <ChevronDown :size="16" aria-hidden="true" />
        </button>
        <div v-if="enabled && canCommute" class="ra-trip-grid">
          <label class="ra-span">
            杭州公共目的地
            <input
              ref="place"
              v-model="travel.destination"
              placeholder="例如杭州东站、武林广场"
              autocomplete="off"
              maxlength="40"
              enterkeyhint="next"
              aria-describedby="ra-place-help"
              :aria-invalid="(tried || !!travel.destination) && !!checkPlace(travel.destination)"
            />
          </label>
          <p id="ra-place-help" class="ra-span ra-small">请填写车站或公共地标，不填写住址和门牌号。</p>
          <label
            >出发日期
            <input
              type="date"
              ref="dateField"
              v-model="travel.day"
              :min="dates.today"
              :max="dates.last"
              @focus="clock = Date.now()"
            />
          </label>
          <label
            >出发时间（北京）
            <input type="time" v-model="travel.time" @focus="clock = Date.now()" />
          </label>
          <label
            >全程上限（分钟）
            <input
              type="number"
              ref="limitField"
              inputmode="numeric"
              v-model.number="travel.limit"
              min="1"
              max="500"
              step="1"
              placeholder="选填"
            />
          </label>
          <label
            >路线偏好
            <select v-model="travel.preference">
              <option value="">不指定</option>
              <option v-for="(name, value) in preferences" :key="value" :value="value">{{ name }}</option>
            </select>
          </label>
          <label class="ra-span ra-metro"><input v-model="travel.metro" type="checkbox" />必须乘坐地铁</label>
          <p class="ra-span ra-small">仅核验有公共入口的房源。先看全程时间，选中房源再查步行、站点与换乘。</p>
        </div>
      </section>
      <p v-if="issue" role="alert" tabindex="-1" ref="alertBox" class="ra-filter-alert">{{ issue }}</p>
      <div class="ra-filter-bottom">
        <button v-if="!laboratory" type="button" class="ra-link" @click="emit('prefs')">长期偏好</button>
        <button v-if="facts.length" type="button" @click="emit('insert', '清空条件')">清空条件</button>
        <button class="ra-primary">填入对话框</button>
      </div>
    </form>
  </Sheet>
</template>
<style scoped>
.ra-trip-filter,
.ra-span,
.ra-filter-alert {
  grid-column: 1 / -1;
  min-width: 0;
}
.ra-trip-filter {
  border-block: 1px solid var(--ra-line);
}
.ra-trip-filter .ra-trip-toggle {
  width: 100%;
  gap: 8px;
  min-height: 46px;
  font-size: 15px;
  font-weight: 600;
  color: var(--ra-action);
  justify-content: flex-start;
}
.ra-trip-toggle[aria-expanded='true'] svg:last-child {
  transform: rotate(180deg);
}
.ra-small {
  color: var(--ra-secondary);
  font-size: 13px;
  font-weight: 400;
}
.ra-trip-toggle .ra-small {
  margin-inline-start: auto;
}
.ra-trip-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px 16px;
  padding: 2px 0 16px;
}
.ra-trip-grid label {
  display: grid;
  min-width: 0;
  gap: 5px;
  font-size: 14px;
}
.ra-trip-grid .ra-metro {
  display: flex;
  align-items: center;
  min-height: 32px;
  gap: 6px;
}
.ra-metro input {
  width: 16px;
  height: 16px;
  accent-color: var(--ra-action);
}
.ra-app .ra-filter-alert {
  color: var(--ra-text);
  font-size: 14px;
  border-inline-start: 3px solid var(--ra-action);
  padding-inline-start: 10px;
}
@media (max-width: 455px) {
  .ra-trip-grid {
    column-gap: 8px;
  }
  .ra-trip-grid label:has(input[type='date']),
  .ra-trip-grid label:has(input[type='time']) {
    grid-column: 1 / -1;
  }
  .ra-app .ra-filter-form {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px 10px;
  }
}
</style>
