<script setup lang="ts">
import {ref,onMounted} from 'vue'
import {TrainFront, Activity, CalendarDays, BookOpen, FileCheck2, RefreshCw} from 'lucide-vue-next'
import {api,message,RequestError,type Booking,type Rule,type Unit,type View} from './api'
import {rent,when,bath,pet,stamp,status,mode} from './format'
import FloorPlan from './FloorPlan.vue'
import Sheet from './Sheet.vue'

const props=defineProps<{view:View;panel:'calendar'|'trace'|'unit'|'rule';unit?:Unit;rule?:Rule}>()
const emit=defineEmits<{close:[];booking:[sessionId:string,value?:Booking,fresh?:View]}>()
const titles={calendar:'模拟看房日历',trace:'运行记录',unit:'房源依据',rule:props.view.profile==='enjoyrent'?'享租客预约规则':'模拟平台规则'}
const icons={calendar:CalendarDays,trace:Activity,unit:FileCheck2,rule:BookOpen}
const error=ref('')
const bookings=ref<Booking[]>()
const target=ref<Booking>()
const withdrawing=ref(false)
const feedback=ref('')
const requestId=/^(?:[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/
function eligible(b:Booking){
  return b.simulated===true && b.status==='REQUESTED' && typeof b.requestId==='string' && requestId.test(b.requestId)
}
const run=props.view.lastRun
const usage=run?.usage
const nodes:Record<string,string>={
  interpret:'理解需求',retrieve:'筛选房源',commute:'核验通勤',respond:'生成回答',
  plan:'制定查询计划',verify:'核验可租状态',rank:'整理推荐依据',rules:'检索有效条款',compare:'核对对比项',
  memory:'处理偏好',slots:'定位待约房源',replan:'补查其他候选',completed:'已完成',partial:'部分完成',
  ok:'成功',failed:'失败',timeout:'超时',inprocess:'进程内调用',stdio:'标准输入输出',
  check_units:'核验单元',estimate_routes:'估算路线',list_viewing_slots:'查可选时段',read_rule:'查规则'
}
const notes:Record<string,string>={
  over_time:'超出通勤时限',no_route_evidence:'通勤信息缺失',unavailable:'当前不可租',hard_filter:'不符合硬性条件',
  local_parser:'切换至本地解析',verify_unavailable:'暂时无法核验房源',route_timeout:'路线查询超时',
  vector_search_timeout:'向量检索超时',rerank_timeout:'重排超时',provider_timeout:'本轮有外部服务请求超时',
  route_unavailable:'路线暂时不可用',calendar_unavailable:'日历暂时不可用',rerank:'重排不可用，沿用融合顺序',
  vector_search:'向量检索不可用',mysql_search:'切换至本地关键词检索',tool_policy_fallback:'采用本地工具选择'
}
const retrieval=run?.retrieval
const ranks=[
  ['向量召回',retrieval?.vectorIds],['关键词召回',retrieval?.keywordIds],
  ['融合顺序',retrieval?.fusedIds],['重排结果',retrieval?.rankedIds]
] as const
async function calendar(){
  error.value=''
  bookings.value=undefined
  const {sessionId,profile,version}=props.view
  const path='/sessions/'+sessionId
  try{
    const fresh=await api<View>(path)
    if(fresh.sessionId!==sessionId || fresh.profile!==profile || fresh.version<version)
      throw new RequestError('会话已变化，请重新载入。',409)
    // Keep the receipt and session version current even if the calendar is offline.
    emit('booking',sessionId,undefined,fresh)
    const {bookings:rows,view}=await api<{bookings:Booking[];view?:View}>(path+'/calendar')
    if(view && (view.sessionId!==sessionId || view.profile!==profile || view.version<fresh.version))
      throw new RequestError('会话已变化，请重新载入。',409)
    const current=rows.find(item=>item.id===(view??fresh).booking?.id)
    if(current || view) emit('booking',sessionId,current,view)
    bookings.value=rows
  }
  catch(e){error.value=message(e)}
}
async function withdraw(){
  const b=target.value
  if(withdrawing.value || !b || !eligible(b) || !bookings.value?.includes(b)) return
  withdrawing.value=true
  const {sessionId}=props.view
  let uncertain=false
  try{
    const result=await api<{booking:Booking;simulated:boolean}>(
      '/sessions/'+sessionId+'/bookings/'+b.requestId+'/withdraw',{confirmed:true})
    const receipt=result.booking
    if(result.simulated!==true || receipt.simulated!==true || receipt.requestId!==b.requestId ||
       receipt.id!==b.id || receipt.status!=='WITHDRAWN') throw new Error()
    emit('booking',sessionId,receipt)
    feedback.value=b.name+' '+b.unitId+' 的申请已撤回。'
  }catch(e){
    if(e instanceof RequestError && e.status===409) feedback.value='申请状态已变化，无法撤回。'
    else if(e instanceof RequestError && e.status===404) feedback.value='当前租客找不到这条申请。'
    else{
      uncertain=true
      feedback.value='未收到撤回结果，正在核对申请状态。'
    }
  }
  target.value=undefined
  // A lost POST response is ambiguous. Reconcile through reads only.
  await calendar()
  if(uncertain){
    const checked=bookings.value?.find(item=>item.id===b.id && item.requestId===b.requestId)
    feedback.value=checked ? b.name+' '+b.unitId+' 最新状态为「'+status(checked.status)+'」。'
      : '未收到撤回结果，请刷新日历核对状态。'
  }
  withdrawing.value=false
}
onMounted(()=>{if(props.panel==='calendar') calendar()})
</script>
<template>
  <Sheet :title="titles[panel]" :locked="withdrawing" @close="emit('close')" class="inspect" :class="{trace:panel==='trace'}">
    <template #icon><component :is="icons[panel]" :size="17"/></template>
    <template v-if="panel==='calendar'">
      <h2>租客{{view.profile}}的看房申请</h2>
      <p class="muted intro">以下均为北京时间，申请以房东回复为准。</p>
      <p v-if="feedback" role="status">{{feedback}}</p>
      <p v-if="error" class="failure" role="alert">{{error}}<button @click="calendar">重新查询</button></p>
      <p v-else-if="!bookings" role="status">正在读取日历…</p>
      <p v-else-if="!bookings.length">暂无申请。可以在房源卡里点击「预约看房」挑选时段。</p>
      <section v-for="b of bookings" :key="b.id" class="booking">
        <p><strong>{{b.name}} {{b.unitId}}</strong>　{{when(b.slot)}}</p>
        <div class="booking-state">
          <p class="accent">{{status(b.status)}}</p>
          <button v-if="eligible(b)" class="withdraw" @click="target=b">撤回申请</button>
        </div>
        <p class="muted">模拟申请编号 {{b.id}}</p>
      </section>
      <button v-if="bookings" class="plain" @click="feedback='';calendar()"><RefreshCw :size="14"/>刷新日历</button>
    </template>
    <template v-if="panel==='rule' && rule">
      <h2>{{rule.title}}</h2>
      <p class="muted intro">{{rule.scope==='enjoyrent'?'享租客 · 预约服务':rule.id+' v'+rule.version+'　演示环境'}}</p>
      <p>{{rule.text}}</p>
      <p v-if="rule.validFrom" class="muted intro">有效期　{{rule.validFrom.slice(0,10)}} 至 {{rule.validTo?.slice(0,10) || '未设截止日'}}</p>
    </template>
    <template v-if="panel==='unit' && unit">
      <h2>{{unit.name}} <small>{{unit.unitId}}</small></h2>
      <div class="overview">
        <FloorPlan :unit="unit"/>
        <div>
          <strong class="accent">¥{{rent(unit.monthlyRentFen)}} / 月</strong>
          <p>{{unit.district}}　{{mode(unit)}}</p>
          <p>{{unit.layout}}　{{unit.area}} ㎡</p>
          <p>朝{{unit.facing}}　{{bath(unit)}}</p>
        </div>
      </div>
      <h3>公开资料</h3>
      <p>{{unit.publicDescription}}<span :class="{warning:unit.petPolicy==='UNKNOWN'}">{{pet(unit)}}。</span></p>
      <p class="muted">模拟房源 {{unit.sourceRef || unit.unitId}}　户型仅为示意</p>
      <h3>通勤估算</h3>
      <template v-if="view.filters.station && unit.minutes!=null">
        <div class="journey"><TrainFront :size="18"/>{{unit.name}}<i/>{{unit.minutes}} 分钟<i/>{{view.filters.station}}</div>
        <p v-if="unit.route">{{unit.route.origin}}　{{unit.route.condition}}</p>
        <p class="muted">{{unit.route?.source || '模拟路线'}}{{unit.route?.checkedAt?'　查询于 '+stamp(unit.route.checkedAt):''}}</p>
        <p class="muted">仅供比较，实际到达时间会受路况影响。</p>
      </template>
      <p v-else>{{view.filters.station?'路线暂未核实，无法判断是否满足通勤要求。':'补充通勤终点后可查看预计用时。'}}</p>
    </template>
    <template v-if="panel==='trace'">
      <h2>最近一轮</h2>
      <p v-if="!run" class="intro">发送一条找房需求后，可以在这里查看运行记录。</p>
      <template v-else>
        <p class="muted intro">脱敏记录　{{run.runId}}</p>
        <div class="run-head">
          <strong>{{nodes[run.status] || run.status}}　{{run.ms}} ms</strong>
          <span v-if="run.replans">重新规划 {{run.replans}} 次</span>
          <span v-if="run.transport">MCP {{nodes[run.transport] || run.transport}}</span>
        </div>
        <p v-for="item in run.degraded" :key="item" class="warning">降级记录　{{notes[item] || item}}</p>
        <p v-if="run.evidence?.shownIds.length" class="muted">实际展示　{{run.evidence.shownIds.join('、')}}{{run.evidence.pricesMatch?' · 租金已核对':''}}</p>
        <p v-if="run.evidence?.comparisonIds.length" class="muted">对比单元　{{run.evidence.comparisonIds.join('、')}}</p>
        <p v-for="rule in run.evidence?.rules" :key="rule.id" class="muted">引用条款　{{rule.id}} v{{rule.version}}</p>
        <h3>执行步骤</h3>
        <ol class="pipeline">
          <li v-for="(step,i) of run.steps" :key="i">
            <span>{{nodes[step.name] || step.name}}</span>
            <meter min="0" :max="Math.max(1,run.ms)" :value="step.ms" :aria-label="step.name"/>
            {{step.ms}} ms
          </li>
        </ol>
        <template v-if="run.tools?.length">
          <h3>工具调用</h3>
          <div v-for="(tool,i) in run.tools" :key="i">
            <p>{{nodes[tool.name] || tool.name}}　{{nodes[tool.status] || tool.status}}　{{tool.ms}} ms</p>
            <p v-if="tool.ids?.length" class="muted">{{tool.ids.join('　')}}</p>
          </div>
          <p v-if="run.routeReuse?.session?.length" class="muted">沿用本次对话内的路线　{{run.routeReuse.session.join('　')}}</p>
          <p v-if="run.routeReuse?.redis?.length" class="muted">复用五分钟内核验的公共路线　{{run.routeReuse.redis.join('　')}}</p>
        </template>
        <template v-if="retrieval?.rankedIds?.length">
          <h3>检索顺序 <small>{{retrieval.timingsMs?.total}} ms</small></h3>
          <p v-if="retrieval.candidateCache==='hit'" class="muted">复用一分钟内的候选顺序，本轮重新核验租金与可租状态。</p>
          <p v-else class="muted">{{retrieval.vectorBackend}}　{{retrieval.keywordBackend}}　{{retrieval.reranker}}</p>
          <dl class="ranks">
            <template v-for="[label,ids] in ranks" :key="label">
              <dt>{{label}}</dt><dd>{{ids?.join('　') || '无结果'}}</dd>
            </template>
          </dl>
          <p v-for="(reason,id) in run.rejected" :key="id" class="muted">排除 {{id}}　{{notes[reason] || reason}}</p>
        </template>
        <template v-if="usage">
          <h3>模型用量</h3>
          <p>{{usage.calls}} 次调用　输入 {{usage.inputTokens}} / 输出 {{usage.outputTokens}} Token</p>
          <p class="muted">估算费用 {{usage.costCny==null?'未提供':'¥'+usage.costCny}}<template v-if="usage.unsettledCny">　待结算 ¥{{usage.unsettledCny}}</template></p>
        </template>
      </template>
    </template>
  </Sheet>
  <Sheet v-if="target" title="撤回模拟看房申请" :locked="withdrawing" @close="target=undefined">
    <template #icon><CalendarDays :size="17"/></template>
    <h2>撤回这次申请？</h2>
    <div class="summary">
      <strong>{{target.name}} · {{target.unitId}}</strong>
      <span>{{when(target.slot)}}（北京时间）</span>
    </div>
    <p>撤回后将释放这个时段。如需看房，请重新申请。</p>
    <div class="decision">
      <button class="outline" :disabled="withdrawing" @click="target=undefined">保留申请</button>
      <button class="solid confirm-withdraw" :disabled="withdrawing" @click="withdraw">{{withdrawing?'正在撤回…':'确认撤回'}}</button>
    </div>
  </Sheet>
</template>
<style scoped>
.inspect{width:min(488px,94vw);max-height:88dvh;scrollbar-width:thin}
.run-head{display:flex;gap:10px;justify-content:space-between;align-items:center;flex-wrap:wrap;color:var(--teal)}
.ranks{display:grid;grid-template-columns:6em 1fr;align-items:baseline;gap:7px;margin:8px 0 12px;font-size:13px}
.ranks dd{margin:0;line-height:1.7}
.ranks dt{color:var(--teal)}
.pipeline li{font-size:13px}
.booking{border-top:1px solid var(--line);padding:14px 0}
.booking-state{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap}
.withdraw{min-height:44px;padding:0 8px;color:#9c4c23;text-decoration:underline;text-underline-offset:4px}
.confirm-withdraw{background:#9c4c23}
.confirm-withdraw:enabled:hover{background:#813e1c}
h3{font-size:15px;margin:18px 0 6px}
small{font-size:14px;color:var(--muted);font-weight:500}
.overview{display:grid;grid-template-columns:1fr 1fr;align-items:center;background:var(--soft);border-radius:12px;margin-top:15px;padding:10px 0;font-size:13px}
.overview strong{font-size:16px}
.journey,.pipeline li{display:flex;align-items:center;gap:7px}
.journey{color:var(--teal);margin:12px 0;flex-wrap:wrap}
.journey i{flex:1;height:1px;background:#67a596}
.pipeline{list-style:none;padding:0;margin:10px 0}
.pipeline li{font-variant-numeric:tabular-nums;min-height:30px}
.pipeline span{min-width:6em}
meter{flex:1;min-width:36px;accent-color:var(--teal)}
meter::-webkit-meter-optimum-value{background:var(--teal)}
@media(min-width:720px){
  .trace{width:548px;padding:20px 26px}
  .trace h3{margin:13px 0 5px}
  .trace .intro,.trace :deep(.dialog-head){margin:2px 0 7px}
  .trace .pipeline{margin:5px 0}
  .trace .pipeline li{min-height:24px}
  .trace .ranks{gap:3px;margin:6px 0}
  .trace p{line-height:1.5}
}
</style>
