import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as S

import httpx
import pytest

from backend import espn_football, result_binding, worker
from backend.sports_sources import SourceError


def _espn_scoreboard_json():
    return {
        'leagues': [{'name': 'Italian Serie A'}],
        'events': [
            {
                'id': '401874761',
                'date': '2026-12-13T17:00Z',
                'competitions': [
                    {
                        'date': '2026-12-13T17:00Z',
                        'status': {'type': {'name': 'STATUS_FULL_TIME'}},
                        'competitors': [
                            {
                                'homeAway': 'home',
                                'score': '1',
                                'team': {
                                    'id': '101',
                                    'displayName': 'Parma',
                                    'shortDisplayName': 'Parma',
                                    'name': 'Parma',
                                },
                            },
                            {
                                'homeAway': 'away',
                                'score': '0',
                                'team': {
                                    'id': '109',
                                    'displayName': 'Fiorentina',
                                    'shortDisplayName': 'Fiorentina',
                                    'name': 'Fiorentina',
                                },
                            },
                        ],
                    }
                ],
            }
        ],
    }


def test_find_espn_football_candidates_and_fetch_by_id():
    espn_football.clear_espn_scoreboard_cache()
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, json=_espn_scoreboard_json())

    starts = datetime(2026, 12, 13, 17, 0, tzinfo=UTC)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        candidates = espn_football.find_espn_football_candidates(
            client, starts, 'Parma Calcio 1913', 'ACF Fiorentina', league_external_id='101962'
        )
        assert len(candidates) == 1
        assert candidates[0].provider == 'espn_football'
        assert candidates[0].external_id == '401874761'
        assert candidates[0].league_name == 'Italian Serie A'

        # Subsequent lookup by ID hits the cached ita.1 scoreboard (still 1 HTTP call total).
        by_id = espn_football.fetch_espn_football_by_id(
            client, '401874761', starts, league_external_id='101962'
        )
        assert by_id.external_id == '401874761'
        assert (by_id.home_score, by_id.away_score) == (1, 0)
        assert by_id.status == 'finished' and by_id.provider_status == 'FT'
        assert len(calls) == 1

        with pytest.raises(SourceError, match='fixture_unavailable'):
            espn_football.fetch_espn_football_by_id(
                client, '999999999', starts, league_external_id='101962'
            )

    espn_football.clear_espn_scoreboard_cache()


@pytest.mark.parametrize('mode', ['missing_key', 'access_error', 'already_espn'])
def test_process_pending_binding_uses_espn_for_football(monkeypatch, mode):
    espn_football.clear_espn_scoreboard_cache()
    now = datetime(2026, 12, 13, 18, 0, tzinfo=UTC)
    req_id = uuid.uuid4()
    game_id = uuid.uuid4()
    league_id = uuid.uuid4()
    request = S(
        id=req_id,
        game_id=game_id,
        provider='espn_football' if mode == 'already_espn' else 'api_football',
        state='pending',
        fixture_id=None,
        candidates=[],
        last_error_code=None,
        created_at=now,
        next_attempt_at=now,
        updated_at=now,
    )
    game = S(
        id=game_id,
        sport='football',
        starts_at=datetime(2026, 12, 13, 17, 0, tzinfo=UTC),
        home_team_id='h',
        away_team_id='a',
        league_id=league_id,
    )
    home = S(id='h', source_name='Parma Calcio 1913', name_zh='帕尔马', translation_status='verified')
    away = S(id='a', source_name='ACF Fiorentina', name_zh='佛罗伦萨', translation_status='verified')
    league = S(id=league_id, external_id='101962')

    class _Db:
        def __init__(self, *args):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def begin(self):
            return nullcontext()

        def begin_nested(self):
            return nullcontext()

        def flush(self):
            return None

        def scalar(self, query):
            if 'result_binding_requests.fixture_id =' in str(query):
                return None
            return request

        def scalars(self, query):
            return iter([])

        def get(self, model, ident):
            return {game_id: game, 'h': home, 'a': away, league_id: league}.get(ident)

        def execute(self, *args, **kwargs):
            return None

    api_football_calls = []

    def fake_api_football(*args, **kwargs):
        api_football_calls.append(1)
        raise SourceError('provider_error_access')

    monkeypatch.setattr(result_binding, 'Session', _Db)
    monkeypatch.setattr(result_binding, 'db_now', lambda db: now)
    monkeypatch.setattr(result_binding, 'find_fixture_candidates', fake_api_football)

    if mode == 'missing_key':
        settings = S(api_football_key=None, api_football_keys=None, balldontlie_key=None)
    else:
        settings = S(
            api_football_key=S(get_secret_value=lambda: 'suspended-key'),
            api_football_keys=None,
            balldontlie_key=None,
        )

    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=_espn_scoreboard_json()))) as client:
        assert result_binding.process_pending_binding(None, settings, client)

    assert api_football_calls == []

    assert request.provider == 'espn_football'
    assert request.state == 'bound'
    assert request.fixture_id == '401874761'
    assert request.last_error_code is None
    assert request.candidates == [
        {
            'id': '401874761',
            'starts_at': '2026-12-13T17:00:00+00:00',
            'home': 'Parma',
            'away': 'Fiorentina',
            'league': 'Italian Serie A',
        }
    ]
    espn_football.clear_espn_scoreboard_cache()


def test_worker_polls_native_espn_football_binding_without_api_football(monkeypatch):
    espn_football.clear_espn_scoreboard_cache()
    now = datetime(2026, 12, 13, 19, 10, tzinfo=UTC)
    token = uuid.uuid4()
    job_id, watch_id, game_id, league_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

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
        external_id='90111254',
        sport='football',
        starts_at=datetime(2026, 12, 13, 17, 0, tzinfo=UTC),
        status='scheduled',
        provider_status='market_discovered',
        home_team_id='h',
        away_team_id='a',
        league_id=league_id,
        home_score=None,
        away_score=None,
        updated_at=now,
    )
    binding = S(game_id=game_id, state='bound', provider='espn_football', fixture_id='401874761')
    league = S(id=league_id, external_id='101962')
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
            return {job_id: job, watch_id: watch, game_id: game, league_id: league}.get(ident)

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

        def add(self, value):
            self.added.append(value)

    monkeypatch.setattr(worker, 'Session', _Db)
    monkeypatch.setattr(worker, 'db_now', lambda db: now)
    monkeypatch.setattr(worker, 'locked_valid_job', lambda db, jid, tok: job)
    monkeypatch.setattr(
        worker,
        'fetch_game',
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError('API-Football must not be called for espn_football')),
    )

    settings = S(api_football_key=None, api_football_keys=None, balldontlie_key=None)
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=_espn_scoreboard_json()))) as client:
        payload = worker.fetch_work(None, job_id, token, settings, client)

    assert payload.provider == 'espn_football'
    assert payload.external_id == '401874761'
    assert worker.apply_work(None, job_id, token, payload=payload)
    assert game.status == 'finished' and game.provider_status == 'FT'
    assert (game.home_score, game.away_score) == (1, 0)
    assert watch.state == 'completed'
    assert job.status == 'done'
    espn_football.clear_espn_scoreboard_cache()


def test_find_espn_football_candidates_early_utc_mls_checks_previous_day():
    espn_football.clear_espn_scoreboard_cache()
    queried_dates = []
    mls_event = {
        'leagues': [{'name': 'MLS'}],
        'events': [
            {
                'id': '401938809',
                'date': '2026-12-19T02:00Z',
                'competitions': [
                    {
                        'date': '2026-12-19T02:00Z',
                        'status': {'type': {'name': 'STATUS_SCHEDULED'}},
                        'competitors': [
                            {
                                'homeAway': 'home',
                                'team': {
                                    'id': '9727',
                                    'displayName': 'Vancouver Whitecaps',
                                    'shortDisplayName': 'Vancouver',
                                    'name': 'Vancouver Whitecaps',
                                },
                            },
                            {
                                'homeAway': 'away',
                                'team': {
                                    'id': '189',
                                    'displayName': 'New England Revolution',
                                    'shortDisplayName': 'New England',
                                    'name': 'New England Revolution',
                                },
                            },
                        ],
                    }
                ],
            }
        ],
    }

    def handler(request):
        day = request.url.params.get('dates')
        queried_dates.append(day)
        if day == '20261218':
            return httpx.Response(200, json=mls_event)
        return httpx.Response(200, json={'leagues': [{'name': 'MLS'}], 'events': []})

    starts = datetime(2026, 12, 19, 2, 0, tzinfo=UTC)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        candidates = espn_football.find_espn_football_candidates(
            client, starts, 'Vancouver Whitecaps FC', 'New England Revolution', league_external_id='100100'
        )
        assert queried_dates == ['20261218', '20261219']
        assert len(candidates) == 1
        assert candidates[0].external_id == '401938809'
        assert candidates[0].provider == 'espn_football'

        by_id = espn_football.fetch_espn_football_by_id(
            client, '401938809', starts, league_external_id='100100'
        )
        assert by_id.external_id == '401938809'
        assert len(queried_dates) == 2

    espn_football.clear_espn_scoreboard_cache()


def test_request_binding_uses_espn_for_football_and_balldontlie_for_nba(monkeypatch):
    inserted = []

    class _FakeInsert:
        def __init__(self, model):
            self.model = model
            self.vals = {}

        def values(self, **kwargs):
            self.vals = kwargs
            return self

        def on_conflict_do_nothing(self, **kwargs):
            return self

    games = {
        'f1': S(id='f1', provider='polymarket', sport='football'),
        'n1': S(id='n1', provider='polymarket', sport='nba'),
    }

    class _Db:
        def get(self, model, ident):
            return games.get(ident)

        def execute(self, stmt):
            inserted.append(stmt.vals)

    monkeypatch.setattr(result_binding, 'insert', _FakeInsert)
    monkeypatch.setattr(result_binding, 'watch_game', lambda db, gid: None)

    result_binding.request_binding_for_accepted_order(_Db(), 'f1')
    result_binding.request_binding_for_accepted_order(_Db(), 'n1')
    assert [row['provider'] for row in inserted] == ['espn_football', 'balldontlie']


def test_unique_football_espn_fixture_id_guards():
    starts = datetime(2026, 12, 19, 15, 0, tzinfo=UTC)
    match = S(provider='espn_football', external_id='401874761', starts_at=starts + timedelta(minutes=25))

    assert result_binding.unique_football_espn_fixture_id('football', starts, [match], {'matched_slug': 'ita.1'}) == '401874761'
    # Unmapped 'all' slug must stay in needs_review.
    assert result_binding.unique_football_espn_fixture_id('football', starts, [match], {'matched_slug': 'all'}) is None
    assert result_binding.unique_football_espn_fixture_id('football', starts, [match], {}) is None
    # Kickoff delta > 30 minutes must stay in needs_review.
    far_match = S(provider='espn_football', external_id='401874761', starts_at=starts + timedelta(minutes=45))
    assert result_binding.unique_football_espn_fixture_id('football', starts, [far_match], {'matched_slug': 'ita.1'}) is None
    # Multiple candidates must stay in needs_review.
    assert result_binding.unique_football_espn_fixture_id('football', starts, [match, match], {'matched_slug': 'ita.1'}) is None


def test_espn_club_affix_stripping_matches_safe_variants_and_blocks_conflicts():
    espn_football.clear_espn_scoreboard_cache()
    starts = datetime(2026, 12, 19, 15, 0, tzinfo=UTC)
    payload = {
        'leagues': [{'name': 'Test League'}],
        'events': [
            {
                'id': '900101',
                'date': '2026-12-19T15:00Z',
                'competitions': [{
                    'date': '2026-12-19T15:00Z',
                    'status': {'type': {'name': 'STATUS_SCHEDULED'}},
                    'competitors': [
                        {'homeAway': 'home', 'team': {'id': '1', 'displayName': 'Lugano', 'shortDisplayName': 'Lugano', 'name': 'Lugano'}},
                        {'homeAway': 'away', 'team': {'id': '2', 'displayName': 'Werder Bremen', 'shortDisplayName': 'Bremen', 'name': 'Werder Bremen'}},
                    ],
                }],
            },
            {
                'id': '900102',
                'date': '2026-12-19T15:00Z',
                'competitions': [{
                    'date': '2026-12-19T15:00Z',
                    'status': {'type': {'name': 'STATUS_SCHEDULED'}},
                    'competitors': [
                        {'homeAway': 'home', 'team': {'id': '3', 'displayName': 'Manchester City', 'shortDisplayName': 'Man City', 'name': 'Manchester City'}},
                        {'homeAway': 'away', 'team': {'id': '4', 'displayName': 'Atletico Madrid', 'shortDisplayName': 'Atletico', 'name': 'Atletico Madrid'}},
                    ],
                }],
            },
            {
                'id': '900103',
                'date': '2026-12-19T15:00Z',
                'competitions': [{
                    'date': '2026-12-19T15:00Z',
                    'status': {'type': {'name': 'STATUS_SCHEDULED'}},
                    'competitors': [
                        {'homeAway': 'home', 'team': {'id': '5', 'displayName': 'Rosario Central', 'shortDisplayName': 'Rosario', 'name': 'Rosario Central'}},
                        {'homeAway': 'away', 'team': {'id': '6', 'displayName': 'Gimnasia L.P.', 'shortDisplayName': 'Gimnasia LP', 'name': 'Gimnasia L.P.'}},
                    ],
                }],
            },
        ],
    }
    diag = {}
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=payload))) as client:
        ok = espn_football.find_espn_football_candidates(
            client, starts, 'FC Lugano 1908', 'SV Werder Bremen', league_external_id='1494', diagnostics=diag
        )
        assert [m.external_id for m in ok] == ['900101']
        assert diag == {'matched_slug': 'ger.1', 'match_mode': 'affix_stripped'}

        assert espn_football.find_espn_football_candidates(
            client, starts, 'Manchester United FC', 'Real Madrid CF', league_external_id='1494'
        ) == []
        assert espn_football.find_espn_football_candidates(
            client, starts, 'CA Rosario Central', 'CA Gimnasia y Esgrima de Mendoza', league_external_id='1494'
        ) == []
    espn_football.clear_espn_scoreboard_cache()


def test_wcq_competitions_map_to_espn_slugs():
    expected = {
        '102544': 'fifa.worldq.uefa',
        '102540': 'fifa.worldq.caf',
        '101680': 'fifa.worldq.afc',
        '101280': 'fifa.worldq.concacaf',
        '100787': 'fifa.worldq.conmebol',
        '104327': 'fifa.worldq.ofc',
    }
    for comp_id, slug in expected.items():
        assert espn_football.COMPETITION_TO_ESPN_SLUG.get(comp_id) == slug


def test_record_verified_binding_aliases(monkeypatch):
    upserted = []

    class _FakeInsert:
        def __init__(self, model):
            self.model = model
            self.vals = {}

        def values(self, **kwargs):
            self.vals = kwargs
            return self

        def on_conflict_do_update(self, **kwargs):
            return self

    entities = {
        'g-fb': S(id='g-fb', sport='football', home_team_id='h1', away_team_id='a1'),
        'g-nba': S(id='g-nba', sport='nba', home_team_id='h2', away_team_id='a2'),
        'h1': S(id='h1', source_name='Vancouver Whitecaps FC'),
        'a1': S(id='a1', source_name='New England Revolution'),
        'h2': S(id='h2', source_name='Lakers'),
        'a2': S(id='a2', source_name='Celtics'),
    }

    class _Db:
        def get(self, model, ident):
            return entities.get(ident)

        def execute(self, stmt):
            upserted.append(stmt.vals)

    monkeypatch.setattr(result_binding, 'insert', _FakeInsert)

    count = result_binding.record_verified_binding_aliases(
        _Db(), 'g-fb', {'home': 'Vancouver Whitecaps', 'away': 'New England Revolution'}
    )
    assert count == 1
    assert len(upserted) == 1
    assert upserted[0]['team_id'] == 'h1'
    assert upserted[0]['alias'] == 'Vancouver Whitecaps'
    assert upserted[0]['normalized_alias'] == 'vancouver whitecaps'
    assert upserted[0]['verified'] is True

    # NBA games are ignored.
    assert result_binding.record_verified_binding_aliases(_Db(), 'g-nba', {'home': 'Los Angeles Lakers', 'away': 'Boston Celtics'}) == 0
