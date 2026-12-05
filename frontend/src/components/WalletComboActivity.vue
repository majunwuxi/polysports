<script setup lang="ts">
import {ref, watch} from 'vue'
import {api} from '../api'
import {formatDateTimeSeconds} from '../utils/format'

const props = defineProps<{gameId?:string, refreshKey?:number}>()
type Fill = {wallet:string, tx:string, token:string, side:string, title:string, size:string, amount:string,
  traded_at:string, legs:{condition:string, title:string, outcome:string}[]}
const items = ref<Fill[]>([])
const more = ref(false), error = ref(false), busy = ref(false)
const resolutions = ref<Record<string,any>>({})
const checking = ref<Record<string,boolean>>({})
function fillKey(fill:Fill) { return [fill.wallet,fill.tx,fill.token,fill.side].join('/') }
function verdict(value:unknown) { return value === true ? '命中' : value === false ? '未命中' : '待确认' }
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
watch(() => [props.gameId,props.refreshKey], () => { items.value=[]; more.value=false; void load() }, {immediate:true})
</script>
<template>
  <article v-for="fill in items" :key="[fill.wallet,fill.tx,fill.token,fill.side].join('/')" class="market-card">
    <strong>钱包组合成交 · {{fill.side==='BUY'?'买入':'卖出'}}</strong>
    <p>{{fill.title}}</p>
    <p>{{fill.size}} 份 · {{fill.amount}} pUSD · {{formatDateTimeSeconds(fill.traded_at)}} UTC+8</p>
    <ul v-if="fill.legs.length"><li v-for="leg in fill.legs" :key="leg.condition">{{leg.title}} · {{leg.outcome}}</li></ul>
    <p v-else>分腿信息待同步</p>
    <button v-if="fill.side==='BUY'" class="text-button" :disabled="checking[fillKey(fill)]" @click="check(fill)">{{checking[fillKey(fill)]?'核对中…':'核对组合胜负'}}</button>
    <div v-if="resolutions[fillKey(fill)]" role="status">
      <p>{{resolutions[fillKey(fill)].reason}}</p>
      <p v-for="(leg,i) in resolutions[fillKey(fill)].legs" :key="i">{{leg.market_question}} · {{leg.outcome_label}}：赛果{{verdict(leg.result_won)}}，市场结算{{verdict(leg.market_won)}}。{{leg.result_judgment.basis}}</p>
    </div>
  </article>
  <button v-if="error || more" class="text-button" :disabled="busy" @click="load(more)">{{error?'重新加载钱包组合成交':'加载更多钱包组合成交'}}</button>
</template>
