import { describe, expect, it } from 'vitest'
import {
  normalizeTradeForImage,
  packTradesIntoImagePages,
  type ExportTradeItem,
} from '../src/utils/tradeImageExport'

function makeItem(id: string, kind: 'single' | 'combo', legCount: number, minuteOffset: number): ExportTradeItem {
  const baseMs = Date.parse('2026-12-20T04:00:00Z') + minuteOffset * 60_000
  return {
    id,
    kind,
    createdAtRaw: new Date(baseMs).toISOString(),
    createdAtMs: baseMs,
    createdAtText: '2026/12/20 12:00:00 UTC+8',
    directionLabel: '买入',
    typeBadge: kind === 'single' ? '单场单关' : `组合 · ${legCount}串1`,
    amountText: '10 pUSD',
    amountNumber: 10,
    sharesText: '20 份',
    legCount,
    legs: Array.from({ length: legCount }, (_, idx) => ({
      home: `主队${idx + 1}`,
      away: `客队${idx + 1}`,
      matchup: `主队${idx + 1} vs 客队${idx + 1}`,
      option: '总进球大于 2.5 球',
      startsAtText: '2026/12/20 20:00:00 UTC+8',
      pollAtText: '2026/12/20 21:55:00 UTC+8',
    })),
  }
}

describe('packTradesIntoImagePages', () => {
  it('returns empty array for empty input', () => {
    expect(packTradesIntoImagePages([])).toEqual([])
  })

  it('packs single trades with minimum 8 per page and tail merge', () => {
    const makeSingles = (n: number) => Array.from({ length: n }, (_, i) => makeItem(`s${i + 1}`, 'single', 1, i))

    expect(packTradesIntoImagePages(makeSingles(5)).map((p) => p.legCount)).toEqual([5])
    expect(packTradesIntoImagePages(makeSingles(8)).map((p) => p.legCount)).toEqual([8])
    expect(packTradesIntoImagePages(makeSingles(10)).map((p) => p.legCount)).toEqual([10])
    expect(packTradesIntoImagePages(makeSingles(16)).map((p) => p.legCount)).toEqual([8, 8])
    expect(packTradesIntoImagePages(makeSingles(20)).map((p) => p.legCount)).toEqual([8, 12])
    expect(packTradesIntoImagePages(makeSingles(25)).map((p) => p.legCount)).toEqual([8, 8, 9])
  })

  it('keeps combos intact, sorts chronologically, and ensures >= 8 legs per page when total >= 8', () => {
    // Pass out of chronological order to verify sorting
    const combos = [
      makeItem('c6', 'combo', 3, 50),
      makeItem('c1', 'combo', 3, 0),
      makeItem('c3', 'combo', 3, 20),
      makeItem('c2', 'combo', 3, 10),
      makeItem('c5', 'combo', 3, 40),
      makeItem('c4', 'combo', 2, 30),
    ]
    const pages = packTradesIntoImagePages(combos)
    expect(pages.map((p) => p.legCount)).toEqual([9, 8])
    expect(pages[0].trades.map((t) => t.id)).toEqual(['c1', 'c2', 'c3'])
    expect(pages[1].trades.map((t) => t.id)).toEqual(['c4', 'c5', 'c6'])
    expect(pages[0].pageIndex).toBe(1)
    expect(pages[0].pageCount).toBe(2)
    expect(pages[1].pageIndex).toBe(2)
    expect(pages[1].pageCount).toBe(2)
  })

  it('merges tail combo bucket when remaining legs < 8', () => {
    const combos = [
      makeItem('c1', 'combo', 3, 0),
      makeItem('c2', 'combo', 3, 10),
      makeItem('c3', 'combo', 3, 20),
      makeItem('c4', 'combo', 2, 30),
    ]
    const pages = packTradesIntoImagePages(combos)
    expect(pages.map((p) => p.legCount)).toEqual([11])
    expect(pages[0].trades.map((t) => t.id)).toEqual(['c1', 'c2', 'c3', 'c4'])
  })

  it('keeps a single 10-leg combo on one image without splitting', () => {
    const pages = packTradesIntoImagePages([makeItem('huge', 'combo', 10, 0)])
    expect(pages.map((p) => p.legCount)).toEqual([10])
    expect(pages[0].trades[0].id).toBe('huge')
  })

  it('packs mixed single and combo orders strictly without splitting combos', () => {
    const mixed = [
      makeItem('s1', 'single', 1, 0),
      makeItem('s2', 'single', 1, 1),
      makeItem('c1', 'combo', 4, 2),
      makeItem('c2', 'combo', 3, 3),
      makeItem('c3', 'combo', 5, 4),
      makeItem('s3', 'single', 1, 5),
      makeItem('s4', 'single', 1, 6),
      makeItem('s5', 'single', 1, 7),
    ]
    const pages = packTradesIntoImagePages(mixed)
    expect(pages.map((p) => p.legCount)).toEqual([9, 8])
    expect(pages[0].trades.map((t) => t.id)).toEqual(['s1', 's2', 'c1', 'c2'])
    expect(pages[1].trades.map((t) => t.id)).toEqual(['c3', 's3', 's4', 's5'])
    // Total legs preserved
    const totalLegs = pages.reduce((s, p) => s + p.legCount, 0)
    expect(totalLegs).toBe(17)
  })
})

describe('normalizeTradeForImage', () => {
  it('normalizes single trade with all 7 required fields', () => {
    const item = normalizeTradeForImage({
      id: 'single-1',
      kind: 'single',
      sport: 'football',
      side: 'BUY',
      created_at: '2026-12-20T05:10:15Z',
      limit_price: '0.5',
      size: '40',
      matched_size: '30',
      filled_amount: '15.00',
      home: '皇家马德里',
      away: '巴塞罗那',
      home_source_name: 'Real Madrid CF',
      away_source_name: 'FC Barcelona',
      market_question: 'Real Madrid CF vs. FC Barcelona: O/U 2.5',
      outcome_label: 'Over 2.5',
      starts_at: '2026-12-20T12:00:00Z',
      first_poll_at: '2026-12-20T13:55:00Z',
      next_poll_at: '2026-12-20T14:00:00Z',
    })
    expect(item.kind).toBe('single')
    expect(item.typeBadge).toBe('单场单关')
    expect(item.createdAtText).toBe('2026/12/20 13:10:15 UTC+8')
    expect(item.amountText).toBe('15 pUSD')
    expect(item.amountNumber).toBe(15)
    expect(item.sharesText).toBe('30 份')
    expect(item.legCount).toBe(1)
    expect(item.legs[0]).toMatchObject({
      home: '皇家马德里',
      away: '巴塞罗那',
      matchup: '皇家马德里 vs 巴塞罗那',
      option: '总进球大于 2.5 球',
      startsAtText: '2026/12/20 20:00:00 UTC+8',
      pollAtText: '2026/12/20 22:00:00 UTC+8',
    })
  })

  it('normalizes combo trade with all legs and summary metrics', () => {
    const item = normalizeTradeForImage({
      id: 'combo-1',
      kind: 'combo',
      direction: 'BUY',
      created_at: '2026-12-20T06:00:00Z',
      quantity: '25',
      buy_summary: { size: '82.5', cost: '25.00', estimated: false },
      legs: [
        {
          sport: 'football',
          home: '拉科鲁尼亚',
          away: '皇家马德里',
          home_source_name: 'RC Deportivo A Coruña',
          away_source_name: 'Real Madrid CF',
          market_question: 'Will Real Madrid CF win on 2026-12-20?',
          outcome_label: 'Yes',
          starts_at: '2026-12-20T20:00:00Z',
          first_poll_at: '2026-12-20T21:55:00Z',
          next_poll_at: null,
        },
        {
          sport: 'nba',
          home: '湖人',
          away: '凯尔特人',
          home_source_name: 'Lakers',
          away_source_name: 'Celtics',
          market_question: 'Lakers vs. Celtics: O/U 220.5',
          outcome_label: 'Under 220.5',
          starts_at: '2026-12-21T01:00:00Z',
          first_poll_at: null,
          next_poll_at: null,
        },
      ],
    })
    expect(item.kind).toBe('combo')
    expect(item.typeBadge).toBe('组合 · 2串1')
    expect(item.createdAtText).toBe('2026/12/20 14:00:00 UTC+8')
    expect(item.amountText).toBe('25 pUSD')
    expect(item.amountNumber).toBe(25)
    expect(item.sharesText).toBe('82.5 份')
    expect(item.legCount).toBe(2)
    expect(item.legs[0].matchup).toBe('拉科鲁尼亚 vs 皇家马德里')
    expect(item.legs[0].option).toBe('皇家马德里获胜')
    expect(item.legs[0].pollAtText).toBe('2026/12/21 05:55:00 UTC+8')
    expect(item.legs[1].option).toBe('总分小于 220.5 分')
    expect(item.legs[1].pollAtText).toBe('未排期')
  })
})
