<script setup lang="ts">
defineProps<{order:{matched_size?:string|null,filled_amount?:string|null,limit_price:string}}>()
</script>
<template>
  <div class="buy-metrics" aria-label="单场订单成交摘要">
    <div class="buy-metric"><span class="buy-metric-label">成交份额</span><strong class="buy-metric-value">{{order.matched_size == null ? '待核实' : order.matched_size+' 份'}}</strong></div>
    <div class="buy-metric"><span class="buy-metric-label">订单限价</span><strong class="buy-metric-value">{{order.limit_price}} pUSD/份</strong></div>
    <div class="buy-metric"><span class="buy-metric-label">成交金额</span><strong class="buy-metric-value">{{order.filled_amount == null ? '待核实' : order.filled_amount+' pUSD'}}</strong></div>
  </div>
</template>
