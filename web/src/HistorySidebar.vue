<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  ArrowLeft,
  CalendarDays,
  Heart,
  MessageCircle,
  Moon,
  PencilLine,
  Search,
  Activity,
  X,
} from 'lucide-vue-next'
import { message, type HistoryPage, type Host, type Profile, type client } from './api'

const props = defineProps<{
  host: Host
  profile: Profile
  sid?: string
  version: number
  api: ReturnType<typeof client>
  mobile: boolean
}>()
const emit = defineEmits<{
  select: [sid: string]
  fresh: []
  close: []
  switch: [profile: Profile]
  tools: [name: 'calendar' | 'preferences' | 'trace']
}>()
const query = ref('')
const items = ref<HistoryPage['items']>([])
const error = ref('')
const more = ref(false)
const loading = ref(false)
const input = ref<HTMLInputElement>()
const drawer = ref<HTMLElement>()
let version = 0
let debounce: ReturnType<typeof setTimeout>
async function load(append = false, main = false) {
  clearTimeout(debounce)
  const current = ++version
  const text = main ? '' : query.value.trim()
  const params = new URLSearchParams({
    q: text,
    offset: String(append ? items.value.length : 0),
    limit: main ? '1' : '40',
  })
  loading.value = true
  error.value = ''
  try {
    const page = await props.api<HistoryPage>('/sessions?' + params)
    if (current !== version) return
    if (main) {
      page.items.length ? emit('select', page.items[0].sessionId) : emit('fresh')
      return
    }
    items.value = append ? [...items.value, ...page.items] : page.items
    more.value = page.more
  } catch (e) {
    if (current === version) error.value = message(e)
  } finally {
    if (current === version) loading.value = false
  }
}
watch(query, () => {
  version++
  loading.value = true
  items.value = []
  more.value = false
  clearTimeout(debounce)
  debounce = setTimeout(() => load(), 180)
})
watch(
  () => props.version,
  () => load(),
)
function trap(e: KeyboardEvent) {
  if (!props.mobile || !drawer.value) return
  const controls = [...drawer.value.querySelectorAll<HTMLElement>('input,button:not(:disabled),select,a')]
  if (e.shiftKey && document.activeElement === controls[0]) {
    e.preventDefault()
    controls.at(-1)?.focus()
  } else if (!e.shiftKey && document.activeElement === controls.at(-1)) {
    e.preventDefault()
    controls[0]?.focus()
  }
}
onMounted(() => {
  void load()
  if (props.mobile) drawer.value?.focus()
  else input.value?.focus()
})
onBeforeUnmount(() => {
  version++
  clearTimeout(debounce)
})
</script>
<template>
  <aside
    ref="drawer"
    class="ra-side"
    id="ra-sidebar"
    :role="mobile ? 'dialog' : 'complementary'"
    :aria-modal="mobile || undefined"
    tabindex="-1"
    aria-label="对话侧边栏"
    @keydown.tab="trap"
  >
    <div class="ra-side-search">
      <label
        ><Search :size="19" /><input
          ref="input"
          v-model="query"
          type="search"
          maxlength="100"
          aria-label="搜索对话内容"
          placeholder="搜索对话内容"
      /></label>
      <button v-if="mobile" class="ra-tool" aria-label="收起侧边栏" @click="emit('close')">
        <X :size="21" />
      </button>
    </div>
    <button class="ra-side-row" @click="load(false, true)"><MessageCircle :size="19" />主对话</button>
    <button class="ra-side-row" @click="emit('fresh')"><PencilLine :size="19" />新对话</button>
    <div class="ra-side-list" aria-label="历史对话">
      <button
        v-for="item in items"
        :key="item.sessionId"
        class="ra-history-row"
        :title="item.title"
        :aria-current="sid === item.sessionId ? 'page' : undefined"
        @click="emit('select', item.sessionId)"
      >
        {{ item.title }}
      </button>
      <p v-if="error" role="alert">{{ error }} <button class="ra-link" @click="load()">重试</button></p>
      <p v-else-if="loading" role="status">正在读取…</p>
      <button v-else-if="more" class="ra-more" @click="load(true)">加载更多</button>
      <p v-else role="status">
        {{ items.length ? '没有更多了' : query.trim() ? '没有匹配的对话' : '还没有历史对话' }}
      </p>
    </div>
    <div class="ra-side-foot">
      <label v-if="!host.transport" class="ra-profile"
        >模拟租客
        <select
          aria-label="模拟租客"
          :value="profile"
          @change="emit('switch', ($event.target as HTMLSelectElement).value as Profile)"
        >
          <option value="甲">租客甲</option>
          <option value="乙">租客乙</option>
        </select>
      </label>
      <button v-if="!host.laboratory" class="ra-side-row" @click="emit('tools', 'preferences')"><Heart :size="18" />长期偏好</button>
      <button v-if="!host.laboratory" class="ra-side-row" @click="host.orders ? host.orders() : emit('tools', 'calendar')">
        <CalendarDays :size="18" />{{ host.orders ? '我的订单' : '看房日历' }}
      </button>
      <button v-if="!host.transport" class="ra-side-row" @click="emit('tools', 'trace')">
        <Activity :size="18" />运行记录
      </button>
      <button v-if="host.theme" class="ra-side-row" @click="host.theme()"><Moon :size="18" />切换主题</button>
      <button v-if="host.back" class="ra-side-row ra-back" @click="host.back()">
        <ArrowLeft :size="18" />返回享租客
      </button>
    </div>
  </aside>
</template>
