<script setup lang="ts">
import {ref,onMounted} from 'vue'
import {Heart, Pencil, Trash2} from 'lucide-vue-next'
import {message,type View,type client} from './api'
import Sheet from './Sheet.vue'

const props=defineProps<{view:View;request:ReturnType<typeof client>}>()
const api=props.request
const emit=defineEmits<{close:[]}>()
const names={district:'所在区域',mode:'出租方式',budget:'月租上限',quiet:'偏好安静',cat:'允许养猫',bathroom:'独立卫浴'}
type Key=keyof typeof names
type Value=string|number|boolean
type Preference={key:Key;value:Value;version:number;preferred?:boolean}
const canRank=(key:Key)=>key==='cat'||key==='bathroom'
const choices:Partial<Record<Key,[Value,string][]>>={
  cat:[[true,'必须'],['preferred','优先考虑'],[false,'不要求']],
  bathroom:[[true,'必须'],['preferred','优先考虑'],[false,'不要求']],
  mode:[['WHOLE','整租'],['ROOM','分间']],
  district:['滨江区','西湖区','上城区','拱墅区','萧山区','钱塘区','临平区','余杭区','富阳区','临安区'].map(d=>[d,d])
}
const options=(key:Key):[Value,string][]=>choices[key] || [[true,'是'],[false,'不要求']]
const saved=ref<Partial<Record<Key,Preference>>>({})
const editing=ref<Key>()
const deleting=ref<Key>()
const value=ref<Value>('')
const busy=ref(false)
const loaded=ref(false)
const error=ref('')
const feedback=ref('')
const query='?sessionId='+encodeURIComponent(props.view.sessionId)
function label(key:Key){
  const item=saved.value[key]
  if(!item) return '未设置'
  if(canRank(key) && item.preferred) return '优先考虑'
  return key==='budget'?item.value+' 元':options(key).find(([v])=>v===item.value)?.[1] ?? item.value
}
function edit(key:Key){
  editing.value=key
  deleting.value=undefined
  feedback.value=''
  const item=saved.value[key]
  const filters=props.view.filters
  const rank=key==='cat'?filters.preferCat:key==='bathroom'?filters.preferBath:false
  value.value=item?.preferred || (!item && rank)?'preferred':
    item?.value ?? filters[key] ?? (key==='budget'?'':options(key)[0][0])
  if(!choices[key] && !saved.value[key] && key!=='budget') value.value=true
}
async function sync(key?:Key){
  if(busy.value) return
  busy.value=true
  feedback.value=error.value=''
  try{
    if(key){
      const version=saved.value[key]?.version ?? 0
      const remove=deleting.value===key
      const ranking=canRank(key) && value.value==='preferred'
      const payload=remove?{version}:{
        version, value:ranking?true:value.value, ...(canRank(key)?{preferred:ranking}:{})
      }
      await api('/preferences/'+key+query,payload,remove?'DELETE':'PUT')
      feedback.value=names[key]+(remove?'已清除':'已保存')
    }
    editing.value=deleting.value=undefined
    const result=await api<{preferences:Preference[]}>('/preferences'+query)
    saved.value=Object.fromEntries(result.preferences.map(p=>[p.key,p]))
    loaded.value=true
  }catch(e){error.value=message(e);loaded.value=false}
  finally{busy.value=false}
}
onMounted(()=>sync())
</script>
<template>
  <Sheet title="长期偏好" :locked="busy" @close="emit('close')">
    <template #icon><Heart :size="17"/></template>
    <h2>{{view.profile==='enjoyrent'?'我':'租客'+view.profile}}的找房偏好</h2>
    <p class="muted intro">保存后从新对话生效。选「优先考虑」会影响排序，选「必须」只展示已核实符合的房源。</p>
    <ul v-if="loaded" class="preferences">
      <li v-for="(name,key) of names" :key="key">
        <label :for="'pref-'+key">{{name}}</label>
        <form v-if="editing===key" class="edit" @submit.prevent="sync(key)">
          <input v-if="key==='budget'" :id="'pref-'+key" type="number" required min="0" max="1000000" v-model.number="value" placeholder="元/月"/>
          <input v-else-if="key==='district' && view.profile==='enjoyrent'" :id="'pref-'+key" required maxlength="9" v-model="value" placeholder="例如滨江区"/>
          <select v-else :id="'pref-'+key" v-model="value">
            <option v-for="[id,text] of options(key)" :key="String(id)" :value="id">{{text}}</option>
          </select>
          <button class="accent" :disabled="busy">保存</button>
          <button type="button" :disabled="busy" @click="editing=undefined">取消</button>
        </form>
        <div v-else-if="deleting===key" class="edit">
          <span>清除此项？</span>
          <button class="warning" :disabled="busy" @click="sync(key)">确认清除</button>
          <button :disabled="busy" @click="deleting=undefined">取消</button>
        </div>
        <template v-else>
          <span :class="{muted:!saved[key]}">{{label(key)}}</span>
          <button class="icon" :aria-label="'编辑'+name" :disabled="busy" @click="edit(key)"><Pencil :size="16"/></button>
          <button class="icon" :aria-label="'清除'+name" :disabled="busy||!saved[key]" @click="editing=undefined;deleting=key"><Trash2 :size="16"/></button>
        </template>
      </li>
    </ul>
    <p v-if="error" class="failure" role="alert">{{error}}<button @click="sync()">重新读取</button></p>
    <p class="accent" role="status">{{busy?'同步偏好中…':feedback}}</p>
  </Sheet>
</template>
<style scoped>
.preferences{list-style:none;padding:0}
li,.edit{display:flex;align-items:center;gap:5px}
li{min-height:55px;border-top:1px solid var(--line)}
li label{width:5em}
li span{flex:1;text-align:right;margin-right:8px}
.edit{flex:1;border:none;background:none;padding:0;box-shadow:none;gap:10px}
.edit input,.edit select{min-width:0;width:0;flex:1;border:1px solid #85b6ab;padding:7px 4px;font:inherit;color:inherit;border-radius:6px}
.edit button{min-height:38px}
@media(max-width:430px){li{font-size:13px}.edit{gap:5px}li:has(.edit){align-items:flex-start;flex-direction:column;gap:6px;padding:10px 0}.edit{width:100%}}
</style>
