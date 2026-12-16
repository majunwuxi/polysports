from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
from typing import Literal

import httpx
from fastapi import APIRouter, BackgroundTasks, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import exists, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import auth
from .close_policy import score_verified_clause
from .markets import begin_refresh, refresh_game, trading_blockers, valid_link
from .models import (
    AuditEvent,
    ComboFill,
    ComboLeg,
    ComboRFQ,
    FootballDisplaySettings,
    Game,
    League,
    MarketLink,
    MarketOutcome,
    MarketRefresh,
    PolyEvent,
    PolyMarket,
    Team,
    TradeFill,
    TradeIntent,
)
from .pnl import confirmed_cost
from .prefetch import objects_by_id, rows_by_attr
from .scheduler import db_now
from .sports_api import football_competition_options, game_data, game_prefetch

router = APIRouter(prefix='/api/v1')
logger = logging.getLogger('polysports')

_DEFAULT_HTTPX_CLIENT = httpx.Client
_QUICK_COMBO_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix='quick-combo')
LIVE_MARKETS_TTL_SECONDS = 25
LIVE_MARKETS_CACHE_MAX = 150
_LIVE_MARKETS_LOCK = threading.Lock()
_LIVE_MARKETS_CACHE: dict[tuple[int, str, str], tuple[float, dict]] = {}

WALLET_SUMMARY_TTL_SECONDS = 30
_WALLET_SUMMARY_LOCK = threading.Lock()
_WALLET_SUMMARY_CACHE: tuple[float, tuple[int, int], dict] | None = None


def invalidate_wallet_summary_cache() -> None:
    global _WALLET_SUMMARY_CACHE
    with _WALLET_SUMMARY_LOCK:
        _WALLET_SUMMARY_CACHE = None


def _fetch_live_markets_cached(client, *, source_id: str | None, sport: str, starts_at: datetime, home: str, away: str):
    from .live_markets import fetch_live_markets

    if source_id is None or not isinstance(client, httpx.Client):
        return fetch_live_markets(
            client,
            source_id=source_id,
            sport=sport,
            starts_at=starts_at,
            home=home,
            away=away,
        )
    key = (id(client), source_id, sport)
    now = time.monotonic()
    with _LIVE_MARKETS_LOCK:
        cached = _LIVE_MARKETS_CACHE.get(key)
        if cached and cached[0] > now:
            return cached[1]
    data = fetch_live_markets(
        client,
        source_id=source_id,
        sport=sport,
        starts_at=starts_at,
        home=home,
        away=away,
    )
    now = time.monotonic()
    with _LIVE_MARKETS_LOCK:
        expired = [k for k, (exp, _) in _LIVE_MARKETS_CACHE.items() if exp <= now]
        for k in expired:
            _LIVE_MARKETS_CACHE.pop(k, None)
        while len(_LIVE_MARKETS_CACHE) >= LIVE_MARKETS_CACHE_MAX:
            oldest = next(iter(_LIVE_MARKETS_CACHE))
            _LIVE_MARKETS_CACHE.pop(oldest, None)
        _LIVE_MARKETS_CACHE[key] = (now + LIVE_MARKETS_TTL_SECONDS, data)
    return data


def ok(request, data):
    return {'data': data, 'request_id': request.state.request_id}


def _filled_outcome_keys(
    db: Session,
    *,
    game_ids: list[uuid.UUID],
    source_ids: list[str],
    condition_ids: list[str],
    asset_ids: list[str],
) -> tuple[set[tuple[str, int]], set[tuple[str, int]], set[str]]:
    by_gamma_market: set[tuple[str, int]] = set()
    by_condition: set[tuple[str, int]] = set()
    by_asset: set[str] = set()

    def _record_market_rows(rows) -> None:
        for gamma_id, cond_id, outcome_idx, asset_id in rows:
            if outcome_idx is None:
                continue
            idx = int(outcome_idx)
            if gamma_id is not None:
                by_gamma_market.add((str(gamma_id), idx))
            if cond_id:
                by_condition.add((str(cond_id).lower(), idx))
            if asset_id:
                by_asset.add(str(asset_id))

    if game_ids:
        single_rows = db.execute(
            select(PolyMarket.gamma_market_id, PolyMarket.condition_id, MarketOutcome.outcome_index, MarketOutcome.asset_id)
            .select_from(TradeIntent)
            .join(MarketOutcome, TradeIntent.outcome_id == MarketOutcome.id)
            .join(PolyMarket, MarketOutcome.market_id == PolyMarket.id)
            .where(TradeIntent.game_id.in_(game_ids), TradeIntent.side == 'BUY', TradeIntent.matched_size > 0)
            .distinct()
        ).all()
        _record_market_rows(single_rows)

        combo_rows = db.execute(
            select(PolyMarket.gamma_market_id, PolyMarket.condition_id, MarketOutcome.outcome_index, MarketOutcome.asset_id)
            .select_from(ComboLeg)
            .join(ComboRFQ, ComboRFQ.id == ComboLeg.rfq_id)
            .join(MarketOutcome, ComboLeg.outcome_id == MarketOutcome.id)
            .join(PolyMarket, MarketOutcome.market_id == PolyMarket.id)
            .where(ComboLeg.game_id.in_(game_ids), ComboRFQ.direction == 'BUY', ComboRFQ.state == 'confirmed')
            .distinct()
        ).all()
        _record_market_rows(combo_rows)

    if asset_ids:
        ext_rows = db.execute(
            select(TradeIntent.external_asset_id)
            .where(
                TradeIntent.side == 'BUY',
                TradeIntent.matched_size > 0,
                TradeIntent.external_asset_id.in_(asset_ids),
            )
            .distinct()
        ).all()
        for (asset_id,) in ext_rows:
            if asset_id:
                by_asset.add(str(asset_id))

    if source_ids or condition_ids:
        wallet_rows = db.execute(
            text("""
                SELECT DISTINCT lower(leg->>'condition') AS condition_id, (leg->>'index')::int AS outcome_index
                FROM wallet_combo_activity a
                CROSS JOIN LATERAL jsonb_array_elements(a.legs) leg
                WHERE a.side = 'BUY'
                  AND leg->>'condition' IS NOT NULL
                  AND leg->>'index' ~ '^[0-9]+$'
                  AND (
                    leg->>'game' = ANY(CAST(:source_ids AS text[]))
                    OR lower(leg->>'condition') = ANY(CAST(:condition_ids AS text[]))
                  )
            """),
            {'source_ids': source_ids, 'condition_ids': condition_ids},
        ).all()
        for cond_id, outcome_idx in wallet_rows:
            if cond_id and outcome_idx is not None:
                by_condition.add((str(cond_id).lower(), int(outcome_idx)))

    return by_gamma_market, by_condition, by_asset


def _annotate_quick_combo_items(
    items_with_meta: list[tuple[uuid.UUID, str | None, dict, list[dict]]],
    engine,
) -> list[dict]:
    if not items_with_meta:
        return []

    game_ids = list(dict.fromkeys(game_id for game_id, _, _, _ in items_with_meta))
    source_ids = list(dict.fromkeys(str(src) for _, src, _, _ in items_with_meta if src))
    condition_ids_set: set[str] = set()
    asset_ids_set: set[str] = set()
    for _, _, _, events in items_with_meta:
        for event in events:
            for market in event.get('markets') or []:
                cond = market.get('condition_id')
                if isinstance(cond, str) and cond:
                    condition_ids_set.add(cond.lower())
                for asset in market.get('asset_ids') or []:
                    if isinstance(asset, str) and asset:
                        asset_ids_set.add(asset)

    with Session(engine) as db:
        by_gamma_market, by_condition, by_asset = _filled_outcome_keys(
            db,
            game_ids=game_ids,
            source_ids=source_ids,
            condition_ids=sorted(condition_ids_set),
            asset_ids=sorted(asset_ids_set),
        )

    annotated_items = []
    for _, _, info, events in items_with_meta:
        new_events = []
        for event in events:
            new_markets = []
            for market in event.get('markets') or []:
                market_id_str = str(market.get('id', ''))
                cond = market.get('condition_id')
                cond_lower = cond.lower() if isinstance(cond, str) and cond else None
                asset_list = market.get('asset_ids') or []
                new_outcomes = []
                for idx, outcome in enumerate(market.get('outcomes') or []):
                    asset = asset_list[idx] if idx < len(asset_list) else None
                    filled = (
                        (market_id_str, idx) in by_gamma_market
                        or (cond_lower is not None and (cond_lower, idx) in by_condition)
                        or (asset is not None and asset in by_asset)
                    )
                    new_outcomes.append({**outcome, 'has_filled_order': filled})
                clean_market = {k: v for k, v in market.items() if k != 'asset_ids'}
                clean_market['outcomes'] = new_outcomes
                new_markets.append(clean_market)
            new_events.append({**event, 'markets': new_markets})
        annotated_items.append({**info, 'events': new_events})
    return annotated_items


@router.get('/quick-combo/games')
def quick_combo_games(
    request: Request,
    sport: Literal['football', 'nba'],
    start: datetime = Query(..., alias='from'),
    end: datetime = Query(..., alias='to'),
):
    from .sports_sources import SourceError

    if start.tzinfo is None or end.tzinfo is None or end <= start:
        return auth.error(request, 422, 'VALIDATION_ERROR', '时间范围必须包含时区且结束时间晚于开始时间')
    if end - start > timedelta(hours=48):
        return auth.error(request, 422, 'VALIDATION_ERROR', '时间范围不能超过 48 小时')

    with Session(request.app.state.engine) as db:
        query = select(Game).where(
            Game.sport == sport,
            Game.provider == 'polymarket',
            Game.market_available.is_(True),
            Game.starts_at >= start,
            Game.starts_at <= end,
        )
        if sport == 'football':
            settings = db.get(FootballDisplaySettings, 1)
            if settings and settings.competition_ids is not None:
                options = football_competition_options()
                league_ids = [
                    ident
                    for selected in settings.competition_ids
                    if selected in options
                    for ident in options[selected][1]
                ]
                query = query.where(
                    Game.league_id.in_(
                        select(League.id).where(League.provider == 'polymarket', League.external_id.in_(league_ids))
                    )
                )
        rows = list(db.scalars(query.order_by(Game.starts_at, Game.id).limit(50)))
        related = game_prefetch(db, rows)
        snapshots = [
            (
                row.id,
                game_data(db, row, related),
                row.external_id,
                row.sport,
                row.starts_at,
            )
            for row in rows
        ]

    allowed_types = frozenset({'moneyline', 'spreads', 'totals'})

    def _filter_events(live: dict) -> list[dict]:
        if live.get('match_status') != 'source_identity':
            return []
        filtered = []
        for event in live.get('events') or []:
            markets = [
                market
                for market in (event.get('markets') or [])
                if market.get('type') in allowed_types
                and market.get('closed') is False
                and market.get('accepting_orders') is True
                and bool(market.get('outcomes'))
            ]
            if markets:
                filtered.append({**event, 'markets': markets})
        return filtered

    def _fetch_one(snapshot):
        game_id, info, source_id, game_sport, starts_at = snapshot
        home_name = info['home_team']['source_name']
        away_name = info['away_team']['source_name']
        try:
            live = _fetch_live_markets_cached(
                request.app.state.market_client,
                source_id=source_id,
                sport=game_sport,
                starts_at=starts_at,
                home=home_name,
                away=away_name,
            )
            return game_id, source_id, info, _filter_events(live), None
        except SourceError as exc:
            logger.warning(
                'quick_combo_live_markets_failed request_id=%s game_id=%s source_id=%s reason=%s',
                request.state.request_id, info['id'], source_id, exc.code,
            )
            return game_id, source_id, info, None, exc.code

    results = list(_QUICK_COMBO_POOL.map(_fetch_one, snapshots)) if snapshots else []

    raw_items = []
    failed_count = 0
    for game_id, source_id, info, events, err in results:
        if err is not None:
            failed_count += 1
            continue
        if events:
            raw_items.append((game_id, source_id, info, events))

    items = _annotate_quick_combo_items(raw_items, request.app.state.engine)

    return ok(
        request,
        {
            'observed_at': datetime.now(UTC).isoformat(),
            'items': items,
            'failed_count': failed_count,
        },
    )


@router.get('/games/{game_id}/live-markets')
def live_markets(request: Request, game_id: uuid.UUID):
    from .sports_sources import SourceError

    with Session(request.app.state.engine) as db:
        game = db.get(Game, game_id)
        if not game:
            return auth.error(request, 404, 'NOT_FOUND', '赛事不存在')
        home, away = db.get(Team, game.home_team_id), db.get(Team, game.away_team_id)
        if not home or not away:
            return auth.error(request, 503, 'MARKETS_UNAVAILABLE', '球队信息不完整，无法查询市场')
        source_id = game.external_id if game.provider == 'polymarket' else None
        snapshot = (source_id, game.sport, game.starts_at, home.source_name, away.source_name)
    try:
        source_id, sport, starts_at, home_name, away_name = snapshot
        data = _fetch_live_markets_cached(
            request.app.state.market_client,
            source_id=source_id,
            sport=sport,
            starts_at=starts_at,
            home=home_name,
            away=away_name,
        )
        return ok(request, data)
    except SourceError as exc:
        logger.warning(
            'live_markets_failed request_id=%s game_id=%s source_id=%s reason=%s',
            request.state.request_id, game_id, source_id, exc.code,
        )
        if exc.code == 'ambiguous_game':
            return auth.error(request, 409, 'MARKET_MATCH_AMBIGUOUS', '找到多个可能的比赛，无法确定市场归属')
        return auth.error(request, 503, 'MARKETS_UNAVAILABLE', 'Polymarket 市场查询失败，请稍后重试')


def link_data(db, link, prefetched=None):
    if prefetched is not None:
        market = prefetched['markets'].get(link.market_id)
        event = prefetched['events'].get(market.poly_event_id) if market else None
        outcomes = prefetched['outcomes'].get(market.id, []) if market else []
    else:
        market = db.get(PolyMarket, link.market_id)
        event = db.get(PolyEvent, market.poly_event_id)
        outcomes = list(
            db.scalars(
                select(MarketOutcome)
                .where(MarketOutcome.market_id == market.id)
                .order_by(MarketOutcome.outcome_index)
            )
        )
    valid = valid_link(db, link, require_confirmed=False)
    state = 'stale' if link.state == 'confirmed' and not valid else link.state
    return {
        'link': {
            'id': str(link.id),
            'state': state,
            'evidence': link.evidence,
            'confirmed_at': link.confirmed_at.isoformat() if link.confirmed_at else None,
            'can_confirm': link.state in ('candidate', 'stale') and valid,
            'trade_ready': False,
            'blockers': trading_blockers(db, link),
        },
        'market': {
            'id': str(market.id),
            'gamma_market_id': market.gamma_market_id,
            'condition_id': market.condition_id,
            'protocol_version': market.protocol_version,
            'question': market.question,
            'slug': market.slug,
            'accepting_orders': market.accepting_orders,
            'combo_enabled': market.combo_enabled,
            'last_verified_at': market.last_verified_at.isoformat(),
            'outcomes': [
                {
                    'id': str(x.id),
                    'label': x.label,
                    'outcome_index': x.outcome_index,
                    'asset_id': x.asset_id,
                    'asset_kind': x.asset_kind,
                    'combo_leg_id': x.combo_leg_id,
                }
                for x in outcomes
            ],
        },
        'event': {
            'id': event.gamma_event_id,
            'title': event.title,
            'starts_at': event.starts_at.isoformat(),
            'home': event.home_name,
            'away': event.away_name,
        },
    }


@router.get('/games/{game_id}/markets')
def list_markets(request: Request, game_id: uuid.UUID):
    with Session(request.app.state.engine) as db:
        if not db.get(Game, game_id):
            return auth.error(request, 404, 'NOT_FOUND', '赛事不存在')
        refresh = db.get(MarketRefresh, game_id)
        links = list(
            db.scalars(
                select(MarketLink).where(MarketLink.game_id == game_id).order_by(MarketLink.created_at, MarketLink.id)
            )
        )
        market_ids = {link.market_id for link in links}
        markets = objects_by_id(db, PolyMarket, market_ids)
        events = objects_by_id(db, PolyEvent, {m.poly_event_id for m in markets.values()})
        outcomes = rows_by_attr(
            db, MarketOutcome, 'market_id', market_ids, order_by=MarketOutcome.outcome_index
        )
        prefetched = {'markets': markets, 'events': events, 'outcomes': outcomes}
        return ok(
            request,
            {
                'items': [link_data(db, x, prefetched=prefetched) for x in links],
                'refresh': {
                    'status': refresh.status,
                    'started_at': refresh.started_at.isoformat(),
                    'finished_at': refresh.finished_at.isoformat() if refresh.finished_at else None,
                    'error_code': refresh.error_code,
                }
                if refresh
                else None,
            },
        )


@router.post('/games/{game_id}/markets/refresh', status_code=202)
def refresh(request: Request, game_id: uuid.UUID, background: BackgroundTasks):
    state = begin_refresh(request.app.state.engine, game_id)
    if state == 'not_found':
        return auth.error(request, 404, 'NOT_FOUND', '赛事不存在')
    if state == 'started':
        background.add_task(refresh_game, request.app.state.engine, game_id)
    return ok(request, {'game_id': str(game_id), 'status': 'refreshing'})


@router.post('/market-links/{link_id}/confirm')
def confirm(request: Request, link_id: uuid.UUID):
    try:
        with Session(request.app.state.engine) as db, db.begin():
            db.execute(text("SELECT pg_advisory_xact_lock(hashtext('polysports-gamma'))"))
            initial = db.get(MarketLink, link_id)
            if not initial:
                return auth.error(request, 404, 'NOT_FOUND', '映射不存在')
            db.scalar(select(Game).where(Game.id == initial.game_id).with_for_update())
            db.scalar(select(PolyMarket).where(PolyMarket.id == initial.market_id).with_for_update())
            link = db.scalar(select(MarketLink).where(MarketLink.id == link_id).with_for_update())
            if link.state == 'rejected' or not valid_link(db, link, require_confirmed=False):
                db.add(
                    AuditEvent(
                        id=uuid.uuid4(),
                        actor_id=request.state.admin_session['admin_id'],
                        action='market_link_conflict',
                        entity_type='market_link',
                        entity_id=link.id,
                        details={'reason': 'invalid_or_stale'},
                    )
                )
                return auth.error(request, 409, 'MAPPING_INVALID', '映射证据不足或已过期，请重新刷新核对')
            if link.state == 'confirmed':
                return ok(request, link_data(db, link))
            referenced = db.scalar(
                select(TradeIntent.id)
                .join(MarketLink, TradeIntent.market_link_id == MarketLink.id)
                .where(MarketLink.market_id == link.market_id, MarketLink.id != link.id)
                .limit(1)
            )
            referenced_combo = db.scalar(
                select(ComboLeg.id)
                .join(MarketLink, ComboLeg.market_link_id == MarketLink.id)
                .where(MarketLink.market_id == link.market_id, MarketLink.id != link.id)
                .limit(1)
            )
            if referenced or referenced_combo:
                db.add(
                    AuditEvent(
                        id=uuid.uuid4(),
                        actor_id=request.state.admin_session['admin_id'],
                        action='market_link_conflict',
                        entity_type='market_link',
                        entity_id=link.id,
                        details={'reason': 'market_has_trade_history'},
                    )
                )
                return auth.error(request, 409, 'MAPPING_CONFLICT', '该市场已有其他赛事的订单历史')
            for other in db.scalars(
                select(MarketLink)
                .where(
                    MarketLink.market_id == link.market_id, MarketLink.state == 'confirmed', MarketLink.id != link.id
                )
                .with_for_update()
            ):
                if valid_link(db, other):
                    db.add(
                        AuditEvent(
                            id=uuid.uuid4(),
                            actor_id=request.state.admin_session['admin_id'],
                            action='market_link_conflict',
                            entity_type='market_link',
                            entity_id=link.id,
                            details={'reason': 'already_confirmed'},
                        )
                    )
                    return auth.error(request, 409, 'MAPPING_CONFLICT', '该市场已关联其他赛事')
                other.state = 'stale'
                other.updated_at = db_now(db)
            db.flush()
            now = db_now(db)
            link.state = 'confirmed'
            link.confirmed_by = request.state.admin_session['admin_id']
            link.confirmed_at = now
            link.updated_at = now
            db.add(
                AuditEvent(
                    id=uuid.uuid4(),
                    actor_id=link.confirmed_by,
                    action='market_link_confirmed',
                    entity_type='market_link',
                    entity_id=link.id,
                    details={},
                )
            )
            db.flush()
            return ok(request, link_data(db, link))
    except IntegrityError:
        with Session(request.app.state.engine) as db, db.begin():
            db.add(
                AuditEvent(
                    id=uuid.uuid4(),
                    actor_id=request.state.admin_session['admin_id'],
                    action='market_link_conflict',
                    entity_type='market_link',
                    entity_id=link_id,
                    details={'reason': 'concurrent_confirmation'},
                )
            )
        return auth.error(request, 409, 'MAPPING_CONFLICT', '该市场已关联其他赛事')


class DirectSelection(BaseModel):
    event_id: str = Field(min_length=1, max_length=255, pattern=r'^[0-9]+$')
    market_id: str = Field(min_length=1, max_length=255, pattern=r'^[0-9]+$')
    outcome_index: int = Field(ge=0, le=31, strict=True)
    outcome_label: str = Field(min_length=1, max_length=300)


SELECTION_REFRESH_FRESH_SECONDS = 60


def _find_valid_selection(db: Session, game_id: uuid.UUID, body: DirectSelection):
    row = db.execute(
        select(MarketLink, MarketOutcome)
        .join(PolyMarket, MarketLink.market_id == PolyMarket.id)
        .join(PolyEvent, PolyMarket.poly_event_id == PolyEvent.id)
        .join(MarketOutcome, MarketOutcome.market_id == PolyMarket.id)
        .where(
            MarketLink.game_id == game_id,
            PolyEvent.gamma_event_id == body.event_id,
            PolyMarket.gamma_market_id == body.market_id,
            MarketOutcome.outcome_index == body.outcome_index,
        )
    ).one_or_none()
    if not row:
        return None
    link, outcome = row
    market = db.get(PolyMarket, link.market_id)
    if (
        not market
        or outcome.label != body.outcome_label
        or market.accepting_orders is not True
        or market.protocol_version not in ('v1', 'v2')
    ):
        return None
    return link.id, outcome.id


@router.post('/games/{game_id}/prepare-selection')
def prepare_selection(request: Request, game_id: uuid.UUID, body: DirectSelection):
    """从展示选项获取市场证据；若近期已刷新且本地映射有效则直接复用，避免重复拉取 Gamma；本接口不发送订单。"""
    engine = request.app.state.engine
    cached_ids: tuple[uuid.UUID, uuid.UUID] | None = None
    with Session(engine) as db:
        game = db.get(Game, game_id)
        if not game:
            return auth.error(request, 404, 'NOT_FOUND', '赛事不存在')
        if game.provider != 'polymarket':
            return auth.error(request, 409, 'SOURCE_UNSUPPORTED', '该赛事不能直接选择市场')
        refresh = db.get(MarketRefresh, game_id)
        if (
            refresh
            and refresh.status == 'succeeded'
            and refresh.finished_at is not None
            and (db_now(db) - refresh.finished_at).total_seconds() <= SELECTION_REFRESH_FRESH_SECONDS
        ):
            cached_ids = _find_valid_selection(db, game_id, body)
    if cached_ids is not None:
        link_id, outcome_id = cached_ids
    else:
        state = begin_refresh(engine, game_id)
        if state != 'started':
            return auth.error(request, 409, 'MARKET_REFRESH_BUSY', '市场正在刷新，请稍后重试')
        refresh_game(engine, game_id)
        with Session(engine) as db:
            refresh = db.get(MarketRefresh, game_id)
            if not refresh or refresh.status != 'succeeded':
                return auth.error(request, 503, 'MARKET_REFRESH_FAILED', '市场核验失败，请刷新后重试')
            found = _find_valid_selection(db, game_id, body)
            if not found:
                return auth.error(request, 409, 'SELECTION_CHANGED', '市场或选项已变化，请刷新后重试')
            link_id, outcome_id = found
    result = confirm(request, link_id)
    if not isinstance(result, dict):
        return result
    return ok(request, {'market_link_id': str(link_id), 'outcome_id': str(outcome_id)})


@router.post('/market-links/{link_id}/reject')
def reject(request: Request, link_id: uuid.UUID):
    with Session(request.app.state.engine) as db, db.begin():
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext('polysports-gamma'))"))
        link = db.scalar(select(MarketLink).where(MarketLink.id == link_id).with_for_update())
        if not link:
            return auth.error(request, 404, 'NOT_FOUND', '映射不存在')
        if db.scalar(select(TradeIntent.id).where(TradeIntent.market_link_id == link.id).limit(1)) or db.scalar(
            select(ComboLeg.id).where(ComboLeg.market_link_id == link.id).limit(1)
        ):
            return auth.error(request, 409, 'MAPPING_IN_USE', '映射已被订单引用，不能拒绝')
        if link.state != 'rejected':
            link.state = 'rejected'
            link.confirmed_at = None
            link.confirmed_by = None
            link.updated_at = db_now(db)
            db.add(
                AuditEvent(
                    id=uuid.uuid4(),
                    actor_id=request.state.admin_session['admin_id'],
                    action='market_link_rejected',
                    entity_type='market_link',
                    entity_id=link.id,
                    details={},
                )
            )
        return ok(request, link_data(db, link))


def wallet_id(address):
    return uuid.uuid5(uuid.NAMESPACE_URL, 'polysports:wallet:' + address)


WALLET_DIAGNOSTICS = {
    'credentials_missing': '未找到钱包凭据，请检查 credential_ref 与凭据名称是否一致。',
    'geoblock_blocked': 'Polymarket 报告服务器当前出口受地区限制。',
    'geoblock_unknown': '无法确认地区状态，请检查服务器到 Polymarket 的网络连接。',
    'wallet_invalid': '签名私钥格式无效，请在服务器安全配置中检查。',
    'signer_mismatch': '签名私钥与配置的签名地址不一致。',
    'wallet_mismatch': '钱包地址、签名地址或钱包类型不匹配，请核对账户配置。',
    'wallet_deployment_unknown': '无法通过 Polygon RPC 核验钱包，请检查 RPC 配置与网络连接。',
    'rpc_wrong_chain': 'RPC 连接的不是 Polygon 主网，请检查网络配置。',
    'wallet_undeployed': '未在 Polygon 主网发现钱包合约，请核对钱包地址和类型。',
    'sdk_unavailable': '交易客户端初始化失败，请检查钱包类型、CLOB 凭据和网络。',
    'balance_unavailable': '余额查询失败，请检查 CLOB 凭据和网络后重试。',
    'engine_restarting': 'Polymarket 撮合服务正在重启，请稍后重试。',
    'post_only_mode': 'Polymarket 当前处于交易限制状态，请稍后重试。',
    'status_unavailable': '钱包状态暂时不可用，请检查服务配置和网络后重试。',
}


@router.get('/wallets')
def wallets(request: Request):
    return ok(
        request,
        {
            'items': [
                {
                    'id': str(wallet_id(w.wallet_address)),
                    'label': w.label,
                    'wallet_address': w.wallet_address,
                    'signer_address': w.signer_address,
                    'wallet_type': w.wallet_type,
                }
                for w in request.app.state.settings.wallets
            ]
        },
    )


def _dec(value) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return number if number.is_finite() else None


def _fmt_money(value: Decimal | None) -> str | None:
    if value is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 60
        rounded = value.quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP)
    text = format(rounded, 'f')
    return (text.rstrip('0').rstrip('.') if '.' in text else text) or '0'


def _unsettled_stake_total(db: Session) -> Decimal:
    total = Decimal(0)

    single_rows = list(
        db.scalars(
            select(TradeIntent).where(
                TradeIntent.side == 'BUY',
                or_(
                    TradeIntent.state.notin_(('rejected', 'cancelled')),
                    (TradeIntent.state == 'cancelled') & (TradeIntent.matched_size > 0),
                ),
                ~exists(select(Game.id).where(Game.id == TradeIntent.game_id, score_verified_clause(Game))),
                ~exists(
                    select(PolyMarket.id)
                    .join(MarketLink, MarketLink.market_id == PolyMarket.id)
                    .where(MarketLink.id == TradeIntent.market_link_id, PolyMarket.accepting_orders.is_(False))
                ),
            )
        )
    )
    if single_rows:
        single_ids = [row.id for row in single_rows]
        fills_by_intent = rows_by_attr(db, TradeFill, 'intent_id', single_ids)
        close_children = list(
            db.scalars(
                select(TradeIntent).where(
                    TradeIntent.parent_trade_id.in_(single_ids),
                    TradeIntent.side == 'SELL',
                    TradeIntent.matched_size > 0,
                    TradeIntent.state.in_(('filled', 'partially_filled', 'cancelled')),
                )
            )
        )
        closed_by_parent: dict[uuid.UUID, Decimal] = {}
        for child in close_children:
            if child.parent_trade_id is None:
                continue
            closed = _dec(child.matched_size) or Decimal(0)
            closed_by_parent[child.parent_trade_id] = closed_by_parent.get(child.parent_trade_id, Decimal(0)) + closed
        for intent in single_rows:
            fills = [
                {'size': fill.size, 'price': fill.price, 'status': fill.status}
                for fill in fills_by_intent.get(intent.id, [])
            ]
            matched = _dec(intent.matched_size)
            requested = _dec(intent.requested_size) or Decimal(0)
            limit_price = _dec(intent.limit_price) or Decimal(0)
            exact = confirmed_cost(fills, intent.matched_size)
            if exact is not None:
                cost = exact
            elif matched is not None and matched > 0:
                cost = matched * limit_price
            else:
                cost = requested * limit_price
            total_shares = matched if matched is not None and matched > 0 else requested
            closed_shares = closed_by_parent.get(intent.id, Decimal(0))
            if closed_shares > 0 and total_shares > 0:
                remaining_ratio = max(Decimal(0), (total_shares - closed_shares) / total_shares)
                cost *= remaining_ratio
            total += max(Decimal(0), cost)

    combo_rows = list(
        db.scalars(
            select(ComboRFQ).where(
                ComboRFQ.direction == 'BUY',
                ComboRFQ.state.notin_(('rejected', 'failed', 'expired')),
                ComboRFQ.position_closed_at.is_(None),
                ~exists(
                    select(ComboLeg.id)
                    .join(Game, Game.id == ComboLeg.game_id)
                    .where(ComboLeg.rfq_id == ComboRFQ.id, score_verified_clause(Game))
                ),
                ~exists(
                    select(ComboLeg.id)
                    .join(MarketLink, MarketLink.market_id == ComboLeg.market_link_id)
                    .join(PolyMarket, PolyMarket.id == MarketLink.market_id)
                    .where(ComboLeg.rfq_id == ComboRFQ.id, PolyMarket.accepting_orders.is_(False))
                ),
            )
        )
    )
    if combo_rows:
        combo_ids = [row.id for row in combo_rows]
        fills_by_combo = {
            fill.rfq_id: fill
            for fill in db.scalars(
                select(ComboFill).where(ComboFill.rfq_id.in_(combo_ids), ComboFill.state == 'confirmed')
            )
        }
        combo_closes = list(
            db.scalars(
                select(ComboRFQ).where(
                    ComboRFQ.parent_combo_id.in_(combo_ids),
                    ComboRFQ.direction == 'SELL',
                    ComboRFQ.state == 'confirmed',
                )
            )
        )
        closed_combo_shares: dict[uuid.UUID, Decimal] = {}
        for child in combo_closes:
            if child.parent_combo_id is None:
                continue
            qty = _dec(child.quantity)
            if qty is not None and qty > 0:
                closed_combo_shares[child.parent_combo_id] = (
                    closed_combo_shares.get(child.parent_combo_id, Decimal(0)) + qty
                )
        for row in combo_rows:
            fill = fills_by_combo.get(row.id)
            fill_cost = _dec(fill.cost) if fill is not None else None
            fill_size = _dec(fill.size) if fill is not None else None
            cost = (
                fill_cost
                if fill_cost is not None
                else (_dec(row.quote_required) if row.quote_required is not None else (_dec(row.quantity) or Decimal(0)))
            )
            total_shares = (
                fill_size
                if fill_size is not None
                else (_dec(row.quote_receive) if row.quote_receive is not None else (_dec(row.quantity) or Decimal(0)))
            )
            closed_shares = closed_combo_shares.get(row.id, Decimal(0))
            if closed_shares > 0 and total_shares > 0:
                remaining_ratio = max(Decimal(0), (total_shares - closed_shares) / total_shares)
                cost *= remaining_ratio
            total += max(Decimal(0), cost)

    return total


def _wallet_collateral_balance(settings, wallet) -> Decimal | None:
    balance: Decimal | None = None
    availability = 'unknown'
    if wallet.credential_ref and wallet.credential_ref in settings.wallet_credentials:
        try:
            from .trading_gateway import Gateway

            gateway = Gateway(settings, wallet)
            with gateway:
                status = gateway.wallet_status()
            availability = 'allowed'
            balance = _dec(status.get('collateral_balance'))
        except Exception:
            if 'gateway' in locals() and getattr(gateway, 'geography_verified', False):
                availability = 'allowed'
    if (
        balance is None
        and availability == 'allowed'
        and wallet.wallet_type == 'DEPOSIT_WALLET'
        and settings.polygon_rpc_url
    ):
        from .combo_gateway import combo_wallet_balance

        try:
            balance = _dec(combo_wallet_balance(settings, wallet))
        except Exception:
            pass
    return balance


@router.get('/wallets/summary')
def wallets_summary(request: Request, fresh: bool = False):
    global _WALLET_SUMMARY_CACHE
    settings = request.app.state.settings
    engine = request.app.state.engine
    cache_key = (id(engine), id(settings))
    now = time.monotonic()
    if not fresh:
        with _WALLET_SUMMARY_LOCK:
            cached = _WALLET_SUMMARY_CACHE
            if cached and cached[0] > now and cached[1] == cache_key:
                return ok(request, cached[2])

    configured = list(settings.wallets)
    balance_total: Decimal | None = Decimal(0) if configured else None
    ok_count = 0
    for wallet in configured:
        bal = _wallet_collateral_balance(settings, wallet)
        if bal is not None:
            ok_count += 1
            if balance_total is not None:
                balance_total += bal
    if configured and ok_count == 0:
        balance_total = None
    with Session(engine) as db:
        unsettled = _unsettled_stake_total(db)
    total_assets = (balance_total + unsettled) if balance_total is not None else None
    payload = {
        'wallet_count': len(configured),
        'balance': _fmt_money(balance_total),
        'balance_complete': bool(configured) and ok_count == len(configured),
        'unsettled_stake': _fmt_money(unsettled),
        'total_assets': _fmt_money(total_assets),
        'checked_at': datetime.now(UTC).isoformat(),
    }
    with _WALLET_SUMMARY_LOCK:
        _WALLET_SUMMARY_CACHE = (time.monotonic() + WALLET_SUMMARY_TTL_SECONDS, cache_key, payload)
    return ok(request, payload)


@router.get('/wallets/{wallet_id_value}/status')
def wallet_status(request: Request, wallet_id_value: uuid.UUID, fresh: bool = False):
    wallet = next(
        (w for w in request.app.state.settings.wallets if wallet_id(w.wallet_address) == wallet_id_value), None
    )
    if not wallet:
        return auth.error(request, 404, 'NOT_FOUND', '钱包不存在')
    result = {
        'wallet': {
            'id': str(wallet_id_value),
            'label': wallet.label,
            'wallet_address': wallet.wallet_address,
            'signer_address': wallet.signer_address,
            'wallet_type': wallet.wallet_type,
        },
        'collateral_balance': None,
        'allowance_status': 'unknown',
        'checked_at': None,
        'availability': 'unknown',
        'builder_access': 'unknown',
        'diagnostic': None,
    }
    if fresh:
        result['steps'] = []
    if wallet.credential_ref and wallet.credential_ref in request.app.state.settings.wallet_credentials:
        try:
            from .trading_gateway import Gateway

            gateway = Gateway(request.app.state.settings, wallet)
            if fresh:
                result.update(gateway.diagnose_wallet(result['steps']))
            else:
                with gateway:
                    result.update(gateway.wallet_status())
            result['checked_at'] = datetime.now(UTC).isoformat()
            result['availability'] = 'allowed'
        except Exception as exc:
            code = getattr(exc, 'code', None)
            code = code if isinstance(code, str) and code in WALLET_DIAGNOSTICS else 'status_unavailable'
            result['diagnostic'] = {'code': code, 'message': WALLET_DIAGNOSTICS[code]}
            if code == 'geoblock_blocked':
                result['availability'] = 'blocked'
            elif 'gateway' in locals() and getattr(gateway, 'geography_verified', False):
                result['availability'] = 'allowed'
    else:
        result['diagnostic'] = {'code': 'credentials_missing', 'message': WALLET_DIAGNOSTICS['credentials_missing']}
        if fresh:
            result['steps'].append({'name': 'credentials', 'state': 'failed', 'elapsed_ms': 0, 'attempts': 1})
    if (
        result['collateral_balance'] is None
        and result['availability'] == 'allowed'
        and wallet.wallet_type == 'DEPOSIT_WALLET'
        and request.app.state.settings.polygon_rpc_url
    ):
        from .combo_gateway import combo_wallet_balance

        try:
            result['collateral_balance'] = combo_wallet_balance(request.app.state.settings, wallet)
            result['checked_at'] = datetime.now(UTC).isoformat()
        except Exception:
            pass  # Preserve the SDK diagnostic when neither source returns a balance.
    return ok(request, result)


@router.post('/wallets/{wallet_id_value}/deposit-address')
def deposit_address(request: Request, wallet_id_value: uuid.UUID):
    wallet = next(
        (w for w in request.app.state.settings.wallets if wallet_id(w.wallet_address) == wallet_id_value), None
    )
    if wallet is None:
        return auth.error(request, 404, 'NOT_FOUND', '钱包不存在')
    bridge = 'https://bridge.polymarket.com'
    address_pattern = r'0x[0-9a-fA-F]{40}'
    try:
        shared_client = getattr(request.app.state, 'market_client', None)
        use_shared = httpx.Client is _DEFAULT_HTTPX_CLIENT and shared_client is not None
        ctx = nullcontext(shared_client) if use_shared else httpx.Client(timeout=8, follow_redirects=False)
        with ctx as client:
            assets = client.get(bridge + '/supported-assets', timeout=8, follow_redirects=False)
            assets.raise_for_status()
            supported = []
            for asset in assets.json()['supportedAssets']:
                if str(asset['chainId']) != '137':
                    continue
                token = asset['token']
                if token['symbol'] not in ('USDC', 'USDC.e', 'USDT'):
                    continue
                minimum = Decimal(str(asset['minCheckoutUsd']))
                if re.fullmatch(address_pattern, token['address']) and minimum.is_finite() and minimum >= 0 and int(token['address'], 16) != 0:
                    supported.append({'symbol': token['symbol'], 'contract': token['address'], 'minimum_usd': str(minimum)})
            if not supported:
                raise ValueError('No verified Polygon stablecoin')
            response = client.post(
                bridge + '/deposit',
                json={'address': wallet.wallet_address},
                timeout=8,
                follow_redirects=False,
            )
            response.raise_for_status()
            address = response.json()['address']['evm']
        if not re.fullmatch(address_pattern, address) or int(address, 16) == 0:
            raise ValueError('Invalid bridge address')
    except (httpx.HTTPError, ValueError, TypeError, KeyError, InvalidOperation):
        return auth.error(request, 503, 'DEPOSIT_ADDRESS_UNAVAILABLE', '暂时无法核实充值地址或支持资产，请稍后重试')
    return ok(request, {
        'address': address,
        'wallet_address': wallet.wallet_address,
        'chain_id': 137,
        'assets': supported,
        'checked_at': datetime.now(UTC).isoformat(),
    })
