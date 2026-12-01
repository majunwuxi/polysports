"""每日北京时间 19:00 / 20:00 / 21:00 足球赛事【全场总进球大小】O/U 4.5 价格快照。"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .live_markets import fetch_live_markets
from .models import FootballDisplaySettings, FootballOu45Snapshot, Game, League, Team
from .sports_api import football_competition_options
from .sports_sources import SourceError

log = logging.getLogger('polysports.ou45_snapshots')

TZ_UTC8 = timezone(timedelta(hours=8))
SNAPSHOT_SLOTS_UTC8 = (19, 20, 21)
_OU45_PATTERN = re.compile(r'(?<!\d)4\.5(?!\d)')
_DEDUPE_PATTERN = re.compile(r'^snapshot:ou45:(\d{4}-\d{2}-\d{2}):(19|20|21)$')


def snapshot_dedupe_key(snapshot_date: date, slot_hour: int) -> str:
    return f'snapshot:ou45:{snapshot_date.isoformat()}:{slot_hour:02d}'


def parse_snapshot_dedupe_key(dedupe_key: str) -> tuple[date, int]:
    match = _DEDUPE_PATTERN.fullmatch(dedupe_key or '')
    if not match:
        raise ValueError(f'invalid ou45 snapshot dedupe_key: {dedupe_key}')
    return date.fromisoformat(match.group(1)), int(match.group(2))


def _to_decimal(value) -> Decimal | None:
    if value is None:
        return None
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return dec if dec.is_finite() and 0 <= dec <= 1 else None


def extract_ou45_market(live_data: dict | None) -> dict | None:
    """从 live_markets 返回结构中提取【全场总进球大小】O/U 4.5 市场的 Over/Under 价格。"""
    if not isinstance(live_data, dict):
        return None
    for event in live_data.get('events') or []:
        if not isinstance(event, dict):
            continue
        for market in event.get('markets') or []:
            if not isinstance(market, dict) or market.get('type') != 'totals':
                continue
            label_text = f"{market.get('group') or ''} {market.get('question') or ''}"
            if not _OU45_PATTERN.search(label_text):
                continue
            over_price = None
            under_price = None
            for outcome in market.get('outcomes') or []:
                if not isinstance(outcome, dict):
                    continue
                label = str(outcome.get('label') or '').strip().casefold()
                price = _to_decimal(outcome.get('price'))
                if label == 'over':
                    over_price = price
                elif label == 'under':
                    under_price = price
            return {
                'market_question': market.get('question') or market.get('group'),
                'over_price': over_price,
                'under_price': under_price,
                'accepting_orders': market.get('accepting_orders'),
            }
    return None


def eligible_football_games(db: Session, slot_time: datetime) -> list[dict]:
    """查询足球赛事中心尚未开赛（开赛时间 >= 当前快照整点，未来 24 小时内）的 Polymarket 足球赛事。"""
    window_start = slot_time
    window_end = slot_time + timedelta(hours=24)
    query = (
        select(Game)
        .where(
            Game.sport == 'football',
            Game.provider == 'polymarket',
            Game.market_available.is_(True),
            Game.status == 'scheduled',
            Game.starts_at >= window_start,
            Game.starts_at < window_end,
        )
        .order_by(Game.starts_at, Game.id)
    )
    settings = db.get(FootballDisplaySettings, 1)
    if settings and settings.competition_ids is not None:
        options = football_competition_options()
        league_ids = [
            ident
            for selected in settings.competition_ids
            if selected in options
            for ident in options[selected][1]
        ]
        if not league_ids:
            return []
        query = query.where(
            Game.league_id.in_(
                select(League.id).where(League.provider == 'polymarket', League.external_id.in_(league_ids))
            )
        )
    games = list(db.scalars(query))
    if not games:
        return []
    team_ids = {g.home_team_id for g in games} | {g.away_team_id for g in games}
    teams = {t.id: t for t in db.scalars(select(Team).where(Team.id.in_(team_ids)))}
    targets = []
    for game in games:
        home = teams.get(game.home_team_id)
        away = teams.get(game.away_team_id)
        if not home or not away:
            continue
        targets.append(
            {
                'game_id': game.id,
                'source_id': game.external_id,
                'starts_at': game.starts_at,
                'home': home.source_name,
                'away': away.source_name,
            }
        )
    return targets


def fetch_ou45_snapshots(engine, client: httpx.Client, slot_time: datetime) -> list[dict]:
    """在数据库事务外逐场拉取 Polymarket Gamma 盘口，提取 O/U 4.5 价格。"""
    with Session(engine) as db:
        targets = eligible_football_games(db, slot_time)
    records = []
    for target in targets:
        try:
            live_data = fetch_live_markets(
                client,
                source_id=target['source_id'],
                sport='football',
                starts_at=target['starts_at'],
                home=target['home'],
                away=target['away'],
            )
            found = extract_ou45_market(live_data)
            if found is None:
                records.append(
                    {
                        'game_id': target['game_id'],
                        'status': 'market_missing',
                        'market_question': None,
                        'over_price': None,
                        'under_price': None,
                        'accepting_orders': None,
                        'error_code': None,
                    }
                )
            else:
                records.append(
                    {
                        'game_id': target['game_id'],
                        'status': 'recorded',
                        'market_question': found['market_question'],
                        'over_price': found['over_price'],
                        'under_price': found['under_price'],
                        'accepting_orders': found['accepting_orders'],
                        'error_code': None,
                    }
                )
        except SourceError as exc:
            records.append(
                {
                    'game_id': target['game_id'],
                    'status': 'source_error',
                    'market_question': None,
                    'over_price': None,
                    'under_price': None,
                    'accepting_orders': None,
                    'error_code': exc.code,
                }
            )
    return records


def apply_ou45_snapshots(
    db: Session,
    now: datetime,
    snapshot_date: date,
    slot_hour: int,
    records: list[dict],
) -> dict[str, int]:
    """将本次抓取的 O/U 4.5 价格快照写入数据库（同一赛事同一时段幂等覆盖）。"""
    counts = {'scanned': len(records), 'recorded': 0, 'missing': 0, 'error': 0}
    for rec in records:
        status = rec['status']
        if status == 'recorded':
            counts['recorded'] += 1
        elif status == 'market_missing':
            counts['missing'] += 1
        else:
            counts['error'] += 1
        stmt = insert(FootballOu45Snapshot).values(
            id=uuid.uuid4(),
            game_id=rec['game_id'],
            snapshot_date=snapshot_date,
            slot_hour=slot_hour,
            captured_at=now,
            line=Decimal('4.5'),
            market_question=rec['market_question'],
            over_price=rec['over_price'],
            under_price=rec['under_price'],
            accepting_orders=rec['accepting_orders'],
            status=status,
            error_code=rec['error_code'],
        )
        db.execute(
            stmt.on_conflict_do_update(
                constraint='uq_football_ou45_game_slot',
                set_={
                    'captured_at': stmt.excluded.captured_at,
                    'market_question': stmt.excluded.market_question,
                    'over_price': stmt.excluded.over_price,
                    'under_price': stmt.excluded.under_price,
                    'accepting_orders': stmt.excluded.accepting_orders,
                    'status': stmt.excluded.status,
                    'error_code': stmt.excluded.error_code,
                },
            )
        )
    return counts
