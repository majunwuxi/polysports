<script setup lang="ts">
import { onActivated, onMounted, ref } from 'vue'
import { session } from '../auth'
import { useSignOut } from '../composables/useSignOut'
import { api } from '../api'
import { formatDateTime } from '../utils/format'
import AppSidebar from '../components/AppSidebar.vue'
import AppTopbar from '../components/AppTopbar.vue'

type Schedule = { sport: 'football' | 'nba'; provider: 'polymarket' | 'balldontlie'; utc_time: string; enabled: boolean }
type Job = {
  id: string
  kind: string
  status: string
  due_at: string
  attempt_count: number
  failure_count: number
  last_error_code: string | null
  last_error_summary: string | null
  target?: { label?: string; starts_at?: string; game_status?: string; state?: string; trade_state?: string } | null
}
type Worker = { id: string; state: string; last_seen_at: string }

const menuOpen = ref(false),
  revision = ref(0),
  items = ref<Schedule[]>([]),
  jobs = ref<Job[]>([]),
  workers = ref<Worker[]>([]),
  message = ref(''),
  busy = ref(false),
  selected = ref<Job | null>(null),
  attempts = ref<any[]>([]),
  system = ref<any>(null),
  syncRuns = ref<any[]>([]),
  audit = ref<any[]>([])

const utc8 = (v: string) => {
  if (!/^\d{2}:\d{2}$/.test(v || '')) return '无效时间'
  const [h, m] = v.split(':').map(Number)
  return String((h + 8) % 24).padStart(2, '0') + ':' + String(m).padStart(2, '0')
}
const jobKind = (kind: string) =>
  (
    ({
      sync: '赛程同步',
      result_poll: '赛果查询',
      trade_reconcile: '订单对账',
      combo_reconcile: '组合对账',
      cleanup: '数据清理',
      combo_watchdog: '组合持仓巡检',
      ou45_snapshot: '足球 O/U 4.5 价格快照',
    }) as Record<string, string>
  )[kind] || kind
const jobStatus = (status: string) =>
  (
    ({
      pending: '待执行',
      leased: '执行中',
      done: '已完成',
      failed: '已停止',
      cancelled: '已取消',
    }) as Record<string, string>
  )[status] || status
const format = formatDateTime

const footballOptions = ref<{ id: string; label: string }[]>([])
const footballSelection = ref<string[]>([])
const footballDisplayMode = ref<'all' | 'selected'>('all')
const footballDisplayBusy = ref(false),
  footballDisplayMessage = ref('')

async function loadFootballDisplay() {
  footballDisplayBusy.value = true
  footballDisplayMessage.value = ''
  try {
    const data = await api('/system/football-display')
    if (!Array.isArray(data?.options)) throw new Error('无法读取足球显示设置')
    footballOptions.value = data.options
    footballDisplayMode.value = data.competition_ids === null ? 'all' : 'selected'
    footballSelection.value = data.competition_ids ?? data.options.map((item: { id: string }) => item.id)
  } catch (e) {
    footballDisplayMessage.value = e instanceof Error ? e.message : '无法读取足球显示设置'
  } finally {
    footballDisplayBusy.value = false
  }
}

async function saveFootballDisplay() {
  footballDisplayBusy.value = true
  footballDisplayMessage.value = ''
  try {
    await api('/system/football-display', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf },
      body: JSON.stringify({ competition_ids: footballDisplayMode.value === 'all' ? null : footballSelection.value }),
    })
    footballDisplayMessage.value = '足球赛事显示设置已保存。'
  } catch (e) {
    footballDisplayMessage.value = e instanceof Error ? e.message : '保存足球显示设置失败'
  } finally {
    footballDisplayBusy.value = false
  }
}

const limits = ref({ percent: '', floor: '1', afternoon: '', morning: '' })
const limitsReady = ref(false),
  limitsBusy = ref(false),
  limitsMessage = ref('')

async function loadLimits() {
  limitsBusy.value = true
  try {
    const data = await api('/system/trade-limits')
    if (typeof data?.order_limit_floor_usd !== 'string') throw new Error('交易限额数据不可用')
    limits.value = {
      percent: data.order_limit_percent ?? '',
      floor: data.order_limit_floor_usd,
      afternoon: data.max_afternoon_usd ?? data.max_daily_usd ?? '',
      morning: data.max_morning_usd ?? data.max_daily_usd ?? '',
    }
    limitsReady.value = true
  } catch (e) {
    limitsMessage.value = e instanceof Error ? e.message : '读取交易限额失败'
  } finally {
    limitsBusy.value = false
  }
}

async function saveLimits() {
  limitsBusy.value = true
  limitsMessage.value = ''
  try {
    await api('/system/trade-limits', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf },
      body: JSON.stringify({
        order_limit_percent: limits.value.percent || null,
        order_limit_floor_usd: limits.value.floor,
        max_afternoon_usd: limits.value.afternoon || null,
        max_morning_usd: limits.value.morning || null,
      }),
    })
    limitsMessage.value = '交易限额已保存，下次提交时生效。'
  } catch (e) {
    limitsMessage.value = e instanceof Error ? e.message : '保存交易限额失败'
  } finally {
    limitsBusy.value = false
  }
}

async function load() {
  const now = Date.now()
  const jobWindow = new URLSearchParams({
    from: new Date(now - 20 * 3600e3).toISOString(),
    to: new Date(now + 24 * 3600e3).toISOString(),
  })
  const recent = new URLSearchParams({
    from: new Date(now - 24 * 3600e3).toISOString(),
    to: new Date(now).toISOString(),
  })
  try {
    const [plan, task, status, info, runs, events] = await Promise.all([
      api('/sync-schedules'),
      api('/jobs?' + jobWindow),
      api('/worker-status'),
      api('/system/status'),
      api('/sync-runs?' + recent),
      api('/audit-events?' + recent),
    ])
    system.value = info
    syncRuns.value = runs.items || []
    audit.value = events.items || []
    revision.value = plan.revision
    items.value = plan.items.map((x: Schedule) => ({ ...x, utc_time: x.utc_time.slice(0, 5) }))
    jobs.value = task.items
    workers.value = status.workers
  } catch {
    message.value = '加载失败，请检查服务状态。'
  }
}

function add(sport: 'football' | 'nba') {
  items.value.push({ sport, provider: 'polymarket', utc_time: '12:00', enabled: true })
}

const enqueueBusy = ref(false)
let runsRevision = 0

async function save() {
  if (items.value.some(item => !/^\d{2}:\d{2}$/.test(item.utc_time || ''))) {
    message.value = '请填写有效的同步时间（HH:MM）。'
    return
  }
  busy.value = true
  message.value = ''
  try {
    await api('/sync-schedules', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf },
      body: JSON.stringify({ revision: revision.value, items: items.value }),
    })
    await load()
    message.value = '同步计划已保存。'
  } catch (e) {
    message.value = e instanceof Error ? e.message : '保存失败。'
  } finally {
    busy.value = false
  }
}

async function enqueue(sport: 'football' | 'nba') {
  if (enqueueBusy.value) return
  enqueueBusy.value = true
  try {
    await api('/sync-runs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf },
      body: JSON.stringify({ sport }),
    })
    message.value = '已提交同步任务，请确认 worker 正在运行。'
    await load()
  } catch {
    message.value = '提交同步任务失败。'
  } finally {
    enqueueBusy.value = false
  }
}

async function showRuns(job: Job) {
  const revision = ++runsRevision
  try {
    selected.value = job
    const data = await api('/jobs/' + job.id + '/runs')
    if (revision === runsRevision) attempts.value = data.items
  } catch {
    if (revision === runsRevision) message.value = '任务记录加载失败。'
  }
}

const emailDefaultSubject = '就在刚刚，我在polymarket投注了我关注的比赛赛事！'
const emailPresets: Record<string, { host: string; port: number; security: 'ssl' | 'starttls' | 'none' }> = {
  gmail: { host: 'smtp.gmail.com', port: 465, security: 'ssl' },
  qq: { host: 'smtp.qq.com', port: 465, security: 'ssl' },
  '163': { host: 'smtp.163.com', port: 465, security: 'ssl' },
  zoho: { host: 'smtp.zoho.com', port: 465, security: 'ssl' },
  outlook: { host: 'smtp.office365.com', port: 587, security: 'starttls' },
}
const emailForm = ref({
  enabled: false,
  recipient_email: '',
  smtp_host: '',
  smtp_port: 465,
  smtp_security: 'ssl' as 'ssl' | 'starttls' | 'none',
  smtp_username: '',
  smtp_password: '',
  clear_smtp_password: false,
  from_email: '',
  from_name: 'PolySports',
  smtp_password_configured: false,
  subject: emailDefaultSubject,
})
const emailPreset = ref('custom')
const emailReady = ref(false),
  emailBusy = ref(false),
  emailTestBusy = ref(false),
  emailMessage = ref('')

function inferEmailPreset(host: string, port: number, security: string) {
  const normalized = host.trim().toLowerCase()
  for (const [key, item] of Object.entries(emailPresets)) {
    if (item.host === normalized && item.port === port && item.security === security) return key
  }
  return 'custom'
}

function applyEmailPreset(preset: string) {
  emailPreset.value = preset
  const item = emailPresets[preset]
  if (!item) return
  emailForm.value.smtp_host = item.host
  emailForm.value.smtp_port = item.port
  emailForm.value.smtp_security = item.security
}

function emailPayload() {
  return {
    enabled: emailForm.value.enabled,
    recipient_email: emailForm.value.recipient_email.trim() || null,
    smtp_host: emailForm.value.smtp_host.trim() || null,
    smtp_port: Number(emailForm.value.smtp_port) || 465,
    smtp_security: emailForm.value.smtp_security,
    smtp_username: emailForm.value.smtp_username.trim() || null,
    smtp_password: emailForm.value.smtp_password || null,
    clear_smtp_password: emailForm.value.clear_smtp_password,
    from_email: emailForm.value.from_email.trim() || null,
    from_name: emailForm.value.from_name.trim() || null,
  }
}

async function loadEmailNotification() {
  emailBusy.value = true
  try {
    const data = await api('/system/email-notification')
    const port = Number(data?.smtp_port) || 465
    const security = (['ssl', 'starttls', 'none'].includes(data?.smtp_security) ? data.smtp_security : 'ssl') as
      | 'ssl'
      | 'starttls'
      | 'none'
    emailForm.value = {
      enabled: Boolean(data?.enabled),
      recipient_email: data?.recipient_email ?? '',
      smtp_host: data?.smtp_host ?? '',
      smtp_port: port,
      smtp_security: security,
      smtp_username: data?.smtp_username ?? '',
      smtp_password: '',
      clear_smtp_password: false,
      from_email: data?.from_email ?? '',
      from_name: data?.from_name ?? 'PolySports',
      smtp_password_configured: Boolean(data?.smtp_password_configured),
      subject: data?.subject || emailDefaultSubject,
    }
    emailPreset.value = inferEmailPreset(emailForm.value.smtp_host, port, security)
    emailReady.value = true
  } catch (e) {
    emailMessage.value = e instanceof Error ? e.message : '读取邮件通知设置失败'
  } finally {
    emailBusy.value = false
  }
}

async function saveEmailNotification() {
  emailBusy.value = true
  emailMessage.value = ''
  try {
    const data = await api('/system/email-notification', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf },
      body: JSON.stringify(emailPayload()),
    })
    emailForm.value.smtp_password = ''
    emailForm.value.clear_smtp_password = false
    if (typeof data?.smtp_password_configured === 'boolean') {
      emailForm.value.smtp_password_configured = data.smtp_password_configured
    }
    if (typeof data?.recipient_email === 'string') {
      emailForm.value.recipient_email = data.recipient_email
    }
    emailMessage.value = '下单邮件通知设置已保存。'
  } catch (e) {
    emailMessage.value = e instanceof Error ? e.message : '保存邮件通知设置失败'
  } finally {
    emailBusy.value = false
  }
}

async function sendTestEmail() {
  emailTestBusy.value = true
  emailMessage.value = ''
  try {
    const data = await api('/system/email-notification/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf },
      body: JSON.stringify(emailPayload()),
    })
    emailMessage.value = `测试邮件已发送至 ${data?.recipient_email || emailForm.value.recipient_email}。`
  } catch (e) {
    emailMessage.value = e instanceof Error ? e.message : '发送测试邮件失败'
  } finally {
    emailTestBusy.value = false
  }
}

const signOut = useSignOut(message)

onMounted(() => {
  void load()
  void loadLimits()
  void loadFootballDisplay()
  void loadEmailNotification()
})
let activated = false
onActivated(() => {
  if (!activated) {
    activated = true
    return
  }
  void load()
})
</script>

<template>
  <div class="app-layout">
    <AppSidebar :open="menuOpen" @toggle="menuOpen = !menuOpen" />
    <main class="workspace system-workspace">
      <AppTopbar breadcrumb="工作台 / 系统管理" :username="session.username" @sign-out="signOut" />
      <div class="page-heading sys-heading">
        <div>
          <p class="eyebrow">SCHEDULE &amp; STATUS</p>
          <h1>同步与任务</h1>
          <p class="muted">同步时间使用 UTC；任务时间显示为 UTC+8。</p>
        </div>
      </div>
      <p v-if="message" role="status" class="form-message sys-banner">{{ message }}</p>

      <div class="sys-grid">
        <!-- 第 1 行：【足球赛事显示】 + 【交易限额】 -->
        <section class="welcome-card detail sys-card">
          <h2>足球赛事显示</h2>
          <p class="sys-desc">设置适用于全站足球赛事名单。同步任务照常运行。</p>
          <form v-if="footballOptions.length" class="sys-form" @submit.prevent="saveFootballDisplay">
            <label for="football-display-mode">显示范围</label>
            <select id="football-display-mode" v-model="footballDisplayMode">
              <option value="all">全部联赛</option>
              <option value="selected">仅勾选的联赛</option>
            </select>
            <fieldset v-if="footballDisplayMode === 'selected'" class="football-competitions">
              <legend>显示的联赛</legend>
              <div class="football-selection-actions">
                <button
                  type="button"
                  class="text-button"
                  @click="footballSelection = footballOptions.map(item => item.id)"
                >
                  全选
                </button>
                <button type="button" class="text-button" @click="footballSelection = []">清空</button>
              </div>
              <div class="football-option-grid">
                <label v-for="option in footballOptions" :key="option.id">
                  <input v-model="footballSelection" type="checkbox" :value="option.id"> {{ option.label }}
                </label>
              </div>
            </fieldset>
            <div class="sys-card-foot">
              <button class="sys-btn sys-btn-primary" :disabled="footballDisplayBusy">保存显示设置</button>
            </div>
          </form>
          <button v-else type="button" class="sys-btn" :disabled="footballDisplayBusy" @click="loadFootballDisplay">
            读取显示设置
          </button>
          <p v-if="footballDisplayMessage" role="status" class="sys-feedback">{{ footballDisplayMessage }}</p>
        </section>

        <section class="welcome-card detail sys-card">
          <h2>交易限额</h2>
          <p class="sys-desc">
            单场和组合共用每个钱包的买入额度。单笔上限按可用余额比例计算，最低按所填金额计算，最高为可用余额；时段总额上限按北京时间分为 12:00~23:59 与 00:00~11:59 分别统计。
          </p>
          <form v-if="limitsReady" class="sys-form" @submit.prevent="saveLimits">
            <div class="trade-limit-grid">
              <div>
                <label for="trade-limit-percent">单笔余额比例（%，留空关闭）</label>
                <input id="trade-limit-percent" v-model="limits.percent" inputmode="decimal" placeholder="6">
              </div>
              <div>
                <label for="trade-limit-floor">单笔上限最低值（pUSD）</label>
                <input id="trade-limit-floor" v-model="limits.floor" inputmode="decimal" required>
              </div>
              <div>
                <label for="trade-limit-afternoon">每钱包时段上限 · 北京时间 12:00~23:59（pUSD，留空关闭）</label>
                <input id="trade-limit-afternoon" v-model="limits.afternoon" inputmode="decimal" placeholder="留空不限">
              </div>
              <div>
                <label for="trade-limit-morning">每钱包时段上限 · 北京时间 00:00~11:59（pUSD，留空关闭）</label>
                <input id="trade-limit-morning" v-model="limits.morning" inputmode="decimal" placeholder="留空不限">
              </div>
            </div>
            <div class="sys-card-foot">
              <button class="sys-btn sys-btn-primary" :disabled="limitsBusy">保存交易限额</button>
            </div>
          </form>
          <button v-else type="button" class="sys-btn" :disabled="limitsBusy" @click="loadLimits">读取交易限额</button>
          <p v-if="limitsMessage" role="status" class="sys-feedback">{{ limitsMessage }}</p>
        </section>

        <!-- 第 2 行：【每日同步计划】 + 【服务配置状态】 -->
        <section class="welcome-card sys-card">
          <h2>每日同步计划</h2>
          <p class="sys-desc">
            足球和 NBA 赛程使用 Polymarket；每一行表示一个同步时间，默认每天两次。每种运动至少保留一个启用时间，修改仅影响未来尚未领取的任务。
          </p>
          <div class="sys-schedule-list">
            <div v-for="(item, index) in items" :key="index" class="schedule-row sys-schedule-row">
              <span class="sys-sport-tag">{{ item.sport === 'football' ? '足球' : 'NBA' }}</span>
              <input v-model="item.utc_time" type="time" :aria-label="`${item.sport} UTC 同步时间`" required>
              <span class="sys-time-note">UTC · {{ utc8(item.utc_time) }} UTC+8</span>
              <button class="text-button sys-del-link" :aria-label="`删除${item.sport}时间`" @click="items.splice(index, 1)">
                删除
              </button>
            </div>
          </div>
          <div class="sys-btn-row sys-card-foot">
            <button type="button" class="sys-btn" @click="add('football')">添加足球时间</button>
            <button type="button" class="sys-btn" @click="add('nba')">添加 NBA 时间</button>
            <button type="button" class="sys-btn sys-btn-primary" :disabled="busy" @click="save">保存计划</button>
          </div>
        </section>

        <section class="welcome-card detail sys-card">
          <h2>服务配置状态</h2>
          <div v-if="system?.configuration" class="sys-kv-list">
            <p>
              足球赛程来源：Polymarket（无需密钥） · API-Football 赛果绑定密钥：<strong>{{
                system.configuration.football_key_configured ? '已配置' : '未配置'
              }}</strong>
            </p>
            <p>
              NBA 赛程来源：Polymarket · BallDontLie 赛果绑定密钥：<strong>{{
                system.configuration.nba_key_configured ? '已配置' : '未配置'
              }}</strong>
            </p>
            <p>
              钱包数量：<strong>{{ system.configuration.wallet_count }}</strong> · 组合交易：<strong>{{
                system.configuration.combo_enabled ? '已启用' : '未启用'
              }}</strong>
            </p>
            <p>
              数据库：<strong>{{ system.database.status }}</strong> · 检查时间 {{ format(system.database.checked_at) }} UTC+8
            </p>
            <p v-for="source in system.sources" :key="source.sport">
              {{ source.sport === 'football' ? '足球' : 'NBA' }}最近同步：<strong>{{ source.status }}</strong> · 下次计划：{{
                source.next_due_at ? format(source.next_due_at) + ' UTC+8' : '未知'
              }}
            </p>
          </div>
          <p v-else class="sys-empty">服务配置状态暂不可用。</p>
        </section>

        <!-- 第 3 行：【后台状态】（顶部按钮） + 【同步日志】 -->
        <section class="welcome-card detail sys-card">
          <div class="sys-card-head">
            <h2>后台状态</h2>
            <div class="sys-btn-row">
              <button type="button" class="sys-btn sys-btn-primary" @click="enqueue('football')">手动同步足球</button>
              <button type="button" class="sys-btn sys-btn-primary" @click="enqueue('nba')">手动同步 NBA</button>
              <button type="button" class="sys-btn" @click="load">刷新状态</button>
            </div>
          </div>
          <div class="sys-kv-list">
            <p v-if="!workers.length" class="sys-empty">未发现 worker 心跳；请启动独立 worker。</p>
            <p v-for="worker in workers" :key="worker.id" class="sys-worker-line">
              <span
                class="sys-dot"
                :class="worker.state === 'running' ? 'is-ok' : worker.state === 'stopping' ? 'is-warn' : 'is-dead'"
              />
              <strong>{{
                worker.state === 'running' ? '运行中' : worker.state === 'stopping' ? '正在停止' : '心跳已过期'
              }}</strong>
              <span>· 最近心跳 {{ format(worker.last_seen_at) }} UTC+8</span>
            </p>
          </div>
        </section>

        <section class="welcome-card detail sys-card">
          <div class="sys-card-head">
            <h2>同步日志</h2>
            <span class="sys-meta-badge">最近 24 小时</span>
          </div>
          <p v-if="!syncRuns.length" class="sys-empty">最近 24 小时暂无同步记录。</p>
          <div v-else class="sys-scroll-box">
            <article v-for="run in syncRuns" :key="run.id" class="sys-log-item">
              <div class="sys-log-top">
                <strong>{{ run.sport === 'football' ? '足球' : 'NBA' }} · {{ run.provider }}</strong>
                <span>{{ run.trigger_type || '未知' }} · {{ run.status }}</span>
              </div>
              <p>
                计划：{{ format(run.scheduled_for || run.started_at) }} UTC+8 · 完成：{{
                  run.finished_at ? format(run.finished_at) + ' UTC+8' : '尚未完成'
                }}
              </p>
              <p v-if="run.window_start && run.window_end">
                时间窗：{{ format(run.window_start) }} 至 {{ format(run.window_end) }} UTC+8
              </p>
              <p>
                页数 {{ run.pages_fetched }} · 收到 {{ run.items_received }} · 更新 {{ run.items_upserted }}
                <span v-if="run.error_code">· {{ run.error_code }}</span>
              </p>
            </article>
          </div>
        </section>

        <!-- 第 4 行（页面最下方）：【任务状态】 + 【审计记录】 -->
        <section class="welcome-card detail sys-card">
          <div class="sys-card-head">
            <h2>任务状态</h2>
            <span class="sys-meta-badge">-20h ~ +24h</span>
          </div>
          <p class="sys-desc">显示过去 20 小时至未来 24 小时的任务，并列出对应比赛或订单。</p>
          <p v-if="!jobs.length" class="sys-empty">该时间范围内暂无任务。</p>
          <div v-else class="sys-scroll-box">
            <div v-for="job in jobs" :key="job.id" class="sys-job-row">
              <div class="sys-job-line">
                <strong>{{ jobKind(job.kind) }}</strong>
                <span class="sys-job-pill">{{ jobStatus(job.status) }}</span>
                <span>{{ format(job.due_at) }} UTC+8</span>
                <span :title="'累计领取次数，包含成功后的周期重排，不等于失败次数'">累计领取 {{ job.attempt_count }} 次</span>
                <span v-if="job.failure_count" class="sys-err-tag" :title="job.last_error_summary || ''">
                  连续异常/未决 {{ job.failure_count }} 次
                </span>
                <span v-if="job.last_error_code" class="sys-err-tag">
                  {{
                    job.last_error_code === 'retry_exhausted' || job.last_error_code === 'reconcile_stale'
                      ? '已停止自动重试'
                      : job.last_error_code
                  }}
                </span>
                <button class="text-button sys-mini-link" @click="showRuns(job)">查看记录</button>
              </div>
              <span v-if="job.target?.label" class="job-target sys-job-target">
                目标：{{ job.target.label }}<template v-if="job.target.starts_at"> · {{ format(job.target.starts_at) }} UTC+8</template><template v-if="job.target.game_status"> · {{ job.target.game_status }}</template><template v-if="job.target.state"> · {{ job.target.state }}</template>
              </span>
            </div>
          </div>
          <div v-if="selected" class="sys-attempts-box">
            <h3>任务尝试记录</h3>
            <p v-for="attempt in attempts" :key="attempt.attempt_no">
              第 {{ attempt.attempt_no }} 次 · {{ attempt.result }} · {{ format(attempt.started_at) }}<span v-if="attempt.error_code"> · {{ attempt.error_code }}</span>
            </p>
          </div>
        </section>

        <section class="welcome-card detail sys-card">
          <div class="sys-card-head">
            <h2>审计记录</h2>
            <span class="sys-meta-badge">最近 24 小时</span>
          </div>
          <p class="sys-desc">仅显示最近 24 小时。</p>
          <p v-if="!audit.length" class="sys-empty">最近 24 小时暂无审计记录。</p>
          <div v-else class="sys-scroll-box">
            <p v-for="event in audit" :key="event.id" class="sys-audit-line">
              <span class="sys-audit-time">{{ format(event.created_at) }} UTC+8</span>
              <strong>{{ event.action }}</strong>
              <span>· {{ event.entity_type || '未知' }}</span>
            </p>
          </div>
        </section>
      </div>

      <section class="welcome-card detail sys-card sys-wide-card">
        <div class="sys-card-head">
          <h2>下单邮件通知</h2>
          <span class="sys-meta-badge">固定主题</span>
        </div>
        <p class="sys-desc">
          确认下单成功后，自动将交易记录中的交易卡片内容发送至指定邮箱。固定主题：<strong>{{ emailForm.subject }}</strong>
        </p>
        <form v-if="emailReady" class="sys-form" @submit.prevent="saveEmailNotification">
          <label class="sys-checkbox-row" for="email-enabled">
            <input id="email-enabled" v-model="emailForm.enabled" type="checkbox">
            <span>启用下单邮件通知</span>
          </label>
          <div class="email-config-grid">
            <div>
              <label for="email-preset">发信服务预设</label>
              <select
                id="email-preset"
                :value="emailPreset"
                @change="applyEmailPreset(($event.target as HTMLSelectElement).value)"
              >
                <option value="custom">自定义 SMTP</option>
                <option value="gmail">Gmail (smtp.gmail.com:465 SSL)</option>
                <option value="qq">QQ 邮箱 (smtp.qq.com:465 SSL)</option>
                <option value="163">163 邮箱 (smtp.163.com:465 SSL)</option>
                <option value="zoho">Zoho Mail (smtp.zoho.com:465 SSL)</option>
                <option value="outlook">Outlook / 365 (smtp.office365.com:587 STARTTLS)</option>
              </select>
            </div>
            <div>
              <label for="email-recipient">收件人邮箱（多个地址请用逗号分隔）</label>
              <input
                id="email-recipient"
                v-model="emailForm.recipient_email"
                type="text"
                placeholder="name@example.com"
              >
            </div>
            <div>
              <label for="email-smtp-host">SMTP 发信服务器</label>
              <input
                id="email-smtp-host"
                v-model="emailForm.smtp_host"
                type="text"
                placeholder="smtp.example.com"
              >
            </div>
            <div class="email-port-security">
              <div>
                <label for="email-smtp-port">SMTP 端口</label>
                <input id="email-smtp-port" v-model.number="emailForm.smtp_port" type="number" min="1" max="65535">
              </div>
              <div>
                <label for="email-smtp-security">加密方式</label>
                <select id="email-smtp-security" v-model="emailForm.smtp_security">
                  <option value="ssl">SSL / TLS</option>
                  <option value="starttls">STARTTLS</option>
                  <option value="none">不加密</option>
                </select>
              </div>
            </div>
            <div>
              <label for="email-smtp-username">SMTP 登录账号</label>
              <input
                id="email-smtp-username"
                v-model="emailForm.smtp_username"
                type="text"
                autocomplete="username"
                placeholder="sender@example.com"
              >
            </div>
            <div>
              <label for="email-smtp-password">SMTP 密码 / 授权码</label>
              <input
                id="email-smtp-password"
                v-model="emailForm.smtp_password"
                type="password"
                autocomplete="new-password"
                :placeholder="emailForm.smtp_password_configured ? '已保存密码（留空保持不变）' : '请输入密码或应用专用授权码'"
              >
              <label v-if="emailForm.smtp_password_configured" class="sys-checkbox-row sys-subcheck" for="email-clear-password">
                <input id="email-clear-password" v-model="emailForm.clear_smtp_password" type="checkbox">
                <span>清除已保存密码</span>
              </label>
            </div>
            <div>
              <label for="email-from-email">发件人邮箱（留空则使用 SMTP 登录账号）</label>
              <input
                id="email-from-email"
                v-model="emailForm.from_email"
                type="email"
                placeholder="noreply@example.com"
              >
            </div>
            <div>
              <label for="email-from-name">发件人名称</label>
              <input id="email-from-name" v-model="emailForm.from_name" type="text" placeholder="PolySports">
            </div>
          </div>
          <div class="sys-btn-row sys-card-foot">
            <button
              type="button"
              class="sys-btn"
              :disabled="emailTestBusy || emailBusy"
              @click="sendTestEmail"
            >
              {{ emailTestBusy ? '发送中…' : '发送测试邮件' }}
            </button>
            <button class="sys-btn sys-btn-primary" :disabled="emailBusy || emailTestBusy">
              保存邮件设置
            </button>
          </div>
        </form>
        <button v-else type="button" class="sys-btn" :disabled="emailBusy" @click="loadEmailNotification">
          读取邮件设置
        </button>
        <p v-if="emailMessage" role="status" class="sys-feedback">{{ emailMessage }}</p>
      </section>
    </main>
  </div>
</template>

<style scoped>
.system-workspace { min-width: 0; }
.sys-heading { margin: 22px 0 14px; }
.sys-heading h1 { margin: 4px 0; font-size: 26px; }
.sys-heading .muted { margin: 0; font-size: 13px; }
.sys-banner { margin: 0 0 12px; min-height: 0; }

/* 四行两列栅格布局，窄屏自动回退为单列 */
.sys-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
  align-items: stretch;
}
@media (max-width: 980px) {
  .sys-grid { grid-template-columns: 1fr; }
}

/* 紧凑型卡片统一样式 */
.sys-card {
  margin: 0 !important;
  padding: 16px 18px !important;
  border-radius: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}
.sys-card h2 {
  margin: 0 !important;
  font-size: 16px;
  font-weight: 800;
  color: #19362c;
  letter-spacing: -.01em;
}
.sys-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.sys-desc {
  margin: 0 !important;
  font-size: 12px !important;
  line-height: 1.5 !important;
  color: #6f8277 !important;
}
.sys-meta-badge {
  padding: 2px 8px;
  border-radius: 999px;
  background: #edf4f0;
  color: #48695b;
  font-size: 11px;
  font-weight: 700;
}
.sys-empty {
  margin: 2px 0 0 !important;
  font-size: 12.5px !important;
  color: #7d9085 !important;
}
.sys-feedback {
  margin: 2px 0 0 !important;
  font-size: 12px !important;
  color: #1e664b !important;
  font-weight: 600;
}

/* 紧凑表单控件 */
.sys-form { margin: 0; display: grid; gap: 8px; }
.sys-form label {
  display: block;
  margin: 0 0 3px !important;
  font-size: 12px;
  font-weight: 700;
  color: #2c4a3e;
}
.sys-form input,
.sys-form select {
  width: 100%;
  height: 34px;
  margin: 0 !important;
  padding: 0 10px;
  border: 1px solid #d2e1d8;
  border-radius: 7px;
  background: #fbfdfc;
  font-size: 13px;
  color: #1c2d29;
  box-sizing: border-box;
}
.sys-form input:focus,
.sys-form select:focus {
  outline: none;
  border-color: #247558;
  box-shadow: 0 0 0 2px rgba(36, 117, 88, .14);
  background: #fff;
}
.trade-limit-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 12px;
}
@media (max-width: 560px) {
  .trade-limit-grid { grid-template-columns: 1fr; }
}

.football-competitions {
  min-width: 0;
  margin: 2px 0;
  padding: 8px 10px;
  border: 1px solid #dce8e0;
  border-radius: 8px;
  background: #f9fcfa;
}
.football-competitions legend { font-size: 11.5px; font-weight: 700; color: #3a5c4d; padding: 0 4px; }
.football-selection-actions { display: flex; gap: 10px; margin-bottom: 4px; font-size: 12px; }
.football-option-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(96px, 1fr));
  gap: 4px 10px;
  max-height: 132px;
  overflow: auto;
}
.football-option-grid label {
  display: flex !important;
  align-items: center;
  gap: 5px;
  margin: 0 !important;
  font-size: 12px;
  font-weight: 500;
}
.football-option-grid input { width: auto; height: auto; margin: 0 !important; }

/* 统一紧凑按钮组 */
.sys-btn-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.sys-card-foot { margin-top: auto; padding-top: 4px; }
.sys-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 30px;
  padding: 0 11px;
  border: 1px solid #c6dad0;
  border-radius: 7px;
  background: #fff;
  color: #215943;
  font-size: 12px;
  font-weight: 700;
  line-height: 1;
  transition: background .15s ease, border-color .15s ease;
}
.sys-btn:hover:not(:disabled) { background: #eef7f2; border-color: #97bfac; }
.sys-btn-primary {
  border-color: #1c6d50;
  background: #1c6d50;
  color: #fff;
}
.sys-btn-primary:hover:not(:disabled) { background: #15563f; border-color: #15563f; }
.sys-btn:disabled { opacity: .55; cursor: not-allowed; }

/* 同步计划列表紧凑化 */
.sys-schedule-list { display: grid; gap: 0; }
.sys-schedule-row {
  padding: 5px 0;
  gap: 8px;
  font-size: 12.5px;
}
.sys-schedule-row input {
  padding: 3px 7px;
  height: 28px;
  font-size: 12.5px;
}
.sys-sport-tag {
  min-width: 34px;
  font-weight: 700;
  color: #214a3b;
}
.sys-time-note { color: #64796e; font-size: 12px; font-variant-numeric: tabular-nums; }
.sys-del-link { margin-left: auto; font-size: 12px; color: #9a4242; }

/* 状态键值与日志列表紧凑限高滚动 */
.sys-kv-list { display: grid; gap: 5px; }
.sys-kv-list p {
  margin: 0 !important;
  padding: 5px 8px;
  border-radius: 6px;
  background: #f7faf8;
  border: 1px solid #ebf1ed;
  font-size: 12.5px !important;
  line-height: 1.45 !important;
  color: #43594e !important;
}
.sys-kv-list strong { color: #193b2f; }
.sys-worker-line { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.sys-dot { width: 8px; height: 8px; border-radius: 50%; flex: none; background: #9aa8a0; }
.sys-dot.is-ok { background: #188659; }
.sys-dot.is-warn { background: #d4881c; }
.sys-dot.is-dead { background: #c24141; }

.sys-scroll-box {
  display: grid;
  gap: 6px;
  max-height: 240px;
  overflow: auto;
  padding-right: 2px;
}
.sys-log-item {
  padding: 7px 9px;
  border-radius: 8px;
  background: #f8fbf9;
  border: 1px solid #e6efe9;
  display: grid;
  gap: 2px;
}
.sys-log-top {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: #214537;
}
.sys-log-item p {
  margin: 0 !important;
  font-size: 11.5px !important;
  line-height: 1.4 !important;
  color: #5d7267 !important;
}

.sys-job-row {
  padding: 6px 8px;
  border-radius: 7px;
  background: #f8fbf9;
  border: 1px solid #e7f0ea;
  display: grid;
  gap: 2px;
}
.sys-job-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  font-size: 12px;
  color: #3f564a;
}
.sys-job-line strong { color: #1b3d30; }
.sys-job-pill {
  padding: 1px 6px;
  border-radius: 999px;
  background: #e6f1eb;
  color: #225e46;
  font-size: 11px;
  font-weight: 700;
}
.sys-err-tag { color: #a33b3b; font-weight: 700; }
.sys-mini-link { margin-left: auto; font-size: 12px; padding: 0; }
.sys-job-target { margin: 0; font-size: 11.5px; line-height: 1.4; color: #64796e; }

.sys-attempts-box {
  margin-top: 4px;
  padding: 8px 10px;
  border-radius: 8px;
  background: #f3f8f5;
  border: 1px solid #dce9e1;
}
.sys-attempts-box h3 { margin: 0 0 4px; font-size: 12.5px; color: #1e4234; }
.sys-attempts-box p { margin: 2px 0 !important; font-size: 11.5px !important; line-height: 1.4 !important; }

.sys-audit-line {
  margin: 0 !important;
  padding: 5px 8px;
  border-radius: 6px;
  background: #f8fbf9;
  border: 1px solid #e8f0eb;
  font-size: 12px !important;
  line-height: 1.4 !important;
  color: #496054 !important;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.sys-audit-time { color: #74887d; font-variant-numeric: tabular-nums; }
.sys-wide-card { margin-top: 14px !important; }
.sys-checkbox-row {
  display: flex !important;
  align-items: center;
  gap: 8px;
  margin: 0 !important;
  cursor: pointer;
}
.sys-checkbox-row input { width: auto !important; height: auto !important; margin: 0 !important; }
.sys-subcheck { margin-top: 5px !important; font-weight: 500 !important; color: #5c7367 !important; }
.email-config-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 12px;
}
.email-port-security {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}
@media (max-width: 720px) {
  .email-config-grid { grid-template-columns: 1fr; }
}
</style>
