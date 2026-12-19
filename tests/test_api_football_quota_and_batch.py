import uuid
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace as S

import httpx
import pytest

from backend import result_binding, scheduler, worker
from backend.sports_sources import (
    MAX_FOOTBALL_BATCH_IDS,
    SourceError,
    fetch_football_date,
    fetch_football_games_batch,
    next_api_football_reset,
)


def _mock_football_row(ident, when='2026-12-13T16:00:00+00:00', status='FT', home='Sandefjord', away='Valerenga'):
    return {
        'fixture': {'id': int(ident), 'date': when, 'status': {'short': status}},
        'teams': {
            'home': {'id': 11, 'name': home, 'logo': None},
            'away': {'id': 22, 'name': away, 'logo': None},
        },
        'league': {'id': 103, 'name': 'Eliteserien', 'logo': None},
        'goals': {'home': 2 if status == 'FT' else None, 'away': 1 if status == 'FT' else None},
    }


def test_next_api_football_reset_returns_next_utc_0005():
    assert next_api_football_reset(datetime(2026, 12, 13, 18, 16, 42, tzinfo=UTC)) == datetime(
        2026, 12, 14, 0, 5, 0, tzinfo=UTC
    )
    assert next_api_football_reset(datetime(2026, 12, 14, 0, 1, 0, tzinfo=UTC)) == datetime(
        2026, 12, 15, 0, 5, 0, tzinfo=UTC
    )


def test_fetch_football_date_paginates_single_date():
    calls = []

    def handler(request):
        calls.append(request)
        page = int(request.url.params.get('page', '1'))
        return httpx.Response(
            200,
            json={
                'errors': [],
                'results': 1,
                'paging': {'current': page, 'total': 2},
                'response': [_mock_football_row(100 + page)],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        games = fetch_football_date('mock-key', date(2026, 12, 13), client)

    assert [g.external_id for g in games] == ['101', '102']
    assert [c.url.params['date'] for c in calls] == ['2026-12-13', '2026-12-13']
    assert [c.url.params.get('page') for c in calls] == [None, '2']


def test_fetch_football_games_batch_handles_single_multi_and_validation():
    calls = []

    def handler(request):
        calls.append(dict(request.url.params))
        if 'id' in request.url.params:
            return httpx.Response(
                200,
                json={'errors': [], 'response': [_mock_football_row(request.url.params['id'])]},
            )
        ids = request.url.params['ids'].split('-')
        return httpx.Response(
            200,
            json={'errors': [], 'response': [_mock_football_row(ident) for ident in ids]},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        single = fetch_football_games_batch('mock-key', ['1494833'], client)
        multi = fetch_football_games_batch('mock-key', ['101', '102', '101', '103'], client)

        with pytest.raises(SourceError, match='invalid_identity'):
            fetch_football_games_batch('mock-key', ['101', 'bad'], client)
        with pytest.raises(ValueError):
            fetch_football_games_batch(
                'mock-key', [str(i) for i in range(1, MAX_FOOTBALL_BATCH_IDS + 2)], client
            )

    assert list(single.keys()) == ['1494833']
    assert list(multi.keys()) == ['101', '102', '103']
    assert calls[0] == {'id': '1494833', 'timezone': 'UTC'}
    assert calls[1] == {'ids': '101-102-103', 'timezone': 'UTC'}


def test_find_fixture_candidates_caches_football_dates_and_scopes_utc_days(monkeypatch):
    result_binding.clear_football_schedule_cache()
    fetched_days = []

    def fake_fetch_date(key, day, client):
        fetched_days.append(day.isoformat())
        if day == date(2026, 12, 13):
            return [
                S(
                    provider='api_football',
                    sport='football',
                    external_id='1494833',
                    starts_at=datetime(2026, 12, 13, 16, 0, tzinfo=UTC),
                    home=S(name='Sandefjord'),
                    away=S(name='Valerenga'),
                    league_name='Eliteserien',
                ),
                S(
                    provider='api_football',
                    sport='football',
                    external_id='1570490',
                    starts_at=datetime(2026, 12, 13, 20, 0, tzinfo=UTC),
                    home=S(name='Real Madrid'),
                    away=S(name='Osasuna'),
                    league_name='La Liga',
                ),
            ]
        return []

    monkeypatch.setattr(result_binding, 'fetch_football_date', fake_fetch_date)

    # Mid-day kickoff only touches 1 UTC date and subsequent matches on the same date hit cache.
    m1 = result_binding.find_fixture_candidates(
        None,
        'mock-key',
        'football',
        datetime(2026, 12, 13, 16, 0, tzinfo=UTC),
        'Sandefjord Fotball',
        'Vålerenga Fotball',
    )
    m2 = result_binding.find_fixture_candidates(
        None,
        'mock-key',
        'football',
        datetime(2026, 12, 13, 20, 0, tzinfo=UTC),
        'Real Madrid CF',
        'CA Osasuna',
    )
    assert [m.external_id for m in m1] == ['1494833']
    assert [m.external_id for m in m2] == ['1570490']
    assert fetched_days == ['2026-12-13']

    # Kickoff within 2 hours of UTC midnight also checks the adjacent UTC date.
    result_binding.find_fixture_candidates(
        None,
        'mock-key',
        'football',
        datetime(2026, 12, 13, 23, 0, tzinfo=UTC),
        'Real Madrid CF',
        'CA Osasuna',
    )
    assert fetched_days == ['2026-12-13', '2026-12-14']
    result_binding.clear_football_schedule_cache()


def test_process_pending_binding_defers_quota_and_backs_off_no_match(monkeypatch):
    now = datetime(2026, 12, 13, 18, 0, tzinfo=UTC)
    req_id = uuid.uuid4()
    request = S(
        id=req_id,
        game_id=uuid.uuid4(),
        provider='api_football',
        state='pending',
        fixture_id=None,
        candidates=[],
        last_error_code=None,
        created_at=now - timedelta(hours=3),
        next_attempt_at=now,
        updated_at=now,
    )
    game = S(id=request.game_id, sport='football', starts_at=now, home_team_id='h', away_team_id='a')
    teams = {'h': S(id='h', source_name='Home', name_zh=None, translation_status='missing'), 'a': S(id='a', source_name='Away', name_zh=None, translation_status='missing')}

    class _Db:
        def __init__(self, *args):
            self.executed = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def begin(self):
            return nullcontext()

        def scalar(self, query):
            return request

        def scalars(self, query):
            return iter([])

        def get(self, model, ident):
            return game if ident == request.game_id else teams[ident]

        def execute(self, stmt, *args, **kwargs):
            self.executed.append(str(stmt))
            return None

    from backend import espn_football

    espn_calls = []
    api_football_calls = []
    monkeypatch.setattr(result_binding, 'Session', _Db)
    monkeypatch.setattr(result_binding, 'db_now', lambda db: now)
    monkeypatch.setattr(
        result_binding,
        'find_fixture_candidates',
        lambda *args, **kwargs: api_football_calls.append(1),
    )
    monkeypatch.setattr(
        espn_football,
        'find_espn_football_candidates',
        lambda *args, **kwargs: espn_calls.append(1) or [],
    )
    settings = S(api_football_key=S(get_secret_value=lambda: 'k'), balldontlie_key=None)
    # Legacy api_football pending football rows migrate to espn_football and back off to 60 min (age 3h).
    request.last_error_code = 'no_matching_fixture'
    assert result_binding.process_pending_binding(None, settings, None)
    assert api_football_calls == []
    assert espn_calls == [1]
    assert request.provider == 'espn_football'
    assert request.last_error_code == 'no_matching_fixture'
    assert request.next_attempt_at == now + timedelta(minutes=60)


def test_worker_fetch_work_batches_football_polls_and_caches_siblings(monkeypatch):
    worker.clear_football_poll_cache()
    now = datetime(2026, 12, 13, 18, 20, tzinfo=UTC)
    token = uuid.uuid4()
    job1_id, job2_id = uuid.uuid4(), uuid.uuid4()
    watch1_id, watch2_id = uuid.uuid4(), uuid.uuid4()
    game1_id, game2_id = uuid.uuid4(), uuid.uuid4()

    jobs = {
        job1_id: S(id=job1_id, kind='result_poll', status='leased', lease_token=token, watched_game_id=watch1_id),
        job2_id: S(id=job2_id, kind='result_poll', status='leased', lease_token=token, watched_game_id=watch2_id),
    }
    watches = {
        watch1_id: S(id=watch1_id, state='active', game_id=game1_id),
        watch2_id: S(id=watch2_id, state='active', game_id=game2_id),
    }
    games = {
        game1_id: S(id=game1_id, provider='polymarket', external_id='pm-1', status='scheduled', home_score=None, away_score=None, starts_at=now, home_team_id='h1', away_team_id='a1', league_id=None),
        game2_id: S(id=game2_id, provider='polymarket', external_id='pm-2', status='scheduled', home_score=None, away_score=None, starts_at=now, home_team_id='h2', away_team_id='a2', league_id=None),
    }
    teams = {
        'h1': S(id='h1', source_name='Home 1', name_zh=None, translation_status='missing'),
        'a1': S(id='a1', source_name='Away 1', name_zh=None, translation_status='missing'),
        'h2': S(id='h2', source_name='Home 2', name_zh=None, translation_status='missing'),
        'a2': S(id='a2', source_name='Away 2', name_zh=None, translation_status='missing'),
    }
    bindings = {
        game1_id: S(game_id=game1_id, state='bound', provider='api_football', fixture_id='1494833'),
        game2_id: S(game_id=game2_id, state='bound', provider='api_football', fixture_id='1494832'),
    }

    class _Db:
        def __init__(self, *args):
            self.current_job_id = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, model, ident):
            if ident in jobs:
                self.current_job_id = ident
                return jobs[ident]
            if ident in watches:
                return watches[ident]
            if ident in games:
                return games[ident]
            if ident in teams:
                return teams[ident]
            return None

        def scalar(self, query):
            return bindings[games[watches[jobs[self.current_job_id].watched_game_id].game_id].id]

        def scalars(self, query):
            return iter([])

    api_calls = []
    espn_calls = []

    def fake_espn(client, starts_at, home_name, away_name, **kwargs):
        espn_calls.append((home_name, away_name))
        return S(provider='espn_football', external_id=f'espn-{home_name[-1]}', status='finished', home_score=2, away_score=1, provider_status='FT')

    monkeypatch.setattr(worker, 'Session', _Db)
    monkeypatch.setattr(worker, 'db_now', lambda db: now)
    monkeypatch.setattr(worker, 'fetch_football_games_batch', lambda *a, **kw: api_calls.append('batch'))
    monkeypatch.setattr(worker, 'fetch_game', lambda *a, **kw: api_calls.append('single'))
    monkeypatch.setattr(worker, 'fetch_espn_football_result', fake_espn)
    settings = S(api_football_key=S(get_secret_value=lambda: 'k'), balldontlie_key=None)

    res1 = worker.fetch_work(None, job1_id, token, settings, None)
    res2 = worker.fetch_work(None, job2_id, token, settings, None)

    assert res1.provider == 'espn_football' and res1.external_id == 'espn-1'
    assert res2.provider == 'espn_football' and res2.external_id == 'espn-2'
    assert api_calls == []
    assert espn_calls == [('Home 1', 'Away 1'), ('Home 2', 'Away 2')]


def test_worker_apply_work_defers_quota_without_killing_job(monkeypatch):
    now = datetime(2026, 12, 13, 18, 20, tzinfo=UTC)
    token = uuid.uuid4()
    job = S(
        id=uuid.uuid4(),
        kind='result_poll',
        watched_game_id=uuid.uuid4(),
        status='leased',
        attempt_count=10,
        failure_count=9,
        lease_token=token,
        lease_owner='w1',
        lease_until=now + timedelta(minutes=2),
        due_at=now,
        last_error_code=None,
        last_error_summary=None,
        updated_at=now,
    )
    watch = S(id=job.watched_game_id, game_id=uuid.uuid4(), state='active', updated_at=now)
    game = S(id=watch.game_id, sport='football', status='scheduled', home_score=None, away_score=None)
    attempt = S(result='running', finished_at=None, error_code=None, error_summary=None)

    class _Db:
        def __init__(self, *args):
            self.scalar_calls = 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def begin(self):
            return nullcontext()

        def scalar(self, query):
            self.scalar_calls += 1
            if self.scalar_calls == 1:
                return watch
            if self.scalar_calls == 2:
                return game
            return attempt

    deferred = []
    monkeypatch.setattr(worker, 'Session', _Db)
    monkeypatch.setattr(worker, 'locked_valid_job', lambda db, jid, tok: job)
    monkeypatch.setattr(worker, 'db_now', lambda db: now)
    monkeypatch.setattr(
        worker,
        '_defer_due_api_football_work',
        lambda db, ts, reset_at, exclude_job_id=None: deferred.append((reset_at, exclude_job_id)),
    )

    assert worker.apply_work(None, job.id, token, error='provider_error_requests')
    expected_reset = datetime(2026, 12, 14, 0, 5, 0, tzinfo=UTC)
    assert job.status == 'pending'
    assert job.failure_count == 9
    assert job.due_at == expected_reset
    assert job.last_error_code == 'provider_error_requests'
    assert deferred == [(expected_reset, job.id)]

    # Rate limit and binding_required also keep job pending without incrementing failure_count.
    for code, check_due in (
        ('provider_error_rate_limit', lambda due: due >= now + timedelta(seconds=65)),
        ('binding_required', lambda due: due == now + timedelta(minutes=3)),
    ):
        attempt.result = 'running'
        job.status = 'leased'
        job.lease_token = token
        job.lease_until = now + timedelta(minutes=2)
        assert worker.apply_work(None, job.id, token, error=code)
        assert job.status == 'pending' and job.failure_count == 9 and check_due(job.due_at)


def test_revive_watch_poll_revives_failed_and_binding_waiting_jobs(monkeypatch):
    now = datetime(2026, 12, 13, 18, 30, tzinfo=UTC)
    game_id = uuid.uuid4()
    watch = S(
        id=uuid.uuid4(),
        game_id=game_id,
        state='active',
        first_due_at=now - timedelta(minutes=30),
        completed_at=None,
        updated_at=now - timedelta(minutes=30),
    )
    game = S(id=game_id, status='scheduled')
    job = S(
        id=uuid.uuid4(),
        watched_game_id=watch.id,
        kind='result_poll',
        status='failed',
        failure_count=10,
        last_error_code='retry_exhausted',
        last_error_summary='binding_required（连续失败 10 次，已停止自动重试）',
        due_at=now - timedelta(minutes=10),
        updated_at=now - timedelta(minutes=10),
    )

    class _Db:
        def __init__(self):
            self.calls = 0

        def scalar(self, query):
            self.calls += 1
            return watch if self.calls % 2 == 1 else job

        def get(self, model, ident):
            return game

    monkeypatch.setattr(scheduler, 'db_now', lambda db: now)
    db = _Db()
    scheduler.revive_watch_poll(db, game_id)
    assert job.status == 'pending'
    assert job.failure_count == 0
    assert job.last_error_code is None
    assert job.last_error_summary is None
    assert job.due_at == now

    # Also resets a pending job waiting on binding_required.
    job.last_error_code = 'binding_required'
    job.due_at = now + timedelta(minutes=9)
    scheduler.revive_watch_poll(db, game_id)
    assert job.due_at == now
    assert job.last_error_code is None
