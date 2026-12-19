"""只为经过交易所确认的订单持久化待绑定记录。"""

import json
import logging
import time
import uuid
from datetime import UTC, timedelta

from sqlalchemy import and_, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .gamma import normal
from .models import Game, League, ResultBindingRequest, Team, TeamAlias
from .scheduler import db_now, watch_game
from .sports_sources import (
    SourceError,
    api_football_keys_from_settings,
    call_with_api_football_keys,
    fetch_football_date,
    fetch_schedule,
    next_api_football_reset,
)
from .team_directory import NBA_SHORT_NAMES, football_name_variants, nba_name_variants

log = logging.getLogger('polysports.result_binding')
FOOTBALL_SCHEDULE_CACHE_TTL_SECONDS = 1800
FOOTBALL_SCHEDULE_CACHE_MAX_DAYS = 16
_football_date_cache: dict[str, tuple[float, list]] = {}
_API_FOOTBALL_UNAVAILABLE_ERRORS = frozenset({
    'provider_error_requests',
    'provider_error_access',
    'provider_error_token',
    'provider_error_plan',
    'missing_api_key',
    'http_401',
    'http_403',
    'http_429',
})


def clear_football_schedule_cache() -> None:
    _football_date_cache.clear()


def _cached_football_date(keys: list[str] | str, day, client) -> list:
    cache_key = day.isoformat()
    now_mono = time.monotonic()
    cached = _football_date_cache.get(cache_key)
    if cached and now_mono < cached[0]:
        return cached[1]
    if isinstance(keys, str):
        rows = fetch_football_date(keys, day, client)
    else:
        rows = call_with_api_football_keys(keys, lambda k: fetch_football_date(k, day, client))
    if len(_football_date_cache) >= FOOTBALL_SCHEDULE_CACHE_MAX_DAYS and cache_key not in _football_date_cache:
        oldest = min(_football_date_cache, key=lambda item: _football_date_cache[item][0])
        _football_date_cache.pop(oldest, None)
    _football_date_cache[cache_key] = (now_mono + FOOTBALL_SCHEDULE_CACHE_TTL_SECONDS, rows)
    return rows


def request_binding_for_accepted_order(db, game_id):
    game = db.get(Game, game_id)
    if not game or game.provider != 'polymarket':
        return
    if game.sport not in ('football', 'nba'):
        raise ValueError('unsupported sport')
    provider = 'espn_football' if game.sport == 'football' else 'balldontlie'
    stmt = insert(ResultBindingRequest).values(id=uuid.uuid4(), game_id=game.id, provider=provider, state='pending')
    db.execute(stmt.on_conflict_do_nothing(index_elements=['game_id']))
    watch_game(db, game.id)


def verified_team_names(db, team):
    names = {team.source_name}
    if team.name_zh and team.translation_status == 'verified':
        names.add(team.name_zh)
    names.update(db.scalars(select(TeamAlias.alias).where(TeamAlias.team_id == team.id, TeamAlias.verified.is_(True))))
    return {value for value in names if isinstance(value, str) and value.strip()}


def _team_names(sport, name, verified_names=None):
    names = {normal(name)}
    if verified_names:
        names.update(normal(value) for value in verified_names if isinstance(value, str) and value.strip())
    if sport == 'football':
        names.update(football_name_variants(name))
    if sport == 'nba':
        full = next((value for short, value in NBA_SHORT_NAMES.items() if normal(short) == normal(name)), None)
        if full:
            names.add(normal(full))
        # Polymarket 与 balldontlie 的队名写法不同（Clippers / LA Clippers），
        # 用目录里的精确别名把两侧统一到同一球队，不做模糊匹配。
        names.update(nba_name_variants(name))
        if full:
            names.update(nba_name_variants(full))
    return names


def match_fixture_candidates(sport, starts_at, home_name, away_name, fixtures, *, home_aliases=None, away_aliases=None):
    """匹配结果仅作为候选，不能据此自动认定最终比分或市场结算。"""
    return match_fixture_candidates_detailed(
        sport, starts_at, home_name, away_name, fixtures, home_aliases=home_aliases, away_aliases=away_aliases
    )[0]


def match_fixture_candidates_detailed(
    sport, starts_at, home_name, away_name, fixtures, *, home_aliases=None, away_aliases=None
):
    """同时返回匹配结果与诊断信息；诊断只用于日志，不参与任何绑定决定。"""
    if sport not in ('football', 'nba'):
        raise ValueError('unsupported sport')
    provider = 'api_football' if sport == 'football' else 'balldontlie'
    home_names = _team_names(sport, home_name, home_aliases)
    away_names = _team_names(sport, away_name, away_aliases)
    matches = []
    seen = {}
    diagnostics = {'provider_rows': 0, 'time_window_rows': 0, 'home_matches': 0, 'away_matches': 0, 'reversed_order': 0}
    for fixture in fixtures:
        if fixture.sport != sport or fixture.provider != provider:
            continue
        diagnostics['provider_rows'] += 1
        if abs((fixture.starts_at - starts_at).total_seconds()) > 7200:
            continue
        diagnostics['time_window_rows'] += 1
        fixture_home, fixture_away = normal(fixture.home.name), normal(fixture.away.name)
        home_ok = fixture_home in home_names
        away_ok = fixture_away in away_names
        if home_ok:
            diagnostics['home_matches'] += 1
        if away_ok:
            diagnostics['away_matches'] += 1
        if not home_ok or not away_ok:
            # 记录主客顺序反向的样本，便于区分“队名不匹配”和“主客颠倒”。
            if not home_ok and not away_ok and fixture_home in away_names and fixture_away in home_names:
                diagnostics['reversed_order'] += 1
            continue
        identity = (fixture.starts_at, fixture_home, fixture_away)
        if fixture.external_id in seen:
            if seen[fixture.external_id] != identity:
                raise SourceError('conflicting_fixture')
            continue
        seen[fixture.external_id] = identity
        matches.append(fixture)
    diagnostics['home_names'] = sorted(home_names)
    diagnostics['away_names'] = sorted(away_names)
    diagnostics['sample'] = [
        {'home': f.home.name, 'away': f.away.name, 'starts_at': f.starts_at.isoformat()}
        for f in fixtures
        if f.sport == sport and f.provider == provider and abs((f.starts_at - starts_at).total_seconds()) <= 7200
    ][:5]
    return sorted(matches, key=lambda item: (item.starts_at, item.external_id)), diagnostics


def find_fixture_candidates(
    client, key, sport, starts_at, home_name, away_name, *, home_aliases=None, away_aliases=None, diagnostics=None
):
    """在包含比赛时间的窗口查询外部数据，不使用推测结果。"""
    provider = 'api_football' if sport == 'football' else 'balldontlie' if sport == 'nba' else None
    if not provider:
        raise ValueError('unsupported sport')
    if provider == 'api_football':
        utc_start = starts_at.astimezone(UTC) if starts_at.tzinfo else starts_at.replace(tzinfo=UTC)
        days = sorted({(utc_start - timedelta(hours=2)).date(), (utc_start + timedelta(hours=2)).date()})
        by_id = {}
        for day in days:
            for item in _cached_football_date(key, day, client):
                by_id.setdefault(item.external_id, item)
        fixtures = list(by_id.values())
    else:
        fixtures, _, _ = fetch_schedule(provider, key, starts_at - timedelta(hours=18), client)
        try:
            preseason, _, _ = fetch_schedule(
                provider, key, starts_at - timedelta(hours=18), client, season_type='preseason'
            )
            if preseason:
                by_id = {item.external_id: item for item in fixtures}
                for item in preseason:
                    by_id.setdefault(item.external_id, item)
                fixtures = list(by_id.values())
        except SourceError:
            pass
    matches, info = match_fixture_candidates_detailed(
        sport, starts_at, home_name, away_name, fixtures, home_aliases=home_aliases, away_aliases=away_aliases
    )
    if diagnostics is not None:
        diagnostics.update(info)
    return matches


def _defer_api_football_bindings(db, now, reset_at, *, exclude_request_id=None) -> None:
    stmt = (
        update(ResultBindingRequest)
        .where(
            ResultBindingRequest.provider == 'api_football',
            ResultBindingRequest.state == 'pending',
            ResultBindingRequest.next_attempt_at < reset_at,
        )
        .values(next_attempt_at=reset_at, last_error_code='provider_error_requests', updated_at=now)
    )
    if exclude_request_id is not None:
        stmt = stmt.where(ResultBindingRequest.id != exclude_request_id)
    db.execute(stmt)


def _no_match_retry_delay(request, previous_error: str | None, now) -> timedelta:
    if previous_error != 'no_matching_fixture':
        return timedelta(minutes=15)
    created_at = getattr(request, 'created_at', None)
    if created_at is None:
        return timedelta(minutes=30)
    age = now - created_at
    if age < timedelta(hours=2):
        return timedelta(minutes=30)
    if age < timedelta(hours=6):
        return timedelta(minutes=60)
    return timedelta(minutes=120)
def record_verified_binding_aliases(db, game_id, candidate: dict | None) -> int:
    """在管理员人工确认足球赛果绑定后，把 ESPN 队名回写为已核验别名，避免后续重复人工确认。"""
    if not isinstance(candidate, dict):
        return 0
    game = db.get(Game, game_id)
    if not game or game.sport != 'football':
        return 0
    saved = 0
    for team_id, raw_alias in ((game.home_team_id, candidate.get('home')), (game.away_team_id, candidate.get('away'))):
        if not isinstance(raw_alias, str):
            continue
        alias = raw_alias.strip()
        if not (1 <= len(alias) <= 200):
            continue
        normalized = normal(alias)
        if not normalized:
            continue
        team = db.get(Team, team_id)
        if team is None or normal(team.source_name) == normalized:
            continue
        stmt = (
            insert(TeamAlias)
            .values(
                id=uuid.uuid4(),
                team_id=team.id,
                alias=alias,
                normalized_alias=normalized,
                language='en',
                verified=True,
            )
            .on_conflict_do_update(
                index_elements=['team_id', 'normalized_alias', 'language'],
                set_={'verified': True, 'alias': alias},
            )
        )
        db.execute(stmt)
        saved += 1
    return saved


def unique_nba_fixture_id(sport, matches):
    """只允许唯一、明确的 NBA 数字来源编号自动绑定。"""
    if sport != 'nba' or len(matches) != 1:
        return None
    ident = matches[0].external_id
    return ident if isinstance(ident, str) and ident.isascii() and ident.isdigit() and len(ident) <= 255 else None


def unique_football_espn_fixture_id(sport, starts_at, matches, diagnostics=None):
    """仅当足球 ESPN 匹配满足指定联赛 slug、唯一候选且开赛时间差 ≤ ±30 分钟时自动绑定。"""
    if sport != 'football' or len(matches) != 1:
        return None
    match = matches[0]
    if getattr(match, 'provider', None) != 'espn_football':
        return None
    matched_slug = (diagnostics or {}).get('matched_slug')
    if not matched_slug or matched_slug == 'all':
        return None
    match_start = match.starts_at.astimezone(UTC) if match.starts_at.tzinfo else match.starts_at.replace(tzinfo=UTC)
    ref_start = starts_at.astimezone(UTC) if starts_at.tzinfo else starts_at.replace(tzinfo=UTC)
    if abs((match_start - ref_start).total_seconds()) > 1800:
        return None
    ident = match.external_id
    return ident if isinstance(ident, str) and ident.isascii() and ident.isdigit() and len(ident) <= 255 else None


def _binding_snapshot(request) -> dict:
    return {
        'state': request.state,
        'provider': request.provider,
        'fixture_id': request.fixture_id,
        'candidates': request.candidates,
        'error_code': request.last_error_code,
        'next_attempt_at': request.next_attempt_at.isoformat() if request.next_attempt_at else None,
    }


def _build_binding_ctx(db, request) -> dict:
    game = db.get(Game, request.game_id)
    home = db.get(Team, game.home_team_id)
    away = db.get(Team, game.away_team_id)
    home_aliases = verified_team_names(db, home) if game.sport == 'football' else None
    away_aliases = verified_team_names(db, away) if game.sport == 'football' else None
    league_id = getattr(game, 'league_id', None)
    league = db.get(League, league_id) if league_id else None
    return {
        'request_id': request.id,
        'provider': request.provider,
        'sport': game.sport,
        'starts_at': game.starts_at,
        'home_name': home.source_name,
        'away_name': away.source_name,
        'home_aliases': home_aliases,
        'away_aliases': away_aliases,
        'league_external_id': league.external_id if league else None,
    }


def _fetch_binding_candidates(ctx: dict, settings, client) -> tuple[list | None, str | None, str, dict]:
    matches = None
    diagnostics = {}
    error_code = None
    resolved_provider = 'espn_football' if ctx['sport'] == 'football' else ctx['provider']
    try:
        if ctx['sport'] == 'football':
            from .espn_football import find_espn_football_candidates

            matches = find_espn_football_candidates(
                client,
                ctx['starts_at'],
                ctx['home_name'],
                ctx['away_name'],
                league_external_id=ctx['league_external_id'],
                home_aliases=ctx['home_aliases'],
                away_aliases=ctx['away_aliases'],
                diagnostics=diagnostics,
            )
            if not matches:
                log.info(
                    'binding_espn_no_match starts_at=%s league=%s home=%s away=%s',
                    ctx['starts_at'].isoformat(),
                    ctx['league_external_id'],
                    ctx['home_name'],
                    ctx['away_name'],
                )
        else:
            secret = settings.balldontlie_key
            key_arg = secret.get_secret_value() if secret else ''
            matches = find_fixture_candidates(
                client,
                key_arg,
                ctx['sport'],
                ctx['starts_at'],
                ctx['home_name'],
                ctx['away_name'],
                home_aliases=ctx['home_aliases'],
                away_aliases=ctx['away_aliases'],
                diagnostics=diagnostics,
            )
    except SourceError as exc:
        error_code = exc.code
    except Exception:
        log.exception('binding_fetch_failed request_id=%s', ctx['request_id'])
        error_code = 'internal_error'

    return matches, error_code, resolved_provider, diagnostics


def _apply_binding_result(
    engine, ctx: dict, matches: list | None, error_code: str | None, resolved_provider: str, diagnostics: dict
) -> dict | None:
    with Session(engine) as db, db.begin():
        now = db_now(db)
        request = db.scalar(
            select(ResultBindingRequest).where(ResultBindingRequest.id == ctx['request_id']).with_for_update()
        )
        if request is None or request.state not in ('pending', 'needs_review'):
            return None
        previous_error = request.last_error_code
        next_delay = timedelta(minutes=10)
        next_attempt_at = None
        if error_code is not None:
            request.last_error_code = error_code
            if error_code == 'provider_error_requests' and ctx['provider'] == 'api_football':
                next_attempt_at = next_api_football_reset(now)
                _defer_api_football_bindings(db, now, next_attempt_at, exclude_request_id=request.id)
            elif error_code == 'provider_error_rate_limit':
                next_delay = timedelta(minutes=2)
        elif matches is not None:
            request.candidates = [
                {
                    'id': item.external_id,
                    'starts_at': item.starts_at.isoformat(),
                    'home': item.home.name,
                    'away': item.away.name,
                    'league': item.league_name,
                }
                for item in matches
            ]
            if resolved_provider != request.provider:
                request.provider = resolved_provider
            request.last_error_code = None if matches else 'no_matching_fixture'
            if not matches:
                next_delay = _no_match_retry_delay(request, previous_error, now)
                # 只记录脱敏的匹配上下文，用于区分队名差异、主客相反或外部赛程缺失。
                log.info(
                    'binding_no_match sport=%s provider=%s starts_at=%s home=%s away=%s %s',
                    ctx['sport'],
                    resolved_provider,
                    ctx['starts_at'].isoformat(),
                    ctx['home_name'],
                    ctx['away_name'],
                    json.dumps(diagnostics, ensure_ascii=False, default=str),
                )
            else:
                request.state = 'needs_review'
                fixture_id = unique_nba_fixture_id(ctx['sport'], matches) or unique_football_espn_fixture_id(
                    ctx['sport'], ctx['starts_at'], matches, diagnostics
                )
                if fixture_id:
                    # 约束之外再按来源编号串行化，避免两个赛事并发绑定同一场比赛。
                    db.execute(
                        text('SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))'),
                        {'key': 'result-binding:' + request.provider + ':' + fixture_id},
                    )
                    occupied = db.scalar(
                        select(ResultBindingRequest.id).where(
                            ResultBindingRequest.provider == request.provider,
                            ResultBindingRequest.fixture_id == fixture_id,
                            ResultBindingRequest.id != request.id,
                        )
                    )
                    if occupied:
                        request.last_error_code = 'fixture_already_bound'
                    else:
                        try:
                            with db.begin_nested():
                                request.fixture_id = fixture_id
                                request.state = 'bound'
                                db.flush()
                        except IntegrityError:
                            request.fixture_id = None
                            request.state = 'needs_review'
                            request.last_error_code = 'fixture_already_bound'
        request.updated_at = now
        request.next_attempt_at = next_attempt_at or (now + next_delay)
        return _binding_snapshot(request)


def process_pending_binding(engine, settings, client):
    """两阶段处理待绑定请求：短事务领单 -> 释放连接后拉取外部赛程 -> 短事务落库。"""
    with Session(engine) as db, db.begin():
        now = db_now(db)
        request = db.scalar(
            select(ResultBindingRequest)
            .where(
                or_(
                    ResultBindingRequest.state == 'pending',
                    and_(ResultBindingRequest.state == 'needs_review', ResultBindingRequest.provider == 'balldontlie'),
                ),
                ResultBindingRequest.next_attempt_at <= now,
            )
            .order_by(ResultBindingRequest.next_attempt_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if request is None:
            return False
        # 短暂占用下次探测时间作为跨进程租约，防止在释放连接期间被其他 worker 重复领取
        request.next_attempt_at = now + timedelta(minutes=2)
        request.updated_at = now
        ctx = _build_binding_ctx(db, request)

    matches, error_code, resolved_provider, diagnostics = _fetch_binding_candidates(ctx, settings, client)
    _apply_binding_result(engine, ctx, matches, error_code, resolved_provider, diagnostics)
    return True


def retry_binding_now(engine, settings, client, game_id: uuid.UUID) -> dict | None:
    """手动立即重新查询一场待绑定赛事的外部赛程，跳过计划等待时间。"""
    with Session(engine) as db, db.begin():
        now = db_now(db)
        request = db.scalar(
            select(ResultBindingRequest).where(ResultBindingRequest.game_id == game_id).with_for_update()
        )
        if request is None:
            return None
        if request.state != 'pending':
            return _binding_snapshot(request)
        request.next_attempt_at = now + timedelta(minutes=2)
        request.updated_at = now
        ctx = _build_binding_ctx(db, request)

    matches, error_code, resolved_provider, diagnostics = _fetch_binding_candidates(ctx, settings, client)
    updated = _apply_binding_result(engine, ctx, matches, error_code, resolved_provider, diagnostics)
    if updated is not None:
        return updated
    with Session(engine) as db:
        row = db.scalar(select(ResultBindingRequest).where(ResultBindingRequest.game_id == game_id))
        return _binding_snapshot(row) if row else None
