import json
import logging
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from .scheduler import db_now

log = logging.getLogger(__name__)


def pages(client, path, params):
    params = dict(params, limit=100)
    seen = set()
    while True:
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
                response = client.get('https://gamma-api.polymarket.com/events/' + event_id)
                response.raise_for_status()
                data = response.json()
                events[event_id] = str(data.get('gameId') or '') if str(data.get('id')) == event_id else ''
            result.append({'index': leg['leg_outcome_index'], 'condition': leg['leg_condition_id'], 'game': events.get(event_id, ''),
                           'title': market.get('question') or market.get('title') or event.get('event_title'),
                           'outcome': leg.get('leg_outcome_label') or market.get('outcome')})
        return result
    return []


def sync_wallet(db, client, wallet):
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtext(:key))"), {'key': 'combo-activity:' + wallet}):
        return
    now = db_now(db)
    last = db.scalar(text("SELECT succeeded_at FROM wallet_combo_sync WHERE wallet=:wallet"), {'wallet': wallet})
    if last and now - last < timedelta(minutes=1):
        return
    start = now - timedelta(hours=1 if last else 8)
    events, positions = {}, {}
    rows = pages(client, 'activity', {'user': wallet, 'type': 'TRADE',
                                       'start': int(start.timestamp()), 'end': int(now.timestamp())})
    for row in rows:
        if row.get('is_combo') is not True or row['proxy_wallet'].lower() != wallet or row['type'] != 'TRADE':
            continue
        token = str(row['token_id'])
        if token not in positions:
            positions[token] = position_legs(client, wallet, row['condition_id'], token, events)
        db.execute(text("""
            INSERT INTO wallet_combo_activity(wallet, tx, token, side, traded_at, title, size, amount, legs)
            VALUES (:wallet,:tx,:token,:side,:at,:title,:size,:amount,CAST(:legs AS jsonb))
            ON CONFLICT (wallet,tx,token,side) DO UPDATE SET legs=CASE WHEN excluded.legs='[]'::jsonb
                THEN wallet_combo_activity.legs ELSE excluded.legs END
        """), dict(wallet=wallet, tx=row['transaction_hash'], token=token, side=row['side'],
                   at=datetime.fromtimestamp(row['timestamp'], UTC), title=row['title'], size=str(row['size']),
                   amount=str(row['usdc_size']), legs=json.dumps(positions[token])))
    db.execute(text("""INSERT INTO wallet_combo_sync VALUES (:wallet,:now)
        ON CONFLICT(wallet) DO UPDATE SET succeeded_at=excluded.succeeded_at"""), {'wallet': wallet, 'now': now})


def sync_wallet_combos(engine, settings):
    with httpx.Client(timeout=10) as client:
        for wallet in settings.wallets:
            try:
                with Session(engine) as db, db.begin():
                    sync_wallet(db, client, wallet.wallet_address.lower())
            except Exception:
                log.exception('wallet_combo_activity_sync_failed')
