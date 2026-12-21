<script setup lang="ts">
import { ref, computed, onActivated, onMounted, onUnmounted, watch, nextTick } from 'vue'
import { session } from '../auth'
import { useSignOut } from '../composables/useSignOut'
import { api } from '../api'
import { useRoute } from 'vue-router'
import { formatDateTimeSeconds } from '../utils/format'
import { computeAutoBudget, trimDecimal } from '../utils/budget'
import { notifyComboDraftChanged } from '../utils/comboDraft'
import AppSidebar from '../components/AppSidebar.vue'
import AppTopbar from '../components/AppTopbar.vue'

const route = useRoute(),
  legs = ref<any[]>([]),
  wallets = ref<any[]>([]),
  wallet = ref(''),
  direction = ref('BUY'),
  quantity = ref(''),
  items = ref<any[]>([]),
  message = ref(''),
  busy = ref(false),
  menuOpen = ref(false),
  closeOriginal = ref<any>(null),
  closeInfo = ref<any>(null),
  refreshingRecords = ref(false)

const stateName = (state: string) =>
  (
    ({
      requesting: '询价中',
      quoted: '已报价',
      accepting: '提交中',
      executing: '执行中，未确认成交',
      confirmed: '已确认',
      expired: '已过期',
      rejected: '已拒绝',
      failed: '未成交',
      unknown: '结果未知',
    }) as Record<string, string>
  )[state] || '未知'

const trim = (value: any) =>
  value == null ? '' : String(value).replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '')

const shortAddr = (addr: any) => {
  const s = String(addr ?? '')
  return s.length > 16 ? `${s.slice(0, 8)}…${s.slice(-6)}` : s
}

const parseLegLabel = (label: any) => {
  const parts = String(label ?? '')
    .split(' · ')
    .map(part => part.trim())
    .filter(Boolean)
  if (parts.length >= 3) {
    return { matchup: parts[0], market: parts.slice(1, -1).join(' · '), pick: parts[parts.length - 1] }
  }
  if (parts.length === 2) {
    return { matchup: parts[0], market: '', pick: parts[1] }
  }
  return { matchup: String(label ?? ''), market: '', pick: '' }
}

const validPositiveDecimal = (raw: string) => {
  const num = Number(raw)
  return !!raw.trim() && Number.isFinite(num) && num > 0
}
const selectedWallet = computed(() => wallets.value.find((w: any) => w.id === wallet.value) || null)
const canSubmit = computed(
  () =>
    !busy.value &&
    !pending.value &&
    legs.value.length >= 2 &&
    !!wallet.value &&
    validPositiveDecimal(quantity.value) &&
    !(
      !!route.query.close &&
      (!closeOriginal.value || closeInfo.value?.approved === false || Number(closeInfo.value?.candidate_shares) <= 0)
    ),
)

const statusTone = computed(() => {
  if (busy.value) return 'is-busy'
  const m = message.value
  if (!m) return ''
  if (m.includes('已按当前市场价提交') || m.includes('已载入') || m.includes('已找到记录') || m.includes('已清除'))
    return 'is-ok'
  if (m.includes('未确认') || m.includes('未核实') || m.includes('未成交') || m.includes('拒绝') || m.includes('失败'))
    return 'is-warn'
  return 'is-info'
})

const nextCursor = ref<string | null>(null)
const recordsMessage = ref('')
const key = 'polysports_combo_legs',
  pendingKey = 'polysports_combo_pending'
const pending = ref<any>(null),
  ack = ref(false)
const comboLimits = ref<{
  order_limit_percent?: string
  order_limit_floor_usd?: string
  period_label?: string | null
  remaining_daily_usd?: string | null
} | null>(null)
const quantityTouched = ref(false)
let comboLimitsRevision = 0

async function loadComboLimits() {
  const revision = ++comboLimitsRevision
  comboLimits.value = null
  if (!wallet.value || direction.value !== 'BUY') return
  const currentWallet = wallet.value
  try {
    const [data, walletStatus] = await Promise.all([
      api('/wallets/' + encodeURIComponent(currentWallet) + '/trade-limits'),
      api('/wallets/' + encodeURIComponent(currentWallet) + '/status').catch(() => null),
    ])
    if (revision !== comboLimitsRevision) return
    comboLimits.value = data
    if (!closeOriginal.value && route.query.draft === undefined && (!quantityTouched.value || !quantity.value)) {
      const suggested = computeAutoBudget({
        balance: walletStatus?.collateral_balance,
        percent: data?.order_limit_percent,
        floor: data?.order_limit_floor_usd,
        remaining: data?.remaining_daily_usd,
      })
      if (suggested) quantity.value = suggested
    }
  } catch {
    /* The server still validates limits on submit. */
  }
}
watch(wallet, () => {
  quantityTouched.value = false
})
watch([wallet, direction], loadComboLimits)

async function load(more = false) {
  refreshingRecords.value = true
  try {
    const [w, r] = await Promise.all([
      api('/wallets'),
      api('/combo-rfqs' + (more && nextCursor.value ? '?cursor=' + encodeURIComponent(nextCursor.value) : '')),
    ])
    wallets.value = w.items
    items.value = more ? [...items.value, ...r.items] : r.items
    nextCursor.value = r.next_cursor || null
    if (!wallet.value && wallets.value.length) wallet.value = wallets.value[0].id
  } catch {
    recordsMessage.value = '读取钱包或组合记录失败。'
  } finally {
    refreshingRecords.value = false
  }
}

const LOOKUP_GRACE_MS = 180_000
const lookupBusy = ref(false)
const reconcileBusy = ref<string | null>(null)
const deleteBusy = ref<string | null>(null)

async function reconcileCombo(id: string) {
  if (reconcileBusy.value) return
  reconcileBusy.value = id
  try {
    await api('/combo-rfqs/' + id + '/reconcile', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf },
      body: '{}',
    })
    recordsMessage.value = '已重新安排对账，请稍后刷新。'
    await load()
  } catch (e) {
    recordsMessage.value = e instanceof Error ? e.message : '重新安排对账失败。'
  } finally {
    reconcileBusy.value = null
  }
}

function remove(i: number) {
  legs.value.splice(i, 1)
  localStorage.setItem(key, JSON.stringify(legs.value))
  notifyComboDraftChanged()
}

function clearLegs(notify = true) {
  legs.value = []
  localStorage.removeItem(key)
  notifyComboDraftChanged()
  if (notify) message.value = '已清空全部待下单组合腿。'
}

// 这些错误在发送下单请求之前就已确定，可以安全地清除本机待查记录并允许重试。
const safeCodes = [
  'BALANCE_UNAVAILABLE',
  'ORDER_LIMIT_EXCEEDED',
  'DAILY_LIMIT_EXCEEDED',
  'COMBO_DISABLED',
  'COMBO_CLOSE_INVALID',
  'MAPPING_INVALID',
  'INVALID_AMOUNT',
  'COMBO_LEGS_INVALID',
  'COMBO_LEGS_DUPLICATE',
  'COMBO_MARKET_UNAVAILABLE',
  'COMBO_CATALOG_UNAVAILABLE',
  'COMBO_CATALOG_INCOMPLETE',
  'COMBO_MARKET_MISMATCH',
  'COMBO_OUTCOME_UNSUPPORTED',
  'COMBO_OUTCOME_MISMATCH',
  'COMBO_POSITION_INVALID',
  'CREDENTIALS_MISSING',
  'BUILDER_CREDENTIALS_MISSING',
  'COMBO_WALLET_UNSUPPORTED',
  'WALLET_NOT_FOUND',
  'WALLET_MISMATCH',
  'SIGNER_MISMATCH',
  'GEOBLOCK_BLOCKED',
  'GEOBLOCK_UNKNOWN',
  'WALLET_UNDEPLOYED',
  'WALLET_DEPLOYMENT_UNKNOWN',
  'BALANCE_INSUFFICIENT',
  'ALLOWANCE_INSUFFICIENT',
  'COMBO_FUNDING_UNKNOWN',
  'QUOTE_UNAVAILABLE',
  'COMBO_QUOTE_EXPIRED',
  'COMBO_QUOTE_MISMATCH',
]

async function place() {
  if (busy.value) return
  busy.value = true
  message.value = ''
  if (localStorage.getItem(pendingKey)) {
    message.value = '上次下单结果未确认，请先查询记录，勿重复下单。'
    busy.value = false
    return
  }
  // 官方组合报价的有效期只有数秒（由上游报价的 expires_at 决定），而一步下单
  // 在服务端做完资金与目录校验后才发出接受请求。这些错误在发出接受之前即已确定、
  // 从未真正下单，因此可以安全地重新询价一次；其余错误绝不自动重试。
  const quoteExpiryCodes = ['COMBO_QUOTE_EXPIRED', 'QUOTE_UNAVAILABLE']
  const post = (id: string) =>
    api('/combo-rfqs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf, 'Idempotency-Key': id },
      body: JSON.stringify({
        wallet_id: wallet.value,
        direction: direction.value,
        quantity: quantity.value,
        auto_accept: true,
        legs: legs.value.map(x => ({ market_link_id: x.market_link_id, outcome_id: x.outcome_id })),
        ...(closeOriginal.value ? { parent_combo_id: closeOriginal.value.id } : {}),
      }),
    })
  let retried = false
  try {
    for (;;) {
      const id = crypto.randomUUID()
      try {
        const entry = { key: id, wallet_id: wallet.value, at: Date.now() }
        localStorage.setItem(pendingKey, JSON.stringify(entry))
        pending.value = entry
      } catch {
        message.value = '无法保存请求标识，未发送下单请求。'
        break
      }
      try {
        const data = await post(id)
        if (!['requesting', 'unknown'].includes(data.state)) {
          localStorage.removeItem(pendingKey)
          pending.value = null
        }
        const expired = data.state === 'expired' || data.error_code === 'quote_expired'
        if (expired && !retried) {
          retried = true
          items.value = [data, ...items.value.filter((x: any) => x.id !== data.id)]
          continue
        }
        items.value = [data, ...items.value.filter((x: any) => x.id !== data.id)]
        const submitted = ['accepting', 'executing', 'confirmed'].includes(data.state)
        if (submitted && !closeOriginal.value) clearLegs(false)
        message.value =
          (['requesting', 'unknown'].includes(data.state)
            ? '下单结果未确认，请查询原记录，不要重复提交。'
            : submitted
              ? '已按当前市场价提交，执行中不代表成交。'
              : data.error_code === 'no_quote'
                ? '本次没有获得市场报价，未成交。'
                : data.error_text
                  ? '下单未成交：' + data.error_text
                  : data.state === 'rejected'
                    ? '上游拒绝本次下单，未能成交。'
                    : '组合下单未成交，请查看记录。') +
          (submitted && !closeOriginal.value ? ' 已清空待下单组合腿。' : '') +
          (retried ? '（此前报价已过期，已自动重新询价一次）' : '')
        break
      } catch (e) {
        const known = safeCodes.includes((e as any)?.code)
        if (known) {
          localStorage.removeItem(pendingKey)
          pending.value = null
        }
        if (known && quoteExpiryCodes.includes((e as any)?.code) && !retried) {
          retried = true
          continue
        }
        await load()
        message.value = known
          ? (e instanceof Error ? e.message : '下单前检查未通过。') + '（本次未发送下单请求）'
          : '下单结果未核实，请查询记录，不要重复提交。'
        break
      }
    }
  } finally {
    busy.value = false
    void loadComboLimits()
  }
}

async function lookup() {
  if (!pending.value || busy.value || lookupBusy.value) return
  lookupBusy.value = true
  try {
    const data = await api(
      '/combo-rfqs/by-key/' + pending.value.key + '?wallet_id=' + encodeURIComponent(pending.value.wallet_id),
    )
    if (!['requesting', 'unknown'].includes(data.state)) {
      localStorage.removeItem(pendingKey)
      pending.value = null
    }
    await load()
    message.value = '已找到记录，状态：' + stateName(data.state)
  } catch (e) {
    if ((e as any)?.code === 'NOT_FOUND') {
      const age = typeof pending.value.at === 'number' ? Date.now() - pending.value.at : Number.POSITIVE_INFINITY
      if (age > LOOKUP_GRACE_MS) {
        localStorage.removeItem(pendingKey)
        pending.value = null
        message.value = '服务端已无该请求记录，本机待查标记已清除，可以重新下单。'
      } else {
        message.value = '服务端暂未查到该请求记录，请求可能仍在处理中，请稍等一两分钟后再查询。'
      }
      return
    }
    message.value = '未能找到记录，请独立核对，不要重新下单。'
  } finally {
    lookupBusy.value = false
  }
}

const deleteTarget = ref<string | null>(null),
  deleteAck = ref(false)
const deletable = (row: any) => ['unknown', 'failed', 'expired', 'rejected'].includes(row.state)
function askDelete(id: string) {
  deleteTarget.value = deleteTarget.value === id ? null : id
  deleteAck.value = false
}
async function confirmDelete(id: string) {
  if (!deleteAck.value || deleteBusy.value) return
  deleteBusy.value = id
  try {
    await api('/combo-rfqs/' + id, {
      method: 'DELETE',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf },
    })
    deleteTarget.value = null
    deleteAck.value = false
    recordsMessage.value = '已删除该组合记录。'
    await load()
  } catch (e) {
    recordsMessage.value = e instanceof Error ? e.message : '删除失败，请刷新后重试。'
  } finally {
    deleteBusy.value = null
  }
}
function clearPending() {
  if (!ack.value) return
  localStorage.removeItem(pendingKey)
  pending.value = null
  ack.value = false
}

const signOut = useSignOut(message)

let closeRevision = 0
async function initialize() {
  const revision = ++closeRevision,
    closeId = route.query.close
  closeOriginal.value = null
  closeInfo.value = null
  await load()
  if (revision !== closeRevision) return
  if (typeof closeId !== 'string') {
    direction.value = 'BUY'
    quantity.value = ''
    if (route.query.draft !== undefined) {
      legs.value = []
      const { draft, wallet: draftWallet, stake } = route.query
      const ids = typeof draft === 'string' ? draft.split(',') : []
      const uuid = '[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
      const pairPattern = new RegExp('^' + uuid + ':' + uuid + '$', 'i')
      if (
        ids.length < 2 ||
        ids.length > 50 ||
        new Set(ids).size !== ids.length ||
        ids.some(id => !pairPattern.test(id)) ||
        !wallets.value.some(item => item.id === draftWallet) ||
        typeof stake !== 'string' ||
        !/^\d{1,24}(?:\.\d{1,6})?$/.test(stake) ||
        Number(stake) < 1
      ) {
        message.value = '组合草稿参数不完整或无效。'
        return
      }
      try {
        const verified = await Promise.all(
          ids.map(async id => {
            const [market_link_id, outcome_id] = id.split(':')
            const option = await api('/combo-legs/' + market_link_id + '/' + outcome_id)
            if (!option.accepting_orders || !option.market_question || !option.outcome_label)
              throw new Error('草稿选项无法核实')
            return { market_link_id, outcome_id, label: option.market_question + ' · ' + option.outcome_label }
          }),
        )
        if (revision !== closeRevision) return
        wallet.value = draftWallet as string
        quantity.value = trim(stake)
        legs.value = verified
        message.value = '已载入组合草稿，请核对钱包、选项和金额。'
      } catch {
        if (revision === closeRevision) message.value = '组合草稿选项无法核实，请重新生成。'
      }
      return
    }
    try {
      const saved = JSON.parse(localStorage.getItem(key) || '[]')
      legs.value = Array.isArray(saved) ? saved : []
    } catch {
      legs.value = []
    }
    return
  }
  try {
    const [original, position] = await Promise.all([
      api('/combo-rfqs/' + encodeURIComponent(closeId)),
      api('/combo-rfqs/' + encodeURIComponent(closeId) + '/close-context'),
    ])
    if (revision !== closeRevision) return
    if (
      original.state !== 'confirmed' ||
      original.direction !== 'BUY' ||
      !original.quote?.net_receive ||
      !Array.isArray(original.legs) ||
      original.legs.length < 2 ||
      !wallets.value.some((item: any) => item.id === original.wallet_id)
    )
      throw new Error('原组合成交或钱包无法核实')
    if (
      position.wallet_id !== original.wallet_id ||
      (original.combo_position_id && position.position_id !== original.combo_position_id)
    )
      throw new Error('原组合钱包或持仓身份不一致')
    closeOriginal.value = original
    closeInfo.value = position
    wallet.value = original.wallet_id
    direction.value = 'SELL'
    quantity.value = String(position.candidate_shares)
      .replace(/(\.\d*?)0+$/, '$1')
      .replace(/\.$/, '')
    legs.value = original.legs.map((leg: any) => ({
      market_link_id: leg.market_link_id,
      outcome_id: leg.outcome_id,
      label: leg.home + ' 对 ' + leg.away + ' · ' + leg.market_question + ' · ' + leg.outcome_label,
    }))
    message.value = '组合平仓：请核对原组合及卖出份额，再按当前市价直接平仓。'
  } catch (e) {
    if (revision === closeRevision) {
      legs.value = []
      message.value = e instanceof Error ? e.message : '无法读取原组合，不能平仓。'
    }
  }
}

async function initializeAndFocus() {
  await initialize()
  void loadComboLimits()
  await nextTick()
  if (route.hash.startsWith('#combo-')) document.getElementById(route.hash.slice(1))?.scrollIntoView?.()
}

onMounted(() => {
  try {
    pending.value = JSON.parse(localStorage.getItem(pendingKey) || 'null')
  } catch {
    pending.value = null
  }
  void initializeAndFocus()
})
watch(
  () => [route.query.close, route.query.draft, route.query.wallet, route.query.stake],
  () => {
    void initializeAndFocus()
  },
)
let activated = false
onActivated(() => {
  if (!activated) {
    activated = true
    return
  }
  try {
    pending.value = JSON.parse(localStorage.getItem(pendingKey) || 'null')
  } catch {
    pending.value = null
  }
  void initializeAndFocus()
})
onUnmounted(() => {
  closeRevision++
})
</script>

<template>
  <div class="app-layout combo-layout">
    <AppSidebar :open="menuOpen" @toggle="menuOpen = !menuOpen" />
    <main class="workspace combo-page">
      <AppTopbar
        :breadcrumb="'工作台 / ' + (closeOriginal ? '组合平仓' : '组合交易')"
        :username="session.username"
        @sign-out="signOut"
      />

      <header class="combo-hero" :class="{ 'is-closing': !!closeOriginal }">
        <div class="combo-hero-copy">
          <span class="combo-hero-kicker">{{ closeOriginal ? 'POSITION EXIT · 组合平仓' : 'PARLAY DESK · 串关组合台' }}</span>
          <h1>{{ closeOriginal ? '组合平仓' : '组合交易' }}</h1>
          <p>从赛事市场中选择至少两条腿。按当前市场报价直接下单，可能使用真实资金；执行中不代表成交。</p>
        </div>
        <div class="combo-hero-badges" aria-hidden="true">
          <div class="hero-stat">
            <span>已选组合腿</span>
            <strong>{{ legs.length }} <small>腿</small></strong>
          </div>
          <div class="hero-stat">
            <span>成单门槛</span>
            <strong>{{ legs.length >= 2 ? '已就绪' : '差 ' + (2 - legs.length) + ' 腿' }}</strong>
          </div>
        </div>
      </header>

      <section class="welcome-card combo-composer" aria-label="组合下单面板">
        <div class="combo-desk-grid">
          <!-- 左侧：组合腿票据区 -->
          <div class="combo-slip">
            <div class="combo-slip-head">
              <div>
                <span class="combo-section-eyebrow">SELECTED LEGS</span>
                <h2>串关选单</h2>
              </div>
              <div class="combo-slip-tools">
                <span class="leg-counter" :class="{ 'is-ready': legs.length >= 2 }">
                  {{ legs.length }} / 至少 2 腿
                </span>
                <button v-if="legs.length && !closeOriginal" type="button" class="combo-clear-btn" @click="clearLegs()">
                  清空全部
                </button>
              </div>
            </div>

            <div v-if="!legs.length" class="combo-empty-slip">
              <div class="combo-empty-orb" aria-hidden="true">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">
                  <rect x="3" y="4" width="18" height="6" rx="2" />
                  <rect x="3" y="14" width="18" height="6" rx="2" />
                  <path d="M12 10v4" />
                </svg>
              </div>
              <strong>请先在赛事中心选择已确认的市场选项。</strong>
              <p class="combo-empty-hint">打开任意赛事详情，点击市场选项旁的「加入组合」，选满 2 条腿即可在此一键询价成交。</p>
              <div class="combo-empty-links">
                <RouterLink to="/sports/football" class="combo-jump-pill">前往足球赛事 <span>↗</span></RouterLink>
                <RouterLink to="/sports/nba" class="combo-jump-pill">前往 NBA 赛事 <span>↗</span></RouterLink>
                <RouterLink to="/quick-combo" class="combo-jump-pill">前往快速组合 <span>↗</span></RouterLink>
              </div>
            </div>

            <ol v-else class="combo-ticket-list">
              <li v-for="(leg, index) in legs" :key="leg.outcome_id" class="combo-ticket-item">
                <span class="combo-ticket-index">{{ Number(index) + 1 }}</span>
                <div class="combo-ticket-main">
                  <!-- 保持原始 leg.label 完整文本在无障碍与文本检索中连续可读，同时赋予优雅的视觉层级 -->
                  <span class="sr-only">{{ leg.label }}</span>
                  <div aria-hidden="true" class="combo-ticket-visual">
                    <template v-if="parseLegLabel(leg.label).pick">
                      <strong class="ticket-matchup">{{ parseLegLabel(leg.label).matchup }}</strong>
                      <div class="ticket-subline">
                        <span v-if="parseLegLabel(leg.label).market" class="ticket-market">
                          {{ parseLegLabel(leg.label).market }}
                        </span>
                        <span class="ticket-pick">{{ parseLegLabel(leg.label).pick }}</span>
                      </div>
                    </template>
                    <strong v-else class="ticket-matchup">{{ leg.label }}</strong>
                  </div>
                </div>
                <button
                  v-if="!closeOriginal"
                  type="button"
                  class="combo-remove-btn"
                  :aria-label="'移除 ' + leg.label"
                  @click="remove(index)"
                >
                  移除
                </button>
              </li>
            </ol>

            <div v-if="legs.length === 1 && !closeOriginal" class="combo-more-leg-tip">
              <span>还需要再添加至少 <strong>1 条腿</strong> 才能构成串关组合</span>
              <div class="combo-inline-jumps">
                <RouterLink to="/sports/football">去选足球</RouterLink>
                <span>·</span>
                <RouterLink to="/sports/nba">去选 NBA</RouterLink>
                <span>·</span>
                <RouterLink to="/quick-combo">去快速组合</RouterLink>
              </div>
            </div>
          </div>

          <!-- 右侧：资金与参数表单区 -->
          <div class="combo-order-pane">
            <div class="combo-pane-head">
              <span class="combo-section-eyebrow">EXECUTION PARAMETERS</span>
              <h2>交易参数</h2>
            </div>

            <div class="combo-field">
              <label for="combo-wallet-select" class="combo-field-label">
                <span>交易钱包</span>
                <small v-if="selectedWallet" class="combo-addr-chip">{{ shortAddr(selectedWallet.wallet_address) }}</small>
              </label>
              <div class="combo-select-wrap">
                <select id="combo-wallet-select" v-model="wallet" :disabled="!!closeOriginal">
                  <option v-for="w in wallets" :key="w.id" :value="w.id">
                    {{ w.label }} · {{ w.wallet_address }}
                  </option>
                </select>
              </div>
            </div>

            <div class="combo-field">
              <label for="combo-direction-select" class="combo-field-label">
                <span>方向</span>
                <small class="combo-mode-hint">{{ direction === 'BUY' ? '建仓买入串关' : '卖出已有组合份额' }}</small>
              </label>
              <div class="combo-direction-group">
                <div class="combo-segmented" role="group" aria-label="买卖方向快捷切换">
                  <button
                    type="button"
                    class="seg-btn"
                    :class="{ 'is-active is-buy': direction === 'BUY' }"
                    :disabled="!!closeOriginal"
                    @click="direction = 'BUY'"
                  >
                    买入组合
                  </button>
                  <button
                    type="button"
                    class="seg-btn"
                    :class="{ 'is-active is-sell': direction === 'SELL' }"
                    :disabled="!!closeOriginal"
                    @click="direction = 'SELL'"
                  >
                    卖出份额
                  </button>
                </div>
                <select id="combo-direction-select" v-model="direction" class="sr-only" :disabled="!!closeOriginal">
                  <option value="BUY">买入</option>
                  <option value="SELL">卖出</option>
                </select>
              </div>
            </div>

            <div class="combo-field">
              <label for="combo-quantity-input" class="combo-field-label">
                <span>{{ direction === 'BUY' ? '最高预算（含费用）' : '出售份额' }}</span>
              </label>
              <div class="combo-amount-box">
                <input
                  id="combo-quantity-input"
                  v-model="quantity"
                  inputmode="decimal"
                  :placeholder="direction === 'BUY' ? '输入最高投入金额，例如 10' : '输入出售组合份额'"
                  @input="quantityTouched = true"
                >
                <span class="combo-amount-unit">{{ direction === 'BUY' ? 'pUSD' : '份' }}</span>
              </div>
            </div>

            <div
              v-if="direction === 'BUY' && (comboLimits?.order_limit_percent || comboLimits?.remaining_daily_usd != null)"
              class="combo-limits-box"
            >
              <p v-if="comboLimits?.order_limit_percent">
                单笔建议金额按可用余额的 <strong>{{ comboLimits.order_limit_percent }}%</strong> 计算，最低按
                <strong>{{ comboLimits.order_limit_floor_usd }} pUSD</strong> 计算（仅用于自动计算，不限制下单金额）。
              </p>
              <p v-if="comboLimits?.remaining_daily_usd != null" class="combo-daily-left">
                <span>{{ comboLimits.period_label ? `本时段（${comboLimits.period_label}）买入剩额` : '今日买入剩额' }}</span>
                <strong>{{ trimDecimal(comboLimits.remaining_daily_usd) }} pUSD</strong>
              </p>
            </div>

            <div v-if="closeInfo" class="combo-close-summary">
              <div class="close-metrics-row">
                <div>
                  <span>候选可卖份额</span>
                  <strong>{{ closeInfo.candidate_shares }}</strong>
                </div>
                <div>
                  <span>钱包当前份额</span>
                  <strong>{{ closeInfo.wallet_shares ?? '未知（报价后核验）' }}</strong>
                </div>
                <div>
                  <span>已平仓</span>
                  <strong>{{ closeInfo.previously_closed_shares }}</strong>
                </div>
                <div>
                  <span>合约授权</span>
                  <strong>{{
                    closeInfo.approved === true ? '已授权' : closeInfo.approved === false ? '未授权' : '待核验'
                  }}</strong>
                </div>
              </div>
              <p class="close-notice-line">{{ closeInfo.notice }}</p>
              <p class="close-rule-line">卖出按当前市场报价一次成交；提交前会核验钱包余额和授权。</p>
            </div>

            <p class="combo-exec-hint">
              点击下方按钮将立即向官方 RFQ 网关询价并自动签名提交，不设二次确认弹窗。
            </p>
          </div>
        </div>

        <!-- 底部提交按钮与紧随其后的状态反馈 / 待核对提醒（箭头由 CSS ::after 渲染，确保按钮纯文本精确匹配） -->
        <button type="button" class="combo-cta-button" :disabled="!canSubmit" @click="place">{{ closeOriginal ? '按当前市价直接平仓' : '按当前市价直接下单' }}</button>

        <p v-if="busy" role="status" class="combo-submit-status is-busy">正在按当前市价提交，请勿重复点击…</p>
        <p v-else-if="message" role="status" class="combo-submit-status" :class="statusTone">{{ message }}</p>

        <div v-if="pending" class="combo-pending-block" role="alert">
          <p>上次下单结果未确认，本次未发送新请求。请先用原请求标识查询。</p>
          <div class="combo-pending-actions">
            <button type="button" class="combo-outline-btn" :disabled="lookupBusy || busy" @click="lookup">查询原请求</button>
          </div>
          <label class="combo-check-label">
            <input v-model="ack" type="checkbox">
            <span>我已独立核实外部状态，理解重复下单风险</span>
          </label>
          <button type="button" class="combo-danger-btn" :disabled="!ack" @click="clearPending">清除本机待查记录</button>
        </div>
      </section>

      <section class="welcome-card combo-history-section" aria-label="组合历史记录">
        <div class="combo-history-head">
          <div>
            <span class="combo-section-eyebrow">RFQ LEDGER</span>
            <h2>组合记录 <small v-if="items.length">{{ items.length }}</small></h2>
          </div>
          <button type="button" class="combo-refresh-btn" :disabled="refreshingRecords" @click="load()">刷新状态</button>
        </div>

        <p v-if="recordsMessage" role="status" class="combo-records-toast">{{ recordsMessage }}</p>

        <div v-if="!items.length" class="combo-empty-records">
          <p>暂无组合记录。</p>
          <span>提交串关订单后，报价明细、链上成交哈希与外部对账状态都会汇总在这里。</span>
        </div>

        <div v-else class="combo-records-stack">
          <article v-for="row in items" :key="row.id" :id="'combo-' + row.id" class="combo-record">
            <header class="combo-record-head">
              <div class="combo-record-title">
                <span class="state-pill" :class="'state-' + row.state">{{ stateName(row.state) }}</span>
                <span class="combo-side-tag" :class="row.direction === 'BUY' ? 'is-buy' : 'is-sell'">
                  {{ row.direction === 'BUY' ? '买入' : '卖出' }}
                </span>
                <span class="combo-leg-count">{{ (row.legs || []).length }} 条腿</span>
              </div>
              <time class="combo-record-time">
                {{ row.created_at ? '下单时间：' + formatDateTimeSeconds(row.created_at) + ' UTC+8' : '下单时间未知' }}
              </time>
            </header>

            <p class="combo-record-meta">
              <span>数量 <strong>{{ trim(row.quantity) }}</strong></span>
              <span class="meta-dot">·</span>
              <span>钱包 <code class="id-text" :title="row.wallet_address">{{ row.wallet_address }}</code></span>
            </p>

            <ol v-if="(row.legs || []).length" class="combo-leg-list">
              <li v-for="(leg, index) in row.legs || []" :key="leg.outcome_id" class="combo-leg">
                <span class="combo-leg-no">{{ Number(index) + 1 }}</span>
                <div class="combo-leg-body">
                  <strong>{{ leg.home }} 对 {{ leg.away }}</strong>
                  <span>{{ leg.market_question }} · <b class="leg-pick-pill">{{ leg.outcome_label }}</b></span>
                  <small>{{ leg.starts_at ? formatDateTimeSeconds(leg.starts_at) + ' UTC+8' : '开赛时间未知' }}</small>
                </div>
              </li>
            </ol>

            <dl v-if="row.buy_summary && row.direction === 'BUY'" class="combo-record-facts">
              <div>
                <dt>组合份额</dt>
                <dd>{{ row.buy_summary.size ?? '未知' }}</dd>
              </div>
              <div>
                <dt>每份价格</dt>
                <dd>{{ row.buy_summary.price ?? '未知' }}</dd>
              </div>
              <div>
                <dt>{{ row.buy_summary.estimated ? '买入金额（约）' : '买入金额' }}</dt>
                <dd>{{ row.buy_summary.cost ?? '未知' }}</dd>
              </div>
            </dl>
            <dl v-else-if="row.quote" class="combo-record-facts">
              <div>
                <dt>组合报价</dt>
                <dd>{{ trim(row.quote.price) }}</dd>
              </div>
              <div>
                <dt>实际需求</dt>
                <dd>{{ trim(row.quote.total_required) }}</dd>
              </div>
              <div>
                <dt>{{ row.direction === 'BUY' ? '预计组合份额' : '扣费后收入' }}</dt>
                <dd>{{ row.quote.net_receive != null ? trim(row.quote.net_receive) : '未知' }}</dd>
              </div>
            </dl>

            <p v-if="row.error_text || row.error_code" class="combo-record-note is-error">
              {{ row.error_text || row.error_code }}
            </p>
            <p v-if="row.state === 'quoted'" class="combo-record-note">旧流程的待确认报价，不再提供接受入口。</p>
            <p v-if="row.state === 'unknown'" class="combo-record-warn">结果未知；请勿重复操作。</p>

            <footer class="combo-record-foot">
              <div class="combo-rfq-group">
                <span class="combo-rfq">RFQ：{{ row.external_rfq_id || '未知' }}</span>
                <span v-if="row.fill && row.fill.state === 'confirmed' && row.fill.tx_hash" class="combo-rfq">
                  成交 tx：{{ row.fill.tx_hash }}
                </span>
              </div>
              <div class="combo-record-actions">
                <button
                  v-if="row.state === 'executing' || row.state === 'unknown'"
                  type="button"
                  class="combo-action-link"
                  :disabled="reconcileBusy === row.id"
                  @click="reconcileCombo(row.id)"
                >
                  重新核对外部状态
                </button>
                <button
                  v-if="deletable(row)"
                  type="button"
                  class="combo-action-link is-subtle-danger"
                  @click="askDelete(row.id)"
                >
                  确认 Polymarket 无此订单并删除
                </button>
              </div>
            </footer>

            <div v-if="deleteTarget === row.id" class="combo-pending-block combo-delete-confirm" role="alert">
              <p>删除只清除本系统记录，不涉及链上资产。请先在 Polymarket 核对确实不存在该订单与持仓。</p>
              <label class="combo-check-label">
                <input v-model="deleteAck" type="checkbox">
                <span>我已到 Polymarket 核对，确认无此订单、无持仓</span>
              </label>
              <div class="combo-confirm-btns">
                <button type="button" class="combo-danger-btn" :disabled="!deleteAck || deleteBusy === row.id" @click="confirmDelete(row.id)">
                  确认删除
                </button>
                <button type="button" class="combo-outline-btn" @click="askDelete(row.id)">取消</button>
              </div>
            </div>
          </article>
        </div>

        <div v-if="nextCursor" class="combo-more-wrap">
          <button type="button" class="combo-outline-btn" :disabled="refreshingRecords" @click="load(true)">
            加载更多
          </button>
        </div>
      </section>
    </main>
  </div>
</template>
