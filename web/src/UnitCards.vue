<script setup lang="ts">
import { computed, ref } from 'vue'
import { Check, House, Plus, Route, ChevronRight } from 'lucide-vue-next'
import { journeyDifference, tripStatus } from './transit'
import type { CardRef, ChatMessage, Unit, TransitFrame } from './api'
import { bath, mode, pet, rent } from './format'

const props = defineProps<{
  row: ChatMessage
  laboratory?: boolean
  picked?: CardRef
  busy: boolean
  frame?: TransitFrame
  canCommute: boolean
}>()
const emit = defineEmits<{
  ask: [text: string, refs: CardRef[]]
  act: [row: ChatMessage, unit: Unit, kind: 'detail' | 'compare' | 'visit' | 'route']
}>()
const missing = ref(new Set<number>())
const chosen = (unit: Unit) => props.picked?.messageId === props.row.id && props.picked.unitId === unit.unitId
function act(unit: Unit, kind: 'detail' | 'compare' | 'visit' | 'route') {
  emit('act', props.row, unit, kind)
}
function trip(unit: Unit) {
  return props.frame?.items?.find((t) => t.unitId === unit.unitId && t.revision === unit.revision)
}
const commuteDifference = computed(() => {
  const pair = props.row.comparison
  return pair?.length === 2 && props.row.commute ? journeyDifference(trip(pair[0]), trip(pair[1])) : ''
})
function compareTrips() {
  const pair = props.row.comparison ?? props.row.units
  if (!pair || pair.length < 2 || props.busy) return
  emit(
    'ask',
    '这两套哪套通勤更快？',
    pair.slice(0, 2).map((u) => ({ messageId: props.row.id, unitId: u.unitId })),
  )
}
const comparison = [
  { label: '月租', value: (u: Unit) => '¥' + rent(u.monthlyRentFen) },
  { label: '位置', value: (u: Unit) => u.city.replace(/市$/, '') + u.district },
  { label: '户型', value: (u: Unit) => [mode(u), u.layout].filter(Boolean).join(' · ') },
  { label: '面积', value: (u: Unit) => u.area + ' ㎡' },
  { label: '朝向', value: (u: Unit) => u.facing || '未注明' },
  { label: '卫浴', value: bath },
  { label: '宠物', value: pet },
  { label: '通勤', value: (u: Unit) => (u.minutes == null ? tripStatus(trip(u)) : u.minutes + ' 分钟') },
]
</script>
<template>
  <div v-if="row.units?.length" class="ra-cards" role="list" aria-label="本轮推荐">
    <article
      v-for="(unit, i) in row.units"
      :key="unit.unitId"
      class="ra-card"
      role="listitem"
      :data-unit="unit.unitId"
      :data-property="unit.propertyId"
      :aria-label="i + 1 + '. ' + unit.name"
    >
      <div class="ra-info">
        <button class="ra-name" :title="unit.name" :disabled="busy" @click="act(unit, 'detail')">
          <span>{{ i + 1 }}.</span> <strong>{{ unit.name }}</strong>
        </button>
        <div class="ra-price">¥{{ rent(unit.monthlyRentFen) }}<small> / 月</small></div>
        <p class="ra-meta">
          {{ [unit.district, mode(unit), unit.layout, unit.area + ' ㎡'].filter(Boolean).join(' · ') }}
        </p>
        <p v-if="unit.reason" class="ra-reason">{{ unit.reason }}</p>
        <p v-if="unit.unitId.startsWith('U')" class="ra-reason">{{ pet(unit) }} · {{ bath(unit) }}</p>
      </div>
      <button class="ra-thumb" :disabled="busy" :aria-label="'查看' + unit.name" @click="act(unit, 'detail')">
        <img
          v-if="unit.photoFileId && !missing.has(unit.photoFileId)"
          :src="'/api/files/' + unit.photoFileId + '/content'"
          alt=""
          @error="missing.add(unit.photoFileId)"
        />
        <House v-else :size="32" :stroke-width="1.3" aria-hidden="true" />
      </button>
      <button
        v-if="row.commute && canCommute"
        class="ra-trip-button"
        type="button"
        :disabled="busy"
        :aria-label="'查看' + unit.name + '到' + row.commute.name + '的路线'"
        @click="act(unit, 'route')"
      >
        <Route :size="16" aria-hidden="true" />
        <span>到{{ row.commute.name }}</span
        ><b>{{ tripStatus(trip(unit)) }}</b
        ><ChevronRight :size="16" aria-hidden="true" />
      </button>
      <div class="ra-actions">
        <button :disabled="busy" @click="act(unit, 'detail')">查看详情</button>
        <button :aria-pressed="chosen(unit)" :disabled="busy" @click="act(unit, 'compare')">
          <Check v-if="chosen(unit)" :size="14" /><Plus v-else :size="14" />{{
            chosen(unit) ? '已选对比' : '加入对比'
          }}
        </button>
        <button v-if="!laboratory" class="ra-book" :disabled="busy" @click="act(unit, 'visit')">预约看房</button>
      </div>
      <details v-if="!unit.unitId.startsWith('U')" class="ra-source">
        <summary>房源依据</summary>
        <p>{{ unit.sourceRef }} · 版本 {{ unit.revision }}</p>
        <p>价格与可租状态以本次核验为准。{{ unit.publicDescription || '暂无公开介绍。' }}</p>
      </details>
    </article>
  </div>
  <button
    type="button"
    class="ra-link ra-pair-query"
    v-if="canCommute && row.commute && (row.units?.length ?? 0) >= 2 && !row.comparison?.length"
    :disabled="busy"
    @click="compareTrips"
  >
    <Route :size="15" aria-hidden="true" />比较前两套通勤时间
  </button>
  <div v-if="row.comparison?.length === 2" class="ra-compare">
    <p class="ra-difference" v-if="row.differences">
      <span
        >月租差 <b>¥{{ rent(Math.abs(row.differences.deltaFen)) }}</b></span
      >
      <span
        >面积差 <b>{{ Math.abs(row.differences.deltaAreaM2) }} ㎡</b></span
      >
    </p>
    <p v-if="row.commute" class="ra-trip-gap" role="status">
      <b>{{ commuteDifference || '未保留地图估算' }}</b>
      <span v-if="commuteDifference">高德地图估算 · 含步行与换乘</span>
      <button v-if="canCommute" type="button" :disabled="busy" class="ra-link" @click="compareTrips">
        重新比较通勤
      </button>
    </p>
    <table aria-label="房源对比">
      <thead>
        <tr>
          <th scope="col">对比</th>
          <th v-for="u in row.comparison" :key="u.unitId" scope="col">
            <button :disabled="busy" @click="act(u, 'detail')">{{ u.name }}</button>
          </th>
        </tr>
      </thead>
      <tbody>
        <template v-for="field in comparison" :key="field.label">
          <tr v-if="field.label !== '通勤' || row.comparison.some((u) => u.minutes != null || !!trip(u))">
            <th scope="row">{{ field.label }}</th>
            <td v-for="unit in row.comparison" :key="unit.unitId">{{ field.value(unit) }}</td>
          </tr>
        </template>
        <tr v-if="row.commute && canCommute">
          <th scope="row">路线</th>
          <td v-for="unit in row.comparison" :key="unit.unitId">
            <button
              type="button"
              :disabled="busy"
              class="ra-link"
              :aria-label="'重查' + unit.name + '到' + row.commute.name + '的路线'"
              @click="act(unit, 'route')"
            >
              怎么走
            </button>
          </td>
        </tr>
        <tr v-if="!laboratory">
          <th scope="row">看房</th>
          <td v-for="unit in row.comparison" :key="unit.unitId">
            <button :disabled="busy" class="ra-link" @click="act(unit, 'visit')">预约看房</button>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
<style scoped>
.ra-pair-query,
.ra-trip-gap {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 12px;
  min-height: 40px;
  padding: 6px 7px;
}
.ra-trip-gap {
  background: var(--ra-faint);
  border-radius: 8px;
  color: var(--ra-secondary);
  font-size: 13px;
  margin: 4px 0 10px;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.ra-trip-gap b {
  color: var(--ra-action);
  font-size: 15px;
}
.ra-trip-gap .ra-link {
  margin-left: auto;
}

.ra-card .ra-trip-button {
  grid-column: 1/-1;
  display: flex;
  gap: 7px;
  justify-content: flex-start;
  align-items: center;
  color: var(--ra-action);
  text-align: left;
  background: var(--ra-faint);
  min-height: 40px;
  border-radius: 8px;
  padding: 7px 9px;
  font-size: 14px;
}
.ra-trip-button span {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ra-trip-button b {
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.ra-source {
  grid-column: 1/-1;
  color: var(--ra-secondary);
  font-size: 13px;
  overflow-wrap: anywhere;
}
.ra-source summary {
  cursor: pointer;
  width: fit-content;
  min-height: 26px;
  padding-top: 3px;
}
.ra-source summary:focus-visible {
  outline: 2px solid var(--ra-action);
  outline-offset: 3px;
}
.ra-source p {
  padding-top: 4px;
}
.ra-difference {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 24px;
  color: var(--ra-secondary);
  font-size: 14px;
  padding: 10px 7px 6px;
}
.ra-difference b {
  display: inline-block;
  color: var(--ra-action);
  font-size: 17px;
  font-variant-numeric: tabular-nums;
  margin-left: 4px;
}
</style>
