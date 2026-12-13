import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as S

import httpx
import pytest

from backend import espn_football, sports_sources, worker
from backend.config import Settings
from backend.log_redaction import collect_secrets, redact_text
from backend.sports_sources import SourceError, SourceGame, SourceTeam


def test_settings_merges_and_redacts_multiple_api_football_keys():
    settings = Settings(
        database_url='postgresql+psycopg://u:p@127.0.0.1:5432/db',
        auth_secret='a' * 40,
        public_origin='https://example.invalid',
        api_football_key='primary-secret-key-1',
        api_football_keys='primary-secret-key-1, backup-secret-key-2;\nbackup-secret-key-3, CHANGE_ME_IGNORE',
    )
    assert settings.get_api_football_keys() == [
        'primary-secret-key-1',
        'backup-secret-key-2',
        'backup-secret-key-3',
    ]
    secrets = collect_secrets(settings)
    redacted = redact_text(
        'failed primary-secret-key-1 then backup-secret-key-2 and backup-secret-key-3',
        secrets,
    )
    assert 'primary-secret-key-1' not in redacted
    assert 'backup-secret-key-2' not in redacted
    assert 'backup-secret-key-3' not in redacted


def test_call_with_api_football_keys_rotates_and_tracks_cooldowns():
    sports_sources.clear_api_football_key_cooldowns()
    now = datetime(2026, 12, 13, 18, 30, tzinfo=UTC)
    keys = ['key-1', 'key-2', 'key-3']
    tried = []

    def fn(key):
        tried.append(key)
        if key == 'key-1':
            raise SourceError('provider_error_requests')
        if key == 'key-2':
            raise SourceError('provider_error_rate_limit')
        return f'ok:{key}'

    # Rotates past key-1 (daily quota) and key-2 (rate limit) to key-3.
    assert sports_sources.call_with_api_football_keys(keys, fn, now=now) == 'ok:key-3'
    assert tried == ['key-1', 'key-2', 'key-3']

    # Next call at now + 10s skips cooled-down key-1 and key-2 immediately.
    tried.clear()
    assert sports_sources.call_with_api_football_keys(keys, lambda k: tried.append(k) or 'fast-ok', now=now + timedelta(seconds=10)) == 'fast-ok'
    assert tried == ['key-3']

    # After 70s, key-2 rate-limit cooldown expires while key-1 stays cooled until next UTC 00:05.
    tried.clear()
    assert sports_sources.call_with_api_football_keys(keys, lambda k: tried.append(k) or 'key2-back', now=now + timedelta(seconds=70)) == 'key2-back'
    assert tried == ['key-2']

    # If all keys hit daily quota, call raises provider_error_requests without hitting fn again.
    sports_sources.clear_api_football_key_cooldowns()
    with pytest.raises(SourceError, match='provider_error_requests'):
        sports_sources.call_with_api_football_keys(['k1', 'k2'], lambda k: (_ for _ in ()).throw(SourceError('provider_error_requests')), now=now)

    called_after_exhausted = []
    with pytest.raises(SourceError, match='provider_error_requests'):
        sports_sources.call_with_api_football_keys(['k1', 'k2'], lambda k: called_after_exhausted.append(k), now=now + timedelta(minutes=5))
    assert called_after_exhausted == []
    sports_sources.clear_api_football_key_cooldowns()


def _espn_event(event_id, when, status_name, home_name, away_name, home_score='2', away_score='1'):
    return {
        'id': str(event_id),
        'date': when,
        'competitions': [
            {
                'date': when,
                'status': {'type': {'name': status_name}},
                'competitors': [
                    {
                        'homeAway': 'home',
                        'score': home_score,
                        'team': {'id': '1', 'displayName': home_name, 'shortDisplayName': home_name, 'name': home_name},
                    },
                    {
                        'homeAway': 'away',
                        'score': away_score,
                        'team': {'id': '2', 'displayName': away_name, 'shortDisplayName': away_name, 'name': away_name},
                    },
                ],
            }
        ],
    }


def test_espn_football_result_matches_league_caches_and_maps_statuses():
    espn_football.clear_espn_scoreboard_cache()
    requests = []

    def handler(request):
        requests.append(str(request.url))
        return httpx.Response(
            200,
            json={
                'events': [
                    _espn_event('7001', '2026-12-13T16:00Z', 'STATUS_FULL_TIME', 'Sandefjord', 'Valerenga', '2', '1'),
                    _espn_event('7002', '2026-12-13T16:00Z', 'STATUS_FINAL_AET', 'Rosenborg', 'KFUM Oslo', '3', '2'),
                    _espn_event('7003', '2026-12-13T16:00Z', 'STATUS_FINAL_PEN', 'Brann', 'Molde', '1', '1'),
                ]
            },
        )

    starts = datetime(2026, 12, 13, 16, 0, tzinfo=UTC)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res1 = espn_football.fetch_espn_football_result(
            client, starts, 'Sandefjord Fotball', 'Vålerenga Fotball', league_external_id='102651'
        )
        res2 = espn_football.fetch_espn_football_result(
            client, starts, 'Rosenborg BK', 'KFUM-Kameratene Oslo', league_external_id='102651'
        )
        res3 = espn_football.fetch_espn_football_result(
            client, starts, 'SK Brann', 'Molde FK', league_external_id='102651'
        )
        assert len(requests) == 1
        swapped = espn_football.fetch_espn_football_result(
            client, starts, 'Vålerenga Fotball', 'Sandefjord Fotball', league_external_id='102651'
        )

    assert len(requests) == 2
    assert '/soccer/nor.1/scoreboard?dates=20261213' in requests[0]
    assert '/soccer/all/scoreboard?dates=20261213' in requests[1]
    assert res1 is not None and res1.provider == 'espn_football' and res1.status == 'finished' and res1.provider_status == 'FT'
    assert (res1.home_score, res1.away_score) == (2, 1)
    assert res2 is not None and res2.provider_status == 'AET' and (res2.home_score, res2.away_score) == (3, 2)
    assert res3 is not None and res3.provider_status == 'PEN' and (res3.home_score, res3.away_score) == (1, 1)
    assert swapped is None
    espn_football.clear_espn_scoreboard_cache()


def test_worker_fetch_and_apply_espn_fallback_when_api_football_exhausted(monkeypatch):
    worker.clear_football_poll_cache()
    sports_sources.clear_api_football_key_cooldowns()
    now = datetime(2026, 12, 13, 18, 30, tzinfo=UTC)
    token = uuid.uuid4()
    job_id = uuid.uuid4()
    watch_id = uuid.uuid4()
    game_id = uuid.uuid4()
    home_id, away_id, league_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    job = S(
        id=job_id,
        kind='result_poll',
        watched_game_id=watch_id,
        status='leased',
        attempt_count=1,
        failure_count=0,
        lease_token=token,
        lease_owner='w1',
        lease_until=now + timedelta(minutes=2),
        due_at=now,
        last_error_code=None,
        last_error_summary=None,
        updated_at=now,
    )
    watch = S(id=watch_id, game_id=game_id, state='active', first_due_at=now, last_checked_at=None, completed_at=None, updated_at=now)
    game = S(
        id=game_id,
        provider='polymarket',
        external_id='200100',
        sport='football',
        starts_at=datetime(2026, 12, 13, 16, 0, tzinfo=UTC),
        status='scheduled',
        provider_status=None,
        home_team_id=home_id,
        away_team_id=away_id,
        league_id=league_id,
        home_score=None,
        away_score=None,
        updated_at=now,
    )
    binding = S(game_id=game_id, state='bound', provider='api_football', fixture_id='1494833')
    home_team = S(id=home_id, source_name='Sandefjord Fotball', name_zh='桑德菲杰', translation_status='verified')
    away_team = S(id=away_id, source_name='Vålerenga Fotball', name_zh='瓦勒伦加', translation_status='verified')
    league = S(id=league_id, external_id='102651')
    attempt = S(result='running', finished_at=None, error_code=None, error_summary=None)

    class _Db:
        def __init__(self, *args):
            self.added = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def begin(self):
            return nullcontext()

        def get(self, model, ident):
            return {
                job_id: job,
                watch_id: watch,
                game_id: game,
                home_id: home_team,
                away_id: away_team,
                league_id: league,
            }.get(ident)

        def scalar(self, query):
            sql = str(query)
            if 'result_binding_requests' in sql:
                return binding
            if 'watched_games' in sql:
                return watch
            if 'games' in sql:
                return game
            if 'job_runs' in sql:
                return attempt
            return None

        def scalars(self, query):
            return iter([])

        def add(self, value):
            self.added.append(value)

    espn_payload = SourceGame(
        provider='espn_football',
        sport='football',
        external_id='espn-7001',
        starts_at=datetime(2026, 12, 13, 16, 0, tzinfo=UTC),
        status='finished',
        provider_status='FT',
        home=SourceTeam('1', 'Sandefjord', None),
        away=SourceTeam('2', 'Valerenga', None),
        league_id=None,
        league_name=None,
        league_logo=None,
        home_score=2,
        away_score=1,
    )

    monkeypatch.setattr(worker, 'Session', _Db)
    monkeypatch.setattr(worker, 'db_now', lambda db: now)
    monkeypatch.setattr(worker, 'locked_valid_job', lambda db, jid, tok: job)
    monkeypatch.setattr(worker, '_collect_due_football_batch_ids', lambda db, ts, excl, ext: [ext])
    monkeypatch.setattr(worker, 'fetch_game', lambda *a, **kw: (_ for _ in ()).throw(SourceError('provider_error_requests')))
    monkeypatch.setattr(worker, 'fetch_espn_football_result', lambda *a, **kw: espn_payload)

    settings = S(api_football_key=S(get_secret_value=lambda: 'exhausted-key'), api_football_keys=None, balldontlie_key=None)
    payload = worker.fetch_work(None, job_id, token, settings, None)
    assert payload.provider == 'espn_football'

    assert worker.apply_work(None, job_id, token, payload=payload)
    assert game.status == 'finished'
    assert (game.home_score, game.away_score) == (2, 1)
    assert game.provider_status == 'FT'
    assert watch.state == 'completed'
    assert job.status == 'done'

    # If ESPN returns None, fetch_work re-raises provider_error_requests so job defers cleanly.
    sports_sources.clear_api_football_key_cooldowns()
    job.status = 'leased'
    job.lease_token = token
    watch.state = 'active'
    game.status = 'scheduled'
    game.home_score = game.away_score = None
    monkeypatch.setattr(worker, 'fetch_espn_football_result', lambda *a, **kw: None)
    with pytest.raises(SourceError, match='provider_error_requests'):
        worker.fetch_work(None, job_id, token, settings, None)

    # When key1 fails with quota and key2 fails with provider_error_access, ESPN fallback still activates.
    sports_sources.clear_api_football_key_cooldowns()
    multi_settings = S(
        api_football_key=S(get_secret_value=lambda: 'exhausted-key'),
        api_football_keys=S(get_secret_value=lambda: 'bad-access-key'),
        balldontlie_key=None,
    )

    def fetch_by_key(provider, key, ext_id, client):
        if key == 'exhausted-key':
            raise SourceError('provider_error_requests')
        raise SourceError('provider_error_access')

    monkeypatch.setattr(worker, 'fetch_game', fetch_by_key)
    monkeypatch.setattr(worker, 'fetch_espn_football_result', lambda *a, **kw: espn_payload)
    payload2 = worker.fetch_work(None, job_id, token, multi_settings, None)
    assert payload2.provider == 'espn_football'
    sports_sources.clear_api_football_key_cooldowns()
