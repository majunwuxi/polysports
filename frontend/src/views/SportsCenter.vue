<script setup lang="ts">
import { ref, watch, nextTick, computed, onMounted, onUnmounted, onActivated, onDeactivated } from 'vue'
import { useRoute } from 'vue-router'
import { session } from '../auth'
import { useSignOut } from '../composables/useSignOut'
import { api } from '../api'
import AppSidebar from '../components/AppSidebar.vue'
import AppTopbar from '../components/AppTopbar.vue'
import ResultBindingSummary from '../components/ResultBindingSummary.vue'
import GameCard from '../components/GameCard.vue'
import GameDetailDialog from '../components/GameDetailDialog.vue'
import { formatDateTime } from '../utils/format'
import { notifyComboDraftChanged } from '../utils/comboDraft'

type Team = { id: string; source_name: string; name_zh: string | null; translation_status: string; name_zh_source?: string | null; logo_url: string | null }
type Game = { id: string; provider: string; starts_at: string; status: string; home_team: Team; away_team: Team; home_score: number | null; away_score: number | null; league: {name:string} | null; last_synced_at:string | null; result_binding_state:string | null; result_detected_at:string | null; result_check_at:string | null; has_matched_order:boolean }
const route=useRoute()
const comboKey='polysports_combo_legs'
type DraftLeg={market_link_id:string;outcome_id:string;label:string;reference_price?:string|null}
function readComboDraft():DraftLeg[]{
  try{
    const stored=JSON.parse(localStorage.getItem(comboKey)||'[]')
    return Array.isArray(stored)?stored:[]
  }catch{return []}
}
const comboDraft=ref(readComboDraft())
const draftReferencePrice=(price:string|null|undefined)=>{if(price===null||price===undefined||price==='')return null;const n=Number(price);return Number.isFinite(n)&&n>=0&&n<=1?`${(n*100).toFixed(1)}%`:null}
const comboReferencePrice=computed(()=>{
  if(!comboDraft.value.length)return null
  let product=1
  for(const leg of comboDraft.value){
    if(leg.reference_price===null||leg.reference_price===undefined||leg.reference_price==='')return null
    const n=Number(leg.reference_price)
    if(!Number.isFinite(n)||n<0||n>1)return null
    product*=n
  }
  return `${(product*100).toFixed(1)}%`
})
const draftOpen=ref(false)
const draftIssues=ref<Record<string,string>>({})
let draftCheck=0
async function checkDraft(){
  const revision=++draftCheck
  const legs=[...comboDraft.value]
  draftIssues.value=Object.fromEntries(legs.map(leg=>[leg.outcome_id,'正在核验…']))
  await Promise.all(legs.map(async leg=>{
    let issue=''
    try{
      const status=await api('/combo-legs/'+leg.market_link_id+'/'+leg.outcome_id)
      if(status?.accepting_orders===false)issue='该市场已停止接单'
    }
    catch(e){issue=e instanceof Error?e.message:'暂时无法核验'}
    if(revision===draftCheck)draftIssues.value[leg.outcome_id]=issue
  }))
}
function toggleDraft(){
  draftOpen.value=!draftOpen.value
  if(draftOpen.value)void checkDraft()
}
function removeDraftLeg(id:string){
  try{
    const remaining=readComboDraft().filter(leg=>leg.outcome_id!==id)
    localStorage.setItem(comboKey,JSON.stringify(remaining))
    comboDraft.value=remaining
    notifyComboDraftChanged()
  }catch{message.value='无法保存组合草稿。'}
}
const detailModal=ref<InstanceType<typeof GameDetailDialog>|null>(null)
const games=ref<Game[]>([]), next=ref<string|null>(null), message=ref(''), loading=ref(false), menuOpen=ref(false)
const lastSync=ref<{status:string;error_code:string|null;started_at:string|null;scheduled_for:string}|null>(null)
const selectedRange=ref('upcoming')
const bindingSummary=ref<any>(null),bindingSummaryLoading=ref(false),bindingSummaryError=ref(''),bindingActionError=ref(''),bindingBusy=ref<string|null>(null),expandedBinding=ref<string|null>(null)
let summaryRequest=0
const sport=()=>String(route.params.sport)
const title=()=>sport()==='football'?'足球赛事中心':'NBA 赛事中心'
const beijingDate=(value:string|Date)=>{const date=value instanceof Date?value:new Date(value);return new Date(date.getTime()+8*3600e3).toISOString().slice(0,10)}
const beijingLabel=(key:string)=>{
  const now=Date.now(),today=beijingDate(new Date(now)),tomorrow=beijingDate(new Date(now+24*3600e3)),yesterday=beijingDate(new Date(now-24*3600e3))
  const [year,month,day]=key.split('-').map(Number)
  const text=`${month}月${day}日 · 周${'日一二三四五六'[new Date(Date.UTC(year,month-1,day)).getUTCDay()]}`
  return key===today?`今天 · ${text}`:key===tomorrow?`明天 · ${text}`:key===yesterday?`昨天 · ${text}`:text
}
const dayGroups=computed(()=>{
  const groups:{key:string;label:string;games:Game[]}[]=[]
  for(const game of games.value){
    const key=beijingDate(game.starts_at),last=groups[groups.length-1]
    if(last&&last.key===key)last.games.push(game)
    else groups.push({key,label:beijingLabel(key),games:[game]})
  }
  return groups
})
const SILENT_REFRESH_MS = 30_000
const UPCOMING_PAGE_LIMIT = '100'
const HISTORY_PAGE_LIMIT = '30'
let loadRevision = 0
let silentBusy = false
let lastRefreshedAt = 0
let savedScrollY: number | null = null
let pollTimer: ReturnType<typeof setInterval> | null = null
let isActive = true
let hasLoadedMore = false
let loadedSport = ''

function mergeSilentGames(existing: Game[], incoming: Game[], preserveExtra: boolean): Game[] {
  if (!existing.length) return incoming
  const incomingById = new Map(incoming.map(item => [item.id, item]))
  // 仅当用户主动点击过「加载更多」且仍处于同一运动视图时，保留后续已加载页的赛事并就地合并最新字段
  if (preserveExtra && existing.length > incoming.length) {
    const existingIds = new Set(existing.map(item => item.id))
    const prepended = incoming.filter(item => !existingIds.has(item.id))
    const updated = existing.map(prev => {
      const fresh = incomingById.get(prev.id)
      return fresh ? { ...prev, ...fresh } : prev
    })
    return [...prepended, ...updated]
  }
  const prevById = new Map(existing.map(item => [item.id, item]))
  return incoming.map(fresh => {
    const prev = prevById.get(fresh.id)
    return prev ? { ...prev, ...fresh } : fresh
  })
}

async function openRequestedGame(expectedSport: string) {
  const gameId = typeof route.query.game === 'string' ? route.query.game : ''
  if (!gameId || detailModal.value?.openGameId === gameId) return
  const target =
    games.value.find(game => game.id === gameId) ??
    (await api('/games/' + encodeURIComponent(gameId)).catch(() => null))
  if (target && route.query.game === target.id && sport() === expectedSport) {
    void showDetail(target)
  }
}

async function load(append=false, silent=false) {
  const revision = ++loadRevision
  const currentSport = sport()
  if (!silent) {
    loading.value=true
    message.value=''
  }
  try {
    const pageLimit = selectedRange.value === 'history' ? HISTORY_PAGE_LIMIT : UPCOMING_PAGE_LIMIT
    const query=new URLSearchParams({sport:currentSport,limit:pageLimit})
    if(route.query.watched==='1')query.set('watched','true')
    if(selectedRange.value==='history') { const now=new Date(); query.set('from','2000-01-01T00:00:00Z'); query.set('to',now.toISOString()) }
    if(append && next.value) query.set('cursor',next.value)
    const [result, runs]=await Promise.all([api('/games?'+query),api('/sync-runs?sport='+currentSport+'&limit=1')])
    if (revision !== loadRevision || sport() !== currentSport) return
    lastRefreshedAt = Date.now()
    lastSync.value=runs.items[0] || null
    if (append) {
      games.value = [...games.value, ...result.items]
      next.value = result.next_cursor
      hasLoadedMore = true
      loadedSport = currentSport
    } else if (silent) {
      const preserveExtra = hasLoadedMore && loadedSport === currentSport
      games.value = mergeSilentGames(loadedSport === currentSport ? games.value : [], result.items, preserveExtra)
      loadedSport = currentSport
      if (!preserveExtra) next.value = result.next_cursor
    } else {
      games.value = result.items
      next.value = result.next_cursor
      hasLoadedMore = false
      loadedSport = currentSport
    }
    if (!silent) {
      if(!append) void openRequestedGame(currentSport)
      if(route.hash==='#binding-summary')void nextTick(()=>document.getElementById('binding-summary')?.scrollIntoView?.())
    }
  } catch {
    if (revision === loadRevision && !silent) {
      message.value='赛事加载失败，请检查服务状态。'
      if(!append) games.value=[]
    }
  }
  finally {
    if (!silent && revision === loadRevision) loading.value=false
  }
}
async function loadBindingSummary(silent=false){
  const request=++summaryRequest
  if(sport()!=='football'){bindingSummary.value=null;bindingSummaryError.value='';bindingActionError.value='';bindingSummaryLoading.value=false;expandedBinding.value=null;return}
  if (!silent) {
    bindingSummaryLoading.value=true
    bindingSummaryError.value=''
    bindingActionError.value=''
  }
  try{
    const data=await api('/result-bindings/summary?sport=football&limit=20')
    if(!data||!data.totals||!Array.isArray(data.items))throw new Error('invalid summary')
    if(request===summaryRequest){
      bindingSummary.value=data
      bindingSummaryError.value=''
    }
  }catch{
    if(request===summaryRequest && !silent){
      bindingSummary.value=null
      bindingSummaryError.value='赛果绑定统计加载失败。'
    }
  }
  finally{if(!silent && request===summaryRequest)bindingSummaryLoading.value=false}
}

async function silentRefreshDetail() {
  await (detailModal.value?.silentRefresh() ?? Promise.resolve())
}

async function runSilentTick() {
  if (silentBusy || loading.value || !['football', 'nba'].includes(sport())) return
  if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
  silentBusy = true
  try {
    await Promise.all([
      load(false, true),
      sport() === 'football' && !bindingBusy.value ? loadBindingSummary(true) : Promise.resolve(),
      silentRefreshDetail(),
    ])
  } finally {
    silentBusy = false
  }
}

function startSilentPoll() {
  stopSilentPoll()
  pollTimer = setInterval(() => {
    void runSilentTick()
  }, SILENT_REFRESH_MS)
}

function stopSilentPoll() {
  if (pollTimer !== null) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

function onVisibilityChange() {
  if (typeof document !== 'undefined' && document.visibilityState === 'visible') {
    if (Date.now() - lastRefreshedAt >= SILENT_REFRESH_MS) {
      void runSilentTick()
    }
  }
}
function openSummaryBinding(item:any){
  if(bindingBusy.value)return
  const candidates=Array.isArray(item.candidates)?item.candidates:[]
  if(candidates.length===1){void confirmSummaryBinding(item,candidates[0]);return}
  expandedBinding.value=expandedBinding.value===item.game_id?null:item.game_id
}
async function confirmSummaryBinding(item:any,candidate:any){
  if(bindingBusy.value)return
  const key=item.game_id+':'+candidate.id;bindingBusy.value=key;bindingActionError.value=''
  try{
    await api('/games/'+item.game_id+'/result-binding/confirm',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':session.csrf},body:JSON.stringify({fixture_id:candidate.id})})
    const text='已绑定 '+item.home+' 对 '+item.away+'：'+candidate.home+' 对 '+candidate.away
    if(expandedBinding.value===item.game_id)expandedBinding.value=null
    await Promise.all([loadBindingSummary(),load()])
    message.value=text
  }catch(e){bindingActionError.value=e instanceof Error?e.message:'确认绑定失败，请刷新后重试。'}
  finally{bindingBusy.value=null}
}
async function retrySummaryBinding(item:any){
  if(bindingBusy.value)return
  bindingBusy.value='retry:'+item.game_id
  bindingActionError.value=''
  try{
    const result=await api('/games/'+item.game_id+'/result-binding/retry',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':session.csrf},body:'{}'})
    await Promise.all([loadBindingSummary(),load()])
    if(result?.state==='bound')message.value=item.home+' 对 '+item.away+' 已自动绑定。'
    else if(result?.state==='needs_review')message.value=item.home+' 对 '+item.away+' 已匹配到 '+(Array.isArray(result.candidates)?result.candidates.length:0)+' 个候选，请确认绑定。'
    else message.value=item.home+' 对 '+item.away+' 暂未找到匹配赛程'+(result?.error_code&&result.error_code!=='no_matching_fixture'?'（'+result.error_code+'）':'')+'。'
  }catch(e){bindingActionError.value=e instanceof Error?e.message:'立即匹配失败，请稍后重试。'}
  finally{bindingBusy.value=null}
}
async function retryAllSummaryBindings(){
  if(bindingBusy.value)return
  bindingBusy.value='retry-all'
  bindingActionError.value=''
  try{
    const result=await api('/result-bindings/retry?sport=football',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':session.csrf},body:'{}'})
    await Promise.all([loadBindingSummary(),load()])
    const matched=Number(result?.matched||0)
    const pending=Number(result?.pending||0)
    message.value='已重查 '+Number(result?.attempted||0)+' 场赛事：匹配成功 '+matched+' 场，待匹配 '+pending+' 场。'
  }catch(e){bindingActionError.value=e instanceof Error?e.message:'批量立即匹配失败，请稍后重试。'}
  finally{bindingBusy.value=null}
}
function onBindingUpdated(){
  void Promise.all([loadBindingSummary(),load()])
}
const followBusy=ref<string|null>(null)
async function followGame(game:Game) {
  if(followBusy.value)return
  followBusy.value=game.id
  try {
    const data=await api('/games/'+game.id+'/watch',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':session.csrf},body:'{}'})
    message.value=data.state==='completed'?'赛事已完赛，已加入关注记录。':'已关注，赛果任务将按计划执行。'
    if(detailModal.value?.openGameId===game.id) await showDetail(game)
  } catch(e) { message.value=e instanceof Error?e.message:'关注失败，请检查服务状态。' }
  finally { followBusy.value=null }
}
function closeDetail(){detailModal.value?.close()}
const polySlugs=new Map<string,string>(),polyBusy=ref<string|null>(null)
async function openPolymarket(game:Game){
  if(polyBusy.value)return
  polyBusy.value=game.id
  try{
    let slug=polySlugs.get(game.id)
    if(!slug){
      const data=await api('/games/'+game.id+'/live-markets')
      const events=Array.isArray(data?.events)?data.events:[]
      slug=events.map((event:any)=>event.slug).find((value:any)=>typeof value==='string'&&value)||null
      if(slug)polySlugs.set(game.id,slug)
    }
    if(!slug){message.value='未找到本场比赛的 Polymarket 页面。';return}
    window.open('https://polymarket.com/event/'+encodeURIComponent(slug),'_blank','noopener,noreferrer')
  }catch(e){message.value=e instanceof Error?e.message:'Polymarket 页面查询失败，请稍后重试。'}
  finally{if(polyBusy.value===game.id)polyBusy.value=null}
}
async function showDetail(game:Game) {
  await (detailModal.value?.open(game) ?? Promise.resolve())
}
function onDetailDraftUpdated(legs:DraftLeg[]) {
  comboDraft.value = legs
  if (draftOpen.value) void checkDraft()
}
function onTeamUpdated(payload: { teamId: string; name_zh: string | null; name_zh_source: string | null }) {
  const patch = (team: Team) => ({ ...team, name_zh: payload.name_zh, name_zh_source: payload.name_zh_source })
  games.value = games.value.map(game => ({
    ...game,
    home_team: game.home_team.id === payload.teamId ? patch(game.home_team) : game.home_team,
    away_team: game.away_team.id === payload.teamId ? patch(game.away_team) : game.away_team,
  }))
}
const signOut = useSignOut(message)
const lastLoadedRouteKey = ref('')
const currentRouteKey = () => `${sport()}|${String(route.query.watched ?? '')}|${String(route.query.game ?? '')}`

watch(
  ()=>[route.params.sport,route.query.watched,route.query.game],
  ([nextSport])=>{
    if (!isActive || !nextSport || !['football','nba'].includes(String(nextSport))) return
    const keyNow = currentRouteKey()
    // 若与本实例上次已加载的路由筛选参数完全一致（例如从其他页面切回 KeepAlive 实例），交由 onActivated 静默同步，不清空已驻留列表与滚动位置
    if (lastLoadedRouteKey.value === keyNow && games.value.length > 0 && loadedSport === String(nextSport)) return
    lastLoadedRouteKey.value = keyNow
    savedScrollY=null
    hasLoadedMore=false
    menuOpen.value=false
    closeDetail()
    selectedRange.value='upcoming'
    load()
    loadBindingSummary()
  },
  {immediate:true}
)
onMounted(()=>{isActive=true;startSilentPoll();document.addEventListener('visibilitychange',onVisibilityChange)})
onUnmounted(()=>{isActive=false;stopSilentPoll();document.removeEventListener('visibilitychange',onVisibilityChange)})
let activated=false
onActivated(()=>{
  isActive=true
  startSilentPoll()
  document.addEventListener('visibilitychange',onVisibilityChange)
  if(!activated){activated=true;return}
  comboDraft.value=readComboDraft()
  if(draftOpen.value)void checkDraft()
  menuOpen.value=false
    closeDetail()
  if (savedScrollY !== null && !route.hash && !route.query.game) {
    const targetY = savedScrollY
    void nextTick(() => window.scrollTo(0, targetY))
  }
  const silent = games.value.length > 0 && loadedSport === sport()
  lastLoadedRouteKey.value = currentRouteKey()
  void load(false, silent)
  void loadBindingSummary(silent)
  if (silent && typeof route.query.game === 'string' && route.query.game) {
    void openRequestedGame(sport())
  }
})
onDeactivated(()=>{
  isActive=false
  savedScrollY = typeof window !== 'undefined' ? window.scrollY : null
  stopSilentPoll()
  document.removeEventListener('visibilitychange',onVisibilityChange)
})

</script>
<template>
<div class="app-layout">
  <AppSidebar :open="menuOpen" @toggle="menuOpen=!menuOpen" />
  <main class="workspace"><AppTopbar :breadcrumb="'工作台 / '+title()" :username="session.username" @sign-out="signOut" />
    <div class="page-heading"><div><h1>{{title()}}</h1><p class="muted">时间显示为北京时间；赛事由配置的数据源提供。</p></div></div>
    <ResultBindingSummary id="binding-summary" v-if="sport()==='football'" :summary="bindingSummary" :loading="bindingSummaryLoading" :error="bindingSummaryError" :action-error="bindingActionError" :busy="bindingBusy" :expanded="expandedBinding" @refresh="loadBindingSummary" @open="openSummaryBinding" @confirm="confirmSummaryBinding" @retry="retrySummaryBinding" @retry-all="retryAllSummaryBindings" />
    <div class="game-tools"><RouterLink :to="{query:route.query.watched==='1'?{}:{watched:'1'}}">{{route.query.watched==='1'?'查看全部赛事':'只看关注'}}</RouterLink><label for="range">赛事范围</label><select id="range" v-model="selectedRange" @change="load()"><option value="upcoming">{{sport()==='football'?'过去 2 小时 30 分至未来 18 小时':'过去 3 小时至未来 18 小时'}}</option><option value="history">历史赛事</option></select><button class="text-button" @click="load()">刷新</button>
      <a v-if="sport()==='football'" href="#binding-summary" class="binding-link">
        赛果绑定 <strong v-if="bindingSummaryError || bindingActionError">查看异常</strong>
        <strong v-else-if="bindingSummary?.totals?.needs_review">{{ bindingSummary.totals.needs_review }} 待确认</strong> ↑
      </a>
    </div>
    <p class="muted" v-if="lastSync">{{lastSync.started_at ? '最近同步' : '计划同步'}}：{{formatDateTime(lastSync.started_at || lastSync.scheduled_for)}} UTC+8 · {{lastSync.status === 'succeeded' ? '成功' : lastSync.status === 'failed' ? '失败' : lastSync.status === 'queued' ? '排队中' : lastSync.status === 'running' ? '进行中' : '未知'}}<span v-if="lastSync.error_code">（{{lastSync.error_code}}）</span></p><p class="muted" v-else>尚无同步记录。</p><p v-if="!detailModal?.isOpen" role="status" class="form-message">{{message}}</p><p v-if="loading && !games.length">正在加载…</p><p v-else-if="!games.length && !message" class="muted">暂无已保存赛事。若尚未同步，请先配置数据源并运行同步命令。</p>
    <div class="games-list">
      <template v-for="group in dayGroups" :key="group.key">
        <div class="day-divider" role="separator"><span>{{group.label}}</span></div>
        <GameCard v-for="game in group.games" :key="game.id" :game="game" :sport="sport()" :poly-loading="polyBusy===game.id" @detail="showDetail" @follow="followGame" @poly="openPolymarket" />
      </template>
    </div>
    <button v-if="next" class="primary more" :disabled="loading" @click="load(true)">加载更多</button>
    <GameDetailDialog
      ref="detailModal"
      :sport="sport()"
      :combo-draft-count="comboDraft.length"
      @open-draft="draftOpen = true; checkDraft()"
      @combo-draft-updated="onDetailDraftUpdated"
      @team-updated="onTeamUpdated"
      @binding-confirmed="onBindingUpdated"
    />
    <aside v-if="comboDraft.length" class="combo-tray" aria-label="组合草稿">
      <div class="combo-tray-actions">
        <div class="combo-tray-summary">
          <button type="button" class="text-button" :aria-expanded="draftOpen" @click="toggleDraft">已选 {{comboDraft.length}} 腿</button>
          <span v-if="comboReferencePrice" class="combo-tray-ref">{{comboDraft.length>1?'参考组合价':'参考价'}} {{comboReferencePrice}}（仅供参考）</span>
        </div>
        <RouterLink to="/combos">查看组合交易</RouterLink>
      </div>
      <ul v-if="draftOpen">
        <li v-for="leg in comboDraft" :key="leg.outcome_id">
          <span>{{leg.label}}</span>
          <span v-if="draftReferencePrice(leg.reference_price)" class="combo-tray-leg-price">参考价 {{draftReferencePrice(leg.reference_price)}}</span>
          <small v-if="draftIssues[leg.outcome_id]" role="status">{{draftIssues[leg.outcome_id]}}</small>
          <button type="button" class="text-button" :aria-label="'移除 '+leg.label" @click="removeDraftLeg(leg.outcome_id)">移除</button>
        </li>
      </ul>
    </aside>
  </main>
</div>
</template>
