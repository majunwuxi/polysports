<script setup lang="ts">
import {onActivated,onMounted,ref,watch} from 'vue'
import { useSignOut } from '../composables/useSignOut'
import {session} from '../auth'
import AppSidebar from '../components/AppSidebar.vue'
import AppTopbar from '../components/AppTopbar.vue'
import {api} from '../api'
import {formatDateTimeSeconds} from '../utils/format'
import {renderTradePagesToPngs, type RenderedTradePng} from '../utils/tradeImageExport'

function todayUtc8(): string {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(new Date())
  const get = (type: string) => parts.find((p) => p.type === type)?.value || ''
  return `${get('year')}-${get('month')}-${get('day')}`
}

const imageDate = ref(todayUtc8())
const imageSport = ref<'' | 'football' | 'nba'>('')
const imageKind = ref<'' | 'single' | 'combo'>('')
const imageWallet = ref('')
const imageBusy = ref(false)
const imageMessage = ref('')
const imagePreviews = ref<RenderedTradePng[]>([])
const imageTotalOrders = ref(0)
const imageTotalLegs = ref(0)

async function fetchAllTradesForDate(dateStr: string, sportFilter: string, kindFilter: string, walletFilter: string) {
  const startDate = new Date(`${dateStr}T00:00:00+08:00`)
  if (Number.isNaN(startDate.getTime())) {
    throw new Error('请选择有效的导出日期。')
  }
  const endDate = new Date(startDate.getTime() + 86_400_000)
  const items: any[] = []
  const seen = new Set<string>()
  let cursor: string | null = null
  do {
    const p = new URLSearchParams({
      from: startDate.toISOString(),
      to: endDate.toISOString(),
      limit: '100',
    })
    if (sportFilter) p.set('sport', sportFilter)
    if (kindFilter) p.set('kind', kindFilter)
    if (walletFilter) p.set('wallet_id', walletFilter)
    if (cursor) p.set('cursor', cursor)
    const data = await api('/history/trades?' + p.toString())
    items.push(...(data.items || []))
    cursor = data.next_cursor || null
    if (cursor) {
      if (seen.has(cursor)) throw new Error('分页游标重复，请重试。')
      seen.add(cursor)
    }
  } while (cursor)
  return items
}

async function generateTradeImages() {
  if (!imageDate.value) {
    imageMessage.value = '请先选择要导出的日期。'
    return
  }
  imageBusy.value = true
  imageMessage.value = ''
  imagePreviews.value = []
  imageTotalOrders.value = 0
  imageTotalLegs.value = 0
  try {
    const rows = await fetchAllTradesForDate(imageDate.value, imageSport.value, imageKind.value, imageWallet.value)
    if (!rows.length) {
      imageMessage.value = `${imageDate.value}（UTC+8）暂无符合条件的下单记录。`
      return
    }
    const sportLabel = imageSport.value === 'football' ? '足球' : imageSport.value === 'nba' ? 'NBA' : '全部运动'
    const kindLabel = imageKind.value === 'single' ? '仅单场单关' : imageKind.value === 'combo' ? '仅组合串关' : '全部类型'
    const walletLabel = imageWallet.value ? wallets.value.find((w) => w.id === imageWallet.value)?.label || '指定钱包' : ''
    const filterLabel = [sportLabel, kindLabel, walletLabel].filter(Boolean).join(' · ')
    const rendered = renderTradePagesToPngs(rows, { date: imageDate.value, filterLabel })
    imagePreviews.value = rendered
    imageTotalOrders.value = rows.length
    imageTotalLegs.value = rendered.reduce((sum, r) => sum + r.page.legCount, 0)
    imageMessage.value = `已生成 ${rendered.length} 张图片：共 ${rows.length} 笔订单、${imageTotalLegs.value} 场比赛/单关记录（组合不拆分，每图尽可能不少于 8 场）。`
  } catch (e) {
    imageMessage.value = e instanceof Error ? e.message : '生成图片失败，请重试。'
  } finally {
    imageBusy.value = false
  }
}

function downloadOneImage(item: RenderedTradePng) {
  const link = document.createElement('a')
  link.href = item.dataUrl
  link.download = item.filename
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
}

async function downloadAllImages() {
  for (let i = 0; i < imagePreviews.value.length; i += 1) {
    downloadOneImage(imagePreviews.value[i])
    if (i < imagePreviews.value.length - 1) {
      await new Promise((resolve) => window.setTimeout(resolve, 180))
    }
  }
}
const applied=ref<{games:string,trades:string,ou45:string}|null>(null)
const menuOpen=ref(false),sport=ref(''),start=ref(''),end=ref(''),wallet=ref(''),kind=ref(''),gameStatus=ref(''),tradeState=ref(''),slotHour=ref(''),wallets=ref<any[]>([]),games=ref<any[]>([]),trades=ref<any[]>([]),ou45=ref<any[]>([]),statistics=ref<any>(null),gameCursor=ref<string|null>(null),tradeCursor=ref<string|null>(null),ou45Cursor=ref<string|null>(null),message=ref(''),loading=ref(false),loaded=ref(false)
watch(sport, (v) => { imageSport.value = v as '' | 'football' | 'nba' })
watch(kind, (v) => { imageKind.value = v as '' | 'single' | 'combo' })
watch(wallet, (v) => { imageWallet.value = v })
watch(start, (v) => { if (v) imageDate.value = v })
const pct=(value:string|null|undefined)=>value==null?'未知':(Number(value)*100).toFixed(1)+'%'
function params(target:'games'|'trades'|'statistics'|'ou45'){const p=new URLSearchParams();if(target!=='ou45'&&sport.value)p.set('sport',sport.value);if(start.value)p.set('from',new Date(start.value+'T00:00:00+08:00').toISOString());if(end.value)p.set('to',new Date(end.value+'T00:00:00+08:00').toISOString());if(target==='ou45'){if(slotHour.value)p.set('slot_hour',slotHour.value);return p}if(target!=='trades'&&gameStatus.value)p.set('status',gameStatus.value);if(target!=='games'){if(wallet.value)p.set('wallet_id',wallet.value);if(kind.value)p.set('kind',kind.value);if(tradeState.value)p.set('state',tradeState.value)}return p}
let historyLoadRevision=0
const moreBusy=ref(false)
async function load(){const revision=++historyLoadRevision;loading.value=true;message.value='';try{const snapshot={games:params('games').toString(),trades:params('trades').toString(),ou45:params('ou45').toString()};const [g,t,s,o]=await Promise.all([api('/history/games?'+snapshot.games),api('/history/trades?'+snapshot.trades),api('/statistics?'+params('statistics')),api('/history/ou45-snapshots?'+snapshot.ou45)]);if(revision!==historyLoadRevision)return;applied.value=snapshot;games.value=g.items;trades.value=t.items;ou45.value=o.items||[];gameCursor.value=g.next_cursor;tradeCursor.value=t.next_cursor;ou45Cursor.value=o.next_cursor||null;statistics.value=s;loaded.value=true}catch(e){if(revision===historyLoadRevision)message.value=e instanceof Error?e.message:'历史数据加载失败。'}finally{if(revision===historyLoadRevision)loading.value=false}}
async function more(target:'games'|'trades'|'ou45'){if(moreBusy.value)return;const revision=historyLoadRevision;const p=new URLSearchParams(applied.value?.[target]||''),cursor=target==='games'?gameCursor.value:target==='trades'?tradeCursor.value:ou45Cursor.value;if(!cursor)return;p.set('cursor',cursor);const path=target==='ou45'?'/history/ou45-snapshots?':'/history/'+target+'?';moreBusy.value=true;try{const data=await api(path+p);if(revision!==historyLoadRevision)return;if(target==='games'){games.value.push(...data.items);gameCursor.value=data.next_cursor}else if(target==='trades'){trades.value.push(...data.items);tradeCursor.value=data.next_cursor}else{ou45.value.push(...data.items);ou45Cursor.value=data.next_cursor}}catch{if(revision===historyLoadRevision)message.value='加载更多失败，请重试。'}finally{moreBusy.value=false}}
async function download(target:'games'|'trades'|'ou45-snapshots',format:'csv'|'xlsx'){message.value='';try{const queryKey=target==='ou45-snapshots'?'ou45':target;const response=await fetch('/api/v1/exports/'+target+'.'+format+'?'+(applied.value?.[queryKey]||''),{credentials:'same-origin',cache:'no-store'});if(!response.ok){const body=await response.json().catch(()=>null);const detail=body?.error?.message||(typeof body?.detail==='string'?body.detail:'');throw new Error(detail||'导出失败，请检查筛选或登录状态。')}const blob=await response.blob();const link=document.createElement('a');link.href=URL.createObjectURL(blob);link.download='polysports-'+target+'.'+format;link.click();URL.revokeObjectURL(link.href)}catch(e){message.value=e instanceof Error?e.message:'导出失败。'}}
const signOut = useSignOut(message)
onMounted(async()=>{try{wallets.value=(await api('/wallets')).items}catch{message.value='钱包列表不可用。'}await load()})
let activated=false
onActivated(()=>{if(!activated){activated=true;return}void load()})
</script>
<template>
  <div class="app-layout">
    <AppSidebar :open="menuOpen" @toggle="menuOpen = !menuOpen" />
    <main class="workspace history-page">
      <AppTopbar breadcrumb="工作台 / 历史与导出" :username="session.username" @sign-out="signOut" />
      <header class="history-heading">
        <h1>历史与导出</h1>
        <p>按 UTC+8 日期筛选；结束日期不含当天。导出包含最近一次应用筛选后的全部记录。</p>
      </header>
      <section class="welcome-card">
        <h2>筛选条件</h2>
        <form @submit.prevent="load">
          <label>
            运动
            <select v-model="sport">
              <option value="">全部</option>
              <option value="football">足球</option>
              <option value="nba">NBA</option>
            </select>
          </label>
          <label>开始日期 <input v-model="start" type="date"></label>
          <label>结束日期（不含） <input v-model="end" type="date"></label>
          <label>赛事状态 <input v-model="gameStatus" placeholder="全部"></label>
          <label>
            钱包
            <select v-model="wallet">
              <option value="">全部</option>
              <option v-for="w in wallets" :key="w.id" :value="w.id">{{ w.label }}</option>
            </select>
          </label>
          <label>
            交易类型
            <select v-model="kind">
              <option value="">全部</option>
              <option value="single">单场</option>
              <option value="combo">组合</option>
            </select>
          </label>
          <label>交易状态 <input v-model="tradeState" placeholder="全部"></label>
          <label>
            O/U 4.5 快照时段
            <select v-model="slotHour">
              <option value="">全部（19/20/21点）</option>
              <option value="19">19:00 UTC+8</option>
              <option value="20">20:00 UTC+8</option>
              <option value="21">21:00 UTC+8</option>
            </select>
          </label>
          <button class="text-button" :disabled="loading">应用筛选</button>
        </form>
      </section>
      <p role="status" class="form-message">{{ message }}</p>
      <p v-if="loading">正在加载历史记录…</p>
      <section v-if="statistics" class="welcome-card">
        <h2>统计</h2>
        <dl>
          <div><dt>赛事</dt><dd>{{ statistics.games_total }}</dd></div>
          <div><dt>完赛</dt><dd>{{ statistics.finished_total }}</dd></div>
          <div><dt>交易意图</dt><dd>{{ statistics.trade_count }}</dd></div>
          <div><dt>已确认单场成交记录</dt><dd>{{ statistics.confirmed_fill_count }}</dd></div>
          <div><dt>已确认组合</dt><dd>{{ statistics.confirmed_combo_count }}</dd></div>
          <div><dt>已实现收益</dt><dd>{{ statistics.realized_pnl ?? '未知' }}</dd></div>
        </dl>
        <p>{{ statistics.scope }}</p>
      </section>
      <section class="welcome-card image-export-card">
        <div class="image-export-head">
          <div>
            <h2>每日下单记录图片导出</h2>
            <p class="image-export-desc">导出指定日期（UTC+8）的高清下单海报。单场单关每图最少 8 场；组合交易按顺序排列、整组不拆分，并保持每图最少 8 条单关记录（当天不足 8 条时合并为一图）。包含下单时间、金额、份额、对阵队伍、下注选项、开赛时间及预定查果时间。</p>
          </div>
        </div>
        <form class="image-export-form" @submit.prevent="generateTradeImages">
          <label>导出日期（UTC+8） <input v-model="imageDate" type="date" required></label>
          <label>
            运动
            <select v-model="imageSport">
              <option value="">全部</option>
              <option value="football">足球</option>
              <option value="nba">NBA</option>
            </select>
          </label>
          <label>
            交易类型
            <select v-model="imageKind">
              <option value="">全部</option>
              <option value="single">仅单场</option>
              <option value="combo">仅组合</option>
            </select>
          </label>
          <label>
            钱包
            <select v-model="imageWallet">
              <option value="">全部</option>
              <option v-for="w in wallets" :key="w.id" :value="w.id">{{ w.label }}</option>
            </select>
          </label>
          <div class="image-export-actions">
            <button type="submit" class="image-btn-primary" :disabled="imageBusy">
              {{ imageBusy ? '正在生成…' : '生成预览图片' }}
            </button>
            <button
              type="button"
              class="image-btn-secondary"
              :disabled="!imagePreviews.length || imageBusy"
              @click="downloadAllImages"
            >
              下载全部图片（{{ imagePreviews.length }}）
            </button>
          </div>
        </form>
        <p role="status" class="image-export-status">{{ imageMessage }}</p>
        <div v-if="imagePreviews.length" class="image-preview-grid">
          <figure v-for="item in imagePreviews" :key="item.filename" class="image-preview-item">
            <figcaption class="image-preview-meta">
              <span>第 {{ item.page.pageIndex }} / {{ item.page.pageCount }} 张 · {{ item.page.trades.length }} 笔订单 · {{ item.page.legCount }} 场</span>
              <button type="button" class="text-button" @click="downloadOneImage(item)">下载第 {{ item.page.pageIndex }} 张</button>
            </figcaption>
            <div class="image-preview-frame">
              <img :src="item.dataUrl" :alt="`下单记录导出 第 ${item.page.pageIndex} 张`" />
            </div>
          </figure>
        </div>
      </section>
      <div class="history-records">
        <section class="welcome-card">
          <h2>历史赛事</h2>
          <button class="text-button" @click="download('games', 'csv')">导出赛事 CSV</button>
          <button class="text-button" @click="download('games', 'xlsx')">导出赛事 Excel</button>
          <p v-if="loaded && !games.length">没有符合条件的赛事。</p>
          <article v-for="game in games" :key="game.id" class="market-card">
            <p>{{ game.home_team.name_zh || game.home_team.source_name }} 对 {{ game.away_team.name_zh || game.away_team.source_name }} · {{ game.status }}</p>
            <p>{{ formatDateTimeSeconds(game.starts_at) }} UTC+8 · {{ game.home_score ?? '未知' }} : {{ game.away_score ?? '未知' }}</p>
          </article>
          <button v-if="gameCursor" class="text-button" @click="more('games')">加载更多赛事</button>
        </section>
        <section class="welcome-card">
          <h2>历史交易</h2>
          <button class="text-button" @click="download('trades', 'csv')">导出交易 CSV</button>
          <button class="text-button" @click="download('trades', 'xlsx')">导出交易 Excel</button>
          <p v-if="loaded && !trades.length">没有符合条件的交易。</p>
          <article v-for="trade in trades" :key="trade.kind + trade.id" class="market-card">
            <p>{{ trade.kind === 'single' ? '单场' : '组合' }} · {{ trade.state }} · {{ trade.side || trade.direction }}</p>
            <p>创建：{{ formatDateTimeSeconds(trade.created_at) }} UTC+8 · 已实现收益：未知</p>
            <RouterLink :to="trade.kind === 'single' ? '/orders' : '/combos'">查看交易记录</RouterLink>
          </article>
          <button v-if="tradeCursor" class="text-button" @click="more('trades')">加载更多交易</button>
        </section>
        <section class="welcome-card">
          <h2>足球 O/U 4.5 价格快照（19:00 / 20:00 / 21:00）</h2>
          <p>每日北京时间 19:00、20:00、21:00 自动记录符合条件的足球赛事【全场总进球大小】O/U 4.5 价格。</p>
          <button class="text-button" @click="download('ou45-snapshots', 'csv')">导出 O/U 4.5 CSV</button>
          <button class="text-button" @click="download('ou45-snapshots', 'xlsx')">导出 O/U 4.5 Excel</button>
          <p v-if="loaded && !ou45.length">暂无 O/U 4.5 价格快照记录。</p>
          <article v-for="row in ou45" :key="row.id" class="market-card">
            <p>{{ row.snapshot_date }} {{ String(row.slot_hour).padStart(2, '0') }}:00 UTC+8 · {{ row.league || '足球' }} · {{ row.home }} 对 {{ row.away }}</p>
            <p v-if="row.status === 'recorded'">O/U 4.5：Over {{ pct(row.over_price) }} · Under {{ pct(row.under_price) }} · {{ row.accepting_orders ? '接收订单' : '暂不接单' }}</p>
            <p v-else-if="row.status === 'market_missing'">该场比赛当时未开出 O/U 4.5 市场</p>
            <p v-else>抓取失败（{{ row.error_code || 'source_error' }}）</p>
            <p>
              采集时间：{{ formatDateTimeSeconds(row.captured_at) }} UTC+8
              <template v-if="row.starts_at"> · 开赛：{{ formatDateTimeSeconds(row.starts_at) }} UTC+8</template>
            </p>
          </article>
          <button v-if="ou45Cursor" class="text-button" @click="more('ou45')">加载更多快照</button>
        </section>
      </div>
    </main>
  </div>
</template>

<style scoped>
.history-page { min-width: 0; color: #193e37; }
.history-heading {
  margin: 22px 0 16px;
  padding: clamp(20px, 3vw, 38px);
  border-radius: 18px;
  color: #f6faf6;
  background: radial-gradient(ellipse at 94% 110%, #538171 0, transparent 48%), linear-gradient(115deg, #183c36, #2c5950);
}
.history-heading h1 { margin: 0; font-family: inherit; font-size: clamp(23px, 2.2vw, 30px); letter-spacing: -.025em; }
.history-heading p { margin: 10px 0 0; color: #deebe5; font-size: 14px; line-height: 1.65; }
.history-page .welcome-card { margin: 0 0 16px; padding: clamp(16px, 2vw, 28px); border-radius: 16px; }
.history-page h2 { margin: 0 0 18px; font-size: 18px; }
form { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 16px; }
label { display: grid; gap: 7px; font-size: 13px; color: #45645b; }
input, select { box-sizing: border-box; width: 100%; min-width: 0; height: 40px; padding: 0 11px; font: inherit; color: #203e36; background: #f8faf8; border: 1px solid #cedbd3; border-radius: 8px; }
:is(input, select, button):focus-visible { outline: 2px solid #337966; outline-offset: 2px; }
.history-page section .text-button { padding: 8px 14px; margin: 0 8px 6px 0; border-radius: 8px; background: #eef5f0; color: #265c4d; text-decoration: none; }
.history-page form .text-button { grid-column: 1 / -1; justify-self: end; margin: 0; background: #285a4d; color: white; }
.form-message:empty { display: none; }
dl { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(135px,100%),1fr)); gap: 8px; margin: 0; }
dl div { padding: 14px; background: #f2f6f2; border-radius: 9px; }
dt { font-size: 13px; color: #486459; }
dd { margin: 6px 0 0; font: 600 26px/1.2 Georgia, serif; font-variant-numeric: tabular-nums; }
@media (max-width: 1000px) { form { grid-template-columns: repeat(2, minmax(0,1fr)); } }
@media (max-width: 480px) { form { gap: 12px 8px; } .history-page form .text-button { justify-self: stretch; } }
.history-records {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  align-items: start;
  gap: 16px;
}
.history-records > .welcome-card {
  min-width: 0;
  margin: 0;
  overflow-wrap: anywhere;
}
@media (max-width: 1100px) {
  .history-records { grid-template-columns: 1fr; }
}
.image-export-card {
  border-color: #d6e4dc;
  background: linear-gradient(180deg, #ffffff 0%, #fafdfb 100%);
}
.image-export-desc {
  margin: -10px 0 18px;
  color: #557065;
  font-size: 13px;
  line-height: 1.65;
}
.image-export-form {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
  align-items: end;
}
.image-export-actions {
  grid-column: 1 / -1;
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  flex-wrap: wrap;
}
.image-btn-primary,
.image-btn-secondary {
  height: 40px;
  padding: 0 18px;
  border-radius: 9px;
  font-size: 13.5px;
  font-weight: 700;
  border: 0;
  white-space: nowrap;
  transition: filter 0.15s ease, opacity 0.15s ease;
}
.image-btn-primary {
  background: #1c6b50;
  color: #ffffff;
}
.image-btn-secondary {
  background: #eaf3ee;
  color: #1c5c46;
}
.image-btn-primary:hover:not(:disabled),
.image-btn-secondary:hover:not(:disabled) {
  filter: brightness(0.96);
}
.image-btn-primary:disabled,
.image-btn-secondary:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.image-export-status {
  margin: 12px 0 0;
  min-height: 18px;
  font-size: 13px;
  color: #2f5e4d;
}
.image-export-status:empty {
  display: none;
}
.image-preview-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 360px), 1fr));
  gap: 18px;
  margin-top: 18px;
}
.image-preview-item {
  margin: 0;
  display: grid;
  gap: 10px;
  padding: 12px;
  border-radius: 14px;
  background: #f3f7f4;
  border: 1px solid #dce8e0;
}
.image-preview-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 12.5px;
  font-weight: 700;
  color: #2a4d3f;
}
.image-preview-meta .text-button {
  margin: 0 !important;
  padding: 5px 12px !important;
  font-size: 12px;
}
.image-preview-frame {
  border-radius: 10px;
  overflow: hidden;
  border: 1px solid #d5e3da;
  background: #edf3ef;
}
.image-preview-frame img {
  display: block;
  width: 100%;
  height: auto;
}
@media (max-width: 1000px) {
  .image-export-form {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .image-export-actions {
    grid-column: 1 / -1;
  }
}
@media (max-width: 480px) {
  .image-export-form {
    grid-template-columns: 1fr;
  }
  .image-btn-primary,
  .image-btn-secondary {
    flex: 1;
  }
}
</style>
