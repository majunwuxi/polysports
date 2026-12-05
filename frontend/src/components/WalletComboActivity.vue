<script setup lang="ts">
import {matchOption} from "../utils/matchOption"
import {ref, watch} from 'vue'
import {api} from '../api'
import {formatDateTimeSeconds} from '../utils/format'
import {resultBadge} from '../utils/labels'

const props = defineProps<{gameId?:string, refreshKey?:number, record?:Fill, match?:Parameters<typeof matchOption>[2]}>()
type Pnl = {tone:string, label?:string, detail?:string}
type Fill = {wallet:string, tx:string, token:string, side:string, title:string, size:string, amount:string,
  traded_at:string, by_score:boolean|null, pnl?:Pnl|null, legs:{condition:string, title:string, outcome:string, result_won:boolean|null, first_poll_at:string|null}[]}
const items = ref<Fill[]>([])
const more = ref(false), error = ref(false), busy = ref(false)
const resolutions = ref<Record<string,any>>({})
const checking = ref<Record<string,boolean>>({})
function fillKey(fill:Fill) { return [fill.wallet,fill.tx,fill.token,fill.side].join('/') }
function verdict(value:unknown) { return value === true ? '命中' : value === false ? '未命中' : '待确认' }
function pnlBadge(fill:Fill) {
  const p = fill.pnl
  if (p && ['profit','loss','flat'].includes(p.tone)) return {cls:'pnl-'+p.tone, text:p.label||'', hint:p.detail||''}
  if (p?.tone === 'na') return {cls:'pnl-pending', text:p.label||'平仓不适用', hint:p.detail||''}
  return {cls:'pnl-pending', text:p?.label||'盈亏待确认', hint:p?.detail||'赛果或成交数据未齐，暂不标注金额'}
}
async function check(fill:Fill) {
  const key = fillKey(fill)
  checking.value[key] = true
  try {
    const {wallet,tx,token,side} = fill
    resolutions.value[key] = await api('/wallet-combo-activity/resolution?' + new URLSearchParams({wallet,tx,token,side}))
  } catch { resolutions.value[key] = {reason:'核对失败，请重试。'} }
  finally { checking.value[key] = false }
}
let version = 0
async function load(append=false) {
  const current = ++version
  busy.value = true
  error.value = false
  const params = new URLSearchParams({offset:String(append ? items.value.length : 0)})
  if (props.gameId) params.set('game_id', props.gameId)
  try {
    const data = await api('/wallet-combo-activity?' + params)
    if (current !== version) return
    items.value = append ? items.value.concat(data.items) : data.items
    more.value = data.more
  } catch {
    if (current === version) error.value = true
  } finally {
    if (current === version) busy.value = false
  }
}
watch(() => [props.gameId,props.refreshKey], () => { if (props.record) return; items.value=[]; more.value=false; void load() }, {immediate:true})
</script>
<template>
  <article v-for="fill in (record ? [record] : items)" :key="[fill.wallet,fill.tx,fill.token,fill.side].join('/')" class="market-card order-card match-order-card external-order-card">
    <h3 class="card-title"><span>组合{{fill.side==='BUY'?'买入':'卖出'}} · 已成交</span><span class="external-order-source">钱包导入</span><span class="pnl-badge" :class="pnlBadge(fill).cls" :title="pnlBadge(fill).hint">{{pnlBadge(fill).text}}</span></h3>
    <div class="buy-metrics wallet-fill-metrics">
      <div class="buy-metric"><span class="buy-metric-label">成交份额</span><strong class="buy-metric-value">{{fill.size}} 份</strong></div>
      <div class="buy-metric"><span class="buy-metric-label">成交金额</span><strong class="buy-metric-value">{{fill.amount}} pUSD</strong></div>
    </div>
    <p class="order-times">成交时间 {{formatDateTimeSeconds(fill.traded_at)}} UTC+8</p>
    <div v-for="leg in fill.legs" :key="leg.condition" class="leg-chip">{{match ? matchOption(leg.title,leg.outcome,match) : leg.title+' · '+leg.outcome}}
      <template v-if="fill.side==='BUY'"><span v-if="resultBadge(leg.result_won)" class="result-badge" :class="resultBadge(leg.result_won)?.cls">{{resultBadge(leg.result_won)?.text}}</span><span v-else> · {{verdict(leg.result_won)}}</span>
        <div v-if="leg.first_poll_at" class="order-times">首轮比分查询 {{formatDateTimeSeconds(leg.first_poll_at)}} UTC+8</div>
      </template>
    </div>
    <p v-if="fill.side==='BUY'" class="summary-line">按比分核对：{{verdict(fill.by_score)}}</p>
    <p v-if="!fill.legs.length">{{fill.title}} · 分腿信息待同步</p>
    <button v-if="fill.side==='BUY'" class="text-button" :disabled="checking[fillKey(fill)]" @click="check(fill)">{{checking[fillKey(fill)]?'核对中…':'核对组合胜负'}}</button>
    <div v-if="resolutions[fillKey(fill)]" role="status">
      <p>{{resolutions[fillKey(fill)].reason}}</p>
      <p v-for="(leg,i) in resolutions[fillKey(fill)].legs" :key="i">{{match ? matchOption(leg.market_question,leg.outcome_label,match) : leg.market_question+' · '+leg.outcome_label}}：赛果{{verdict(leg.result_won)}}，市场结算{{verdict(leg.market_won)}}。{{leg.result_judgment.basis}}</p>
    </div>
  </article>
  <button v-if="error || more" class="text-button" :disabled="busy" @click="load(more)">{{error?'重新加载钱包组合成交':'加载更多钱包组合成交'}}</button>
</template>
