<script setup lang="ts">
import {ref, watch} from 'vue'
import {api} from '../api'
import {formatDateTimeSeconds} from '../utils/format'

const props = defineProps<{gameId?:string, refreshKey?:number}>()
type Fill = {wallet:string, tx:string, token:string, side:string, title:string, size:string, amount:string,
  traded_at:string, legs:{condition:string, title:string, outcome:string}[]}
const items = ref<Fill[]>([])
const more = ref(false), error = ref(false), busy = ref(false)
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
  </article>
  <button v-if="error || more" class="text-button" :disabled="busy" @click="load(more)">{{error?'重新加载钱包组合成交':'加载更多钱包组合成交'}}</button>
</template>
