<script setup lang="ts">
import WalletSingleMetrics from "../components/WalletSingleMetrics.vue"
import WalletComboActivity from "../components/WalletComboActivity.vue"
import ComboBuyMetrics from '../components/ComboBuyMetrics.vue'
import {computed,onActivated,onMounted,ref,watch} from 'vue'
import {useRoute} from 'vue-router'
import {formatDateTimeSeconds} from '../utils/format'
import {session} from '../auth'
import {useSignOut} from '../composables/useSignOut'
import {api} from '../api'
import AppSidebar from '../components/AppSidebar.vue'
import AppTopbar from '../components/AppTopbar.vue'
import SingleResolution from '../components/SingleResolution.vue'
import ComboLegDetails from '../components/ComboLegDetails.vue'
import ComboResolution from '../components/ComboResolution.vue'
import {cancelStateName,comboResult,comboStateName,orderStateName,resultBadge} from '../utils/labels'
const route=useRoute()
const menuOpen=ref(false),orders=ref<any[]>([]),loaded=ref(false),message=ref(''),pendingCancel=ref<string|null>(null),recoveryId=ref<string|null>(null),candidates=ref<any[]>([]),fillOrder=ref<string|null>(null),fills=ref<any[]>([]),fillsTruncated=ref(false),attachId=ref(''),ack=ref(false)
const walletRows = ref<any[]>([])
const singleLimit = ref(20), comboLimit = ref(20)
function timestamp(value?: string) {
  const n = Date.parse(value || '')
  return Number.isFinite(n) ? n : -Infinity
}
const sortedSingles = computed(() => [...orders.value].sort((a,b) =>
  timestamp(b.last_matched_at) - timestamp(a.last_matched_at)))
const sortedCombos = computed(() => [...combos.value, ...walletRows.value].sort((a,b) =>
  timestamp(b.traded_at ?? b.fill_confirmed_at) - timestamp(a.traded_at ?? a.fill_confirmed_at)))

async function allPages(path:string, query:URLSearchParams) {
  const items:any[] = []
  const seen = new Set<string>()
  let page
  do {
    page = await api(path + '?' + query)
    items.push(...page.items)
    if (page.next_cursor) {
      if (seen.has(page.next_cursor)) throw new Error('重复分页游标')
      seen.add(page.next_cursor)
      query.set('cursor', page.next_cursor)
    }
  } while (page.next_cursor)
  return {...page,items}
}

async function allWalletRows() {
  const rows:any[] = []
  while (true) {
    const query = new URLSearchParams({offset: String(rows.length), hide_settled: 'true'})
    const page = await api('/wallet-combo-activity?' + query)
    rows.push(...page.items)
    if (!page.more) return rows
    if (!page.items.length) throw new Error('钱包分页未前进')
  }
}
const combos=ref<any[]>([]),comboLoaded=ref(false),comboError=ref(''),comboBusy=ref(false)
const fullId=ref<string|null>(null)
const redeemMap=ref<Record<string,any>>({}),redeemEnabled=ref(false),redeemBusy=ref<string|null>(null),redeemErrors=ref<Record<string,string>>({})


// 列表摘要只保留结论；题目里重复的对阵前缀、完整订单编号等证据放入明细。
const shortQuestion=(q:any)=>{const s=String(q??'');return /^[^:]*\bvs\.?\b[^:]*:\s*/i.test(s)?s.replace(/^[^:]*\bvs\.?\b[^:]*:\s*/i,''):s}
const orderTime = (value?: string | null, empty = '暂无记录') =>
  value ? `${formatDateTimeSeconds(value)} UTC+8` : empty

const shortId=(v:any)=>{const s=String(v??'');return s.length>18?s.slice(0,10)+'…'+s.slice(-6):s}
const sharesLine=(o:any)=>{
  const parts=[`限价 ${o.limit_price}`,`${o.matched_size??o.size} 份`]
  if(o.matched_size!=null&&String(o.matched_size)!==String(o.size))parts.push(`已成交 ${o.matched_size}`)
  return parts.join(' · ')
}
const canClose=(o:any)=>o.side==='BUY'&&Number(o.matched_size)>0&&!o.close_blocked
const closeHint=(o:any)=>o.close_blocked?(o.close_block_reason||'比赛结果已确认或市场已结算，不能平仓'):'该记录没有已确认的买入持仓可供平仓'
const confirmedAmount=(o:any)=>resolutionOrder.value===o.id&&resolution.value?.settlement?.agreement==='consistent'?resolution.value.settlement.settlement_amount:null
// 卡片盈亏由列表接口直接给出：黑底为亏损、红底为盈利；未确认时用中性样式，不用黑白/红白误导。
const pnlBadge=(o:any)=>{
  const p=o?.pnl
  if(p&&['profit','loss','flat'].includes(p.tone))return {cls:'pnl-'+p.tone,text:p.label,hint:p.detail||''}
  if(p?.tone==='na')return {cls:'pnl-pending',text:p.label||'平仓不适用',hint:p.detail||''}
  return {cls:'pnl-pending',text:p?.label||'盈亏待确认',hint:p?.detail||'赛果或成交数据未齐，暂不标注金额'}
}

const ordersBusy = ref(false)
const externalSync = ref<{wallet_id:string, succeeded_at:string|null, error:string|null}[]>([])

async function loadCombos(append = false): Promise<string[] | undefined> {
  if (comboBusy.value) return
  if (append) { comboLimit.value += 20; return [] }
  comboBusy.value = true
  comboError.value = ''
  try {
    const query = new URLSearchParams({limit: '20', state: 'confirmed', hide_settled: 'true'})
    if(route.query.state==='unknown')query.set('state','unknown')
    const [data, wallet] = await Promise.all([allPages('/combo-rfqs', query),
      route.query.state === 'unknown' ? Promise.resolve([]) : allWalletRows()])
    combos.value = data.items
    walletRows.value = wallet
    comboLoaded.value = true
    return data.items.map((row: {id: string}) => row.id)
  } catch {
    comboError.value = '组合记录加载失败，请重试。'
  } finally {
    comboBusy.value = false
  }
}

async function load(append = false): Promise<string[] | undefined> {
  if (append) { singleLimit.value += 20; return [] }
  if (ordersBusy.value) return
  ordersBusy.value = true
  try {
    const query = new URLSearchParams({limit: '20', hide_settled: 'true'})
    if(route.query.state==='unknown')query.set('state','unknown')
    const data = await allPages('/trade-intents', query)
    externalSync.value = data.external_sync ?? []
    orders.value = data.items
    loaded.value = true
    return data.items.map((row: {id: string}) => row.id)
  } catch {
    message.value = '订单状态加载失败。'
  } finally {
    ordersBusy.value = false
  }
}
const actionBusy = ref(false)
const attachBusy = ref(false)
let fillRevision = 0
let resolutionRevision = 0
let candidatesRevision = 0
let comboResolutionRevision = 0

async function action(id:string,kind:'cancel'|'reconcile'){
  if(actionBusy.value)return
  actionBusy.value=true
  try{
    await api(kind==='cancel'?'/single-orders/'+id+'/cancel':'/trade-intents/'+id+'/reconcile',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':session.csrf},body:'{}'})
    pendingCancel.value=null
    message.value=kind==='cancel'?'撤单请求已处理，请查看状态。':'已安排只读对账。'
    await load()
  }catch{
    message.value='请求结果未确认，请刷新或安排只读对账。'
  }finally{
    actionBusy.value=false
  }
}
async function loadFills(id: string) {
  const revision = ++fillRevision
  try {
    const data = await api('/trade-intents/' + id + '/fills')
    if (revision !== fillRevision) return
    fillOrder.value = id
    fills.value = data.items
    fillsTruncated.value = data.truncated
    const order = orders.value.find(row => row.id === id)
    if (order) order.last_matched_at = data.last_matched_at ?? null
    message.value = '已查询交易所成交记录。'
  } catch (e) {
    if (revision === fillRevision) {
      message.value = e instanceof Error ? e.message : '成交记录查询失败。'
    }
  }
}
const redeemKey=(kind:'single'|'combo',id:string)=>kind+':'+id
const redeemInfo=(kind:'single'|'combo',id:string)=>redeemMap.value[redeemKey(kind,id)]
const canRedeem=(kind:'single'|'combo',id:string)=>redeemEnabled.value&&redeemInfo(kind,id)?.eligible===true
const eligibilityBatchSize = 100
let eligibilityGeneration = 0

async function loadRedeemEligibility(intentIds: string[], comboIds: string[], replace = false) {
  const generation = replace ? ++eligibilityGeneration : eligibilityGeneration
  if (replace) {
    redeemMap.value = {}
    redeemEnabled.value = false
  }
  const count = Math.max(intentIds.length, comboIds.length)
  for (let offset = 0; offset < count && generation === eligibilityGeneration; offset += eligibilityBatchSize) {
    const batch = {
      intent_ids: intentIds.slice(offset, offset + eligibilityBatchSize),
      combo_ids: comboIds.slice(offset, offset + eligibilityBatchSize),
    }
    try {
      const data = await api('/redemptions/eligibility', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf},
        body: JSON.stringify(batch),
      })
      if (generation !== eligibilityGeneration) return
      const next = {...redeemMap.value}
      for (const item of data.items || []) next[redeemKey(item.kind, item.id)] = item
      redeemMap.value = next
      redeemEnabled.value = data.execution_enabled === true
    } catch {
      if (generation !== eligibilityGeneration) return
      const next = {...redeemMap.value}
      for (const id of batch.intent_ids) delete next[redeemKey('single', id)]
      for (const id of batch.combo_ids) delete next[redeemKey('combo', id)]
      redeemMap.value = next
    }
  }
}

async function refreshAll() {
  await Promise.all([load(), loadCombos()])
  await loadRedeemEligibility(
    orders.value.map((row: {id: string}) => row.id),
    combos.value.map((row: {id: string}) => row.id),
    true,
  )
}

async function loadMoreOrders() {
  const ids = await load(true)
  if (ids) await loadRedeemEligibility(ids, [])
}

async function refreshCombos(append = false) {
  const previousIds = append ? [] : combos.value.map((row: {id: string}) => row.id)
  const ids = await loadCombos(append)
  if (!ids) return
  for (const id of previousIds) delete redeemMap.value[redeemKey('combo', id)]
  await loadRedeemEligibility([], ids)
}
async function redeem(kind:'single'|'combo',id:string){
  if(!canRedeem(kind,id)||redeemBusy.value)return
  const busyKey=redeemKey(kind,id);redeemBusy.value=busyKey;delete redeemErrors.value[busyKey]
  message.value=kind==='combo'?'正在提交组合整仓赎回…':'正在提交整仓赎回…'
  try{
    const key=crypto.randomUUID()
    const path=kind==='single'?'/trade-intents/'+id+'/redeem':'/combo-rfqs/'+id+'/redeem'
    const data=await api(path,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':session.csrf,'Idempotency-Key':key},body:'{}'})
    if(data.state==='confirmed'){
      const credit=data.credited_amount!=null?'，现金余额增加 '+data.credited_amount+' pUSD':''
      const balance=data.collateral_balance!=null?'；当前现金余额 '+data.collateral_balance+' pUSD':''
      message.value='赎回已确认'+credit+balance
    }else if(data.state==='unknown')message.value=data.message||'赎回结果未知，请勿重复操作。'
    else message.value=data.message||'赎回请求已处理。'
    await refreshAll()
  }catch(e){const text=e instanceof Error?e.message:'赎回请求结果未确认，请勿重复操作。';message.value=text;redeemErrors.value[busyKey]=text}
  finally{redeemBusy.value=null}
}
const resolutionOrder=ref<string|null>(null), resolution=ref<any>(null)
async function loadResolution(id:string){
  const revision=++resolutionRevision
  try{
    const data=await api('/trade-intents/'+id+'/resolution')
    if(revision!==resolutionRevision)return
    resolution.value=data
    resolutionOrder.value=id
    if(data?.state==='resolved'){const row=orders.value.find((o:any)=>o.id===id);if(row){row.close_blocked=true;row.close_block_reason='市场已最终结算，不能平仓'}}
  }catch(e){if(revision===resolutionRevision)message.value=e instanceof Error?e.message:'结算查询失败'}
}
async function findCandidates(id:string){
  const revision=++candidatesRevision
  recoveryId.value=id;candidates.value=[];attachId.value='';ack.value=false
  try{
    const data=await api('/trade-intents/'+id+'/reconcile-candidates')
    if(revision!==candidatesRevision)return
    candidates.value=data.items
    message.value=data.truncated?'候选可能不完整，请到 Polymarket 独立核查。':'候选仅包括未完成订单；请独立核实。'
  }catch{if(revision===candidatesRevision)message.value='候选订单查询失败，请稍后重试。'}
}
async function attach(){
  if(!recoveryId.value||!ack.value||attachBusy.value)return
  attachBusy.value=true
  try{
    await api('/trade-intents/'+recoveryId.value+'/attach-order',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':session.csrf},body:JSON.stringify({order_id:attachId.value,acknowledge_uncertainty:true})})
    message.value='订单编号已关联，状态仍需只读对账。'
    recoveryId.value=null
    await load()
  }catch(e){message.value=e instanceof Error?e.message:'订单编号关联失败。'}
  finally{attachBusy.value=false}
}
const signOut = useSignOut(message)
const comboResolutionId=ref<string|null>(null),comboResolution=ref<any>(null)
async function loadComboResolution(id:string){
  const revision=++comboResolutionRevision
  try{
    const data=await api('/combo-rfqs/'+id+'/resolution')
    if(revision!==comboResolutionRevision)return
    comboResolution.value=data
    comboResolutionId.value=id
    if(data?.resolved_legs===data?.leg_count&&data?.leg_count>0){const row=combos.value.find((c:any)=>c.id===id);if(row){row.close_blocked=true;row.close_block_reason='各腿市场均已终态结算，不能平仓'}}
  }catch(e){if(revision===comboResolutionRevision)message.value=e instanceof Error?e.message:'组合胜负核对失败'}
}
const buyNote=(c:any)=>({quote_rebuilt:'金额按签名报价重建，标「约」为估算值。',quote_partial:'报价字段不完整，金额待核实。',unavailable:'缺少可核实数据，金额不做猜测。'} as Record<string,string>)[c?.buy_summary?.basis]||''
const emailBusy=ref<string|null>(null),emailSentMap=ref<Record<string,boolean>>({})
const emailKey=(kind:'single'|'combo',id:string)=>kind+':'+id
const isEmailSent=(kind:'single'|'combo',item:any)=>Boolean(item?.email_sent||emailSentMap.value[emailKey(kind,item?.id)])
async function sendOrderEmail(kind:'single'|'combo',item:any){
  const key=emailKey(kind,item.id)
  if(isEmailSent(kind,item)||emailBusy.value)return
  emailBusy.value=key
  message.value=''
  try{
    const path=kind==='single'?'/trade-intents/'+item.id+'/send-email':'/combo-rfqs/'+item.id+'/send-email'
    const data=await api(path,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':session.csrf},body:'{}'})
    emailSentMap.value={...emailSentMap.value,[key]:true}
    item.email_sent=true
    message.value='订单邮件已发送至 '+(data?.recipient_email||'指定邮箱')+'。'
  }catch(e){
    message.value=e instanceof Error?e.message:'订单邮件发送失败，请检查系统管理中的发信设置。'
  }finally{
    emailBusy.value=null
  }
}
async function loadAndFocus(){
  await refreshAll()
  if(route.hash.startsWith('#trade-'))document.getElementById(route.hash.slice(1))?.scrollIntoView?.()
}
onMounted(loadAndFocus)
watch(()=>route.query.state,()=>{if(activated)void loadAndFocus()})
let activated=false
onActivated(()=>{if(!activated){activated=true;return}void loadAndFocus()})
</script>

<template>
<div class="app-layout">
  <AppSidebar :open="menuOpen" @toggle="menuOpen=!menuOpen" />
  <main class="workspace order-history">
    <AppTopbar breadcrumb="工作台 / 交易记录" :username="session.username" @sign-out="signOut" />
    <div class="page-heading"><div><h1>交易记录</h1><p class="muted">已接受不等于成交；未知状态请对账，不要重复提交。开赛超过 24 小时且已结算的历史记录不再显示。</p></div></div>
    <p role="status" class="form-message">{{message}}</p>
    <button class="text-button" @click="refreshAll">刷新订单</button>
    <p v-for="sync in externalSync" :key="sync.wallet_id" class="muted">外部订单同步{{sync.error === 'history_unavailable' ? '部分完成（成交查询暂不可用）' : sync.error ? '失败' : '成功'}} · 最近成功 {{orderTime(sync.succeeded_at)}}</p>

    <div class="order-columns">
    <section class="welcome-card" aria-label="单场交易记录">
      <h2>单场订单</h2>
      <p class="scope-note">金额以赛果判断与 Polymarket 终态结算一致为准；粉色卡片可整仓赎回。</p>
      <p v-if="loaded && !orders.length">暂无已记录订单。</p>
      <article v-for="order in sortedSingles.slice(0,singleLimit)" :key="order.id" :id="'trade-'+order.id" :class="['market-card','order-card',{'external-order-card':order.source==='external','is-redeemable':canRedeem('single',order.id)}]">
        <h2 class="card-title"><span>{{order.side==='BUY'?'买入':'卖出'}} · {{orderStateName(order.state)}}<span v-if="resultBadge(order.result_won)" class="result-badge" :class="resultBadge(order.result_won)?.cls">{{resultBadge(order.result_won)?.text}}</span></span><span v-if="order.source==='external'" class="external-order-source">钱包导入</span><span class="pnl-badge" :class="pnlBadge(order).cls" :title="pnlBadge(order).hint">{{pnlBadge(order).text}}</span></h2>
        <WalletSingleMetrics v-if="order.source==='external'" :order="order" />
        <p>{{order.game_id ? order.home + ' 对 ' + order.away : '未关联赛事'}} · {{shortQuestion(order.market_question)}} · {{order.outcome_label}}</p>
        <div class="order-times">
          <span>成交时间（最近一笔） {{orderTime(order.last_matched_at)}}</span>
          <span v-if="!order.last_matched_at && order.first_fill_observed_at">首次记录成交 {{orderTime(order.first_fill_observed_at)}}</span>
          <span>比赛开始 {{orderTime(order.starts_at)}}</span>
          <span>赛果首轮轮询（计划） {{orderTime(order.first_poll_at, '未排期')}}</span>
        </div>
        <p class="summary-line"><span>{{sharesLine(order)}}<template v-if="confirmedAmount(order)!=null"> · 结算 {{confirmedAmount(order)}} pUSD</template></span><span v-if="order.external_order_id" class="id-text id-compact">ID <template v-if="fullId===order.id">{{order.external_order_id}}</template><template v-else>{{shortId(order.external_order_id)}}</template><button class="text-button id-toggle" @click="fullId=fullId===order.id?null:order.id">{{fullId===order.id?'收起':'全文'}}</button></span></p>
        <p v-if="order.error_code">状态说明：{{order.error_code}}<span v-if="order.retry_after_seconds!==null"> · 建议等待 {{order.retry_after_seconds}} 秒</span></p>
        <p v-if="order.cancel_state">撤单状态：{{cancelStateName(order.cancel_state)}}</p>
        <div class="order-actions">
          <button v-if="canRedeem('single',order.id)" class="text-button redeem-button" :disabled="redeemBusy===redeemKey('single',order.id)" :title="'整仓赎回该钱包在 '+order.market_question+' 的全部可赎回份额'" @click="redeem('single',order.id)">赎回</button>
          <span v-else-if="redeemInfo('single',order.id)?.state==='confirmed'" class="redeem-state">已赎回</span>
          <span v-else-if="redeemInfo('single',order.id)?.state==='unknown'" class="redeem-state redeem-state-warn">赎回结果未知</span>
          <RouterLink v-if="canClose(order)" class="text-button" :to="{path:'/orders/new/'+order.market_link_id+'/'+order.outcome_id,query:{close:order.id}}">立即平仓</RouterLink>
          <button v-else class="text-button" disabled :title="closeHint(order)">{{!order.game_id?'未关联赛事 · 不可平仓':order.close_blocked?'已结算 · 不可平仓':'立即平仓'}}</button>
          <button v-if="order.external_order_id" class="text-button" @click="loadFills(order.id)">查询成交记录</button>
          <button v-if="order.game_id" class="text-button" @click="loadResolution(order.id)">核对赛果和市场结算</button>
          <button type="button" :class="['text-button',{'email-sent-btn':isEmailSent('single',order)}]" :disabled="isEmailSent('single',order)||emailBusy===emailKey('single',order.id)" @click="sendOrderEmail('single',order)">{{isEmailSent('single',order)?'已发送邮件':emailBusy===emailKey('single',order.id)?'发送中…':'发送邮件'}}</button>
          <details class="more-actions"><summary>更多</summary><div>
            <button v-if="order.source!=='external'" class="text-button" @click="action(order.id,'reconcile')">安排只读对账</button>
            <button v-if="order.state==='unknown' && !order.external_order_id" class="text-button" @click="findCandidates(order.id)">查找相似未完成订单</button>
            <button v-if="order.external_order_id && ['pending','partially_filled','unknown'].includes(order.state) && (!order.cancel_state || order.cancel_state==='rejected')" class="text-button" @click="pendingCancel=order.id">撤单</button>
          </div></details>
        </div>
        <p v-if="redeemErrors[redeemKey('single',order.id)]" class="redeem-error" role="alert">{{redeemErrors[redeemKey('single',order.id)]}}</p>
        <div v-if="fillOrder===order.id">
          <p>成交状态由交易所提供，未确认状态不等于结算完成。</p>
          <p v-if="!fills.length">当前查询未返回成交记录。</p>
          <p v-if="fillsTruncated">结果可能不完整，请到交易所核查。</p>
          <p v-for="fill in fills" :key="fill.trade_id" class="id-text">{{fill.trade_id}} · {{fill.size}} 份 · 价格 {{fill.price}} · {{fill.status}} · 成交时间 {{orderTime(fill.matched_at)}}</p>
        </div>
        <div v-if="recoveryId===order.id" class="mapping-confirm">
          <p>候选仅按参数筛选，不证明属于本次提交。请到 Polymarket 独立核对订单编号；未出现不代表订单不存在。</p>
          <p v-for="candidate in candidates" :key="candidate.order_id" class="id-text">{{candidate.order_id}} · {{candidate.created_at}} · {{candidate.status}}</p>
          <label :for="'attach-'+order.id">经独立核实的交易所订单 ID</label>
          <input :id="'attach-'+order.id" v-model="attachId" placeholder="0x…" maxlength="66">
          <label><input v-model="ack" type="checkbox">我已独立核实该编号属于本次订单</label>
          <button class="text-button" :disabled="!ack || !attachId || attachBusy" @click="attach">关联并继续只读对账</button>
        </div>
        <div v-if="pendingCancel===order.id">
          <p>确认向交易所撤销此订单？</p>
          <button class="text-button" :disabled="actionBusy" @click="pendingCancel=null">返回</button>
          <button class="text-button" :disabled="actionBusy" @click="action(order.id,'cancel')">确认撤单</button>
        </div>

        <SingleResolution v-if="resolutionOrder===order.id" :resolution="resolution" />
      </article>
      <button v-if="singleLimit < sortedSingles.length" class="text-button" :disabled="ordersBusy" @click="loadMoreOrders()">加载更多</button>
    </section>

    <section class="welcome-card" aria-label="组合交易记录">
      <h2>组合交易</h2>
      <p class="scope-note">{{ route.query.state==='unknown' ? '显示提交结果待核实的组合。各腿赛果不代表订单已成交。' : '仅显示已确认组合；全部腿命中才算组合获胜；粉色卡片可整仓赎回。' }}</p>
      <button class="text-button" :disabled="comboBusy" @click="refreshCombos()">刷新组合记录</button>
      <p v-if="comboError" role="alert">{{comboError}}</p>
      <p v-else-if="comboLoaded && !sortedCombos.length">暂无本站已确认的组合交易。</p>
      <template v-for="combo in sortedCombos.slice(0,comboLimit)" :key="combo.id ?? [combo.wallet,combo.tx,combo.token,combo.side].join('/')">
      <WalletComboActivity v-if="combo.tx" :record="combo" />
      <article v-else :id="'trade-'+combo.id" :class="['market-card','order-card',{'is-redeemable':canRedeem('combo',combo.id)}]">
        <h3 class="card-title"><span>组合{{combo.direction==='BUY'?'买入':'卖出'}} · {{comboStateName(combo.state)}}</span><span class="pnl-badge" :class="pnlBadge(combo).cls" :title="pnlBadge(combo).hint">{{pnlBadge(combo).text}}</span></h3>
        <ComboBuyMetrics v-if="combo.direction==='BUY'" :summary="combo.buy_summary" />
        <p class="order-times">成交确认时间 {{orderTime(combo.fill_confirmed_at)}}</p>
        <p v-if="buyNote(combo)" class="buy-note">{{buyNote(combo)}}</p>
        <RouterLink v-if="combo.state==='unknown'" :to="{path:'/combos',hash:'#combo-'+combo.id}">打开组合记录核对</RouterLink>
        <div v-for="leg in combo.legs" :key="leg.outcome_id" class="leg-chip" :title="leg.result_basis ?? ''">{{leg.home}} 对 {{leg.away}} · {{shortQuestion(leg.market_question)}} · {{leg.outcome_label}}<span v-if="leg.reference_price"> · 参考价 {{leg.reference_price}}</span><span v-if="leg.home_score != null && leg.away_score != null"> · {{leg.home_score}} : {{leg.away_score}}</span><span v-if="resultBadge(leg.result_won)" class="result-badge" :class="resultBadge(leg.result_won)?.cls">{{resultBadge(leg.result_won)?.text}}</span><span v-else> · 无法判断</span>
          <div class="order-times">
            <span>比赛开始 {{orderTime(leg.starts_at)}}</span>
            <span>赛果首轮轮询（计划） {{orderTime(leg.first_poll_at, '未排期')}}</span>
          </div>
        </div>
        <p class="summary-line" :title="combo.score_reason || ''"><span>组合结果：{{comboResult(combo.by_score)}} · {{combo.judged_legs ?? 0}}/{{combo.leg_count ?? combo.legs?.length ?? 0}} 腿</span><span class="id-compact">{{shortId(combo.external_rfq_id)}}</span></p>
        <div class="order-actions">
          <button v-if="canRedeem('combo',combo.id)" class="text-button redeem-button" :disabled="redeemBusy===redeemKey('combo',combo.id)" title="整仓赎回该组合的全部可赎回份额" @click="redeem('combo',combo.id)">赎回</button>
          <span v-else-if="redeemInfo('combo',combo.id)?.state==='confirmed'" class="redeem-state">已赎回</span>
          <span v-else-if="redeemInfo('combo',combo.id)?.state==='unknown'" class="redeem-state redeem-state-warn">赎回结果未知</span>
          <RouterLink v-if="combo.direction==='BUY' && combo.state==='confirmed' && !combo.close_blocked" class="text-button" :to="{path:'/combos',query:{close:combo.id}}">立即平仓</RouterLink>
          <button v-else class="text-button" disabled :title="closeHint(combo)">{{combo.close_blocked?'已结算 · 不可平仓':'立即平仓'}}</button>
          <button class="text-button" @click="loadComboResolution(combo.id)">核对组合赛果和市场结算</button>
          <button type="button" :class="['text-button',{'email-sent-btn':isEmailSent('combo',combo)}]" :disabled="isEmailSent('combo',combo)||emailBusy===emailKey('combo',combo.id)" @click="sendOrderEmail('combo',combo)">{{isEmailSent('combo',combo)?'已发送邮件':emailBusy===emailKey('combo',combo.id)?'发送中…':'发送邮件'}}</button>
          <details class="more-actions"><summary>更多</summary><div>
            <details class="detail-box"><summary>逐腿与报价明细</summary>
              <ComboLegDetails :combo="combo" />
            </details>
            <RouterLink to="/combos">查看组合记录</RouterLink>
          </div></details>
        </div>
        <p v-if="redeemErrors[redeemKey('combo',combo.id)]" class="redeem-error" role="alert">{{redeemErrors[redeemKey('combo',combo.id)]}}</p>

        <ComboResolution v-if="comboResolutionId===combo.id" :resolution="comboResolution" />
      </article>
      </template>
      <button v-if="comboLimit < sortedCombos.length" class="text-button" :disabled="comboBusy" @click="refreshCombos(true)">加载更多组合</button>
    </section>
    </div>
  </main>
</div>
</template>
