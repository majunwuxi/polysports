export interface BookLevel {
  price: string
  size: string
}

export interface BookSnapshotPatch {
  bids: BookLevel[]
  asks: BookLevel[]
}

export type BookWsState = 'connecting' | 'connected' | 'reconnecting' | 'disconnected'

const CLOB_WS_URL = 'wss://ws-subscriptions-clob.polymarket.com/ws/market'
const THROTTLE_MS = 250
const PING_MS = 15_000
const MAX_RECONNECT_ATTEMPTS = 8

/**
 * 订阅 Polymarket CLOB 公开盘口 WebSocket，并将高频推送节流后回调给下单页。
 * 断线时按指数退避自动重连；达到重连上限或环境不支持时降级为手动刷新。
 */
export function subscribeClobBook(
  assetId: string,
  onUpdate: (patch: BookSnapshotPatch) => void,
  onDisconnect?: () => void,
  onStateChange?: (state: BookWsState) => void,
): () => void {
  if (!assetId || typeof WebSocket === 'undefined') {
    return () => {}
  }
  let closed = false
  let ws: WebSocket | null = null
  let pingTimer: ReturnType<typeof setInterval> | null = null
  let flushTimer: ReturnType<typeof setTimeout> | null = null
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null
  let reconnectAttempts = 0
  let pending: BookSnapshotPatch | null = null
  let lastEmit = 0

  const clearTimers = () => {
    if (pingTimer !== null) {
      clearInterval(pingTimer)
      pingTimer = null
    }
    if (flushTimer !== null) {
      clearTimeout(flushTimer)
      flushTimer = null
    }
    if (reconnectTimer !== null) {
      clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
  }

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

  const scheduleReconnect = () => {
    if (closed) return
    if (reconnectAttempts >= MAX_RECONNECT_ATTEMPTS) {
      onStateChange?.('disconnected')
      onDisconnect?.()
      return
    }
    reconnectAttempts += 1
    onStateChange?.('reconnecting')
    const delay = Math.min(30_000, 1000 * 2 ** (reconnectAttempts - 1))
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null
      connect()
    }, delay)
  }

  const connect = () => {
    if (closed) return
    onStateChange?.(reconnectAttempts === 0 ? 'connecting' : 'reconnecting')
    let socket: WebSocket
    try {
      socket = new WebSocket(CLOB_WS_URL)
    } catch {
      scheduleReconnect()
      return
    }
    ws = socket
    socket.onopen = () => {
      if (closed || ws !== socket) return
      reconnectAttempts = 0
      onStateChange?.('connected')
      try {
        socket.send(JSON.stringify({ assets_ids: [assetId], type: 'market' }))
      } catch {
        return
      }
      if (pingTimer !== null) clearInterval(pingTimer)
      pingTimer = setInterval(() => {
        if (!closed && ws === socket && socket.readyState === WebSocket.OPEN) {
          try {
            socket.send('PING')
          } catch {
            // 忽略单次心跳异常
          }
        }
      }, PING_MS)
    }
    socket.onmessage = (event: MessageEvent) => {
      if (closed || ws !== socket || typeof event.data !== 'string' || event.data === 'PONG') return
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
    socket.onerror = () => {
      // 交由 onclose 统一清理定时器并触发重连
    }
    socket.onclose = () => {
      if (ws !== socket) return
      if (pingTimer !== null) {
        clearInterval(pingTimer)
        pingTimer = null
      }
      if (flushTimer !== null) {
        clearTimeout(flushTimer)
        flushTimer = null
      }
      ws = null
      scheduleReconnect()
    }
  }

  connect()

  return () => {
    closed = true
    clearTimers()
    if (ws) {
      const current = ws
      ws = null
      try {
        current.close()
      } catch {
        // 忽略关闭异常
      }
    }
  }
}
