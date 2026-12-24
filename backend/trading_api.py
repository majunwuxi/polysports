from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictStr
from sqlalchemy import and_, or_, select, text, tuple_
from sqlalchemy.orm import Session

from . import auth
from .close_policy import score_verified_clause, settled_visibility_cutoff
from .models import (
    AuditEvent,
    Game,
    Job,
    MarketLink,
    PolyMarket,
    TradeFill,
    TradeIntent,
    TradeStateEvent,
    TradeSubmission,
)
from .scheduler import db_now
from .sports_api import cursor_decode, cursor_encode
from .trading import as_data, execute, prefetch_intents, prepare, wallet_for
from .trading_gateway import Gateway, TradingError, restriction

log = logging.getLogger('polysports.trading_api')

router = APIRouter(prefix='/api/v1')


class OrderBody(BaseModel):
    wallet_id: uuid.UUID
    market_link_id: uuid.UUID
    outcome_id: uuid.UUID
    side: Literal['BUY', 'SELL']
    limit_price: StrictStr = Field(min_length=1, max_length=64)
    size: StrictStr = Field(min_length=1, max_length=64)
    order_type: Literal['GTC', 'FOK'] = 'GTC'
    parent_trade_id: uuid.UUID | None = None


class SubmitBody(OrderBody):
    # 一步式下单不需要预览令牌：服务端在本次幂等请求内重新核对实时盘口后直接签名提交。
    # 保留该字段以兼容仍使用「预览 → 提交」两步流程的旧客户端与自动化测试。
    preview_token: StrictStr | None = Field(default=None, max_length=3000)


def ok(request, data):
    return {'data': data, 'request_id': request.state.request_id}


def error(request, exc):
    code = exc.code
    status = (
        403
        if code == 'geoblock_blocked'
        else 409
        if code
        in (
            'preview_stale',
            'mapping_invalid',
            'market_unavailable',
            'idempotency_conflict',
            'duplicate_unresolved',
            'position_settled',
        )
        else 422
        if code in ('invalid_amount', 'price_tick_invalid', 'size_invalid', 'order_limit_exceeded', 'daily_limit_exceeded')
        else 503
    )
    return auth.error(request, status, code.upper(), exc.message, delay=exc.retry_after)


@router.post('/single-orders/preview')
def preview(request: Request, body: OrderBody):
    try:
        return ok(request, prepare(request.app.state.engine, request.app.state.settings, body))
    except TradingError as exc:
        return error(request, exc)


@router.post('/single-orders', responses={201: {'description': '已记录'}, 202: {'description': '处理中或结果未知'}})
def submit(request: Request, body: SubmitBody, idempotency_key: str = Header(..., alias='Idempotency-Key')):
    try:
        try:
            key = uuid.UUID(idempotency_key)
        except (ValueError, TypeError):
            raise TradingError('invalid_amount', '幂等键必须是 UUID')
        ident, created = execute(request.app.state.engine, request.app.state.settings, body, key)
        from .market_api import invalidate_wallet_summary_cache

        invalidate_wallet_summary_cache()
        with Session(request.app.state.engine) as db:
            intent = db.get(TradeIntent, ident)
            data = as_data(intent, db)
            intent_state = intent.state
            submission = db.scalar(select(TradeSubmission).where(TradeSubmission.intent_id == ident))
            submission_data = (
                {
                    'state': submission.state,
                    'error_code': submission.error_code,
                    'started_at': submission.started_at.isoformat(),
                    'finished_at': submission.finished_at.isoformat() if submission.finished_at else None,
                }
                if submission
                else None
            )
            status = 202 if intent_state in ('submitting', 'unknown') else (201 if created else 200)
        if created and intent_state in ('pending', 'partially_filled', 'filled'):
            try:
                from .email_notifications import notify_single_order_async

                notify_single_order_async(request.app.state.engine, request.app.state.settings, data)
            except Exception:
                log.exception('order_email_dispatch_failed intent_id=%s', ident)
        return JSONResponse(
            status_code=status, content=ok(request, {'intent': data, 'submission': submission_data})
        )
    except TradingError as exc:
        return error(request, exc)


class TradeLimitSettings(BaseModel):
    order_limit_percent: Decimal | None = Field(gt=0, le=100, allow_inf_nan=False)
    order_limit_floor_usd: Decimal = Field(ge=0, allow_inf_nan=False)
    max_morning_usd: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    max_afternoon_usd: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    max_daily_usd: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)


def limit_settings_payload(settings):
    morning = getattr(settings, 'max_morning_usd', None)
    afternoon = getattr(settings, 'max_afternoon_usd', None)
    daily = getattr(settings, 'max_daily_usd', None)
    # 若仅配置了旧版 max_daily_usd 且尚未设置分时段值，展示层同步回填到两个时段
    if morning is None and afternoon is None and daily is not None:
        morning = daily
        afternoon = daily
    return {
        'order_limit_percent': str(v) if (v := getattr(settings, 'order_limit_percent', None)) is not None else None,
        'order_limit_floor_usd': str(settings.order_limit_floor_usd),
        'max_morning_usd': str(morning) if morning is not None else None,
        'max_afternoon_usd': str(afternoon) if afternoon is not None else None,
        'max_daily_usd': str(daily) if daily is not None else None,
    }


@router.get('/system/trade-limits')
def get_trade_limit_settings(request: Request):
    from .risk_limits import configured_limits

    with Session(request.app.state.engine) as db:
        return ok(request, limit_settings_payload(configured_limits(db, request.app.state.settings)))


@router.put('/system/trade-limits')
def save_trade_limit_settings(request: Request, body: TradeLimitSettings):
    # 兼容仅传旧字段 max_daily_usd 的请求：若未显式给出分时段字段但给出了 max_daily_usd，则同步赋予两个时段
    morning = body.max_morning_usd
    afternoon = body.max_afternoon_usd
    if (
        morning is None
        and afternoon is None
        and body.max_daily_usd is not None
        and 'max_morning_usd' not in body.model_fields_set
        and 'max_afternoon_usd' not in body.model_fields_set
    ):
        morning = body.max_daily_usd
        afternoon = body.max_daily_usd
    legacy_daily = morning if morning is not None and morning == afternoon else None
    params = {
        'order_limit_percent': body.order_limit_percent,
        'order_limit_floor_usd': body.order_limit_floor_usd,
        'max_morning_usd': morning,
        'max_afternoon_usd': afternoon,
        'max_daily_usd': legacy_daily,
    }
    payload = {
        key: str(val) if val is not None else None
        for key, val in params.items()
    }
    with Session(request.app.state.engine) as db, db.begin():
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('polysports:trade-limit-settings', 0))"))
        db.execute(
            text('''INSERT INTO trade_limit_settings (
                        id, order_limit_percent, order_limit_floor_usd,
                        max_daily_usd, max_morning_usd, max_afternoon_usd
                    )
                    VALUES (
                        1, :order_limit_percent, :order_limit_floor_usd,
                        :max_daily_usd, :max_morning_usd, :max_afternoon_usd
                    )
                    ON CONFLICT (id) DO UPDATE SET
                      order_limit_percent = EXCLUDED.order_limit_percent,
                      order_limit_floor_usd = EXCLUDED.order_limit_floor_usd,
                      max_daily_usd = EXCLUDED.max_daily_usd,
                      max_morning_usd = EXCLUDED.max_morning_usd,
                      max_afternoon_usd = EXCLUDED.max_afternoon_usd'''),
            params,
        )
        db.add(AuditEvent(
            actor_id=request.state.admin_session['admin_id'],
            action='trade_limits_updated',
            entity_type='trade_limits',
            details=payload,
        ))
    return ok(request, payload)


@router.get('/wallets/{wallet_id}/trade-limits')
def trade_limits(request: Request, wallet_id: uuid.UUID):
    from .risk_limits import configured_limits, limit_snapshot

    settings = request.app.state.settings
    try:
        wallet_for(settings, wallet_id)
    except TradingError as exc:
        return error(request, exc)
    with Session(request.app.state.engine) as db:
        snapshot = limit_snapshot(db, configured_limits(db, settings), wallet_id)
    snapshot.pop('day')
    snapshot['resets_at'] = snapshot['resets_at'].isoformat()
    return ok(
        request,
        {
            key: (val if isinstance(val, str) else str(val)) if val is not None else None
            for key, val in snapshot.items()
        },
    )


@router.get('/trade-intents/by-key/{request_id}')
def by_key(request: Request, request_id: uuid.UUID, wallet_id: uuid.UUID):
    with Session(request.app.state.engine) as db:
        intent = db.scalar(
            select(TradeIntent).where(TradeIntent.wallet_id == wallet_id, TradeIntent.client_request_id == request_id)
        )
        if not intent:
            return auth.error(request, 404, 'NOT_FOUND', '订单不存在')
        return ok(request, as_data(intent, db))


def hide_old_settled_intents(query, cutoff=None):
    """交易记录视图：在分页前排除「开赛超过 24 小时且已结算」的单场订单。

    已结算沿用列表的 close_blocked 口径（外部赛果已绑定核实，或市场已停单）；
    未结算的老订单仍保留，避免把待核对的交易藏起来。
    """
    cutoff = cutoff or settled_visibility_cutoff()
    query = query.outerjoin(Game, Game.id == TradeIntent.game_id)
    query = query.outerjoin(MarketLink, MarketLink.id == TradeIntent.market_link_id)
    query = query.outerjoin(PolyMarket, PolyMarket.id == MarketLink.market_id)
    settled = or_(score_verified_clause(Game), PolyMarket.accepting_orders.is_(False))
    return query.where(or_(TradeIntent.game_id.is_(None), ~and_(Game.starts_at < cutoff, settled)))


def _build_list_intents_query(
    wallet_id: uuid.UUID | None,
    game_id: uuid.UUID | None,
    state: str | None,
    start: datetime | None,
    end: datetime | None,
    hide_settled: bool,
    cursor: str | None,
) -> tuple[select, Exception | None]:
    """构建查询订单列表的SQLAlchemy查询对象"""
    query = select(TradeIntent)
    if wallet_id:
        query = query.where(TradeIntent.wallet_id == wallet_id)
    if game_id:
        query = query.where(TradeIntent.game_id == game_id)
    if state:
        query = query.where(TradeIntent.state == state)
    if start:
        query = query.where(TradeIntent.created_at >= start)
    if end:
        query = query.where(TradeIntent.created_at < end)
    if hide_settled:
        query = hide_old_settled_intents(query)

    if cursor:
        try:
            date, ident = cursor_decode(cursor)
            date = datetime.fromisoformat(date)
            if date.tzinfo is None:
                raise ValueError()
            query = query.where(tuple_(TradeIntent.created_at, TradeIntent.id) < tuple_(date, uuid.UUID(ident)))
        except (ValueError, TypeError):
            return query, ValueError("分页参数无效")

    return query, None


def _fetch_intents_data(db: Session, query: select, limit: int) -> dict:
    """从数据库获取订单数据并转换为API响应格式"""
    rows = list(db.scalars(query.order_by(TradeIntent.created_at.desc(), TradeIntent.id.desc()).limit(limit + 1)))
    items = rows[:limit]

    # 一次取出本页全部成交明细，避免每张卡片各查一次；缺失明细时 pnl 会明确标为限价估算。
    fill_map = {}
    if items:
        for fill in db.scalars(select(TradeFill).where(TradeFill.intent_id.in_([x.id for x in items]))):
            fill_map.setdefault(fill.intent_id, []).append(
                {'size': fill.size, 'price': fill.price, 'status': fill.status, 'matched_at': fill.matched_at}
            )

    related = prefetch_intents(db, items)
    from .email_notifications import sent_email_entity_ids

    sent_ids = sent_email_entity_ids(db, 'trade_intent', [x.id for x in items])

    return {
        'items': [{**as_data(x, db, fill_map.get(x.id, []), related.get(x.id)), 'email_sent': x.id in sent_ids} for x in items],
        'next_cursor': cursor_encode([items[-1].created_at.isoformat(), str(items[-1].id)])
        if len(rows) > limit
        else None,
    }


@router.get('/trade-intents')
def list_intents(
    request: Request,
    limit: int = 50,
    wallet_id: uuid.UUID | None = None,
    game_id: uuid.UUID | None = None,
    state: str | None = None,
    kind: Literal['single'] | None = None,
    cursor: str | None = None,
    start: datetime | None = Query(None, alias='from'),
    end: datetime | None = Query(None, alias='to'),
    hide_settled: bool = False,
):
    if (start and start.tzinfo is None) or (end and end.tzinfo is None) or (start and end and end <= start):
        return auth.error(request, 422, 'VALIDATION_ERROR', '时间范围无效')
    if limit < 1 or limit > 100:
        return auth.error(request, 422, 'VALIDATION_ERROR', '分页参数无效')

    query, query_error = _build_list_intents_query(
        wallet_id=wallet_id,
        game_id=game_id,
        state=state,
        start=start,
        end=end,
        hide_settled=hide_settled,
        cursor=cursor,
    )

    if query_error:
        return auth.error(request, 422, 'VALIDATION_ERROR', '分页参数无效')

    with Session(request.app.state.engine) as db:
        data = _fetch_intents_data(db, query, limit)
        if game_id is None:
            from sqlalchemy import text
            from .market_api import wallet_id as configured_wallet_id

            configured = {configured_wallet_id(w.wallet_address) for w in request.app.state.settings.wallets}
            data['external_sync'] = [
                {'wallet_id': str(row.wallet_id), 'attempted_at': row.attempted_at.isoformat(),
                 'succeeded_at': row.succeeded_at.isoformat() if row.succeeded_at else None,
                 'error': row.error}
                for row in db.execute(text('SELECT wallet_id, attempted_at, succeeded_at, error FROM external_order_sync'))
                if row.wallet_id in configured and (wallet_id is None or wallet_id == row.wallet_id)
            ]
        return ok(request, data)


@router.get('/trade-intents/{intent_id}')
def detail(request: Request, intent_id: uuid.UUID):
    with Session(request.app.state.engine) as db:
        intent = db.get(TradeIntent, intent_id)
        if not intent:
            return auth.error(request, 404, 'NOT_FOUND', '订单不存在')
        subs = db.scalars(select(TradeSubmission).where(TradeSubmission.intent_id == intent_id))
        events = db.scalars(
            select(TradeStateEvent).where(TradeStateEvent.intent_id == intent_id).order_by(TradeStateEvent.created_at)
        )
        return ok(
            request,
            {
                'intent': as_data(intent, db),
                'rfqs': [],
                'submissions': [
                    {
                        'state': x.state,
                        'error_code': x.error_code,
                        'started_at': x.started_at.isoformat(),
                        'finished_at': x.finished_at.isoformat() if x.finished_at else None,
                    }
                    for x in subs
                ],
                'state_events': [
                    {'state': x.state, 'code': x.code, 'created_at': x.created_at.isoformat()} for x in events
                ],
            },
        )


@router.get('/trade-intents/{intent_id}/close-context')
def close_context(request: Request, intent_id: uuid.UUID):
    from .close_positions import inspect_single_position

    try:
        return ok(request, inspect_single_position(request.app.state.engine, request.app.state.settings, intent_id))
    except TradingError as exc:
        return error(request, exc)


@router.get('/trade-intents/{intent_id}/resolution')
def resolution(request: Request, intent_id: uuid.UUID):
    """并列返回赛果判断与 Polymarket 终态结算两个独立结果，互相印证一致才确认金额。"""
    import httpx

    from .models import Game, MarketOutcome, PolyMarket, ResultBindingRequest, Team, TradeFill
    from .order_resolution import compare_score, judge_score_detail, read_resolution, settlement_amounts
    from .sports_sources import SourceError

    with Session(request.app.state.engine) as db:
        intent = db.get(TradeIntent, intent_id)
        if not intent:
            return auth.error(request, 404, 'NOT_FOUND', '订单不存在')
        if intent.game_id is None:
            return auth.error(request, 409, 'MARKET_UNLINKED', '订单尚未关联赛事')
        game = db.get(Game, intent.game_id)
        link = db.get(MarketLink, intent.market_link_id)
        market = db.get(PolyMarket, link.market_id)
        outcome = db.get(MarketOutcome, intent.outcome_id)
        binding = db.scalar(select(ResultBindingRequest).where(ResultBindingRequest.game_id == game.id))
        verified = bool(
            binding
            and binding.state == 'bound'
            and game.status == 'finished'
            and game.home_score is not None
            and game.away_score is not None
        )
        # 赛事终态（比赛是否结束）与市场终态（Polymarket 是否结算）是两个独立状态，都返回给前端。
        base = {
            'score_verified': verified,
            'game_finished': game.status == 'finished',
            'game_status': game.status,
            'provider_status': game.provider_status,
            'binding_state': binding.state if binding else None,
            'home_score': game.home_score if verified else None,
            'away_score': game.away_score if verified else None,
            'matched_size': str(intent.matched_size) if intent.matched_size is not None else None,
            'side': intent.side,
        }
        side, matched = intent.side, intent.matched_size
        fills = [
            {'size': x.size, 'price': x.price, 'status': x.status}
            for x in db.scalars(select(TradeFill).where(TradeFill.intent_id == intent_id))
        ]
        condition, index = market.condition_id, outcome.outcome_index
        home = db.get(Team, game.home_team_id)
        away = db.get(Team, game.away_team_id)
        score_context = {
            'sport': game.sport,
            'question': market.question,
            'outcome_label': outcome.label,
            'home': getattr(home, 'source_name', None),
            'away': getattr(away, 'source_name', None),
            'home_score': game.home_score if verified else None,
            'away_score': game.away_score if verified else None,
            'provider_status': game.provider_status,
        }
        result_won, judgment_basis = (
            judge_score_detail(**score_context) if verified else (None, '外部赛果尚未绑定或比分未确认')
        )
        result_judgment = {
            'state': 'judged' if result_won is not None else ('unsupported' if verified else 'unavailable'),
            'outcome_won': result_won,
            'payout_per_share': ('1' if result_won else '0') if result_won is not None else None,
            'basis': judgment_basis,
        }
    if matched is None or matched <= 0:
        return ok(
            request,
            {
                **base,
                'state': 'pending',
                'score_consistency': 'unverified',
                'result_judgment': result_judgment,
                'market_error': '订单没有已确认的成交份额，未查询市场结算',
                'settlement': settlement_amounts(
                    side=side, matched_size=matched, fills=fills, market_outcome_won=None, result_outcome_won=result_won
                ),
            },
        )
    try:
        from contextlib import nullcontext

        shared_client = getattr(request.app.state, 'market_client', None)
        with (nullcontext(shared_client) if shared_client is not None else httpx.Client()) as client:
            data = read_resolution(client, condition, index)
        market_won = data['outcome_won'] if data['state'] == 'resolved' else None
        data['score_consistency'] = (
            compare_score(**score_context, outcome_won=market_won)
            if market_won is not None and verified
            else 'unverified'
        )
        data['result_judgment'] = result_judgment
        data['settlement'] = settlement_amounts(
            side=side, matched_size=matched, fills=fills, market_outcome_won=market_won, result_outcome_won=result_won
        )
        return ok(request, {**base, **data})
    except SourceError:
        # 上游暂不可用时仍返回赛果这一个独立结果，但明确标注市场结果缺失、金额不确认。
        return ok(
            request,
            {
                **base,
                'state': 'unavailable',
                'score_consistency': 'unverified',
                'result_judgment': result_judgment,
                'market_error': '市场结算状态暂不可用',
                'settlement': settlement_amounts(
                    side=side, matched_size=matched, fills=fills, market_outcome_won=None, result_outcome_won=result_won
                ),
            },
        )


def update_cancel(engine, intent_id, state, code=None, delay=None):
    with Session(engine) as db, db.begin():
        job = db.scalar(select(Job).where(Job.trade_intent_id == intent_id).with_for_update())
        intent = db.scalar(select(TradeIntent).where(TradeIntent.id == intent_id).with_for_update())
        if not intent or intent.cancel_state not in ('submitting', 'unknown'):
            return
        now = db_now(db)
        intent.updated_at = now
        if intent.state in ('filled', 'rejected'):
            if state == 'confirmed' and intent.state == 'filled':
                intent.cancel_state = 'rejected'
                intent.error_code = code or 'cancel_after_fill'
            else:
                intent.cancel_state = state
                intent.error_code = code
        else:
            intent.cancel_state = state
            if state == 'confirmed':
                intent.state = 'cancelled'
            intent.error_code = code
        intent.retry_after_seconds = delay
        db.add(TradeStateEvent(id=uuid.uuid4(), intent_id=intent.id, state=intent.state, code='cancel_' + intent.cancel_state))
        if job and job.status in ('pending', 'done', 'failed'):
            job.status = 'pending'
            job.failure_count = 0
            job.due_at = now + timedelta(seconds=30)


@router.post('/single-orders/{intent_id}/cancel', responses={202: {'description': '撤单结果未知'}})
def cancel(request: Request, intent_id: uuid.UUID):
    engine = request.app.state.engine
    with Session(engine) as db, db.begin():
        db.scalar(select(Job).where(Job.trade_intent_id == intent_id).with_for_update())
        intent = db.scalar(select(TradeIntent).where(TradeIntent.id == intent_id).with_for_update())
        if not intent:
            return auth.error(request, 404, 'NOT_FOUND', '订单不存在')
        if intent.cancel_state and intent.cancel_state != 'rejected':
            return JSONResponse(
                status_code=202 if intent.cancel_state in ('submitting', 'unknown') else 200,
                content=ok(request, {'intent': as_data(intent, db)}),
            )
        if not intent.external_order_id or intent.state not in ('pending', 'partially_filled', 'unknown'):
            return auth.error(request, 409, 'CANCEL_UNAVAILABLE', '订单状态不允许撤单')
        order_id = intent.external_order_id
        wallet_ident = intent.wallet_id
        wallet_address = intent.wallet_address
        intent.cancel_state = 'submitting'
        intent.updated_at = db_now(db)
    sent = False
    try:
        wallet = wallet_for(request.app.state.settings, wallet_ident)
        if wallet.wallet_address != wallet_address:
            raise TradingError('wallet_mismatch', '订单钱包已变化')
        with Gateway(request.app.state.settings, wallet) as gateway:
            # 初始化失败可证明尚未调用撤单；调用后的异常保持未知。
            try:
                sent = True
                result = gateway.cancel(order_id)
                canceled = {str(x).lower() for x in (result.canceled or ())}
                not_canceled = {str(x).lower() for x in (result.not_canceled or ())}
                if order_id.lower() in canceled:
                    update_cancel(engine, intent_id, 'confirmed')
                elif order_id.lower() in not_canceled:
                    update_cancel(engine, intent_id, 'rejected', 'cancel_rejected')
                else:
                    update_cancel(engine, intent_id, 'unknown', 'cancel_unknown')
            except Exception as exc:
                issue = restriction(exc)
                update_cancel(
                    engine,
                    intent_id,
                    'rejected' if issue else 'unknown',
                    issue.code if issue else 'cancel_unknown',
                    issue.retry_after if issue else None,
                )
    except Exception as exc:
        issue = exc if isinstance(exc, TradingError) else restriction(exc)
        update_cancel(
            engine,
            intent_id,
            'unknown' if sent else 'rejected',
            'cancel_unknown' if sent else (issue.code if issue else 'cancel_not_sent'),
            issue.retry_after if issue else None,
        )
    from .market_api import invalidate_wallet_summary_cache

    invalidate_wallet_summary_cache()
    with Session(engine) as db:
        intent = db.get(TradeIntent, intent_id)
        return JSONResponse(
            status_code=202 if intent.cancel_state in ('submitting', 'unknown') else 200,
            content=ok(request, {'intent': as_data(intent, db)}),
        )


@router.post('/trade-intents/{intent_id}/reconcile', status_code=202)
def schedule_reconcile(request: Request, intent_id: uuid.UUID):
    with Session(request.app.state.engine) as db, db.begin():
        job = db.scalar(select(Job).where(Job.trade_intent_id == intent_id).with_for_update())
        if not job:
            return auth.error(request, 404, 'NOT_FOUND', '订单对账任务不存在')
        if job.status in ('pending', 'done', 'failed'):
            job.status = 'pending'
            job.due_at = db_now(db)
            job.failure_count = 0
            job.last_error_code = job.last_error_summary = None
        return ok(request, {'intent_id': str(intent_id), 'job_id': str(job.id), 'status': job.status})


@router.get('/order-context/{link_id}/{outcome_id}')
def order_context(request: Request, link_id: uuid.UUID, outcome_id: uuid.UUID):
    from .markets import valid_link
    from .models import Game, MarketOutcome, PolyMarket, Team

    with Session(request.app.state.engine) as db:
        link = db.get(MarketLink, link_id)
        outcome = db.get(MarketOutcome, outcome_id)
        if not link or not outcome or link.market_id != outcome.market_id or not valid_link(db, link):
            return auth.error(request, 409, 'MAPPING_INVALID', '赛事映射未确认或已过期')
        market = db.get(PolyMarket, link.market_id)
        game = db.get(Game, link.game_id)
        home = db.get(Team, game.home_team_id)
        away = db.get(Team, game.away_team_id)
        return ok(
            request,
            {
                'market_question': market.question,
                'outcome_label': outcome.label,
                'home': home.name_zh or home.source_name,
                'away': away.name_zh or away.source_name,
                'starts_at': game.starts_at.isoformat(),
                'condition_id': market.condition_id,
                'asset_id': outcome.asset_id,
                'protocol_version': market.protocol_version,
            },
        )


@router.get('/outcomes/{outcome_id}/book')
def public_book(request: Request, outcome_id: uuid.UUID):
    from decimal import Decimal

    import httpx

    from .models import MarketOutcome, PolyMarket

    with Session(request.app.state.engine) as db:
        outcome = db.get(MarketOutcome, outcome_id)
        if not outcome:
            return auth.error(request, 404, 'NOT_FOUND', '市场选项不存在')
        market = db.get(PolyMarket, outcome.market_id)
        asset_id = outcome.asset_id
        condition_id = market.condition_id
    # 外部盘口请求必须在数据库事务之外执行，避免慢请求长时间占用连接池。
    try:
        response = httpx.get(
            'https://clob.polymarket.com/book',
            params={'token_id': asset_id},
            timeout=10,
            follow_redirects=False,
        )
        if response.status_code == 425:
            from .sports_sources import retry_delay

            delay = retry_delay(response) if response.headers.get('Retry-After') else None
            return auth.error(request, 503, 'ENGINE_RESTARTING', '撮合引擎正在重启', delay=delay)
        response.raise_for_status()
        body = response.json()
        if (
            not isinstance(body, dict)
            or str(body.get('asset_id')) != asset_id
            or str(body.get('market', '')).lower() != condition_id
        ):
            raise ValueError('book mismatch')
        if isinstance(body['tick_size'], float) or isinstance(body['min_order_size'], float):
            raise ValueError('imprecise rules')
        tick = Decimal(str(body['tick_size']))
        minimum = Decimal(str(body['min_order_size']))
        if not tick.is_finite() or not minimum.is_finite() or not 0 < tick < Decimal('0.5') or minimum <= 0:
            raise ValueError('rules invalid')

        def levels(name):
            rows = body.get(name)
            if not isinstance(rows, list):
                raise ValueError('invalid levels')
            result = []
            for item in rows:
                if not isinstance(item, dict):
                    raise ValueError('invalid level')
                if isinstance(item['price'], float) or isinstance(item['size'], float):
                    raise ValueError('imprecise level')
                p = Decimal(str(item['price']))
                s = Decimal(str(item['size']))
                if not p.is_finite() or not s.is_finite() or not 0 < p < 1 or s < 0:
                    raise ValueError('invalid level')
                result.append({'price': str(p), 'size': str(s)})
            return result

        return ok(
            request,
            {
                'outcome_id': str(outcome_id),
                'asset_id': asset_id,
                'bids': levels('bids'),
                'asks': levels('asks'),
                'tick_size': str(tick),
                'min_order_size': str(minimum),
                'observed_at': datetime.now(UTC).isoformat(),
            },
        )
    except Exception:
        log.exception('book_unavailable outcome_id=%s', outcome_id)
        return auth.error(request, 503, 'BOOK_UNAVAILABLE', '订单簿暂不可用')


class AttachOrder(BaseModel):
    order_id: StrictStr = Field(pattern=r'^0x[0-9a-fA-F]{64}$')
    acknowledge_uncertainty: Literal[True]


@router.get('/trade-intents/{intent_id}/reconcile-candidates')
def reconcile_candidates(request: Request, intent_id: uuid.UUID):
    from .models import MarketOutcome, PolyMarket
    from .trade_reconcile import order_matches

    with Session(request.app.state.engine) as db:
        intent = db.get(TradeIntent, intent_id)
        if not intent:
            return auth.error(request, 404, 'NOT_FOUND', '订单不存在')
        if intent.state != 'unknown' or intent.external_order_id:
            return auth.error(request, 409, 'RECONCILE_UNAVAILABLE', '订单不需要候选查询')
        link = db.get(MarketLink, intent.market_link_id)
        market = db.get(PolyMarket, link.market_id)
        outcome = db.get(MarketOutcome, intent.outcome_id)
        try:
            wallet = wallet_for(request.app.state.settings, intent.wallet_id)
            if wallet.wallet_address != intent.wallet_address:
                raise TradingError('wallet_mismatch', '钱包信息已变化')
            with Gateway(request.app.state.settings, wallet) as gateway:
                orders, truncated = gateway.candidate_orders(outcome.asset_id)
            candidates = []
            for order in orders:
                valid, _ = order_matches(intent, market, outcome, order, order_id=str(order.id), require_time=True)
                if valid:
                    candidates.append(
                        {
                            'order_id': str(order.id),
                            'created_at': order.created_at.isoformat(),
                            'status': str(order.status),
                        }
                    )
            return ok(
                request,
                {
                    'items': candidates,
                    'truncated': truncated,
                    'scope': 'open_orders_only',
                    'notice': '候选仅表示参数相似，不证明是本次订单；请到 Polymarket 独立核实。',
                },
            )
        except Exception:
            log.exception('reconcile_candidates_failed intent_id=%s', intent_id)
            return auth.error(request, 503, 'RECONCILE_UNAVAILABLE', '无法查询候选订单')


@router.post('/trade-intents/{intent_id}/attach-order', status_code=202)
def attach_order(request: Request, intent_id: uuid.UUID, body: AttachOrder):
    from sqlalchemy.exc import IntegrityError

    from .models import AuditEvent, MarketOutcome, PolyMarket
    from .trade_reconcile import order_matches

    engine = request.app.state.engine
    order_id = body.order_id.lower()
    from .market_api import invalidate_wallet_summary_cache

    invalidate_wallet_summary_cache()
    with Session(engine) as db:
        intent = db.get(TradeIntent, intent_id)
        if not intent:
            return auth.error(request, 404, 'NOT_FOUND', '订单不存在')
        if intent.state != 'unknown' or intent.external_order_id:
            return auth.error(request, 409, 'RECONCILE_UNAVAILABLE', '订单状态不允许绑定')
        link = db.get(MarketLink, intent.market_link_id)
        market = db.get(PolyMarket, link.market_id)
        outcome = db.get(MarketOutcome, intent.outcome_id)
        try:
            wallet = wallet_for(request.app.state.settings, intent.wallet_id)
            if wallet.wallet_address != intent.wallet_address:
                raise ValueError('wallet mismatch')
            with Gateway(request.app.state.settings, wallet) as gateway:
                order = gateway.get_order(order_id)
            valid, _ = order_matches(intent, market, outcome, order, order_id=order_id, require_time=True)
            if not valid:
                return auth.error(request, 409, 'ORDER_EVIDENCE_MISMATCH', '订单信息不匹配，不能关联')
        except Exception:
            log.exception('attach_order_check_failed intent_id=%s', intent_id)
            return auth.error(request, 503, 'RECONCILE_UNAVAILABLE', '无法核对交易所订单')
    try:
        with Session(engine) as db, db.begin():
            job = db.scalar(select(Job).where(Job.trade_intent_id == intent_id).with_for_update())
            intent = db.scalar(select(TradeIntent).where(TradeIntent.id == intent_id).with_for_update())
            if intent.state != 'unknown' or intent.external_order_id:
                return auth.error(request, 409, 'RECONCILE_UNAVAILABLE', '订单状态已变化')
            intent.external_order_id = order_id
            intent.updated_at = db_now(db)
            db.add(
                TradeStateEvent(id=uuid.uuid4(), intent_id=intent_id, state='unknown', code='external_order_attached')
            )
            db.add(
                AuditEvent(
                    id=uuid.uuid4(),
                    actor_id=request.state.admin_session['admin_id'],
                    action='trade_order_attached',
                    entity_type='trade_intent',
                    entity_id=intent_id,
                    details={},
                )
            )
            if job and job.status in ('pending', 'done', 'failed'):
                job.status = 'pending'
                job.due_at = db_now(db)
        return ok(request, {'intent_id': str(intent_id), 'status': 'unknown', 'order_id': order_id})
    except IntegrityError:
        return auth.error(request, 409, 'ORDER_ALREADY_LINKED', '该订单已关联其他意图')


@router.get('/trade-intents/{intent_id}/fills')
def fills(request: Request, intent_id: uuid.UUID):
    from sqlalchemy import text

    from .models import MarketOutcome, PolyMarket, TradeFill
    from .trading import canonical

    engine = request.app.state.engine
    from .market_api import invalidate_wallet_summary_cache

    invalidate_wallet_summary_cache()
    with Session(engine) as db:
        intent = db.get(TradeIntent, intent_id)
        if not intent:
            return auth.error(request, 404, 'NOT_FOUND', '订单不存在')
        if not intent.external_order_id:
            return auth.error(request, 409, 'ORDER_UNKNOWN', '订单编号未知，无法查询成交')
        asset_id, condition_id = intent.external_asset_id, intent.external_condition_id
        if not asset_id:
            link = db.get(MarketLink, intent.market_link_id)
            asset_id = db.get(MarketOutcome, intent.outcome_id).asset_id
            condition_id = db.get(PolyMarket, link.market_id).condition_id
        try:
            wallet = wallet_for(request.app.state.settings, intent.wallet_id)
            if wallet.wallet_address != intent.wallet_address:
                raise TradingError('wallet_mismatch', '订单钱包已变化')
            with Gateway(request.app.state.settings, wallet) as gateway:
                records, truncated = gateway.fills(
                    asset_id,
                    condition_id,
                    intent.external_order_id,
                    intent.side,
                    intent.wallet_address,
                    intent.requested_size,
                )
        except Exception:
            log.exception('fills_unavailable intent_id=%s', intent_id)
            return auth.error(request, 503, 'FILLS_UNAVAILABLE', '成交记录暂不可用')
    with Session(engine) as db, db.begin():
        db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:key))'), {'key': 'trade-fills:' + str(intent_id)})
        now = db_now(db)
        known = {
            x.external_trade_id: x
            for x in db.scalars(select(TradeFill).where(TradeFill.intent_id == intent_id).with_for_update())
        }
        for item in records:
            existing = known.get(item['trade_id'])
            if existing and (
                existing.size != item['size']
                or existing.price != item['price']
                or existing.matched_at != item['matched_at']
            ):
                return auth.error(request, 409, 'FILL_CONFLICT', '成交记录不一致，请核实来源')
        returned_ids = {item['trade_id'] for item in records}
        confirmed_times = [
            fill.matched_at for trade_id, fill in known.items()
            if trade_id not in returned_ids and str(fill.status).upper() == 'CONFIRMED'
        ]
        confirmed_times.extend(item['matched_at'] for item in records if str(item['status']).upper() == 'CONFIRMED')
        last_matched_at = max(confirmed_times, default=None)
        for item in records:
            existing = known.get(item['trade_id'])
            if existing:
                existing.status = item['status']
                existing.observed_at = now
            else:
                db.add(
                    TradeFill(
                        id=uuid.uuid4(),
                        intent_id=intent_id,
                        external_trade_id=item['trade_id'],
                        size=item['size'],
                        price=item['price'],
                        status=item['status'],
                        matched_at=item['matched_at'],
                        observed_at=now,
                    )
                )
        db.flush()
        return ok(
            request,
            {
                'items': [
                    {
                        'trade_id': x['trade_id'],
                        'size': canonical(x['size']),
                        'price': canonical(x['price']),
                        'status': x['status'],
                        'matched_at': x['matched_at'].isoformat(),
                    }
                    for x in records
                ],
                'truncated': truncated,
                'last_matched_at': last_matched_at.isoformat() if last_matched_at else None,
                'notice': '成交状态由交易所提供，未确认状态不得视为结算完成。',
            },
        )


@router.get('/wallet-combo-activity')
def wallet_combo_activity(
    request: Request,
    game_id: uuid.UUID | None = None,
    offset: int = Query(0, ge=0),
    hide_settled: bool = False,
):
    from .wallet_combo_activity import WALLET_COMBO_HIDE_SETTLED, WALLET_ONLY_FILL, wallet_leg_scores

    wallets = [wallet.wallet_address.lower() for wallet in request.app.state.settings.wallets]
    settled_filter = f' AND {WALLET_COMBO_HIDE_SETTLED}' if hide_settled else ''
    params = {'wallets': wallets, 'game': game_id, 'offset': offset}
    if hide_settled:
        params['cutoff'] = settled_visibility_cutoff()
    with Session(request.app.state.engine) as db:
        rows = db.execute(text(f"""
            SELECT a.* FROM wallet_combo_activity a
            WHERE wallet=ANY(:wallets) AND {WALLET_ONLY_FILL} AND (CAST(:game AS uuid) IS NULL OR EXISTS (
                SELECT 1 FROM jsonb_array_elements(a.legs) leg JOIN games g ON g.id=CAST(:game AS uuid)
                WHERE (g.provider='polymarket' AND g.external_id=leg->>'game') OR EXISTS (
                    SELECT 1 FROM market_links l JOIN poly_markets m ON m.id=l.market_id
                    WHERE l.game_id=g.id AND l.state='confirmed' AND m.condition_id=leg->>'condition'
                )
            )){settled_filter} ORDER BY traded_at DESC, wallet, tx, token, side LIMIT 51 OFFSET :offset
        """), params).mappings().all()
        from .combo_resolution import summarize_combo
        from .pnl import combo_pnl

        items = []
        for row in rows[:50]:
            legs = row['legs']
            scores = wallet_leg_scores(db, legs)
            by_score = summarize_combo(scores, direction=row['side'])['by_score']
            pnl = combo_pnl(
                direction=row['side'],
                by_score=by_score,
                fill={'state': 'confirmed', 'cost': row['amount'], 'size': row['size'], 'source': 'wallet_activity'},
            )
            items.append({**row, 'traded_at': row['traded_at'].isoformat(), 'size': str(row['size']),
                          'amount': str(row['amount']), 'legs': [dict(leg, **score) for leg, score in zip(legs, scores)],
                          'by_score': by_score, 'pnl': pnl})
        return ok(request, {'items': items, 'more': len(rows) > 50})


@router.get('/wallet-combo-activity/resolution')
def wallet_combo_resolution(request: Request, wallet: str, tx: str, token: str, side: str):
    import httpx
    from .combo_api import resolve_combo_items
    from .wallet_combo_activity import position_legs, wallet_leg_scores

    wallet = wallet.lower()
    if wallet not in {w.wallet_address.lower() for w in request.app.state.settings.wallets}:
        return auth.error(request, 404, 'NOT_FOUND', '钱包成交不存在')
    from contextlib import nullcontext

    shared_client = getattr(request.app.state, 'market_client', None)
    with Session(request.app.state.engine) as db:
        legs = db.scalar(text("""SELECT legs FROM wallet_combo_activity
            WHERE wallet=:wallet AND tx=:tx AND token=:token AND side=:side"""),
            dict(wallet=wallet, tx=tx, token=token, side=side))
        if legs is None:
            return auth.error(request, 404, 'NOT_FOUND', '钱包成交不存在')
        if not legs or any('index' not in leg for leg in legs):
            try:
                with (nullcontext(shared_client) if shared_client is not None else httpx.Client(timeout=10)) as client:
                    legs = position_legs(client, wallet, None, token, {}) or legs
            except httpx.HTTPError:
                pass
        items = wallet_leg_scores(db, legs)
    summary = resolve_combo_items(items, side, client=shared_client)
    return ok(request, {**summary, 'legs': items})
