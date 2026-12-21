<script setup lang="ts">
import { ref } from 'vue'
import { Check, House, Plus } from 'lucide-vue-next'
import type { CardRef, ChatMessage, Unit } from './api'
import { bath, mode, pet, rent } from './format'

const props = defineProps<{ row: ChatMessage; picked?: CardRef; busy: boolean }>()
const emit = defineEmits<{ act: [row: ChatMessage, unit: Unit, kind: 'detail' | 'compare' | 'visit'] }>()
const missing = ref(new Set<number>())
const chosen = (unit: Unit) => props.picked?.messageId === props.row.id && props.picked.unitId === unit.unitId
function act(unit: Unit, kind: 'detail' | 'compare' | 'visit') {
  emit('act', props.row, unit, kind)
}
const comparison = [
  { label: '月租', value: (u: Unit) => '¥' + rent(u.monthlyRentFen) },
  { label: '位置', value: (u: Unit) => u.city.replace(/市$/, '') + u.district },
  { label: '户型', value: (u: Unit) => [mode(u), u.layout].filter(Boolean).join(' · ') },
  { label: '面积', value: (u: Unit) => u.area + ' ㎡' },
  { label: '朝向', value: (u: Unit) => u.facing || '未注明' },
  { label: '卫浴', value: bath },
  { label: '宠物', value: pet },
  { label: '通勤', value: (u: Unit) => (u.minutes == null ? '未核实' : u.minutes + ' 分钟') },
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
      <div class="ra-actions">
        <button :disabled="busy" @click="act(unit, 'detail')">查看详情</button>
        <button :aria-pressed="chosen(unit)" :disabled="busy" @click="act(unit, 'compare')">
          <Check v-if="chosen(unit)" :size="14" /><Plus v-else :size="14" />{{
            chosen(unit) ? '已选对比' : '加入对比'
          }}
        </button>
        <button class="ra-book" :disabled="busy" @click="act(unit, 'visit')">预约看房</button>
      </div>
    </article>
  </div>
  <div v-if="row.comparison?.length === 2" class="ra-compare">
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
          <tr v-if="field.label !== '通勤' || row.comparison.some((u) => u.minutes != null)">
            <th scope="row">{{ field.label }}</th>
            <td v-for="unit in row.comparison" :key="unit.unitId">{{ field.value(unit) }}</td>
          </tr>
        </template>
        <tr>
          <th scope="row">看房</th>
          <td v-for="unit in row.comparison" :key="unit.unitId">
            <button :disabled="busy" class="ra-link" @click="act(unit, 'visit')">预约看房</button>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
