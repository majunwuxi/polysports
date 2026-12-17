<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import OrderEntry from '../views/OrderEntry.vue'
import { api } from '../api'
import { session } from '../auth'
import { formatDateTime, formatDateTimeSeconds } from '../utils/format'
import { gameStatusName, orderStateName, resultBadge } from '../utils/labels'
import { matchOption, matchTeamName } from '../utils/matchOption'
import { notifyComboDraftChanged } from '../utils/comboDraft'
import ComboBuyMetrics from './ComboBuyMetrics.vue'
import WalletComboActivity from './WalletComboActivity.vue'
import WalletSingleMetrics from './WalletSingleMetrics.vue'

type Team = {
  id: string
  source_name: string
  name_zh: string | null
  translation_status: string
  name_zh_source?: string | null
  logo_url: string | null
}
type DraftLeg = { market_link_id: string; outcome_id: string; label: string; reference_price?: string | null }

const props = withDefaults(
  defineProps<{
    sport: string
    comboDraftCount?: number
  }>(),
  { comboDraftCount: 0 },
)

const emit = defineEmits<{
  'open-draft': []
  'combo-draft-updated': [legs: DraftLeg[]]
  'team-updated': [payload: { teamId: string; name_zh: string | null; name_zh_source: string | null }]
  'binding-confirmed': []
  closed: []
}>()

const COMBO_KEY = 'polysports_combo_legs'

const detail = ref<Record<string, any> | null>(null)
const detailDialog = ref<HTMLDialogElement | null>(null)
const liveData = ref<any>(null)
const liveError = ref('')
const liveLoading = ref(false)
const binding = ref<any>(null)
const detailBindingBusy = ref(false)
const mappingBusy = ref(false)
const message = ref('')

const matchSingle = ref<any[]>([])
const matchCombo = ref<any[]>([])
const singleCursor = ref<string | null>(null)
const comboCursor = ref<string | null>(null)
const singleError = ref('')
const comboError = ref('')
const singleLoading = ref(false)
const comboLoading = ref(false)

const orderDialog = ref<HTMLDialogElement | null>(null)
const orderSelection = ref<{ link: string; outcome: string; reference?: string; marketUrl?: string } | null>(null)

const teamDialog = ref<HTMLDialogElement | null>(null)
const editor = ref<Team | null>(null)
const chinese = ref('')
const alias = ref('')
const savingTeam = ref(false)
const teamError = ref('')

let detailRequest = 0

const activeSport = () => String(detail.value?.sport || props.sport)
const name = (team: Team) => team.name_zh || team.source_name
const scoreLabel = (game: any) =>
  game.status === 'finished' ? '全场比分' : game.status === 'live' ? '当前比分' : '比分'

const totalLine = (market: any) => {
  const text = String(market.group || market.question || '')
  const match = text.match(/-?\d+(?:\.\d+)?/)
  return match ? Number.parseFloat(match[0]) : null
}
const compareTotals = (a: any, b: any) => {
  const left = totalLine(a)
  const right = totalLine(b)
  if (left === null && right === null) return String(a.id).localeCompare(String(b.id))
  if (left === null) return 1
  if (right === null) return -1
  return left - right || String(a.id).localeCompare(String(b.id))
}
const marketGroups = computed(() => {
  const defs = [
    { type: 'moneyline', football: '全场胜平负', nba: '胜负' },
    { type: 'totals', football: '全场总进球大小', nba: '总分大小' },
  ]
  return defs.map(def => ({
    ...def,
    label: activeSport() === 'football' ? def.football : def.nba,
    events: (liveData.value?.events || [])
      .map((event: any) => {
        const markets = event.markets.filter((market: any) => market.type === def.type)
        if (def.type === 'totals') markets.sort(compareTotals)
        return { ...event, markets }
      })
      .filter((event: any) => event.markets.length),
  }))
})

const comboPrompt = computed(() => message.value === '已加入组合，可继续选择其他比赛，或打开')
const openGameId = computed<string | null>(() => detail.value?.id ?? null)
const isOpen = computed(() => detail.value !== null)

function closeOrder() {
  orderDialog.value?.close()
  orderSelection.value = null
}

function closeTeamEditor() {
  teamDialog.value?.close()
  editor.value = null
  chinese.value = ''
  alias.value = ''
  teamError.value = ''
}

function close() {
  const wasOpen = detail.value !== null
  detailRequest++
  closeTeamEditor()
  closeOrder()
  detailDialog.value?.close()
  detail.value = null
  liveData.value = null
  binding.value = null
  matchSingle.value = []
  matchCombo.value = []
  message.value = ''
  if (wasOpen) emit('closed')
}

async function loadMatchOrders(kind: 'single' | 'combo', gameId: string, request: number, append = false) {
  const values = kind === 'single' ? matchSingle : matchCombo
  const cursor = kind === 'single' ? singleCursor : comboCursor
  const error = kind === 'single' ? singleError : comboError
  const busy = kind === 'single' ? singleLoading : comboLoading
  busy.value = true
  error.value = ''
  try {
    const query = new URLSearchParams({ game_id: gameId, limit: '20' })
    if (kind === 'combo') query.set('state', 'confirmed')
    if (append && cursor.value) query.set('cursor', cursor.value)
    const result = await api((kind === 'single' ? '/trade-intents?' : '/combo-rfqs?') + query)
    if (request !== detailRequest) return
    if (!Array.isArray(result.items)) throw new Error('invalid response')
    const rows =
      kind === 'combo'
        ? result.items.filter(
            (item: any) =>
              item.state === 'confirmed' &&
              Array.isArray(item.legs) &&
              item.legs.some((leg: any) => leg.game_id === gameId),
          )
        : result.items
    if (kind === 'combo' && rows.length !== result.items.length) {
      error.value = '组合记录与当前赛事不一致，已隐藏不匹配的记录；请确认后端已更新并重启。'
    }
    values.value = append ? [...values.value, ...rows] : rows
    cursor.value = result.next_cursor || null
  } catch {
    if (request === detailRequest) error.value = kind === 'single' ? '单场订单加载失败。' : '组合订单加载失败。'
  } finally {
    if (request === detailRequest) busy.value = false
  }
}

async function open(game: Record<string, any>) {
  const request = ++detailRequest
  detail.value = { home_score: null, away_score: null, ...game, recent_revisions: [] }
  liveData.value = null
  liveError.value = ''
  liveLoading.value = true
  message.value = ''
  matchSingle.value = []
  matchCombo.value = []
  singleCursor.value = null
  comboCursor.value = null
  singleError.value = ''
  comboError.value = ''
  singleLoading.value = true
  comboLoading.value = true
  await nextTick()
  if (request !== detailRequest) return
  if (detailDialog.value && !detailDialog.value.open) detailDialog.value.showModal()
  void loadMatchOrders('single', game.id, request)
  void loadMatchOrders('combo', game.id, request)
  const [info, live, bindingResult] = await Promise.allSettled([
    api('/games/' + game.id),
    api('/games/' + game.id + '/live-markets'),
    api('/games/' + game.id + '/result-binding'),
  ])
  if (request !== detailRequest) return
  if (info.status === 'fulfilled' && info.value) detail.value = { ...detail.value, ...info.value }
  else message.value = '赛事详情加载失败。'
  if (live.status === 'fulfilled') liveData.value = live.value
  else liveError.value = live.reason instanceof Error ? live.reason.message : '市场查询失败，请稍后重试。'
  binding.value = bindingResult.status === 'fulfilled' ? bindingResult.value : null
  liveLoading.value = false
}

async function silentRefresh() {
  if (!detail.value || mappingBusy.value || orderSelection.value || editor.value || liveLoading.value) return
  const gameId = detail.value.id
  const request = detailRequest
  const [info, live, bindingResult] = await Promise.allSettled([
    api('/games/' + gameId),
    api('/games/' + gameId + '/live-markets'),
    api('/games/' + gameId + '/result-binding'),
  ])
  if (request !== detailRequest || detail.value?.id !== gameId) return
  if (info.status === 'fulfilled' && info.value) detail.value = { ...detail.value, ...info.value }
  if (live.status === 'fulfilled' && live.value) {
    liveData.value = live.value
    liveError.value = ''
  }
  if (bindingResult.status === 'fulfilled') binding.value = bindingResult.value
}

async function confirmBinding(id: string) {
  if (!detail.value || detailBindingBusy.value) return
  detailBindingBusy.value = true
  try {
    binding.value = await api('/games/' + detail.value.id + '/result-binding/confirm', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf },
      body: JSON.stringify({ fixture_id: id }),
    })
    emit('binding-confirmed')
    message.value = '已确认赛果来源，将按计划查询。'
  } catch (e) {
    message.value = e instanceof Error ? e.message : '绑定失败'
  } finally {
    detailBindingBusy.value = false
  }
}

async function retryBinding() {
  if (!detail.value || detailBindingBusy.value) return
  detailBindingBusy.value = true
  try {
    binding.value = await api('/games/' + detail.value.id + '/result-binding/retry', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf },
      body: '{}',
    })
    emit('binding-confirmed')
    if (binding.value?.state === 'bound') message.value = '已自动绑定赛果来源。'
    else if (binding.value?.state === 'needs_review') message.value = '已匹配到候选赛程，请核对后确认绑定。'
    else message.value = '暂未找到匹配赛程，稍后可再次查询。'
  } catch (e) {
    message.value = e instanceof Error ? e.message : '立即匹配失败'
  } finally {
    detailBindingBusy.value = false
  }
}

async function selectOutcome(event: any, market: any, outcome: any, index: string | number) {
  if (!detail.value || mappingBusy.value) return
  const selectionRequest = detailRequest
  mappingBusy.value = true
  message.value = '正在核验市场和选项…'
  try {
    const data = await api('/games/' + detail.value.id + '/prepare-selection', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf },
      body: JSON.stringify({
        event_id: event.id,
        market_id: market.id,
        outcome_index: Number(index),
        outcome_label: outcome.label,
      }),
    })
    if (selectionRequest !== detailRequest) return
    message.value = ''
    orderSelection.value = {
      link: data.market_link_id,
      outcome: data.outcome_id,
      reference: outcome.price == null ? undefined : String(outcome.price),
      marketUrl: event.slug ? 'https://polymarket.com/event/' + encodeURIComponent(event.slug) : undefined,
    }
    await nextTick()
    if (orderSelection.value && !orderDialog.value?.open) orderDialog.value?.showModal()
  } catch (e) {
    if (selectionRequest === detailRequest) {
      message.value = e instanceof Error ? e.message : '市场核验失败，请刷新后重试。'
    }
  } finally {
    mappingBusy.value = false
  }
}

async function addComboOutcome(event: any, market: any, outcome: any, index: string | number) {
  if (!detail.value || mappingBusy.value) return
  const selectionRequest = detailRequest
  const game = detail.value
  mappingBusy.value = true
  message.value = '正在检查组合市场…'
  try {
    const chosen = await api('/games/' + game.id + '/prepare-selection', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf },
      body: JSON.stringify({
        event_id: event.id,
        market_id: market.id,
        outcome_index: Number(index),
        outcome_label: outcome.label,
      }),
    })
    await api('/combo-legs/' + chosen.market_link_id + '/' + chosen.outcome_id)
    if (selectionRequest !== detailRequest) return
    const legs = JSON.parse(localStorage.getItem(COMBO_KEY) || '[]')
    if (!Array.isArray(legs)) throw new Error('组合单数据无法读取，请先清理组合单。')
    if (legs.some((leg: any) => leg.market_link_id === chosen.market_link_id)) {
      message.value = '该市场已有选项在组合单中，请先移除原选项。'
      return
    }
    legs.push({
      ...chosen,
      label:
        name(game.home_team) +
        ' 对 ' +
        name(game.away_team) +
        ' · ' +
        (market.group || market.question || '市场') +
        ' · ' +
        outcome.label,
      reference_price: outcome.price ?? null,
    })
    localStorage.setItem(COMBO_KEY, JSON.stringify(legs))
    notifyComboDraftChanged()
    emit('combo-draft-updated', legs)
    message.value = '已加入组合，可继续选择其他比赛，或打开'
  } catch (e) {
    message.value = e instanceof Error ? e.message : '无法验证组合市场，请稍后重试。'
  } finally {
    mappingBusy.value = false
  }
}

function editFromDetail(team: Team) {
  editor.value = team
  chinese.value = team.name_zh || ''
  alias.value = ''
  teamError.value = ''
  void nextTick().then(() => {
    if (teamDialog.value && !teamDialog.value.open) teamDialog.value.showModal()
  })
}

async function saveTeam() {
  if (!editor.value || savingTeam.value) return
  savingTeam.value = true
  teamError.value = ''
  try {
    const updated = await api('/teams/' + editor.value.id, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf },
      body: JSON.stringify({
        name_zh: chinese.value.trim() || null,
        translation_status: chinese.value.trim() ? 'verified' : 'missing',
      }),
    })
    if (alias.value.trim()) {
      await api('/teams/' + editor.value.id + '/aliases', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf },
        body: JSON.stringify({ alias: alias.value.trim(), language: 'zh-CN', verified: true }),
      })
    }
    const nextZh = updated?.name_zh ?? (chinese.value.trim() || null)
    const nextSource = chinese.value.trim() ? 'manual' : null
    const patch = (team: Team) => ({ ...team, name_zh: nextZh, name_zh_source: nextSource })
    if (detail.value) {
      if (detail.value.home_team?.id === editor.value.id) detail.value = { ...detail.value, home_team: patch(detail.value.home_team) }
      if (detail.value.away_team?.id === editor.value.id) detail.value = { ...detail.value, away_team: patch(detail.value.away_team) }
    }
    emit('team-updated', { teamId: editor.value.id, name_zh: nextZh, name_zh_source: nextSource })
    message.value = '球队中文名已保存。'
    closeTeamEditor()
  } catch {
    teamError.value = '球队资料保存失败，译名可能已保存；请刷新后核对。'
  } finally {
    savingTeam.value = false
  }
}

defineExpose({ open, close, silentRefresh, openGameId, isOpen })
</script>

<template>
  <dialog ref="detailDialog" class="game-dialog" aria-labelledby="game-dialog-title" @close="close">
    <div v-if="detail" class="dialog-content">
      <div class="detail-sticky">
        <header class="dialog-heading">
          <div>
            <p class="eyebrow">MATCH CENTRE <span> / </span> UTC+8</p>
            <h2 id="game-dialog-title">赛事详情</h2>
          </div>
          <button class="dialog-close" autofocus aria-label="关闭详情" @click="close">×</button>
        </header>
        <button v-if="comboDraftCount" type="button" class="text-button" @click="close(); emit('open-draft')">
          查看已选 {{ comboDraftCount }} 腿
        </button>
        <p v-if="message" role="status" class="form-message">
          {{ message }}<RouterLink v-if="comboPrompt" to="/combos" @click="close">组合交易</RouterLink><template v-if="comboPrompt">。</template>
        </p>
        <section class="match-summary" aria-label="比赛信息">
          <div class="summary-meta">
            <span>{{ detail.league?.name || (activeSport() === 'nba' ? 'NBA' : '足球') }}</span>
            <span>·</span>
            <span>{{ detail.starts_at ? formatDateTime(detail.starts_at) + ' UTC+8' : '开赛时间未知' }}</span>
            <span class="summary-status">{{ gameStatusName(detail.status) }}</span>
          </div>
          <div v-if="detail.home_team && detail.away_team" class="summary-teams">
            <div class="summary-team">
              <img v-if="detail.home_team.logo_url" :src="detail.home_team.logo_url" alt="" />
              <span v-else class="summary-logo">主</span>
              <div>
                <small>主队</small>
                <strong>{{ name(detail.home_team) }}</strong>
                <small v-if="detail.home_team.name_zh" class="summary-source-name">{{ detail.home_team.source_name }}</small>
                <button class="text-button team-maintain" @click="editFromDetail(detail.home_team)">维护名称</button>
              </div>
            </div>
            <div
              v-if="detail.home_score !== null && detail.away_score !== null"
              class="game-scoreboard summary-scoreboard"
              :aria-label="`${scoreLabel(detail)}：${name(detail.home_team)} ${detail.home_score} 比 ${detail.away_score} ${name(detail.away_team)}`"
            >
              <span class="game-score-label">{{ scoreLabel(detail) }}</span>
              <div class="game-score-line">
                <strong :class="detail.home_score > detail.away_score ? 'score-winner' : detail.home_score < detail.away_score ? 'score-loser' : ''">
                  {{ detail.home_score }}
                </strong>
                <span class="game-score-sep">:</span>
                <strong :class="detail.away_score > detail.home_score ? 'score-winner' : detail.away_score < detail.home_score ? 'score-loser' : ''">
                  {{ detail.away_score }}
                </strong>
              </div>
            </div>
            <span v-else class="summary-versus">VS</span>
            <div class="summary-team away">
              <div>
                <small>客队</small>
                <strong>{{ name(detail.away_team) }}</strong>
                <small v-if="detail.away_team.name_zh" class="summary-source-name">{{ detail.away_team.source_name }}</small>
                <button class="text-button team-maintain" @click="editFromDetail(detail.away_team)">维护名称</button>
              </div>
              <img v-if="detail.away_team.logo_url" :src="detail.away_team.logo_url" alt="" />
              <span v-else class="summary-logo">客</span>
            </div>
          </div>
          <div class="summary-foot">
            <span>来源：{{ detail.provider }} · 来源 ID：{{ detail.external_id }}</span>
            <span v-if="detail.result_binding_state === 'bound'">
              赛果首次检测：{{
                detail.result_detected_at
                  ? formatDateTimeSeconds(detail.result_detected_at) + ' UTC+8'
                  : detail.watch?.next_due_at
                    ? '排期 ' + formatDateTime(detail.watch.next_due_at) + ' UTC+8'
                    : '尚未检测'
              }}
            </span>
            <span>最近同步：{{ detail.last_synced_at ? formatDateTime(detail.last_synced_at) + ' UTC+8' : '未知' }}</span>
          </div>
        </section>
      </div>
      <section class="welcome-card detail match-orders" aria-label="本场订单明细">
        <h3>本场订单</h3>
        <p v-if="singleLoading || comboLoading">正在加载订单…</p>
        <WalletComboActivity :key="detail.id" :game-id="detail.id" :match="detail" />
        <p v-if="singleError" role="alert">
          {{ singleError }} <button class="text-button" @click="loadMatchOrders('single', detail.id, detailRequest)">重试</button>
        </p>
        <p v-if="comboError" role="alert">
          {{ comboError }} <button class="text-button" @click="loadMatchOrders('combo', detail.id, detailRequest)">重试</button>
        </p>
        <p v-if="!singleLoading && !comboLoading && !singleError && !comboError && !matchSingle.length && !matchCombo.length">
          暂无其他本场订单。
        </p>
        <article
          v-for="order in matchSingle"
          :key="order.id"
          class="match-order-card"
          :class="{ 'external-order-card': order.source === 'external' }"
        >
          <strong>
            单场{{ order.side === 'BUY' ? '买入' : '卖出' }} · {{ orderStateName(order.state) }}
            <span v-if="resultBadge(order.result_won)" class="result-badge" :class="resultBadge(order.result_won)?.cls">
              {{ resultBadge(order.result_won)?.text }}
            </span>
            <span v-if="order.source === 'external'" class="external-order-source">钱包导入</span>
          </strong>
          <WalletSingleMetrics v-if="order.source === 'external'" :order="order" />
          <p>{{ matchOption(order.market_question, order.outcome_label, detail) }}</p>
          <p v-if="order.source !== 'external'">
            限价 {{ order.limit_price }} · 份额 {{ order.size }} · 已成交 {{ order.matched_size ?? '未知' }}
          </p>
          <p>创建时间：{{ formatDateTime(order.created_at) }} UTC+8</p>
          <p v-if="order.source === 'external' && order.first_poll_at">
            赛果首轮查询 {{ formatDateTime(order.first_poll_at) }} UTC+8
          </p>
          <RouterLink v-if="order.source === 'external'" class="text-button" :to="{ path: '/orders', hash: '#trade-' + order.id }">
            查看订单并核对赛果
          </RouterLink>
          <p>订单编号：{{ order.external_order_id || '尚未取得' }}</p>
        </article>
        <button v-if="singleCursor" class="text-button" :disabled="singleLoading" @click="loadMatchOrders('single', detail.id, detailRequest, true)">
          加载更多单场订单
        </button>
        <article v-for="combo in matchCombo" :key="combo.id" class="match-order-card">
          <strong>组合{{ combo.direction === 'BUY' ? '买入' : '卖出' }} · 已确认</strong>
          <p v-for="leg in combo.legs.filter((item: any) => item.game_id === detail?.id)" :key="leg.outcome_id">
            本场选项：{{ matchOption(leg.market_question, leg.outcome_label, detail) }}
            <span v-if="resultBadge(leg.result_won)" class="result-badge" :class="resultBadge(leg.result_won)?.cls">
              {{ resultBadge(leg.result_won)?.text }}
            </span>
          </p>
          <p
            v-for="leg in combo.legs.filter((item: any) => item.game_id !== detail?.id)"
            :key="leg.outcome_id"
            class="other-match-leg"
          >
            <span class="other-match-tag">其他场次</span>
            <template v-if="leg.home && leg.away">
              {{ matchTeamName(leg.home_source_name || leg.home, leg.home) }} 对
              {{ matchTeamName(leg.away_source_name || leg.away, leg.away) }} ·
            </template>
            {{
              matchOption(
                leg.market_question,
                leg.outcome_label,
                {
                  sport: leg.sport,
                  home_team: { source_name: leg.home_source_name || leg.home, name_zh: leg.home },
                  away_team: { source_name: leg.away_source_name || leg.away, name_zh: leg.away },
                },
                !(leg.home && leg.away),
              )
            }}
            <span v-if="leg.home_score != null && leg.away_score != null"> · {{ leg.home_score }} : {{ leg.away_score }}</span>
            <span v-if="resultBadge(leg.result_won)" class="result-badge" :class="resultBadge(leg.result_won)?.cls">
              {{ resultBadge(leg.result_won)?.text }}
            </span>
          </p>
          <ComboBuyMetrics v-if="combo.direction === 'BUY'" :summary="combo.buy_summary" />
          <p v-else>委托卖出份额：{{ String(combo.quantity ?? '').replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '') || '待核实' }}</p>
          <p>创建时间：{{ formatDateTime(combo.created_at) }} UTC+8</p>
          <p>组合 RFQ：{{ combo.external_rfq_id || '未知' }}<span v-if="combo.tx_hash"> · 交易哈希：{{ combo.tx_hash }}</span></p>
        </article>
        <button v-if="comboCursor" class="text-button" :disabled="comboLoading" @click="loadMatchOrders('combo', detail.id, detailRequest, true)">
          加载更多组合订单
        </button>
        <RouterLink v-if="matchSingle.length || matchCombo.length" to="/orders">查看全部交易记录</RouterLink>
      </section>
      <section v-if="binding" class="welcome-card detail">
        <h3>外部赛果绑定</h3>
        <p>
          状态：{{ binding.state }} <span v-if="binding.error_code">· {{ binding.error_code }}</span>
          <button v-if="binding.state === 'pending'" type="button" class="text-button" :disabled="detailBindingBusy" @click="retryBinding">
            {{ detailBindingBusy ? '匹配中…' : '立即匹配' }}
          </button>
        </p>
        <p v-for="candidate in binding.candidates" :key="candidate.id">
          {{ candidate.home }} 对 {{ candidate.away }} · {{ formatDateTime(candidate.starts_at) }} UTC+8 ·
          {{ candidate.league || 'NBA' }}
          <button v-if="binding.state === 'needs_review'" class="text-button" :disabled="detailBindingBusy" @click="confirmBinding(candidate.id)">
            确认绑定
          </button>
        </p>
      </section>
      <aside v-if="detail.provider === 'polymarket'" class="bet-notice">
        <div>
          <strong>下单说明</strong>
          <p>点击选项可单场下单，或点击“＋组合”加入组合单；订单确认后开始匹配外部赛果。</p>
        </div>
        <span>接受不等于成交</span>
      </aside>
      <section class="market-panel" aria-label="Polymarket 市场信息">
        <div class="market-panel-heading">
          <div>
            <p class="eyebrow">POLYMARKET</p>
            <h3>市场信息</h3>
          </div>
          <span v-if="liveData" class="market-time">{{ formatDateTime(liveData.observed_at) }} UTC+8 更新</span>
        </div>
        <p class="market-caption">
          参考价格以查询时来源数据为准，不保证成交。<span v-if="liveData?.match_status === 'candidate'"> · 球队与时间匹配的候选，尚未确认。</span>
        </p>
        <p v-if="liveLoading" role="status" class="market-empty">正在查询市场…</p>
        <p v-else-if="liveError" role="alert" class="market-empty">{{ liveError }}</p>
        <template v-else-if="liveData">
          <p v-if="!liveData.events.length" class="market-empty">未发现可核对的 Polymarket 市场。</p>
          <section v-for="group in marketGroups" :key="group.type" class="classified-markets">
            <div class="market-category-heading">
              <h4>{{ group.label }}</h4>
              <span>{{ group.events.reduce((count: number, event: any) => count + event.markets.length, 0) }} 个市场</span>
            </div>
            <p v-if="!group.events.length" class="market-empty">暂无该类市场。</p>
            <article v-for="event in group.events" :key="event.id" class="market-group">
              <div class="market-group-heading">
                <strong>{{ event.title || '市场事件' }}</strong>
                <a
                  v-if="event.slug"
                  :href="'https://polymarket.com/event/' + encodeURIComponent(event.slug)"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  在 Polymarket 查看 ↗
                </a>
              </div>
              <div class="moneyline-grid">
                <div v-for="market in event.markets" :key="market.id" class="market-tile">
                  <h4>{{ market.group || market.question || '市场' }}</h4>
                  <p v-if="market.group && market.question" class="market-question">{{ market.question }}</p>
                  <span class="market-state">
                    {{
                      event.read_only
                        ? market.closed === false && market.accepting_orders === true
                          ? '仅支持组合'
                          : '仅供查看'
                        : market.closed === true
                          ? '已关闭'
                          : market.accepting_orders === true
                            ? '接收订单'
                            : market.accepting_orders === false
                              ? '暂不接单'
                              : '状态未知'
                    }}
                  </span>
                  <div v-if="market.outcomes.length" class="outcome-list">
                    <span v-for="(outcome, index) in market.outcomes" :key="index" class="outcome-choice">
                      <button
                        type="button"
                        class="outcome-button"
                        :disabled="
                          mappingBusy ||
                          event.read_only ||
                          detail.provider !== 'polymarket' ||
                          liveData?.match_status !== 'source_identity' ||
                          market.closed !== false ||
                          market.accepting_orders !== true
                        "
                        @click="selectOutcome(event, market, outcome, index)"
                      >
                        {{ outcome.label }} <b>{{ outcome.price === null ? '未知' : (Number(outcome.price) * 100).toFixed(1) + '%' }}</b>
                      </button>
                      <button
                        type="button"
                        class="combo-add"
                        :disabled="
                          mappingBusy ||
                          detail.provider !== 'polymarket' ||
                          liveData?.match_status !== 'source_identity' ||
                          market.closed !== false ||
                          market.accepting_orders !== true
                        "
                        :aria-label="'将' + outcome.label + '加入组合'"
                        @click="addComboOutcome(event, market, outcome, index)"
                      >
                        ＋组合
                      </button>
                    </span>
                  </div>
                  <p v-else>选项数据暂不可用。</p>
                </div>
              </div>
            </article>
          </section>
        </template>
      </section>
      <details class="match-history">
        <summary>赛事来源与变更记录</summary>
        <p v-if="detail.watch">
          关注状态：{{ detail.watch.state }}
          <span v-if="detail.watch.next_due_at"> · 下次查询：{{ formatDateTime(detail.watch.next_due_at) }} UTC+8</span>
        </p>
        <p v-if="!(detail.recent_revisions || []).length">暂无变更记录</p>
        <p v-for="(revision, index) in detail.recent_revisions" :key="index">
          {{ formatDateTime(revision.observed_at) }} · {{ revision.old_status }} → {{ revision.new_status }}
          <span v-if="revision.old_starts_at !== revision.new_starts_at"> · 时间已调整</span>
        </p>
      </details>
    </div>
  </dialog>
  <dialog ref="orderDialog" class="trade-drawer" aria-label="单场交易" @cancel.prevent="closeOrder" @close="orderSelection = null">
    <button type="button" class="dialog-close trade-drawer-close" aria-label="关闭单场交易" @click="closeOrder">×</button>
    <OrderEntry v-if="orderSelection" :selection="orderSelection" />
  </dialog>
  <dialog ref="teamDialog" class="team-dialog" aria-labelledby="team-dialog-title" @cancel.prevent="closeTeamEditor" @close="editor = null">
    <form v-if="editor" class="team-dialog-body" @submit.prevent="saveTeam">
      <header class="dialog-heading">
        <div>
          <p class="eyebrow">TEAM DIRECTORY</p>
          <h2 id="team-dialog-title">维护球队：{{ editor.name_zh || editor.source_name }}</h2>
        </div>
        <button type="button" class="dialog-close" aria-label="关闭球队维护" @click="closeTeamEditor">×</button>
      </header>
      <p class="team-dialog-source">来源名称：{{ editor.source_name }}</p>
      <label for="chinese">已确认中文名（留空表示待补充）</label>
      <input id="chinese" v-model="chinese" maxlength="200" autofocus />
      <label for="alias">中文别名（可选）</label>
      <input id="alias" v-model="alias" maxlength="200" />
      <p v-if="teamError" role="alert" class="form-message">{{ teamError }}</p>
      <div class="team-dialog-actions">
        <button type="button" class="text-button" :disabled="savingTeam" @click="closeTeamEditor">取消</button>
        <button type="submit" class="text-button" :disabled="savingTeam">{{ savingTeam ? '保存中…' : '保存' }}</button>
      </div>
    </form>
  </dialog>
</template>
