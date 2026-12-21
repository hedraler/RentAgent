<script setup lang="ts">
import { ref } from 'vue'
import type { View } from './api'
import Sheet from './Sheet.vue'

const props = defineProps<{ filters?: View['filters']; integrated: boolean }>()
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
  const text = [
    district.value.trim(),
    budget.value != null && String(budget.value) ? '月租 ' + budget.value + ' 元以内' : '',
    rentalMode.value,
    ...choices.value,
    order.value,
  ]
    .filter(Boolean)
    .join('，')
  if (text) emit('insert', text)
  else emit('close')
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
      <div class="ra-filter-bottom">
        <button type="button" class="ra-link" @click="emit('prefs')">长期偏好</button>
        <button v-if="facts.length" type="button" @click="emit('insert', '清空条件')">清空条件</button>
        <button class="ra-primary">填入对话框</button>
      </div>
    </form>
  </Sheet>
</template>
