export interface BookLevel {
  price: string
  size: string
}

export interface BookSnapshotPatch {
  bids: BookLevel[]
  asks: BookLevel[]
}

const CLOB_WS_URL = 'wss://ws-subscriptions-clob.polymarket.com/ws/market'
const THROTTLE_MS = 250
const PING_MS = 15_000

/**
 * 订阅 Polymarket CLOB 公开盘口 WebSocket，并将高频推送节流后回调给下单页。
 * 若运行环境不支持 WebSocket 或连接断开，静默降级为手动刷新，不阻断下单操作。
 */
export function subscribeClobBook(
  assetId: string,
  onUpdate: (patch: BookSnapshotPatch) => void,
  onDisconnect?: () => void,
): () => void {
  if (!assetId || typeof WebSocket === 'undefined') {
    return () => {}
  }
  let closed = false
  let ws: WebSocket | null = null
  let pingTimer: ReturnType<typeof setInterval> | null = null
  let flushTimer: ReturnType<typeof setTimeout> | null = null
  let pending: BookSnapshotPatch | null = null
  let lastEmit = 0

  const flush = () => {
    flushTimer = null
    if (closed || !pending) return
    const next = pending
    pending = null
    lastEmit = Date.now()
    onUpdate(next)
  }

  const scheduleEmit = (patch: BookSnapshotPatch) => {
    pending = patch
    const elapsed = Date.now() - lastEmit
    if (elapsed >= THROTTLE_MS) {
      if (flushTimer !== null) {
        clearTimeout(flushTimer)
        flushTimer = null
      }
      flush()
    } else if (flushTimer === null) {
      flushTimer = setTimeout(flush, THROTTLE_MS - elapsed)
    }
  }

  const normalizeLevels = (rows: unknown): BookLevel[] | null => {
    if (!Array.isArray(rows)) return null
    const out: BookLevel[] = []
    for (const item of rows) {
      if (!item || typeof item !== 'object') continue
      const price = String((item as Record<string, unknown>).price ?? '')
      const size = String((item as Record<string, unknown>).size ?? '')
      if (price && size) out.push({ price, size })
    }
    return out
  }

  try {
    ws = new WebSocket(CLOB_WS_URL)
    ws.onopen = () => {
      if (closed || !ws) return
      try {
        ws.send(JSON.stringify({ assets_ids: [assetId], type: 'market' }))
      } catch {
        return
      }
      pingTimer = setInterval(() => {
        if (!closed && ws && ws.readyState === WebSocket.OPEN) {
          try {
            ws.send('PING')
          } catch {
            // 忽略单次心跳异常
          }
        }
      }, PING_MS)
    }
    ws.onmessage = (event: MessageEvent) => {
      if (closed || typeof event.data !== 'string' || event.data === 'PONG') return
      let parsed: unknown
      try {
        parsed = JSON.parse(event.data)
      } catch {
        return
      }
      const messages = Array.isArray(parsed) ? parsed : [parsed]
      for (const msg of messages) {
        if (!msg || typeof msg !== 'object') continue
        const rec = msg as Record<string, unknown>
        if (rec.event_type === 'book' && String(rec.asset_id ?? '') === assetId) {
          const bids = normalizeLevels(rec.bids)
          const asks = normalizeLevels(rec.asks)
          if (bids && asks) {
            scheduleEmit({ bids, asks })
          }
        }
      }
    }
    ws.onerror = () => {
      // 静默降级，不干扰用户下单
    }
    ws.onclose = () => {
      if (pingTimer !== null) {
        clearInterval(pingTimer)
        pingTimer = null
      }
      if (flushTimer !== null) {
        clearTimeout(flushTimer)
        flushTimer = null
      }
      ws = null
      if (!closed) {
        onDisconnect?.()
      }
    }
  } catch {
    return () => {}
  }

  return () => {
    closed = true
    if (pingTimer !== null) {
      clearInterval(pingTimer)
      pingTimer = null
    }
    if (flushTimer !== null) {
      clearTimeout(flushTimer)
      flushTimer = null
    }
    if (ws) {
      try {
        ws.close()
      } catch {
        // 忽略关闭异常
      }
      ws = null
    }
  }
}
