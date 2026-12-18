<script setup lang="ts">
import {ref, computed, onMounted, onUnmounted} from 'vue'
import {CalendarDays, ArrowRight, Check, RefreshCw} from 'lucide-vue-next'
import {api, message, readOperation, RequestError, type View, type TourTarget, type Operation} from './api'
import {when, rent, stamp, status, pendingOperation} from './format'
import Sheet from './Sheet.vue'

const props=defineProps<{view:View;unit:TourTarget}>()
const emit=defineEmits<{update:[value:View];close:[];search:[];uncertain:[id:string]}>()
const slots=ref<string[]>([])
const choice=ref('')
const stage=ref<'pick'|'preview'|'done'|'check'|'conflict'>(props.view.draft?.unitId===props.unit.unitId?'preview':'pick')
const waiting=ref(false)
const error=ref('')
const path='/sessions/'+props.view.sessionId
const operationId=ref('')
const now=ref(Date.now())
const expired=computed(()=>!!props.view.draft && now.value>=Date.parse(props.view.draft.expiresAt))
const retryable=computed(()=>props.view.bookingOperation?.retryable &&
  props.view.bookingOperation.operationId===props.view.draft?.operationId)
const heads=computed(()=>({
  pick:'选择看房时间', preview:expired.value?'草稿已过期':'核对预约信息',
  done:status(props.view.booking?.status || ''), check:'申请核对中', conflict:'需要重新核验'
}))
const timer=setInterval(()=>now.value=Date.now(),1000)
onUnmounted(()=>clearInterval(timer))

async function run(job:()=>Promise<void>){
  if(waiting.value) return
  waiting.value=true
  error.value=''
  try{await job()}
  catch(e){error.value=message(e)}
  finally{waiting.value=false}
}
async function loadSlots(){
  stage.value='pick'
  choice.value=''
  slots.value=[]
  slots.value=(await api<{slots:string[]}>(path+'/slots/'+props.unit.unitId)).slots
}
function preview(){
  if(!choice.value) return
  run(async()=>{
    try{
      const v=await api<View>(path+'/drafts',{unitId:props.unit.unitId,slot:choice.value,version:props.view.version})
      emit('update',v)
      stage.value='preview'
    }catch(e){
      if(e instanceof RequestError && e.status===409) stage.value='conflict'
      else if(!(e instanceof RequestError) || e.status>=500){
        // A missing response may still have created a draft. Never replay the POST.
        const fresh=await api<View>(path)
        emit('update',fresh)
        if(fresh.draft?.unitId===props.unit.unitId && fresh.draft.slot===choice.value &&
          !pendingOperation(fresh.bookingOperation?.status)){
          stage.value='preview'
          return
        }
        if(pendingOperation(fresh.bookingOperation?.status)) stage.value='conflict'
      }
      throw e
    }
  })
}
function markUncertain(id:string){
  operationId.value=id
  emit('uncertain',id)
  stage.value='check'
}
async function check(confirmed?:Operation){
  const {operation:op,view}=await readOperation(props.view,operationId.value,confirmed)
  emit('update',view)
  if(op && pendingOperation(op.status) && !op.retryable) return
  emit('uncertain','')
  if(!op){
    stage.value='conflict'
    error.value='确认卡已更新，请关闭窗口后核对最新申请。'
  }else if((op.retryable || op.status==='WAITING') && view.draft?.operationId===op.operationId){
    stage.value='preview'
    if(op.status==='WAITING') error.value='未收到确认操作，请再次核对后确认。'
  }else if(op.status==='COMPLETED' && op.booking){
    stage.value='done'
  }else{
    stage.value='conflict'
    error.value=op.message
  }
}
function decide(action:'confirm'|'dismiss'){
  const d=props.view.draft
  if(!d || d.unitId!==props.unit.unitId || (action==='confirm' && Date.now()>=Date.parse(d.expiresAt))) return
  run(async()=>{
    const {draftId,confirmationToken,draftVersion}=d
    let v:View
    try{
      v=await api<View>(path+'/drafts/'+action,{draftId,confirmationToken,draftVersion})
    }catch(e){
      if(e instanceof RequestError && e.status===409){
        stage.value='conflict'
        emit('update',await api<View>(path))
      }else if(!(e instanceof RequestError)||e.status>=500){
        if(action==='confirm'){
          markUncertain(d.operationId)
          await check()
          return
        }
        const fresh=await api<View>(path)
        emit('update',fresh)
        if(fresh.bookingOperation?.operationId===d.operationId && fresh.bookingOperation.status==='DISMISSED'){
          await loadSlots()
          return
        }
        if(fresh.draft?.draftId!==d.draftId || pendingOperation(fresh.bookingOperation?.status)) stage.value='conflict'
      }
      throw e
    }
    if(action==='dismiss'){
      emit('update',v)
      await loadSlots()
      return
    }
    // An idempotent reply describes this card even if another tab has since
    // started a new application. Install only the reconciled session.
    markUncertain(d.operationId)
    const op=v.bookingOperation
    await check(op?.status==='COMPLETED' && op.booking ? op : undefined)
  })
}
async function repick(){
  emit('update',await api<View>(path))
  await loadSlots()
}
onMounted(()=>{if(stage.value==='pick') run(loadSlots)})
</script>

<template>
  <Sheet title="模拟看房申请" :locked="waiting" @close="emit('close')">
    <template #icon><CalendarDays :size="17"/></template>
    <h2 role="status">{{heads[stage]}}</h2>
    <div class="summary">
      <strong>{{unit.name}} · {{unit.unitId}}</strong>
      <span>¥{{rent(view.draft?.unitId===unit.unitId?view.draft.monthlyRentFen:unit.monthlyRentFen)}} / 月</span>
    </div>
    <template v-if="stage==='pick'">
      <p class="muted">以下时段均为北京时间</p>
      <div class="slots">
        <button v-for="s in slots" :key="s" :disabled="waiting" :aria-pressed="choice===s" @click="choice=s">{{when(s)}}</button>
      </div>
      <p v-if="!slots.length && !error" role="status">{{waiting?'正在查询时段…':'暂无可选时段，可稍后重查或看看其他房源。'}}</p>
      <p v-if="view.draft" class="muted">继续预览会替换之前的预约草稿。</p>
      <button v-if="!slots.length" class="outline wide" :disabled="waiting" @click="run(repick)">重新查询</button>
      <button v-else class="solid wide" :disabled="!choice||waiting" @click="preview">预览申请 <ArrowRight :size="16"/></button>
    </template>
    <template v-else-if="stage==='preview' && view.draft">
      <p class="time">{{when(view.draft.slot)}}（北京时间）</p>
      <p>预约费用　<strong>{{view.draft.feeFen!=null?'¥'+rent(view.draft.feeFen):'待核实'}}</strong></p>
      <p class="muted">{{view.draft.feeNote}}</p>
      <p v-if="retryable" class="warning" role="status">尚无申请，请核对原时段后重试。</p>
      <p class="expiry" :class="{warning:expired}">{{expired?'已失效':'确认截止'}}　{{stamp(view.draft.expiresAt)}}</p>
      <div class="decision">
        <button v-if="!retryable" class="outline" :disabled="waiting" @click="decide('dismiss')">放弃草稿</button>
        <button v-if="expired && retryable" class="solid" :disabled="waiting" @click="markUncertain(view.draft.operationId);run(check)">查询进度</button>
        <button v-else-if="expired" class="solid" :disabled="waiting" @click="run(repick)">重选时段</button>
        <button v-else class="solid" :disabled="waiting" @click="decide('confirm')"><Check :size="16"/> 确认申请</button>
      </div>
    </template>
    <template v-else-if="stage==='check'">
      <p>正在核对原申请。关闭此窗口后，仍可在对话区查询结果。请勿重复申请。</p>
      <button class="outline wide" :disabled="waiting" @click="run(check)"><RefreshCw :size="15"/>查询进度</button>
    </template>
    <template v-else-if="stage==='done' && view.booking">
      <p class="time">{{when(view.booking.slot)}}（北京时间）</p>
      <p class="muted">模拟申请编号<br>{{view.booking.id}}</p>
      <button class="solid wide" @click="emit('close')">完成</button>
    </template>
    <p v-if="error" role="alert" class="failure">{{error}}</p>
    <div v-if="stage==='conflict' && !pendingOperation(view.bookingOperation?.status)" class="decision">
      <button class="outline" :disabled="waiting" @click="emit('search')">重新找房</button>
      <button class="solid" :disabled="waiting" @click="run(repick)">重选时段</button>
    </div>
  </Sheet>
</template>
<style scoped>
.expiry{font-size:13px;color:var(--teal);margin-top:15px;border-top:1px dashed #c8d9d3;padding-top:15px}
</style>
