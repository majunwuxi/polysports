import json
import logging
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .result_binding import request_binding_for_accepted_order
from .scheduler import db_now, watch_game

log = logging.getLogger(__name__)


def pages(client, path, params, max_pages=50):
    params = dict(params, limit=100)
    seen = set()
    for _ in range(max_pages):
        response = client.get('https://data-api.polymarket.com/v2/' + path, params=params)
        response.raise_for_status()
        payload = response.json()
        yield from payload['data']
        pagination = payload['pagination']
        if not pagination['has_more']:
            return
        cursor = pagination.get('next_cursor')
        if not cursor or cursor in seen:
            raise ValueError('Invalid activity cursor')
        seen.add(cursor)
        params['cursor'] = cursor


def position_legs(client, wallet, condition, token, events):
    for position in pages(client, 'positions/combos', {'user': wallet, **({'condition_id': condition} if condition else {})}):
        if (position['proxy_wallet'].lower() != wallet or (condition and position['combo_condition_id'] != condition)
                or str(position['combo_position_id']) != token):
            continue
        result = []
        for leg in position['legs']:
            market = leg.get('market') or {}
            event = market.get('event') or {}
            event_id = str(event.get('event_id') or '')
            if event_id.isdecimal() and event_id not in events:
                try:
                    response = client.get('https://gamma-api.polymarket.com/events/' + event_id)
                    response.raise_for_status()
                    data = response.json()
                    events[event_id] = str(data.get('gameId') or '') if str(data.get('id')) == event_id else ''
                except (httpx.HTTPError, ValueError):
                    events[event_id] = ''
            result.append({'index': leg['leg_outcome_index'], 'condition': leg['leg_condition_id'], 'game': events.get(event_id, ''),
                           'title': market.get('question') or market.get('title') or event.get('event_title'),
                           'outcome': leg.get('leg_outcome_label') or market.get('outcome')})
        return result
    return []


def _fetch_wallet_combo_records(client, wallet, start, now):
    events, positions, records = {}, {}, []
    rows = pages(
        client,
        'activity',
        {'user': wallet, 'type': 'TRADE', 'start': int(start.timestamp()), 'end': int(now.timestamp())},
    )
    for row in rows:
        if row.get('is_combo') is not True or row['proxy_wallet'].lower() != wallet or row['type'] != 'TRADE':
            continue
        token = str(row['token_id'])
        if token not in positions:
            positions[token] = position_legs(client, wallet, row['condition_id'], token, events)
        records.append(
            {
                'wallet': wallet,
                'tx': row['transaction_hash'],
                'token': token,
                'side': row['side'],
                'at': datetime.fromtimestamp(row['timestamp'], UTC),
                'title': row['title'],
                'size': str(row['size']),
                'amount': str(row['usdc_size']),
                'legs': json.dumps(positions[token]),
            }
        )
    return records


def sync_wallet(db, client, wallet):
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtext(:key))"), {'key': 'combo-activity:' + wallet}):
        return
    now = db_now(db)
    last = db.scalar(text("SELECT succeeded_at FROM wallet_combo_sync WHERE wallet=:wallet"), {'wallet': wallet})
    if last and timedelta(0) <= now - last < timedelta(minutes=1):
        return
    if last and last > now:
        log.warning('wallet_combo_sync_clock_skew wallet=%s last=%s now=%s', wallet, last.isoformat(), now.isoformat())
    start = now - timedelta(hours=1 if last and last <= now else 8)
    for params in _fetch_wallet_combo_records(client, wallet, start, now):
        db.execute(
            text("""
                INSERT INTO wallet_combo_activity(wallet, tx, token, side, traded_at, title, size, amount, legs)
                VALUES (:wallet,:tx,:token,:side,:at,:title,:size,:amount,CAST(:legs AS jsonb))
                ON CONFLICT (wallet,tx,token,side) DO UPDATE SET legs=CASE WHEN excluded.legs='[]'::jsonb
                    THEN wallet_combo_activity.legs ELSE excluded.legs END
            """),
            params,
        )
    db.execute(
        text("""INSERT INTO wallet_combo_sync VALUES (:wallet,:now)
            ON CONFLICT(wallet) DO UPDATE SET succeeded_at=excluded.succeeded_at"""),
        {'wallet': wallet, 'now': now},
    )


def sync_wallet_combos(engine, settings, client: httpx.Client | None = None):
    ctx = nullcontext(client) if client is not None else httpx.Client(timeout=10)
    with ctx as http:
        for wallet in settings.wallets:
            addr = wallet.wallet_address.lower()
            try:
                with Session(engine) as db:
                    now = db_now(db)
                    last = db.scalar(
                        text("SELECT succeeded_at FROM wallet_combo_sync WHERE wallet=:wallet"), {'wallet': addr}
                    )
                    if last and timedelta(0) <= now - last < timedelta(minutes=1):
                        continue
                    if last and last > now:
                        log.warning('wallet_combo_sync_clock_skew wallet=%s last=%s now=%s', addr, last.isoformat(), now.isoformat())
                    start = now - timedelta(hours=1 if last and last <= now else 8)
                records = _fetch_wallet_combo_records(http, addr, start, now)
                with Session(engine) as db, db.begin():
                    if not db.scalar(
                        text("SELECT pg_try_advisory_xact_lock(hashtext(:key))"), {'key': 'combo-activity:' + addr}
                    ):
                        continue
                    write_now = db_now(db)
                    latest = db.scalar(
                        text("SELECT succeeded_at FROM wallet_combo_sync WHERE wallet=:wallet"), {'wallet': addr}
                    )
                    if latest and timedelta(0) <= write_now - latest < timedelta(minutes=1):
                        continue
                    for params in records:
                        db.execute(
                            text("""
                                INSERT INTO wallet_combo_activity(wallet, tx, token, side, traded_at, title, size, amount, legs)
                                VALUES (:wallet,:tx,:token,:side,:at,:title,:size,:amount,CAST(:legs AS jsonb))
                                ON CONFLICT (wallet,tx,token,side) DO UPDATE SET legs=CASE WHEN excluded.legs='[]'::jsonb
                                    THEN wallet_combo_activity.legs ELSE excluded.legs END
                            """),
                            params,
                        )
                    db.execute(
                        text("""INSERT INTO wallet_combo_sync VALUES (:wallet,:now)
                            ON CONFLICT(wallet) DO UPDATE SET succeeded_at=excluded.succeeded_at"""),
                        {'wallet': addr, 'now': write_now},
                    )
            except Exception:
                log.exception('wallet_combo_activity_sync_failed')


def schedule_imported_combo_games(engine, settings):
    """Include earlier fills and markets linked since their import."""
    wallets = [wallet.wallet_address.lower() for wallet in settings.wallets]
    with Session(engine) as db, db.begin():
        games = db.execute(text("""
            WITH legs AS (
                SELECT DISTINCT leg->>'game' AS source_id, leg->>'condition' AS condition_id
                FROM wallet_combo_activity a CROSS JOIN LATERAL jsonb_array_elements(a.legs) leg
                WHERE a.wallet=ANY(:wallets) AND a.side='BUY'
            ), matches AS (
                SELECT g.id, g.provider FROM legs JOIN games g
                    ON g.provider='polymarket' AND g.external_id=legs.source_id
                UNION
                SELECT g.id, g.provider FROM legs JOIN poly_markets m ON m.condition_id=legs.condition_id
                    JOIN market_links l ON l.market_id=m.id AND l.state='confirmed'
                    JOIN games g ON g.id=l.game_id
                    WHERE NOT EXISTS (SELECT 1 FROM games direct
                        WHERE direct.provider='polymarket' AND direct.external_id=legs.source_id)
            )
            SELECT matches.* FROM matches LEFT JOIN watched_games w ON w.game_id=matches.id
            LEFT JOIN result_binding_requests b ON b.game_id=matches.id
            WHERE w.id IS NULL OR (matches.provider='polymarket' AND b.id IS NULL)
            ORDER BY matches.id
        """), {'wallets': wallets}).all()
        for game_id, provider in games:
            if provider == 'polymarket':
                request_binding_for_accepted_order(db, game_id)
            else:
                watch_game(db, game_id)


WALLET_ONLY_FILL = """NOT EXISTS (
                SELECT 1 FROM combo_rfqs r LEFT JOIN combo_fills f ON f.rfq_id=r.id
                WHERE r.state='confirmed' AND lower(r.wallet_address)=a.wallet AND r.direction=a.side
                AND (lower(r.tx_hash)=lower(a.tx) OR lower(f.tx_hash)=lower(a.tx)
                     OR (r.tx_hash IS NULL AND f.tx_hash IS NULL AND r.combo_position_id=a.token
                         AND coalesce(f.size, CASE WHEN r.direction='BUY' THEN r.quote_receive ELSE r.quantity END)=a.size
                         AND a.traded_at BETWEEN r.accept_started_at - interval '10 seconds'
                                             AND r.accept_started_at + interval '90 seconds'))
            )"""


WALLET_COMBO_HIDE_SETTLED = """NOT (
                EXISTS (
                    SELECT 1 FROM jsonb_array_elements(a.legs) leg JOIN games g
                        ON (g.provider='polymarket' AND g.external_id=leg->>'game') OR EXISTS (
                            SELECT 1 FROM market_links l JOIN poly_markets m ON m.id=l.market_id
                            WHERE l.game_id=g.id AND l.state='confirmed' AND m.condition_id=leg->>'condition'
                        )
                )
                AND NOT EXISTS (
                    SELECT 1 FROM jsonb_array_elements(a.legs) leg JOIN games g
                        ON (g.provider='polymarket' AND g.external_id=leg->>'game') OR EXISTS (
                            SELECT 1 FROM market_links l JOIN poly_markets m ON m.id=l.market_id
                            WHERE l.game_id=g.id AND l.state='confirmed' AND m.condition_id=leg->>'condition'
                        )
                    WHERE g.starts_at >= :cutoff
                )
                AND EXISTS (
                    SELECT 1 FROM jsonb_array_elements(a.legs) leg
                    WHERE EXISTS (
                        SELECT 1 FROM games g
                        WHERE ((g.provider='polymarket' AND g.external_id=leg->>'game') OR EXISTS (
                            SELECT 1 FROM market_links l JOIN poly_markets m ON m.id=l.market_id
                            WHERE l.game_id=g.id AND l.state='confirmed' AND m.condition_id=leg->>'condition'
                        ))
                        AND g.status='finished' AND g.home_score IS NOT NULL AND g.away_score IS NOT NULL
                        AND EXISTS (
                            SELECT 1 FROM result_binding_requests b
                            WHERE b.game_id=g.id AND b.state='bound'
                        )
                    ) OR EXISTS (
                        SELECT 1 FROM poly_markets m
                        WHERE m.condition_id=leg->>'condition' AND m.accepting_orders IS FALSE
                    )
                )
            )"""


def wallet_leg_scores(db, legs):
    from .close_policy import game_result_state
    from .models import Game, MarketLink, PolyMarket, Team
    from .order_resolution import judge_score_detail
    from .scheduler import first_delay

    items = []
    for leg in legs:
        game = db.scalar(select(Game).where(Game.provider == 'polymarket', Game.external_id == leg.get('game')))
        if not game:
            game = db.scalar(select(Game).join(MarketLink, MarketLink.game_id == Game.id)
                             .join(PolyMarket, PolyMarket.id == MarketLink.market_id)
                             .where(MarketLink.state == 'confirmed', PolyMarket.condition_id == leg['condition']))
        won, basis = None, '外部赛果尚未核实'
        finished, verified = game_result_state(db, game)
        if verified or (game and game.provider != 'polymarket' and finished):
            won, basis = judge_score_detail(sport=game.sport, question=leg.get('title'),
                outcome_label=leg.get('outcome'), home=db.get(Team, game.home_team_id).source_name,
                away=db.get(Team, game.away_team_id).source_name, home_score=game.home_score,
                away_score=game.away_score, provider_status=game.provider_status)
        items.append({'game_id': str(game.id) if game else None, 'sport': game.sport if game else None,
                      'score_verified': verified or bool(game and game.provider != 'polymarket' and finished),
                      'first_poll_at': (game.starts_at + first_delay(game.sport)).isoformat() if game else None,
                      'result_won': won, 'market_question': leg.get('title'), 'outcome_label': leg.get('outcome'),
                      'condition_id': leg['condition'], 'outcome_index': leg.get('index'),
                      'result_judgment': {'outcome_won': won, 'basis': basis}})
    return items
