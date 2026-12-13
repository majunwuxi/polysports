from __future__ import annotations

import logging
import signal
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta, timezone

import httpx
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from .config import get_settings
from .database import make_engine
from .espn_football import fetch_espn_football_by_id, fetch_espn_football_result
from .log_redaction import install_log_redaction
from .models import Game, GameRevision, Job, League, ResultBindingRequest, SyncRun, Team, WatchedGame
from .result_binding import verified_team_names
from .scheduler import (
    claim_next,
    db_now,
    ensure_scheduled,
    finish_attempt,
    first_delay,
    heartbeat,
    interval,
    locked_valid_job,
    renew,
    retry_or_fail,
)
from .sports_sources import (
    MAX_FOOTBALL_BATCH_IDS,
    SourceError,
    api_football_keys_from_settings,
    call_with_api_football_keys,
    fetch_football_games_batch,
    fetch_game,
    fetch_schedule,
    next_api_football_reset,
)
from .sports_sync import apply_polymarket_scan, upsert_game
from .trading_gateway import TradingError

log = logging.getLogger('polysports.worker')
IDLE_SECONDS = 15
HEARTBEAT_SECONDS = 15
SCHEDULE_SECONDS = 60
EXTERNAL_SYNC_ACTIVE_SECONDS = 60
EXTERNAL_SYNC_QUIET_SECONDS = 300
FOOTBALL_POLL_CACHE_TTL_SECONDS = 150
_BEIJING_TZ = timezone(timedelta(hours=8))
_ESPN_FALLBACK_ERRORS = frozenset({
    'provider_error_requests',
    'provider_error_access',
    'provider_error_token',
    'provider_error_plan',
    'missing_api_key',
    'http_401',
    'http_403',
    'http_429',
})
_football_poll_cache: dict[str, tuple[float, object]] = {}


def clear_football_poll_cache() -> None:
    _football_poll_cache.clear()


def _pop_football_poll_cache(external_id: str):
    now_mono = time.monotonic()
    expired = [k for k, (expires_at, _) in _football_poll_cache.items() if expires_at <= now_mono]
    for k in expired:
        _football_poll_cache.pop(k, None)
    entry = _football_poll_cache.pop(external_id, None)
    return entry[1] if entry and entry[0] > now_mono else None


def _store_football_poll_cache(games: dict[str, object], *, exclude_id: str) -> None:
    expires_at = time.monotonic() + FOOTBALL_POLL_CACHE_TTL_SECONDS
    for ext_id, game in games.items():
        if ext_id != exclude_id:
            _football_poll_cache[ext_id] = (expires_at, game)


def _collect_due_football_batch_ids(
    db: Session, now: datetime, exclude_job_id: uuid.UUID, primary_external_id: str
) -> list[str]:
    batch_ids = [primary_external_id]
    seen = {primary_external_id}
    horizon = now + timedelta(minutes=2)
    extra = db.scalars(
        select(ResultBindingRequest.fixture_id)
        .join(Game, Game.id == ResultBindingRequest.game_id)
        .join(WatchedGame, WatchedGame.game_id == Game.id)
        .join(Job, Job.watched_game_id == WatchedGame.id)
        .where(
            Job.id != exclude_job_id,
            Job.kind == 'result_poll',
            Job.status == 'pending',
            Job.due_at <= horizon,
            WatchedGame.state == 'active',
            Game.status != 'finished',
            ResultBindingRequest.state == 'bound',
            ResultBindingRequest.provider == 'api_football',
            ResultBindingRequest.fixture_id.is_not(None),
        )
        .order_by(Job.due_at, Job.id)
        .limit(MAX_FOOTBALL_BATCH_IDS * 2)
    ).all()
    for ext_id in extra:
        if isinstance(ext_id, str) and ext_id.isdecimal() and ext_id not in seen:
            seen.add(ext_id)
            batch_ids.append(ext_id)
            if len(batch_ids) >= MAX_FOOTBALL_BATCH_IDS:
                break
    return batch_ids


def _defer_due_api_football_work(
    db: Session, now: datetime, reset_at: datetime, *, exclude_job_id: uuid.UUID | None = None
) -> None:
    # Keep sibling result_poll jobs on schedule so ESPN fallback can resolve them;
    # only defer pending api_football bindings because bindings have no ESPN source.
    db.execute(
        update(ResultBindingRequest)
        .where(
            ResultBindingRequest.provider == 'api_football',
            ResultBindingRequest.state == 'pending',
            ResultBindingRequest.next_attempt_at < reset_at,
        )
        .values(
            next_attempt_at=reset_at,
            last_error_code='provider_error_requests',
            updated_at=now,
        )
    )


def is_quiet_hours(now_utc: datetime | None = None) -> bool:
    """北京时间 00:00~05:00 与 14:00~18:30 为低关注时段，降低外部轮询频率。"""
    current = now_utc or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    local = current.astimezone(_BEIJING_TZ)
    minute_of_day = local.hour * 60 + local.minute
    return (0 <= minute_of_day < 5 * 60) or (14 * 60 <= minute_of_day < 18 * 60 + 30)


def external_sync_interval(now_utc: datetime | None = None) -> int:
    return EXTERNAL_SYNC_QUIET_SECONDS if is_quiet_hours(now_utc) else EXTERNAL_SYNC_ACTIVE_SECONDS


class LeaseLost(Exception):
    pass


def fetch_work(engine, job_id, token, settings, client):
    cached_poll = None
    poll_batch_ids = None
    fallback_ctx = None
    espn_direct_ctx = None
    with Session(engine) as db:
        job = db.get(Job, job_id)
        if not job or job.status != 'leased' or job.lease_token != token:
            raise LeaseLost()
        if job.kind == 'cleanup':
            return None
        if job.kind == 'sync':
            run = db.get(SyncRun, job.sync_run_id)
            provider = run.provider
            start = run.window_start
            sport = run.sport
        elif job.kind == 'combo_reconcile':
            combo_id = job.combo_rfq_id
        elif job.kind == 'trade_reconcile':
            from .trade_reconcile import fetch_order

            trade_id = job.trade_intent_id
        elif job.kind == 'ou45_snapshot':
            snapshot_now = db_now(db)
        elif job.kind != 'combo_watchdog':
            watched = db.get(WatchedGame, job.watched_game_id)
            if watched.state != 'active':
                return None
            game = db.get(Game, watched.game_id)
            if game.status == 'finished' and game.home_score is not None and game.away_score is not None:
                return None
            provider = game.provider
            external_id = game.external_id
            if provider == 'polymarket':
                binding = db.scalar(
                    select(ResultBindingRequest).where(
                        ResultBindingRequest.game_id == game.id, ResultBindingRequest.state == 'bound'
                    )
                )
                if not binding or not binding.fixture_id:
                    raise SourceError('binding_required')
                provider = binding.provider
                external_id = binding.fixture_id
            if job.kind == 'result_poll' and provider == 'espn_football':
                league_id = getattr(game, 'league_id', None)
                league = db.get(League, league_id) if league_id else None
                espn_direct_ctx = {
                    'starts_at': game.starts_at,
                    'league_external_id': league.external_id if league else None,
                }
            elif job.kind == 'result_poll' and provider == 'api_football':
                cached_poll = _pop_football_poll_cache(external_id)
                if cached_poll is None:
                    poll_batch_ids = _collect_due_football_batch_ids(db, db_now(db), job_id, external_id)
                    home_id = getattr(game, 'home_team_id', None)
                    away_id = getattr(game, 'away_team_id', None)
                    home = db.get(Team, home_id) if home_id else None
                    away = db.get(Team, away_id) if away_id else None
                    if home and away:
                        league_id = getattr(game, 'league_id', None)
                        league = db.get(League, league_id) if league_id else None
                        fallback_ctx = {
                            'game_external_id': game.external_id,
                            'starts_at': game.starts_at,
                            'home_name': home.source_name,
                            'away_name': away.source_name,
                            'home_aliases': verified_team_names(db, home),
                            'away_aliases': verified_team_names(db, away),
                            'league_external_id': league.external_id if league else None,
                        }
    if job.kind == 'ou45_snapshot':
        from .ou45_snapshots import fetch_ou45_snapshots

        return fetch_ou45_snapshots(engine, client, job.due_at or snapshot_now)
    if job.kind == 'combo_watchdog':
        from .combo_reconcile import fetch_combo_watchdog

        return fetch_combo_watchdog(engine, settings)
    if job.kind == 'combo_reconcile':
        from .combo_reconcile import fetch_combo

        return fetch_combo(engine, combo_id, settings)
    if job.kind == 'trade_reconcile':
        return fetch_order(engine, trade_id, settings)
    if provider == 'polymarket':
        if job.kind == 'result_poll':
            raise SourceError('binding_required')
        if sport == 'football':
            from .polymarket_football import discover_football

            return discover_football(client, start)
        if sport == 'nba':
            from .polymarket_nba import discover_nba

            return discover_nba(client, start)
        raise SourceError('invalid_sport')
    if provider == 'espn_football':
        if job.kind == 'result_poll':
            assert espn_direct_ctx is not None
            return fetch_espn_football_by_id(
                client,
                external_id,
                espn_direct_ctx['starts_at'],
                league_external_id=espn_direct_ctx['league_external_id'],
            )
        raise SourceError('invalid_provider')
    if provider == 'api_football':
        api_football_keys = api_football_keys_from_settings(settings)
        if job.kind == 'result_poll':
            if cached_poll is not None:
                return cached_poll

            def _poll_football(api_key: str):
                if poll_batch_ids and len(poll_batch_ids) > 1:
                    try:
                        batch = fetch_football_games_batch(api_key, poll_batch_ids, client)
                    except SourceError as exc:
                        if exc.code not in ('provider_error_ids', 'provider_error_plan'):
                            raise
                        log.warning('football_batch_poll_fallback code=%s count=%s', exc.code, len(poll_batch_ids))
                        return fetch_game('api_football', api_key, external_id, client)
                    _store_football_poll_cache(batch, exclude_id=external_id)
                    if external_id not in batch:
                        raise SourceError('fixture_unavailable')
                    return batch[external_id]
                return fetch_game('api_football', api_key, external_id, client)

            try:
                return call_with_api_football_keys(api_football_keys, _poll_football)
            except SourceError as exc:
                if exc.code not in _ESPN_FALLBACK_ERRORS or not fallback_ctx:
                    raise
                try:
                    espn_game = fetch_espn_football_result(
                        client,
                        fallback_ctx['starts_at'],
                        fallback_ctx['home_name'],
                        fallback_ctx['away_name'],
                        league_external_id=fallback_ctx['league_external_id'],
                        home_aliases=fallback_ctx['home_aliases'],
                        away_aliases=fallback_ctx['away_aliases'],
                    )
                except Exception as fallback_exc:
                    log.warning(
                        'espn_fallback_failed game_external_id=%s error=%s',
                        fallback_ctx['game_external_id'],
                        str(fallback_exc)[:200],
                    )
                    espn_game = None
                if espn_game is not None:
                    log.info(
                        'football_result_espn_fallback game_external_id=%s espn_id=%s status=%s provider_status=%s',
                        fallback_ctx['game_external_id'],
                        espn_game.external_id,
                        espn_game.status,
                        espn_game.provider_status,
                    )
                    return espn_game
                log.info(
                    'espn_fallback_no_match game_external_id=%s league=%s home=%s away=%s api_error=%s',
                    fallback_ctx['game_external_id'],
                    fallback_ctx['league_external_id'],
                    fallback_ctx['home_name'],
                    fallback_ctx['away_name'],
                    exc.code,
                )
                raise
        return call_with_api_football_keys(api_football_keys, lambda k: fetch_schedule(provider, k, start, client))
    secret = settings.balldontlie_key
    key = secret.get_secret_value() if secret else ''
    if job.kind == 'result_poll':
        return fetch_game(provider, key, external_id, client)
    games, pages, received = fetch_schedule(provider, key, start, client)
    if provider == 'balldontlie':
        extra, p2, r2 = fetch_schedule(provider, key, start, client, season_type='preseason')
        unique = {x.external_id: x for x in games}
        for game in extra:
            if game.external_id in unique and unique[game.external_id] != game:
                raise SourceError('conflicting_fixture')
            unique[game.external_id] = game
        games, pages, received = list(unique.values()), pages + p2, received + r2
    return games, pages, received


def apply_work(
    engine, job_id, token, payload=None, error: str | None = None, retry_after_seconds: int = 0, settings=None
) -> bool:
    try:
        with Session(engine) as db, db.begin():
            job = locked_valid_job(db, job_id, token)
            if not job:
                return False
            now = db_now(db)
            lease_expiry = job.lease_until
            if job.kind == 'sync':
                run = db.get(SyncRun, job.sync_run_id)
                if error:
                    run.status = 'failed'
                    run.error_code = error
                    run.error_summary = '来源暂不可用'
                    run.finished_at = now
                    if error in ('superseded_sync', 'missing_api_key', 'invalid_sport'):
                        finish_attempt(db, job, now, 'failed', error)
                        job.status = 'failed'
                        job.last_error_code = error
                        job.last_error_summary = '同步任务已终止，不再自动重试'
                    else:
                        retry_or_fail(
                            db, job, now, error, max(timedelta(minutes=10), timedelta(seconds=retry_after_seconds))
                        )
                else:
                    games, pages, received = payload
                    db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:provider))'), {'provider': run.provider})
                    if run.provider == 'polymarket':
                        apply_polymarket_scan(db, games, run)
                    else:
                        for game in games:
                            upsert_game(db, game, run.id)
                    run.status = 'succeeded'
                    run.pages_fetched = pages
                    run.items_received = received
                    run.items_upserted = len(games)
                    run.finished_at = now
                    run.error_code = run.error_summary = None
                    finish_attempt(db, job, now, 'succeeded')
                    job.status = 'done'
            elif job.kind == 'combo_reconcile':
                from .combo_reconcile import apply_combo

                apply_combo(db, job, payload, error, settings=settings)
            elif job.kind == 'trade_reconcile':
                from .trade_reconcile import apply_reconciliation

                apply_reconciliation(db, job, payload, error)
            elif job.kind == 'cleanup':
                if error:
                    retry_or_fail(db, job, now, error, timedelta(hours=1))
                else:
                    from .maintenance import cleanup_expired

                    counts = cleanup_expired(db)
                    finish_attempt(db, job, now, 'succeeded')
                    job.status = 'done'
                    log.info(
                        'maintenance_cleanup admin_sessions=%s auth_rate_limits=%s audit_events=%s',
                        counts['admin_sessions'],
                        counts['auth_rate_limits'],
                        counts['audit_events'],
                    )
            elif job.kind == 'ou45_snapshot':
                if error:
                    retry_or_fail(db, job, now, error, timedelta(minutes=5))
                else:
                    from .ou45_snapshots import apply_ou45_snapshots, parse_snapshot_dedupe_key

                    snap_date, slot_hour = parse_snapshot_dedupe_key(job.dedupe_key)
                    counts = apply_ou45_snapshots(db, now, snap_date, slot_hour, payload or [])
                    finish_attempt(db, job, now, 'succeeded')
                    job.status = 'done'
                    log.info(
                        'ou45_snapshot date=%s slot=%02d scanned=%s recorded=%s missing=%s error=%s',
                        snap_date.isoformat(),
                        slot_hour,
                        counts['scanned'],
                        counts['recorded'],
                        counts['missing'],
                        counts['error'],
                    )
            elif job.kind == 'combo_watchdog':
                if error:
                    retry_or_fail(db, job, now, error, timedelta(minutes=5))
                else:
                    from .combo_reconcile import apply_combo_watchdog

                    counts = apply_combo_watchdog(db, now, payload or {})
                    finish_attempt(db, job, now, 'succeeded')
                    job.status = 'done'
                    log.info(
                        'combo_watchdog scanned=%s confirmed=%s closed=%s',
                        counts['scanned'],
                        counts['confirmed'],
                        counts['closed'],
                    )
            else:
                watch = db.scalar(select(WatchedGame).where(WatchedGame.id == job.watched_game_id).with_for_update())
                game = db.scalar(select(Game).where(Game.id == watch.game_id).with_for_update())
                if watch.state != 'active' or (
                    game.status == 'finished' and game.home_score is not None and game.away_score is not None
                ):
                    if watch.state == 'active':
                        watch.state = 'completed'
                        watch.completed_at = now
                        watch.updated_at = now
                    finish_attempt(db, job, now, 'succeeded')
                    job.status = 'done'
                elif error:
                    if error == 'fixture_mismatch':
                        finish_attempt(db, job, now, 'failed', error)
                        job.status = 'failed'
                        job.last_error_code = error
                        job.last_error_summary = '赛程标识不匹配，已停止自动轮询'
                    elif error == 'provider_error_requests':
                        reset_at = next_api_football_reset(now)
                        finish_attempt(db, job, now, 'failed', error, count_failure=False)
                        job.status = 'pending'
                        job.due_at = reset_at
                        job.last_error_summary = 'API-Football 当日配额已耗尽，已顺延至次日 UTC 00:05 自动重试'
                        _defer_due_api_football_work(db, now, reset_at, exclude_job_id=job.id)
                    elif error == 'provider_error_rate_limit':
                        finish_attempt(db, job, now, 'failed', error, count_failure=False)
                        job.status = 'pending'
                        job.due_at = now + max(timedelta(seconds=65), timedelta(seconds=retry_after_seconds))
                        job.last_error_summary = 'API-Football 分钟限频，已自动延后重试'
                    elif error == 'binding_required':
                        finish_attempt(db, job, now, 'failed', error, count_failure=False)
                        job.status = 'pending'
                        job.due_at = now + interval(game.sport)
                        job.last_error_summary = '等待赛果绑定确认后自动轮询'
                    else:
                        retry_or_fail(
                            db, job, now, error, max(interval(game.sport), timedelta(seconds=retry_after_seconds))
                        )
                else:
                    # 严格防止错误的来源记录关联至被关注赛事。
                    if game.provider == 'polymarket':
                        binding = db.scalar(
                            select(ResultBindingRequest).where(
                                ResultBindingRequest.game_id == game.id, ResultBindingRequest.state == 'bound'
                            )
                        )
                        espn_allowed = (
                            payload.provider == 'espn_football'
                            and binding is not None
                            and binding.provider == 'api_football'
                            and game.sport == 'football'
                        )
                        if not binding or (
                            not espn_allowed
                            and (payload.provider != binding.provider or payload.external_id != binding.fixture_id)
                        ):
                            raise SourceError('fixture_mismatch')
                    elif payload.provider != game.provider or payload.external_id != game.external_id:
                        raise SourceError('fixture_mismatch')
                    if payload.status == 'finished' and (payload.home_score is None or payload.away_score is None):
                        raise SourceError('final_score_missing')
                    old_start = game.starts_at
                    first = watch.last_checked_at is None
                    if game.provider == 'polymarket':
                        if (game.starts_at, game.status, game.home_score, game.away_score) != (
                            payload.starts_at,
                            payload.status,
                            payload.home_score,
                            payload.away_score,
                        ):
                            db.add(
                                GameRevision(
                                    id=uuid.uuid4(),
                                    game_id=game.id,
                                    old_starts_at=game.starts_at,
                                    new_starts_at=payload.starts_at,
                                    old_status=game.status,
                                    new_status=payload.status,
                                    provider_status=payload.provider_status,
                                    home_score=payload.home_score,
                                    away_score=payload.away_score,
                                    change_reason=(
                                        'espn_fallback_result'
                                        if payload.provider == 'espn_football' and binding.provider != 'espn_football'
                                        else 'verified_result'
                                    ),
                                )
                            )
                        game.starts_at = payload.starts_at
                        game.status = payload.status
                        game.provider_status = payload.provider_status
                        game.home_score = payload.home_score
                        game.away_score = payload.away_score
                        game.updated_at = now
                    else:
                        upsert_game(db, payload, None, reschedule=False)
                    watch.last_checked_at = now
                    watch.updated_at = now
                    if old_start != game.starts_at:
                        watch.first_due_at = game.starts_at + first_delay(game.sport)
                    finish_attempt(db, job, now, 'succeeded')
                    if game.status == 'finished':
                        watch.state = 'completed'
                        watch.completed_at = now
                        job.status = 'done'
                    else:
                        job.status = 'pending'
                        job.due_at = (
                            max(now + interval(game.sport), watch.first_due_at)
                            if first or old_start != game.starts_at
                            else now + interval(game.sport)
                        )
            # 持有行锁时再次按数据库时钟验证，超时则整个业务事务回滚。
            if lease_expiry <= db_now(db):
                raise LeaseLost()
        return True
    except LeaseLost:
        return False


def process_one(engine, settings, owner, client=None, lease_seconds=120) -> bool:
    claimed = claim_next(engine, owner, lease_seconds)
    if not claimed:
        return False
    job_id, token = claimed
    stop = threading.Event()

    def renew_loop():
        while not stop.wait(max(1, lease_seconds / 3)):
            try:
                if not renew(engine, job_id, token, lease_seconds):
                    return
                try:
                    heartbeat(engine, uuid.UUID(owner), 'running')
                except ValueError:
                    pass
            except Exception:
                log.exception('lease_renewal_failed')
                return

    thread = threading.Thread(target=renew_loop, daemon=True)
    thread.start()
    owned = client is None
    source_client = client or httpx.Client()
    try:
        try:
            payload = fetch_work(engine, job_id, token, settings, source_client)
            apply_work(engine, job_id, token, payload, settings=settings)
        except (SourceError, TradingError) as exc:
            apply_work(
                engine,
                job_id,
                token,
                error=exc.code,
                retry_after_seconds=getattr(exc, 'retry_after_seconds', 0),
                settings=settings,
            )
        except LeaseLost:
            pass
        except Exception as exc:
            log.exception('job_failed type=%s job_id=%s error=%s', type(exc).__name__, job_id, str(exc)[:300])
            apply_work(engine, job_id, token, error='internal_error', settings=settings)
    finally:
        stop.set()
        thread.join(timeout=5)
        if owned:
            source_client.close()
    return True


def main():
    logging.basicConfig(level=logging.INFO)
    from .external_order_sync import sync_external_orders
    from .redeem import reconcile_stuck_redemptions
    from .wallet_combo_activity import schedule_imported_combo_games, sync_wallet_combos

    settings = get_settings()
    install_log_redaction(settings)
    engine = make_engine(settings, pool_size=2, max_overflow=2)
    worker_id = uuid.uuid4()
    stopping = threading.Event()

    def stop(*_):
        stopping.set()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    last_heartbeat = last_schedule = last_external_sync = -float('inf')
    client = httpx.Client(limits=httpx.Limits(max_keepalive_connections=6, max_connections=12))
    try:
        while not stopping.is_set():
            try:
                now = time.monotonic()
                if now - last_heartbeat >= HEARTBEAT_SECONDS:
                    heartbeat(engine, worker_id, 'running')
                    last_heartbeat = now
                if now - last_schedule >= SCHEDULE_SECONDS:
                    try:
                        ensure_scheduled(engine)
                    except Exception:
                        log.exception('scheduler_failed')
                    last_schedule = now
                if now - last_external_sync >= external_sync_interval():
                    try:
                        sync_wallet_combos(engine, settings, client=client)
                        schedule_imported_combo_games(engine, settings)
                        sync_external_orders(engine, settings)
                    except Exception:
                        log.exception('external_sync_failed')
                    try:
                        reconcile_stuck_redemptions(engine, settings, client=client)
                    except Exception:
                        log.exception('redeem_reconcile_failed')
                    last_external_sync = now
                worked = process_one(engine, settings, str(worker_id), client=client)
                from .result_binding import process_pending_binding

                bound = process_pending_binding(engine, settings, client)
                if not worked and not bound:
                    stopping.wait(IDLE_SECONDS)
            except Exception as exc:
                log.exception('worker_iteration_failed type=%s', type(exc).__name__)
                stopping.wait(5)
    finally:
        client.close()
        try:
            heartbeat(engine, worker_id, 'stopping')
        finally:
            engine.dispose()


if __name__ == '__main__':
    main()
