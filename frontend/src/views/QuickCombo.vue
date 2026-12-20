<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'
import { session } from '../auth'
import AppSidebar from '../components/AppSidebar.vue'
import AppTopbar from '../components/AppTopbar.vue'
import GameDetailDialog from '../components/GameDetailDialog.vue'
import { useSignOut } from '../composables/useSignOut'
import { formatDateTime, formatDateTimeSeconds } from '../utils/format'
import { addMinutesBeijing, defaultQuickComboWindow, parseBeijingInputValue } from '../utils/quickComboTime'
import { notifyComboDraftChanged } from '../utils/comboDraft'

defineOptions({ name: 'QuickCombo' })

type Sport = 'football' | 'nba'
type Team = {
  id: string
  source_name: string
  name_zh: string | null
  translation_status: string
  logo_url: string | null
}
type Outcome = { label: string; price: string | null; has_filled_order?: boolean }
type Market = {
  id: string
  question: string | null
  group: string | null
  type: string | null
  accepting_orders: boolean | null
  closed: boolean | null
  outcomes: Outcome[]
}
type LiveEvent = {
  id: string
  title: string | null
  slug: string | null
  markets: Market[]
}
type QuickComboGame = {
  id: string
  provider: string
  sport: Sport
  starts_at: string
  status: string
  home_team: Team
  away_team: Team
  league: { name: string } | null
  events: LiveEvent[]
}
type DraftLeg = { market_link_id: string; outcome_id: string; label: string; reference_price?: string | null }

const COMBO_KEY = 'polysports_combo_legs'
const REFRESH_MS = 60_000

function readComboDraft(): DraftLeg[] {
  try {
    const stored = JSON.parse(localStorage.getItem(COMBO_KEY) || '[]')
    return Array.isArray(stored) ? stored : []
  } catch {
    return []
  }
}

const initialWindow = defaultQuickComboWindow()
const sport = ref<Sport>('football')
const startInput = ref(initialWindow.start)
const endInput = ref(initialWindow.end)
const games = ref<QuickComboGame[]>([])
const observedAt = ref('')
const failedCount = ref(0)
const loading = ref(false)
const mappingBusy = ref(false)
const message = ref('')
const validationError = ref('')
const menuOpen = ref(false)

const comboDraft = ref<DraftLeg[]>(readComboDraft())
const draftOpen = ref(false)
const draftIssues = ref<Record<string, string>>({})
const detailModal = ref<InstanceType<typeof GameDetailDialog> | null>(null)
let draftCheck = 0

const signOut = useSignOut(message)
const comboPrompt = computed(() => message.value === '已加入组合，可继续选择其他比赛，或打开')

const teamName = (team: Team) => team.name_zh || team.source_name

const teamEnglishName = (team: Team) => {
  const en = team.source_name?.trim() || ''
  const zh = team.name_zh?.trim() || ''
  if (!en || !zh || en === zh) return ''
  return en
}

const totalLine = (market: Market) => {
  const text = String(market.group || market.question || '')
  const match = text.match(/-?\d+(?:\.\d+)?/)
  return match ? Number.parseFloat(match[0]) : null
}

const compareTotals = (a: { market: Market }, b: { market: Market }) => {
  const left = totalLine(a.market)
  const right = totalLine(b.market)
  if (left === null && right === null) return String(a.market.id).localeCompare(String(b.market.id))
  if (left === null) return 1
  if (right === null) return -1
  return left - right || String(a.market.id).localeCompare(String(b.market.id))
}

const SPREAD_QUESTION_RE =
  /^(?:spread|handicap)\s*[:：-]\s*(.+?)\s*(?:\(\s*([+-]\d+(?:\.\d+)?)\s*\)|([+-]\d+(?:\.\d+)?))$/i

const formatSignedLine = (line: number) => (line > 0 ? `+${line}` : `${line === 0 ? 0 : line}`)

const marketTitle = (market: Market) => {
  if (market.type === 'spreads') {
    return market.question || market.group || '市场'
  }
  return market.group || market.question || '市场'
}

const normalizeTeamText = (value: string) =>
  value
    .normalize('NFKC')
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, ' ')
    .trim()

const outcomeDisplayLabel = (market: Market, outcome: Outcome) => {
  const raw = outcome.label.trim()
  if (market.type !== 'spreads' || market.outcomes.length !== 2 || /[+-]\d+(?:\.\d+)?$/.test(raw)) {
    return outcome.label
  }
  const title = marketTitle(market)
  const match = SPREAD_QUESTION_RE.exec(title.trim())
  if (!match) return outcome.label
  const line = Number.parseFloat(match[2] || match[3])
  if (!Number.isFinite(line)) return outcome.label
  const spreadTeam = normalizeTeamText(match[1])
  if (!spreadTeam) return outcome.label

  const normalizedOutcomes = market.outcomes.map(item => normalizeTeamText(item.label))
  if (normalizedOutcomes[0] === normalizedOutcomes[1]) return outcome.label
  let favoriteIdx = normalizedOutcomes.findIndex(name => name === spreadTeam)
  if (favoriteIdx === -1) {
    const partialMatches = normalizedOutcomes
      .map((name, idx) => ({ name, idx }))
      .filter(({ name }) => name && (spreadTeam.includes(name) || name.includes(spreadTeam)))
    if (partialMatches.length === 1) favoriteIdx = partialMatches[0].idx
  }
  if (favoriteIdx === -1) return outcome.label

  const currentNorm = normalizeTeamText(outcome.label)
  const isFavorite = currentNorm === normalizedOutcomes[favoriteIdx]
  const applied = isFavorite ? line : -line
  return `${outcome.label} ${formatSignedLine(applied)}`
}

const spreadSortKey = (market: Market) => {
  const primaryText = String(marketTitle(market) || '')
  const primaryMatch = primaryText.match(/-?\d+(?:\.\d+)?/)
  const fallbackText = String(market.outcomes?.[0]?.label || '')
  const match = primaryMatch || fallbackText.match(/-?\d+(?:\.\d+)?/)
  const sourceText = primaryMatch ? primaryText : fallbackText
  if (!match || match.index === undefined) {
    return { hasLine: false, prefix: '', absLine: Number.POSITIVE_INFINITY, line: Number.POSITIVE_INFINITY }
  }
  const line = Number.parseFloat(match[0])
  const prefix = sourceText.slice(0, match.index).replace(/[:()\s]+$/g, '').trim().toLowerCase()
  return { hasLine: true, prefix, absLine: Math.abs(line), line }
}

const compareSpreads = (a: { market: Market }, b: { market: Market }) => {
  const left = spreadSortKey(a.market)
  const right = spreadSortKey(b.market)
  if (left.hasLine !== right.hasLine) return left.hasLine ? -1 : 1
  if (left.prefix !== right.prefix) return left.prefix.localeCompare(right.prefix)
  if (left.absLine !== right.absLine) return left.absLine - right.absLine
  if (left.line !== right.line) return left.line - right.line
  return String(a.market.id).localeCompare(String(b.market.id))
}

function marketGroupsForGame(game: QuickComboGame) {
  const defs =
    game.sport === 'football'
      ? [
          { type: 'moneyline', label: '胜平负' },
          { type: 'spreads', label: '让球' },
          { type: 'totals', label: '大小球' },
        ]
      : [
          { type: 'moneyline', label: '胜负' },
          { type: 'spreads', label: '让球' },
          { type: 'totals', label: '大小球' },
        ]

  const flatMarkets: { event: LiveEvent; market: Market }[] = []
  for (const event of game.events || []) {
    for (const market of event.markets || []) {
      flatMarkets.push({ event, market })
    }
  }

  return defs
    .map(def => {
      const items = flatMarkets.filter(entry => entry.market.type === def.type)
      if (def.type === 'totals') items.sort(compareTotals)
      else if (def.type === 'spreads') items.sort(compareSpreads)
      return { ...def, items }
    })
    .filter(group => group.items.length > 0)
}

function legLabel(game: QuickComboGame, market: Market, outcome: Outcome) {
  return `${teamName(game.home_team)} 对 ${teamName(game.away_team)} · ${marketTitle(market)} · ${outcomeDisplayLabel(market, outcome)}`
}

const selectedLabels = computed(() => new Set(comboDraft.value.map(leg => leg.label)))

function isSelectedOutcome(game: QuickComboGame, market: Market, outcome: Outcome) {
  return selectedLabels.value.has(legLabel(game, market, outcome))
}

function formatPrice(price: string | null) {
  if (price === null || price === undefined || price === '') return '未知'
  const num = Number(price)
  return Number.isFinite(num) ? `${(num * 100).toFixed(1)}%` : '未知'
}

const livePriceByLabel = computed(() => {
  const prices = new Map<string, string | null>()
  for (const game of games.value) {
    for (const event of game.events || []) {
      for (const market of event.markets || []) {
        for (const outcome of market.outcomes || []) {
          prices.set(legLabel(game, market, outcome), outcome.price ?? null)
        }
      }
    }
  }
  return prices
})

function legReferencePrice(leg: DraftLeg): string | null {
  if (livePriceByLabel.value.has(leg.label)) {
    return livePriceByLabel.value.get(leg.label) ?? null
  }
  return leg.reference_price ?? null
}

const comboReferencePrice = computed(() => {
  if (!comboDraft.value.length) return null
  let product = 1
  for (const leg of comboDraft.value) {
    const raw = legReferencePrice(leg)
    if (raw === null || raw === '') return null
    const num = Number(raw)
    if (!Number.isFinite(num) || num < 0 || num > 1) return null
    product *= num
  }
  return `${(product * 100).toFixed(1)}%`
})

let loadRevision = 0
let silentBusy = false
let lastRefreshedAt = 0
let pollTimer: ReturnType<typeof setInterval> | null = null
let isActive = true

async function load(silent = false) {
  const startDate = parseBeijingInputValue(startInput.value)
  const endDate = parseBeijingInputValue(endInput.value)
  if (!startDate || !endDate || endDate <= startDate) {
    validationError.value = '结束时间必须晚于开始时间。'
    if (!silent) {
      games.value = []
      observedAt.value = ''
      failedCount.value = 0
    }
    return
  }
  validationError.value = ''
  const revision = ++loadRevision
  const currentSport = sport.value
  if (!silent) {
    loading.value = true
    message.value = ''
  }
  try {
    const query = new URLSearchParams({
      sport: currentSport,
      from: startDate.toISOString(),
      to: endDate.toISOString(),
    })
    const data = await api('/quick-combo/games?' + query)
    if (revision !== loadRevision || sport.value !== currentSport) return
    games.value = Array.isArray(data?.items) ? data.items : []
    observedAt.value = data?.observed_at || ''
    failedCount.value = Number(data?.failed_count || 0)
    lastRefreshedAt = Date.now()
  } catch (e) {
    if (revision === loadRevision && !silent) {
      message.value = e instanceof Error ? e.message : '快速组合赛事加载失败，请稍后重试。'
      games.value = []
    }
  } finally {
    if (!silent && revision === loadRevision) loading.value = false
  }
}

function selectSport(nextSport: Sport) {
  if (sport.value === nextSport) return
  sport.value = nextSport
  void load()
}

function onStartChange() {
  const nextEnd = addMinutesBeijing(startInput.value, 80)
  if (nextEnd) {
    endInput.value = nextEnd
  }
  void load()
}

function onEndChange() {
  void load()
}

function resetDefaultWindow() {
  const nextWindow = defaultQuickComboWindow()
  startInput.value = nextWindow.start
  endInput.value = nextWindow.end
  void load()
}

async function checkDraft() {
  const revision = ++draftCheck
  const legs = [...comboDraft.value]
  draftIssues.value = Object.fromEntries(legs.map(leg => [leg.outcome_id, '正在核验…']))
  await Promise.all(
    legs.map(async leg => {
      let issue = ''
      try {
        const status = await api('/combo-legs/' + leg.market_link_id + '/' + leg.outcome_id)
        if (status?.accepting_orders === false) issue = '该市场已停止接单'
      } catch (e) {
        issue = e instanceof Error ? e.message : '暂时无法核验'
      }
      if (revision === draftCheck) draftIssues.value[leg.outcome_id] = issue
    }),
  )
}

function toggleDraft() {
  draftOpen.value = !draftOpen.value
  if (draftOpen.value) void checkDraft()
}

function removeDraftLeg(id: string) {
  try {
    const remaining = readComboDraft().filter(leg => leg.outcome_id !== id)
    localStorage.setItem(COMBO_KEY, JSON.stringify(remaining))
    comboDraft.value = remaining
    notifyComboDraftChanged()
  } catch {
    message.value = '无法保存组合草稿。'
  }
}

async function addComboOutcome(
  game: QuickComboGame,
  event: LiveEvent,
  market: Market,
  outcome: Outcome,
  index: number,
) {
  if (mappingBusy.value) return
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
    const legs = JSON.parse(localStorage.getItem(COMBO_KEY) || '[]')
    if (!Array.isArray(legs)) throw new Error('组合单数据无法读取，请先清理组合单。')
    if (legs.some((leg: any) => leg.outcome_id === chosen.outcome_id)) {
      message.value = '该选项已在组合单中。'
      return
    }
    if (legs.some((leg: any) => leg.market_link_id === chosen.market_link_id)) {
      message.value = '该市场已有选项在组合单中，请先移除原选项。'
      return
    }
    legs.push({ ...chosen, label: legLabel(game, market, outcome), reference_price: outcome.price ?? null })
    localStorage.setItem(COMBO_KEY, JSON.stringify(legs))
    comboDraft.value = legs
    notifyComboDraftChanged()
    if (draftOpen.value) void checkDraft()
    message.value = '已加入组合，可继续选择其他比赛，或打开'
  } catch (e) {
    message.value = e instanceof Error ? e.message : '无法验证组合市场，请稍后重试。'
  } finally {
    mappingBusy.value = false
  }
}

async function runSilentTick() {
  if (!isActive || silentBusy || loading.value || mappingBusy.value) return
  if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
  silentBusy = true
  try {
    await Promise.all([load(true), detailModal.value?.silentRefresh() ?? Promise.resolve()])
  } finally {
    silentBusy = false
  }
}

function onMatchupClick(event: MouseEvent, game: QuickComboGame) {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return
  event.preventDefault()
  void detailModal.value?.open(game)
}

function onDetailDraftUpdated(legs: DraftLeg[]) {
  comboDraft.value = legs
  if (draftOpen.value) void checkDraft()
}

function onTeamUpdated(payload: { teamId: string; name_zh: string | null }) {
  games.value = games.value.map(game => ({
    ...game,
    home_team: game.home_team.id === payload.teamId ? { ...game.home_team, name_zh: payload.name_zh } : game.home_team,
    away_team: game.away_team.id === payload.teamId ? { ...game.away_team, name_zh: payload.name_zh } : game.away_team,
  }))
}

function startSilentPoll() {
  stopSilentPoll()
  pollTimer = setInterval(() => {
    void runSilentTick()
  }, REFRESH_MS)
}

function stopSilentPoll() {
  if (pollTimer !== null) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

function onVisibilityChange() {
  if (typeof document !== 'undefined' && document.visibilityState === 'visible') {
    if (Date.now() - lastRefreshedAt >= REFRESH_MS) {
      void runSilentTick()
    }
  }
}

let activated = false
onMounted(() => {
  isActive = true
  startSilentPoll()
  document.addEventListener('visibilitychange', onVisibilityChange)
  void load()
})
onUnmounted(() => {
  isActive = false
  stopSilentPoll()
  document.removeEventListener('visibilitychange', onVisibilityChange)
  detailModal.value?.close()
})
onActivated(() => {
  isActive = true
  startSilentPoll()
  document.addEventListener('visibilitychange', onVisibilityChange)
  if (!activated) {
    activated = true
    return
  }
  comboDraft.value = readComboDraft()
  if (draftOpen.value) void checkDraft()
  menuOpen.value = false
  void load(games.value.length > 0)
})
onDeactivated(() => {
  isActive = false
  stopSilentPoll()
  document.removeEventListener('visibilitychange', onVisibilityChange)
  detailModal.value?.close()
})
</script>

<template>
  <div class="app-layout">
    <AppSidebar :open="menuOpen" @toggle="menuOpen = !menuOpen" />
    <main class="workspace">
      <AppTopbar breadcrumb="工作台 / 快速组合" :username="session.username" @sign-out="signOut" />
      <div class="page-heading">
        <div>
          <h1>快速组合下单</h1>
          <p class="muted">按比赛项目与北京时间段筛选可组合场次，价格每 60 秒自动刷新；点击选项即可加入底部组合单。</p>
        </div>
      </div>

      <section class="welcome-card quick-combo-filters" aria-label="快速组合筛选条件">
        <div class="quick-combo-sport-row">
          <span class="quick-combo-label">比赛项目</span>
          <div class="quick-combo-sport-tabs" role="group" aria-label="选择比赛项目">
            <button
              type="button"
              class="quick-combo-tab"
              :class="{ 'is-active': sport === 'football' }"
              :aria-pressed="sport === 'football'"
              @click="selectSport('football')"
            >
              足球
            </button>
            <button
              type="button"
              class="quick-combo-tab"
              :class="{ 'is-active': sport === 'nba' }"
              :aria-pressed="sport === 'nba'"
              @click="selectSport('nba')"
            >
              NBA
            </button>
          </div>
        </div>

        <div class="quick-combo-time-row">
          <label class="quick-combo-field">
            <span>开始时间（北京时间）</span>
            <input v-model="startInput" type="datetime-local" @change="onStartChange" />
          </label>
          <label class="quick-combo-field">
            <span>结束时间（北京时间）</span>
            <input v-model="endInput" type="datetime-local" @change="onEndChange" />
          </label>
          <div class="quick-combo-actions">
            <button type="button" class="text-button" :disabled="loading" @click="resetDefaultWindow">重置默认时间</button>
            <button type="button" class="text-button" :disabled="loading" @click="load()">刷新价格</button>
          </div>
        </div>

        <p v-if="validationError" role="alert" class="form-message">{{ validationError }}</p>
        <p v-else class="muted quick-combo-status">
          <template v-if="observedAt">{{ formatDateTimeSeconds(observedAt) }} UTC+8 更新 · </template>
          每 60 秒自动刷新 · 共 {{ games.length }} 场可组合赛事
          <template v-if="failedCount > 0">（另有 {{ failedCount }} 场盘口暂不可用，已自动跳过）</template>
          · <span class="quick-combo-legend-filled">红底</span>表示已有成交记录
        </p>
      </section>

      <p v-if="message" role="status" class="form-message">
        {{ message }}<RouterLink v-if="comboPrompt" to="/combos">组合交易</RouterLink><template v-if="comboPrompt">。</template>
      </p>

      <p v-if="loading && !games.length" class="muted">正在筛选赛事与实时价格…</p>
      <p v-else-if="!games.length && !validationError" class="muted">当前时间段内暂无可组合的{{ sport === 'football' ? '足球' : 'NBA' }}盘口。</p>

      <div v-if="games.length" class="quick-combo-list">
        <article v-for="game in games" :key="game.id" class="welcome-card quick-combo-game">
          <header class="quick-combo-game-head">
            <div class="quick-combo-game-meta">
              <span class="quick-combo-league">{{ game.league?.name || (game.sport === 'nba' ? 'NBA' : '足球') }}</span>
              <span>·</span>
              <time>{{ formatDateTime(game.starts_at) }} UTC+8</time>
            </div>
            <h2 class="quick-combo-matchup">
              <a
                :href="'/sports/' + game.sport + '?game=' + encodeURIComponent(game.id)"
                class="quick-combo-matchup-link"
                title="查看比赛详情"
                @click="onMatchupClick($event, game)"
              >
                <span class="quick-combo-team">
                  <span class="quick-combo-team-primary">{{ teamName(game.home_team) }}</span>
                  <span v-if="teamEnglishName(game.home_team)" class="quick-combo-team-en">{{ teamEnglishName(game.home_team) }}</span>
                </span>
                <span class="quick-combo-vs">VS</span>
                <span class="quick-combo-team">
                  <span class="quick-combo-team-primary">{{ teamName(game.away_team) }}</span>
                  <span v-if="teamEnglishName(game.away_team)" class="quick-combo-team-en">{{ teamEnglishName(game.away_team) }}</span>
                </span>
              </a>
            </h2>
          </header>

          <div class="quick-combo-groups">
            <section
              v-for="group in marketGroupsForGame(game)"
              :key="group.type"
              class="quick-combo-group"
            >
              <h3>{{ group.label }}</h3>
              <div class="quick-combo-markets">
                <div v-for="entry in group.items" :key="entry.market.id" class="market-tile quick-combo-market">
                  <h4>{{ marketTitle(entry.market) }}</h4>
                  <div class="outcome-list quick-combo-outcomes">
                    <button
                      v-for="(outcome, idx) in entry.market.outcomes"
                      :key="idx"
                      type="button"
                      class="outcome-button quick-combo-outcome"
                      :class="{
                        'is-selected': isSelectedOutcome(game, entry.market, outcome),
                        'is-filled': Boolean(outcome.has_filled_order),
                      }"
                      :title="outcome.has_filled_order ? '该选项已有成交记录' : undefined"
                      :aria-pressed="isSelectedOutcome(game, entry.market, outcome)"
                      :disabled="mappingBusy"
                      @click="addComboOutcome(game, entry.event, entry.market, outcome, idx)"
                    >
                      <span>{{ outcomeDisplayLabel(entry.market, outcome) }}</span>
                      <b>{{ formatPrice(outcome.price) }}</b>
                    </button>
                  </div>
                </div>
              </div>
            </section>
          </div>
        </article>
      </div>

      <aside v-if="comboDraft.length" class="combo-tray" aria-label="组合草稿">
        <div class="combo-tray-actions">
          <div class="combo-tray-summary">
            <button type="button" class="text-button" :aria-expanded="draftOpen" @click="toggleDraft">
              已选 {{ comboDraft.length }} 腿
            </button>
            <span v-if="comboReferencePrice" class="combo-tray-ref">
              {{ comboDraft.length > 1 ? '参考组合价' : '参考价' }} {{ comboReferencePrice }}（仅供参考）
            </span>
          </div>
          <RouterLink to="/combos">查看组合交易</RouterLink>
        </div>
        <ul v-if="draftOpen">
          <li v-for="leg in comboDraft" :key="leg.outcome_id">
            <span>{{ leg.label }}</span>
            <span class="combo-tray-leg-price">参考价 {{ formatPrice(legReferencePrice(leg)) }}</span>
            <small v-if="draftIssues[leg.outcome_id]" role="status">{{ draftIssues[leg.outcome_id] }}</small>
            <button
              type="button"
              class="text-button"
              :aria-label="'移除 ' + leg.label"
              @click="removeDraftLeg(leg.outcome_id)"
            >
              移除
            </button>
          </li>
        </ul>
      </aside>
      <GameDetailDialog
        ref="detailModal"
        :sport="sport"
        :combo-draft-count="comboDraft.length"
        @open-draft="draftOpen = true; checkDraft()"
        @combo-draft-updated="onDetailDraftUpdated"
        @team-updated="onTeamUpdated"
        @closed="void load(true)"
      />
    </main>
  </div>
</template>
