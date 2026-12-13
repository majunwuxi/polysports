"""Discover orders belonging to the same authenticated wallets as local orders."""
import logging
import re
import uuid
from collections import Counter
from datetime import timedelta

from polymarket import RequestRejectedError
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .market_api import wallet_id
from .models import MarketLink, MarketOutcome, PolyMarket, TradeIntent
from .result_binding import request_binding_for_accepted_order
from .scheduler import db_now
from .trading_gateway import Gateway, NoDeployClient

log = logging.getLogger(__name__)
MAX_SYNC_PAGES = 50


class OrderSyncClient(NoDeployClient):
    def _ensure_wallet_ready(self):
        # Gateway._credential has already checked the signer and verified smart
        # wallet deployment through Polygon RPC. CLOB reads need no relayer.
        return self


class OrderSyncGateway(Gateway):
    client_cls = OrderSyncClient
    pool_subclass_client = True


def discover_open(gateway, start, end, counts):
    orders = {}
    list_orders = (gateway.client.list_wallet_open_orders if gateway.wallet.wallet_type == 'DEPOSIT_WALLET'
                   else gateway.client.list_open_orders)
    for page_num, page in enumerate(list_orders(), start=1):
        for order in page.items:
            counts['open_received'] += 1
            if start <= order.created_at <= end:
                orders[str(order.id).lower()] = order
        if page_num >= MAX_SYNC_PAGES:
            counts['open_page_cap_reached'] += 1
            break
    return orders


def discover_history(gateway, address, start, end, tracked, orders, counts):
    ids = {str(ident).lower() for ident in tracked if ident}
    for page_num, page in enumerate(gateway.client.list_account_trades(after=str(int(start.timestamp()))), start=1):
        for trade in page.items:
            counts['trades_received'] += 1
            if not start <= trade.matched_at <= end:
                continue
            if trade.trader_side == 'TAKER':
                ids.add(str(trade.taker_order_id).lower())
            if trade.trader_side == 'MAKER':
                ids.update(
                    str(row.order_id).lower()
                    for row in trade.maker_orders
                    if row.maker_address.lower() == address
                )
        if page_num >= MAX_SYNC_PAGES:
            counts['history_page_cap_reached'] += 1
            break
    counts['history_ids'] = len(ids)
    for ident in ids - orders.keys():
        try:
            orders[ident] = gateway.get_order(ident)
        except RequestRejectedError as exc:
            if exc.status != 404:
                raise
            counts['detail_missing'] += 1


def persist(db, ident, address, order, now):
    order_id = str(order.id).lower()
    asset = str(order.asset_id)
    condition = str(order.condition_id).lower()
    side = str(order.side).upper()
    price, size, matched = order.price, order.original_size, order.size_matched
    if (
        order.maker_address.lower() != address
        or not re.fullmatch(r'0x[0-9a-fA-F]{64}', order_id)
        or not re.fullmatch(r'[0-9]{1,78}', asset)
        or not re.fullmatch(r'0x[0-9a-f]{64}', condition)
        or side not in ('BUY', 'SELL')
        or not all(value.is_finite() for value in (price, size, matched))
        or not (0 < price < 1 and 0 < size < 10**20 and 0 <= matched <= size)
    ):
        return 'invalid_or_other_wallet'
    status = str(order.status).lower()
    if status in ('canceled', 'cancelled'):
        state = 'cancelled'
    elif status in ('matched', 'filled') and matched == size:
        state = 'filled'
    elif status in ('live', 'open', 'active', 'delayed', 'matched'):
        state = 'partially_filled' if matched else 'pending'
    else:
        state = 'unknown'

    existing = db.scalar(select(TradeIntent).where(TradeIntent.external_order_id == order_id).with_for_update())
    if existing and (existing.wallet_id != ident or not existing.external_asset_id):
        return 'already_local_or_other_wallet'

    association = db.execute(
        select(MarketLink, MarketOutcome)
        .join(PolyMarket, PolyMarket.id == MarketLink.market_id)
        .join(MarketOutcome, MarketOutcome.market_id == PolyMarket.id)
        .where(MarketLink.state == 'confirmed', PolyMarket.condition_id == condition, MarketOutcome.asset_id == asset)
    ).one_or_none()
    link, outcome = association or (None, None)
    if existing:
        if (
            existing.external_asset_id != asset or existing.external_condition_id != condition
            or existing.limit_price != price or existing.requested_size != size or existing.side != side
        ):
            return 'identity_mismatch'
        if association and existing.game_id is None:
            existing.game_id, existing.market_link_id, existing.outcome_id = link.game_id, link.id, outcome.id
            request_binding_for_accepted_order(db, link.game_id)
        if matched < existing.matched_size or existing.state in ('cancelled', 'filled') and state != existing.state:
            return 'stale'
        existing.state, existing.matched_size, existing.updated_at = state, matched, now
        if state == 'cancelled':
            existing.cancel_state = 'confirmed'
        return 'updated'

    result = db.execute(insert(TradeIntent).values(
        id=uuid.uuid4(), wallet_id=ident, wallet_address=address, client_request_id=uuid.uuid4(),
        request_fingerprint=order_id[2:].lower(),
        game_id=link.game_id if link else None, market_link_id=link.id if link else None,
        outcome_id=outcome.id if outcome else None, external_order_id=order_id,
        external_asset_id=asset, external_condition_id=condition, side=side, limit_price=price,
        requested_size=size, matched_size=matched, state=state,
        cancel_state='confirmed' if state == 'cancelled' else None, created_at=order.created_at, updated_at=now,
    ).on_conflict_do_nothing(index_elements=['external_order_id']))
    if result.rowcount and link:
        request_binding_for_accepted_order(db, link.game_id)
    return 'inserted' if result.rowcount else 'duplicate'


def sync_external_orders(engine, settings, gateway_cls=OrderSyncGateway):
    for wallet in settings.wallets:
        if not wallet.credential_ref:
            continue
        ident = wallet_id(wallet.wallet_address)
        address = wallet.wallet_address.lower()
        with Session(engine) as db:
            now = db_now(db)
            previous = db.execute(
                text('SELECT attempted_at, succeeded_at FROM external_order_sync WHERE wallet_id=:wallet'), {'wallet': ident}
            ).one_or_none()
            if previous and timedelta(0) <= now - previous.attempted_at < timedelta(minutes=1):
                continue
            if previous and previous.attempted_at > now:
                log.warning(
                    'external_order_sync_clock_skew wallet_id=%s attempted_at=%s now=%s',
                    ident,
                    previous.attempted_at.isoformat(),
                    now.isoformat(),
                )
            start = now - timedelta(hours=1 if previous and previous.succeeded_at and previous.succeeded_at <= now else 8)
            tracked = db.scalars(
                select(TradeIntent.external_order_id).where(
                    TradeIntent.wallet_id == ident,
                    TradeIntent.external_asset_id.is_not(None),
                    TradeIntent.state.in_(('pending', 'partially_filled', 'unknown')),
                )
            ).all()
        tracked_set = {str(x).lower() for x in tracked if x}
        counts = Counter()
        error = None
        orders = {}
        try:
            with gateway_cls(settings, wallet) as gateway:
                orders = discover_open(gateway, start, now, counts)
                try:
                    discover_history(gateway, address, start, now, tracked_set, orders, counts)
                except RequestRejectedError as exc:
                    if not 500 <= exc.status < 600:
                        raise
                    error = 'history_unavailable'
                    log.warning('external_order_history_unavailable wallet_id=%s status=%s', ident, exc.status)
        except Exception:
            log.exception('external_order_sync_failed wallet_id=%s', ident)
            error = 'sync_failed'

        with Session(engine) as db, db.begin():
            acquired = db.scalar(
                text('SELECT pg_try_advisory_xact_lock(hashtext(:key))'), {'key': 'external-orders:' + str(ident)}
            )
            if not acquired:
                continue
            write_now = db_now(db)
            previous = db.execute(
                text('SELECT attempted_at, succeeded_at FROM external_order_sync WHERE wallet_id=:wallet'), {'wallet': ident}
            ).one_or_none()
            if previous and timedelta(0) <= write_now - previous.attempted_at < timedelta(minutes=1):
                continue
            if error != 'sync_failed':
                try:
                    with db.begin_nested():
                        for order in orders.values():
                            if start <= order.created_at <= now or str(order.id).lower() in tracked_set:
                                counts[persist(db, ident, address, order, write_now)] += 1
                            else:
                                counts['outside_window'] += 1
                except Exception:
                    log.exception('external_order_sync_persist_failed wallet_id=%s', ident)
                    error = 'sync_failed'
            db.execute(
                text("""
                    INSERT INTO external_order_sync (wallet_id, attempted_at, succeeded_at, error)
                    VALUES (:wallet, :now, :success, :error)
                    ON CONFLICT (wallet_id) DO UPDATE SET attempted_at=excluded.attempted_at,
                        succeeded_at=CASE
                            WHEN excluded.succeeded_at IS NOT NULL THEN excluded.succeeded_at
                            WHEN external_order_sync.succeeded_at > excluded.attempted_at THEN NULL
                            ELSE external_order_sync.succeeded_at
                        END,
                        error=excluded.error
                """),
                {'wallet': ident, 'now': write_now, 'success': None if error else write_now, 'error': error},
            )
        log.info(
            'external_order_sync_summary wallet_id=%s window_start=%s result=%s counts=%s',
            ident,
            start.isoformat(),
            error or 'ok',
            dict(counts),
        )
