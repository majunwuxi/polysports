import { formatDateTimeSeconds } from './format'
import { matchOption } from './matchOption'

export const MIN_LEGS_PER_PAGE = 8

export interface ExportLeg {
  home: string
  away: string
  matchup: string
  option: string
  startsAtText: string
  pollAtText: string
}

export interface ExportTradeItem {
  id: string
  kind: 'single' | 'combo'
  createdAtRaw: string
  createdAtMs: number
  createdAtText: string
  directionLabel: string
  typeBadge: string
  amountText: string
  amountNumber: number | null
  sharesText: string
  legCount: number
  legs: ExportLeg[]
}

export interface ExportImagePage {
  pageIndex: number
  pageCount: number
  trades: ExportTradeItem[]
  legCount: number
  totalAmount: number | null
}

export interface ExportPosterMeta {
  date: string
  filterLabel?: string
  generatedAtText?: string
}

export interface RenderedTradePng {
  page: ExportImagePage
  dataUrl: string
  filename: string
}

function toFiniteNumber(value: unknown): number | null {
  if (value === null || value === undefined || value === '') return null
  const num = Number(value)
  return Number.isFinite(num) ? num : null
}

function formatDecimalText(value: unknown, maxDecimals = 4): string | null {
  const num = toFiniteNumber(value)
  if (num === null) return null
  const fixed = num.toFixed(maxDecimals).replace(/\.?0+$/, '')
  return fixed === '-0' ? '0' : fixed
}

function formatTimeUtc8(raw: string | null | undefined, emptyText: string): string {
  if (!raw) return emptyText
  const formatted = formatDateTimeSeconds(raw)
  return formatted === '未知' ? emptyText : `${formatted} UTC+8`
}

function formatLegOption(
  sport: string | undefined,
  question: string | undefined,
  outcome: string | undefined,
  homeSource: string | undefined,
  homeZh: string | undefined,
  awaySource: string | undefined,
  awayZh: string | undefined,
): string {
  const formatted = matchOption(
    question || '',
    outcome || '',
    {
      sport,
      home_team: { source_name: homeSource, name_zh: homeZh },
      away_team: { source_name: awaySource, name_zh: awayZh },
    },
    false,
  )
  return formatted || outcome || question || '选项信息未知'
}

export function normalizeTradeForImage(trade: any): ExportTradeItem {
  const createdAtRaw = String(trade?.created_at || '')
  const parsedCreated = Date.parse(createdAtRaw)
  const createdAtMs = Number.isFinite(parsedCreated) ? parsedCreated : 0
  const createdAtText = formatTimeUtc8(createdAtRaw, '时间未知')

  if (trade?.kind === 'single') {
    const matchedNum = toFiniteNumber(trade.matched_size)
    const sizeNum = toFiniteNumber(trade.size)
    const priceNum = toFiniteNumber(trade.limit_price)
    const filledAmountNum = toFiniteNumber(trade.filled_amount)

    const effectiveAmount =
      filledAmountNum !== null
        ? filledAmountNum
        : matchedNum !== null && matchedNum > 0 && priceNum !== null
          ? matchedNum * priceNum
          : sizeNum !== null && priceNum !== null
            ? sizeNum * priceNum
            : null

    const effectiveShares =
      matchedNum !== null && matchedNum > 0 ? matchedNum : sizeNum

    const amountFormatted = formatDecimalText(effectiveAmount, 2)
    const sharesFormatted = formatDecimalText(effectiveShares, 4)

    const home = String(trade.home || '主队待定')
    const away = String(trade.away || '客队待定')
    const option = formatLegOption(
      trade.sport,
      trade.market_question,
      trade.outcome_label,
      trade.home_source_name || home,
      home,
      trade.away_source_name || away,
      away,
    )
    const pollRaw = trade.next_poll_at || trade.first_poll_at || null

    return {
      id: String(trade.id || ''),
      kind: 'single',
      createdAtRaw,
      createdAtMs,
      createdAtText,
      directionLabel: trade.side === 'SELL' ? '卖出' : '买入',
      typeBadge: '单场单关',
      amountText: amountFormatted !== null ? `${amountFormatted} pUSD` : '待核实',
      amountNumber: effectiveAmount,
      sharesText: sharesFormatted !== null ? `${sharesFormatted} 份` : '待核实',
      legCount: 1,
      legs: [
        {
          home,
          away,
          matchup: `${home} vs ${away}`,
          option,
          startsAtText: formatTimeUtc8(trade.starts_at, '待定'),
          pollAtText: formatTimeUtc8(pollRaw, '未排期'),
        },
      ],
    }
  }

  const rawLegs: any[] = Array.isArray(trade?.legs) ? trade.legs : []
  const legs: ExportLeg[] = rawLegs.map((leg) => {
    const home = String(leg?.home || '主队待定')
    const away = String(leg?.away || '客队待定')
    const pollRaw = leg?.next_poll_at || leg?.first_poll_at || null
    return {
      home,
      away,
      matchup: `${home} vs ${away}`,
      option: formatLegOption(
        leg?.sport,
        leg?.market_question,
        leg?.outcome_label,
        leg?.home_source_name || home,
        home,
        leg?.away_source_name || away,
        away,
      ),
      startsAtText: formatTimeUtc8(leg?.starts_at, '待定'),
      pollAtText: formatTimeUtc8(pollRaw, '未排期'),
    }
  })

  const rawCost =
    trade?.buy_summary?.cost ??
    trade?.fill?.cost ??
    trade?.quote?.total_required ??
    (trade?.direction === 'BUY' ? trade?.quantity : null)
  const rawShares =
    trade?.buy_summary?.size ??
    trade?.fill?.size ??
    trade?.quote?.net_receive ??
    (trade?.direction === 'SELL' ? trade?.quantity : null)

  const amountNum = toFiniteNumber(rawCost)
  const sharesNum = toFiniteNumber(rawShares)
  const estimated = Boolean(trade?.buy_summary?.estimated)
  const amountFormatted = formatDecimalText(amountNum, 2)
  const sharesFormatted = formatDecimalText(sharesNum, 4)
  const legCount = Math.max(1, legs.length)

  return {
    id: String(trade?.id || ''),
    kind: 'combo',
    createdAtRaw,
    createdAtMs,
    createdAtText,
    directionLabel: trade?.direction === 'SELL' ? '卖出' : '买入',
    typeBadge: `组合 · ${legCount}串1`,
    amountText: amountFormatted !== null ? `${estimated ? '约 ' : ''}${amountFormatted} pUSD` : '待核实',
    amountNumber: amountNum,
    sharesText: sharesFormatted !== null ? `${sharesFormatted} 份` : '待核实',
    legCount,
    legs:
      legs.length > 0
        ? legs
        : [
            {
              home: '未知',
              away: '未知',
              matchup: '赛程明细缺失',
              option: '选项信息未知',
              startsAtText: '待定',
              pollAtText: '未排期',
            },
          ],
  }
}

export function packTradesIntoImagePages(
  trades: ExportTradeItem[],
  minLegsPerPage = MIN_LEGS_PER_PAGE,
): ExportImagePage[] {
  if (!trades.length) return []

  const sorted = [...trades].sort((a, b) => {
    if (a.createdAtMs !== b.createdAtMs) return a.createdAtMs - b.createdAtMs
    return a.id.localeCompare(b.id)
  })

  const suffixLegs = new Array<number>(sorted.length + 1).fill(0)
  for (let i = sorted.length - 1; i >= 0; i -= 1) {
    suffixLegs[i] = suffixLegs[i + 1] + sorted[i].legCount
  }

  const buckets: ExportTradeItem[][] = []
  let current: ExportTradeItem[] = []
  let currentLegs = 0

  for (let i = 0; i < sorted.length; i += 1) {
    const item = sorted[i]
    current.push(item)
    currentLegs += item.legCount

    const remainingLegs = suffixLegs[i + 1]
    if (currentLegs >= minLegsPerPage && remainingLegs >= minLegsPerPage) {
      buckets.push(current)
      current = []
      currentLegs = 0
    }
  }
  if (current.length > 0) {
    buckets.push(current)
  }

  const pageCount = buckets.length
  return buckets.map((bucket, idx) => {
    const legCount = bucket.reduce((sum, t) => sum + t.legCount, 0)
    const knownAmounts = bucket
      .map((t) => t.amountNumber)
      .filter((v): v is number => v !== null && Number.isFinite(v))
    const totalAmount =
      knownAmounts.length > 0 ? knownAmounts.reduce((sum, v) => sum + v, 0) : null
    return {
      pageIndex: idx + 1,
      pageCount,
      trades: bucket,
      legCount,
      totalAmount,
    }
  })
}

const FONT_STACK = '"PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", system-ui, -apple-system, sans-serif'

function drawRoundedRect(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  r: number,
) {
  const radius = Math.min(r, w / 2, h / 2)
  ctx.beginPath()
  ctx.moveTo(x + radius, y)
  ctx.arcTo(x + w, y, x + w, y + h, radius)
  ctx.arcTo(x + w, y + h, x, y + h, radius)
  ctx.arcTo(x, y + h, x, y, radius)
  ctx.arcTo(x, y, x + w, y, radius)
  ctx.closePath()
}

function wrapText(
  ctx: CanvasRenderingContext2D,
  text: string,
  maxWidth: number,
): string[] {
  const source = String(text || '')
  if (!source) return ['']
  const lines: string[] = []
  let current = ''
  for (const ch of source) {
    const candidate = current + ch
    if (ctx.measureText(candidate).width > maxWidth && current.length > 0) {
      lines.push(current)
      current = ch
    } else {
      current = candidate
    }
  }
  if (current) lines.push(current)
  return lines
}

function formatTotalAmount(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return '待核实'
  return `${value.toFixed(2).replace(/\.?0+$/, '')} pUSD`
}

interface MeasuredLeg {
  leg: ExportLeg
  matchupLines: string[]
  optionLines: string[]
  optionPillWidths: number[]
  height: number
}

interface MeasuredCard {
  trade: ExportTradeItem
  legs: MeasuredLeg[]
  height: number
  headerHeight: number
}

export function renderTradePageCanvas(
  page: ExportImagePage,
  meta: ExportPosterMeta,
): HTMLCanvasElement {
  const LOGICAL_WIDTH = 1080
  const DPR = 2
  const OUTER_PAD = 36
  const POSTER_X = OUTER_PAD
  const POSTER_W = LOGICAL_WIDTH - OUTER_PAD * 2
  const CONTENT_PAD_X = 36
  const CARD_X = POSTER_X + CONTENT_PAD_X
  const CARD_W = POSTER_W - CONTENT_PAD_X * 2
  const CARD_GAP = 22
  const HEADER_H = 264
  const BODY_TOP_PAD = 30
  const BODY_BOTTOM_PAD = 26
  const FOOTER_H = 74

  const measureCanvas = document.createElement('canvas')
  measureCanvas.width = 1
  measureCanvas.height = 1
  const mctx = measureCanvas.getContext('2d')
  if (!mctx) throw new Error('浏览器不支持 Canvas 2D 渲染。')

  const cards: MeasuredCard[] = page.trades.map((trade) => {
    const headerHeight = 68
    const legInnerX = 76
    const legContentW = CARD_W - legInnerX - 24
    const measuredLegs: MeasuredLeg[] = trade.legs.map((leg) => {
      mctx.font = `700 18px ${FONT_STACK}`
      const matchupLines = wrapText(mctx, leg.matchup, legContentW)

      mctx.font = `600 15px ${FONT_STACK}`
      const optionLines = wrapText(mctx, leg.option, legContentW - 24)
      const optionPillWidths = optionLines.map((line) =>
        Math.min(legContentW, mctx.measureText(line).width + 24),
      )

      const matchupH = matchupLines.length * 25
      const optionH = optionLines.length * 24 + 8
      const timeH = 24
      const height = 16 + matchupH + 8 + optionH + 8 + timeH + 16
      return { leg, matchupLines, optionLines, optionPillWidths, height }
    })

    const totalLegsH = measuredLegs.reduce((sum, l) => sum + l.height, 0)
    return {
      trade,
      legs: measuredLegs,
      headerHeight,
      height: headerHeight + totalLegsH,
    }
  })

  const cardsTotalH =
    cards.reduce((sum, c) => sum + c.height, 0) +
    Math.max(0, cards.length - 1) * CARD_GAP
  const POSTER_H = HEADER_H + BODY_TOP_PAD + cardsTotalH + BODY_BOTTOM_PAD + FOOTER_H
  const TOTAL_H = POSTER_H + OUTER_PAD * 2

  const canvas = document.createElement('canvas')
  canvas.width = LOGICAL_WIDTH * DPR
  canvas.height = TOTAL_H * DPR
  const ctx = canvas.getContext('2d')
  if (!ctx) throw new Error('浏览器不支持 Canvas 2D 渲染。')
  ctx.scale(DPR, DPR)

  // Soft outer backdrop
  ctx.fillStyle = '#edf3ef'
  ctx.fillRect(0, 0, LOGICAL_WIDTH, TOTAL_H)

  // Subtle decorative dots/glow on outer frame
  const bgGlow = ctx.createRadialGradient(
    LOGICAL_WIDTH - 100,
    80,
    10,
    LOGICAL_WIDTH - 100,
    80,
    420,
  )
  bgGlow.addColorStop(0, 'rgba(45, 131, 103, 0.10)')
  bgGlow.addColorStop(1, 'rgba(237, 243, 239, 0)')
  ctx.fillStyle = bgGlow
  ctx.fillRect(0, 0, LOGICAL_WIDTH, TOTAL_H)

  // Main elevated poster surface
  const posterY = OUTER_PAD
  ctx.save()
  ctx.shadowColor = 'rgba(17, 53, 43, 0.12)'
  ctx.shadowBlur = 32
  ctx.shadowOffsetY = 12
  drawRoundedRect(ctx, POSTER_X, posterY, POSTER_W, POSTER_H, 28)
  ctx.fillStyle = '#ffffff'
  ctx.fill()
  ctx.restore()

  // Clip inner poster content
  ctx.save()
  drawRoundedRect(ctx, POSTER_X, posterY, POSTER_W, POSTER_H, 28)
  ctx.clip()

  // Hero header gradient
  const heroGrad = ctx.createLinearGradient(
    POSTER_X,
    posterY,
    POSTER_X + POSTER_W,
    posterY + HEADER_H,
  )
  heroGrad.addColorStop(0, '#0f3027')
  heroGrad.addColorStop(0.55, '#194d3f')
  heroGrad.addColorStop(1, '#256c57')
  ctx.fillStyle = heroGrad
  ctx.fillRect(POSTER_X, posterY, POSTER_W, HEADER_H)

  // Decorative arcs inside hero header
  ctx.save()
  ctx.strokeStyle = 'rgba(255, 255, 255, 0.08)'
  ctx.lineWidth = 1.5
  ctx.beginPath()
  ctx.arc(POSTER_X + POSTER_W - 60, posterY + 260, 220, 0, Math.PI * 2)
  ctx.stroke()
  ctx.strokeStyle = 'rgba(255, 255, 255, 0.05)'
  ctx.beginPath()
  ctx.arc(POSTER_X + POSTER_W - 60, posterY + 260, 290, 0, Math.PI * 2)
  ctx.stroke()
  const accentGlow = ctx.createRadialGradient(
    POSTER_X + POSTER_W - 120,
    posterY + 10,
    10,
    POSTER_X + POSTER_W - 120,
    posterY + 10,
    300,
  )
  accentGlow.addColorStop(0, 'rgba(131, 210, 173, 0.22)')
  accentGlow.addColorStop(1, 'rgba(131, 210, 173, 0)')
  ctx.fillStyle = accentGlow
  ctx.fillRect(POSTER_X, posterY, POSTER_W, HEADER_H)
  ctx.restore()

  // Brand pill & page pill
  const headerPadX = 40
  drawRoundedRect(ctx, POSTER_X + headerPadX, posterY + 34, 152, 30, 15)
  ctx.fillStyle = 'rgba(255, 255, 255, 0.14)'
  ctx.fill()
  ctx.strokeStyle = 'rgba(255, 255, 255, 0.22)'
  ctx.lineWidth = 1
  ctx.stroke()
  ctx.font = `700 12px ${FONT_STACK}`
  ctx.fillStyle = '#c5f0dc'
  ctx.textBaseline = 'middle'
  ctx.textAlign = 'left'
  ctx.fillText('●  POLYSPORTS', POSTER_X + headerPadX + 16, posterY + 49.5)

  // Page badge on top right
  const pageText = `第 ${page.pageIndex} / ${page.pageCount} 张`
  ctx.font = `700 13px ${FONT_STACK}`
  const pageBadgeW = Math.max(108, ctx.measureText(pageText).width + 32)
  const pageBadgeX = POSTER_X + POSTER_W - headerPadX - pageBadgeW
  drawRoundedRect(ctx, pageBadgeX, posterY + 34, pageBadgeW, 30, 15)
  ctx.fillStyle = 'rgba(255, 255, 255, 0.14)'
  ctx.fill()
  ctx.strokeStyle = 'rgba(255, 255, 255, 0.22)'
  ctx.stroke()
  ctx.fillStyle = '#eaf6ef'
  ctx.textAlign = 'center'
  ctx.fillText(pageText, pageBadgeX + pageBadgeW / 2, posterY + 49.5)

  // Main title & date subtitle
  ctx.textAlign = 'left'
  ctx.font = `800 36px ${FONT_STACK}`
  ctx.fillStyle = '#ffffff'
  ctx.fillText('每日下单记录', POSTER_X + headerPadX, posterY + 104)

  const subtitle = `${meta.date} · UTC+8${meta.filterLabel ? `  |  ${meta.filterLabel}` : ''}`
  ctx.font = `500 15px ${FONT_STACK}`
  ctx.fillStyle = 'rgba(220, 240, 230, 0.88)'
  ctx.fillText(subtitle, POSTER_X + headerPadX, posterY + 138)

  // 3 Glass KPI tiles
  const kpiY = posterY + 166
  const kpiGap = 16
  const kpiW = (POSTER_W - headerPadX * 2 - kpiGap * 2) / 3
  const kpiH = 72
  const kpis = [
    { label: '本图订单数', value: `${page.trades.length} 笔` },
    { label: '包含比赛场次', value: `${page.legCount} 场` },
    { label: '本图合计金额', value: formatTotalAmount(page.totalAmount) },
  ]
  kpis.forEach((kpi, idx) => {
    const x = POSTER_X + headerPadX + idx * (kpiW + kpiGap)
    drawRoundedRect(ctx, x, kpiY, kpiW, kpiH, 14)
    ctx.fillStyle = 'rgba(255, 255, 255, 0.10)'
    ctx.fill()
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.18)'
    ctx.lineWidth = 1
    ctx.stroke()

    ctx.textAlign = 'left'
    ctx.font = `500 12px ${FONT_STACK}`
    ctx.fillStyle = 'rgba(216, 238, 227, 0.78)'
    ctx.fillText(kpi.label, x + 18, kpiY + 24)

    ctx.font = `800 22px ${FONT_STACK}`
    ctx.fillStyle = '#ffffff'
    ctx.fillText(kpi.value, x + 18, kpiY + 51)
  })

  // Render trade cards
  let cursorY = posterY + HEADER_H + BODY_TOP_PAD
  cards.forEach((card, cardIdx) => {
    const { trade } = card
    const isCombo = trade.kind === 'combo'
    const accent = isCombo ? '#b7791f' : '#1d7a59'
    const badgeBg = isCombo ? '#fdf3df' : '#e3f4ec'
    const badgeText = isCombo ? '#8c560b' : '#146245'
    const cardHeaderBg = isCombo ? '#fcfaf5' : '#f6faf7'

    // Card container with soft shadow
    ctx.save()
    ctx.shadowColor = 'rgba(17, 53, 43, 0.05)'
    ctx.shadowBlur = 14
    ctx.shadowOffsetY = 4
    drawRoundedRect(ctx, CARD_X, cursorY, CARD_W, card.height, 16)
    ctx.fillStyle = '#ffffff'
    ctx.fill()
    ctx.restore()

    // Clip card for header background & left accent bar
    ctx.save()
    drawRoundedRect(ctx, CARD_X, cursorY, CARD_W, card.height, 16)
    ctx.clip()

    // Card header band
    ctx.fillStyle = cardHeaderBg
    ctx.fillRect(CARD_X, cursorY, CARD_W, card.headerHeight)

    // Left accent stripe
    ctx.fillStyle = accent
    ctx.fillRect(CARD_X, cursorY, 6, card.height)

    // Header bottom divider
    ctx.strokeStyle = '#e5ede8'
    ctx.lineWidth = 1
    ctx.beginPath()
    ctx.moveTo(CARD_X, cursorY + card.headerHeight)
    ctx.lineTo(CARD_X + CARD_W, cursorY + card.headerHeight)
    ctx.stroke()

    // Order index chip
    const idxLabel = `#${String(cardIdx + 1).padStart(2, '0')}`
    drawRoundedRect(ctx, CARD_X + 22, cursorY + 20, 42, 28, 8)
    ctx.fillStyle = accent
    ctx.fill()
    ctx.font = `800 13px ${FONT_STACK}`
    ctx.fillStyle = '#ffffff'
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    ctx.fillText(idxLabel, CARD_X + 43, cursorY + 34.5)

    // Type badge
    ctx.font = `700 12.5px ${FONT_STACK}`
    const badgeLabel = `${trade.typeBadge} · ${trade.directionLabel}`
    const badgeW = ctx.measureText(badgeLabel).width + 20
    const badgeX = CARD_X + 74
    drawRoundedRect(ctx, badgeX, cursorY + 20, badgeW, 28, 8)
    ctx.fillStyle = badgeBg
    ctx.fill()
    ctx.fillStyle = badgeText
    ctx.textAlign = 'left'
    ctx.fillText(badgeLabel, badgeX + 10, cursorY + 34.5)

    // Placed at timestamp
    const timeX = badgeX + badgeW + 14
    ctx.font = `500 13px ${FONT_STACK}`
    ctx.fillStyle = '#5c7267'
    ctx.fillText(`下单：${trade.createdAtText}`, timeX, cursorY + 34.5)

    // Right side: Amount & Shares pills
    ctx.textAlign = 'right'
    const rightEdge = CARD_X + CARD_W - 22

    // Shares pill
    ctx.font = `700 13px ${FONT_STACK}`
    const sharesDisplay = `份额 ${trade.sharesText}`
    const sharesW = ctx.measureText(sharesDisplay).width + 20
    drawRoundedRect(ctx, rightEdge - sharesW, cursorY + 19, sharesW, 30, 8)
    ctx.fillStyle = '#eef4f0'
    ctx.fill()
    ctx.fillStyle = '#2b4f41'
    ctx.textAlign = 'center'
    ctx.fillText(sharesDisplay, rightEdge - sharesW / 2, cursorY + 34.5)

    // Amount pill (primary visual highlight)
    ctx.font = `800 14px ${FONT_STACK}`
    const amtDisplay = `金额 ${trade.amountText}`
    const amtW = ctx.measureText(amtDisplay).width + 22
    const amtX = rightEdge - sharesW - 10 - amtW
    drawRoundedRect(ctx, amtX, cursorY + 18, amtW, 32, 8)
    ctx.fillStyle = isCombo ? '#f7e6c4' : '#d8f0e4'
    ctx.fill()
    ctx.fillStyle = isCombo ? '#7a4906' : '#0f543a'
    ctx.textAlign = 'center'
    ctx.fillText(amtDisplay, amtX + amtW / 2, cursorY + 34.5)

    // Legs rows
    let legY = cursorY + card.headerHeight
    card.legs.forEach((mLeg, legIdx) => {
      if (legIdx > 0) {
        ctx.save()
        ctx.strokeStyle = '#e1ebe5'
        ctx.lineWidth = 1
        ctx.setLineDash([5, 5])
        ctx.beginPath()
        ctx.moveTo(CARD_X + 22, legY)
        ctx.lineTo(CARD_X + CARD_W - 22, legY)
        ctx.stroke()
        ctx.restore()
      }

      // Leg number circle
      const circleX = CARD_X + 43
      const circleY = legY + 30
      ctx.beginPath()
      ctx.arc(circleX, circleY, 13, 0, Math.PI * 2)
      ctx.fillStyle = isCombo ? '#fbf0d9' : '#e8f4ee'
      ctx.fill()
      ctx.font = `700 12px ${FONT_STACK}`
      ctx.fillStyle = accent
      ctx.textAlign = 'center'
      ctx.textBaseline = 'middle'
      ctx.fillText(String(legIdx + 1), circleX, circleY + 0.5)

      const textX = CARD_X + 76
      let lineY = legY + 16
      ctx.textAlign = 'left'
      ctx.textBaseline = 'top'

      // Matchup teams
      ctx.font = `700 18px ${FONT_STACK}`
      ctx.fillStyle = '#153129'
      mLeg.matchupLines.forEach((line) => {
        ctx.fillText(line, textX, lineY)
        lineY += 25
      })

      // Option highlight pill
      lineY += 8
      ctx.font = `600 15px ${FONT_STACK}`
      const maxPillW = Math.max(...mLeg.optionPillWidths)
      const pillH = mLeg.optionLines.length * 24 + 8
      drawRoundedRect(ctx, textX, lineY, maxPillW, pillH, 8)
      ctx.fillStyle = '#ecf6f1'
      ctx.fill()
      ctx.strokeStyle = '#cce4d7'
      ctx.lineWidth = 1
      ctx.stroke()

      ctx.fillStyle = '#166146'
      mLeg.optionLines.forEach((line, oi) => {
        ctx.fillText(line, textX + 12, lineY + 6 + oi * 24)
      })
      lineY += pillH + 10

      // Start time & Scheduled result poll time
      ctx.font = `500 13px ${FONT_STACK}`
      ctx.fillStyle = '#62786d'
      const timeMeta = `开赛：${mLeg.leg.startsAtText}   ·   预定查果：${mLeg.leg.pollAtText}`
      ctx.fillText(timeMeta, textX, lineY)

      legY += mLeg.height
    })

    ctx.restore()

    // Crisp outer border on card
    drawRoundedRect(ctx, CARD_X, cursorY, CARD_W, card.height, 16)
    ctx.strokeStyle = '#dce8e0'
    ctx.lineWidth = 1.2
    ctx.stroke()

    cursorY += card.height + CARD_GAP
  })

  // Footer band
  const footerY = posterY + POSTER_H - FOOTER_H
  ctx.fillStyle = '#f6faf7'
  ctx.fillRect(POSTER_X, footerY, POSTER_W, FOOTER_H)
  ctx.strokeStyle = '#e3ece6'
  ctx.lineWidth = 1
  ctx.beginPath()
  ctx.moveTo(POSTER_X, footerY)
  ctx.lineTo(POSTER_X + POSTER_W, footerY)
  ctx.stroke()

  ctx.textBaseline = 'middle'
  ctx.font = `600 12.5px ${FONT_STACK}`
  ctx.fillStyle = '#4e6b5e'
  ctx.textAlign = 'left'
  ctx.fillText(
    `PolySports · 交易记录导出（每图 ≥ ${MIN_LEGS_PER_PAGE} 场 / 组合不拆分）`,
    POSTER_X + CONTENT_PAD_X,
    footerY + FOOTER_H / 2,
  )

  ctx.textAlign = 'right'
  ctx.font = `500 12.5px ${FONT_STACK}`
  ctx.fillStyle = '#71877c'
  const generatedText = meta.generatedAtText || `${formatDateTimeSeconds(new Date())} UTC+8`
  ctx.fillText(
    `生成于 ${generatedText}  ·  第 ${page.pageIndex}/${page.pageCount} 张`,
    POSTER_X + POSTER_W - CONTENT_PAD_X,
    footerY + FOOTER_H / 2,
  )

  ctx.restore()

  // Subtle poster border
  drawRoundedRect(ctx, POSTER_X, posterY, POSTER_W, POSTER_H, 28)
  ctx.strokeStyle = '#d4e2d9'
  ctx.lineWidth = 1.5
  ctx.stroke()

  return canvas
}

export function renderTradePagesToPngs(
  trades: any[],
  meta: { date: string; filterLabel?: string; minLegsPerPage?: number },
): RenderedTradePng[] {
  const normalized = trades.map(normalizeTradeForImage)
  const pages = packTradesIntoImagePages(normalized, meta.minLegsPerPage ?? MIN_LEGS_PER_PAGE)
  const generatedAtText = `${formatDateTimeSeconds(new Date())} UTC+8`
  return pages.map((page) => {
    const canvas = renderTradePageCanvas(page, {
      date: meta.date,
      filterLabel: meta.filterLabel,
      generatedAtText,
    })
    const dataUrl = canvas.toDataURL('image/png')
    const filename =
      page.pageCount > 1
        ? `polysports-trades-${meta.date}-p${page.pageIndex}.png`
        : `polysports-trades-${meta.date}.png`
    return { page, dataUrl, filename }
  })
}
