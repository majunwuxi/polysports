"""快速组合接口的单元测试（使用模拟市场数据，不连接真实网络或外部交易）。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy.dialects import postgresql

from backend import market_api
from backend.sports_sources import SourceError


def _make_team(sport: str, name: str, name_zh: str | None = None):
    return SimpleNamespace(
        id=uuid.uuid4(),
        sport=sport,
        source_name=name,
        name_zh=name_zh,
        translation_status='verified' if name_zh else 'missing',
        logo_url=None,
    )


def _make_game(
    *,
    sport: str,
    external_id: str,
    starts_at: datetime,
    home: SimpleNamespace,
    away: SimpleNamespace,
    league: SimpleNamespace | None = None,
):
    return SimpleNamespace(
        id=uuid.uuid4(),
        provider='polymarket',
        external_id=external_id,
        sport=sport,
        starts_at=starts_at,
        status='scheduled',
        provider_status='scheduled',
        home_team_id=home.id,
        away_team_id=away.id,
        home_score=None,
        away_score=None,
        league_id=league.id if league else None,
        last_synced_at=starts_at - timedelta(hours=1),
        market_available=True,
    )


def _request():
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(engine=object(), market_client=object())),
        state=SimpleNamespace(request_id='req-quick-combo'),
    )


def test_quick_combo_rejects_invalid_and_oversized_windows():
    req = _request()
    start = datetime(2026, 12, 8, 1, 0, tzinfo=UTC)

    # 缺少时区
    naive = datetime(2026, 12, 8, 2, 0)
    resp_naive = market_api.quick_combo_games(req, sport='football', start=naive, end=start + timedelta(hours=2))
    assert resp_naive.status_code == 422

    # 结束时间不晚于开始时间
    resp_reversed = market_api.quick_combo_games(req, sport='football', start=start, end=start)
    assert resp_reversed.status_code == 422

    # 超过 48 小时
    resp_too_long = market_api.quick_combo_games(
        req, sport='football', start=start, end=start + timedelta(hours=48, minutes=1)
    )
    assert resp_too_long.status_code == 422


def test_quick_combo_filters_markets_hides_empty_games_and_applies_football_display(monkeypatch):
    t0 = datetime(2026, 12, 8, 1, 0, tzinfo=UTC)
    league = SimpleNamespace(id=uuid.uuid4(), name='英超', name_zh='英超', logo_url=None)
    home1, away1 = _make_team('football', 'Arsenal', '阿森纳'), _make_team('football', 'Chelsea', '切尔西')
    home2, away2 = _make_team('football', 'Liverpool', '利物浦'), _make_team('football', 'Everton', '埃弗顿')
    home3, away3 = _make_team('football', 'Man City', '曼城'), _make_team('football', 'Spurs', '热刺')

    g1 = _make_game(sport='football', external_id='101', starts_at=t0 + timedelta(minutes=10), home=home1, away=away1, league=league)
    g2 = _make_game(sport='football', external_id='102', starts_at=t0 + timedelta(minutes=30), home=home2, away=away2, league=league)
    g3 = _make_game(sport='football', external_id='103', starts_at=t0 + timedelta(minutes=50), home=home3, away=away3, league=league)

    seen_queries = []

    class SessionMock:
        def __init__(self, engine):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, model, ident):
            if model is market_api.FootballDisplaySettings and ident == 1:
                return SimpleNamespace(competition_ids=['306'])
            return None

        def scalars(self, query):
            seen_queries.append(query)
            return [g1, g2, g3]

        def execute(self, *args, **kwargs):
            return SimpleNamespace(all=lambda: [])

    monkeypatch.setattr(market_api, 'Session', SessionMock)
    monkeypatch.setattr(
        market_api,
        'game_prefetch',
        lambda db, rows: (
            {
                home1.id: home1,
                away1.id: away1,
                home2.id: home2,
                away2.id: away2,
                home3.id: home3,
                away3.id: away3,
            },
            {league.id: league},
        ),
    )

    def fake_fetch_live_markets(client, *, source_id, sport, starts_at, home, away):
        if source_id == '101':
            return {
                'match_status': 'source_identity',
                'observed_at': t0.isoformat(),
                'events': [
                    {
                        'id': 'ev-1',
                        'title': 'Arsenal vs Chelsea',
                        'slug': 'arsenal-chelsea',
                        'markets': [
                            {
                                'id': 'm-ml',
                                'type': 'moneyline',
                                'closed': False,
                                'accepting_orders': True,
                                'group': '主胜',
                                'question': 'Arsenal win?',
                                'outcomes': [{'label': 'Yes', 'price': '0.55'}],
                            },
                            {
                                'id': 'm-spread',
                                'type': 'spreads',
                                'closed': False,
                                'accepting_orders': True,
                                'group': '-1.5',
                                'question': 'Spread',
                                'outcomes': [{'label': 'Yes', 'price': '0.4'}],
                            },
                            {
                                'id': 'm-unsupported',
                                'type': 'points',
                                'closed': False,
                                'accepting_orders': True,
                                'group': 'Player Points',
                                'question': 'Player Points',
                                'outcomes': [{'label': 'Over', 'price': '0.5'}],
                            },
                            {
                                'id': 'm-closed',
                                'type': 'totals',
                                'closed': True,
                                'accepting_orders': True,
                                'group': 'O/U 2.5',
                                'question': 'O/U 2.5',
                                'outcomes': [{'label': 'Over', 'price': '0.5'}],
                            },
                            {
                                'id': 'm-paused',
                                'type': 'totals',
                                'closed': False,
                                'accepting_orders': False,
                                'group': 'O/U 3.5',
                                'question': 'O/U 3.5',
                                'outcomes': [{'label': 'Over', 'price': '0.3'}],
                            },
                            {
                                'id': 'm-tot',
                                'type': 'totals',
                                'closed': False,
                                'accepting_orders': True,
                                'group': 'O/U 2.5',
                                'question': 'O/U 2.5',
                                'outcomes': [{'label': 'Over', 'price': '0.52'}, {'label': 'Under', 'price': '0.48'}],
                            },
                        ],
                    }
                ],
            }
        if source_id == '102':
            # 无可用盘口（只有不支持的类型 points 或已停单）→ 应隐藏整场比赛
            return {
                'match_status': 'source_identity',
                'observed_at': t0.isoformat(),
                'events': [
                    {
                        'id': 'ev-2',
                        'title': 'Liverpool vs Everton',
                        'slug': 'liv-eve',
                        'markets': [
                            {
                                'id': 'm-2-points',
                                'type': 'points',
                                'closed': False,
                                'accepting_orders': True,
                                'outcomes': [{'label': 'Yes', 'price': '0.5'}],
                            },
                            {
                                'id': 'm-2-off',
                                'type': 'moneyline',
                                'closed': False,
                                'accepting_orders': False,
                                'outcomes': [{'label': 'Yes', 'price': '0.6'}],
                            },
                        ],
                    }
                ],
            }
        # source_id == '103' 拉取失败 → 跳过并计入 failed_count
        raise SourceError('timeout')

    import backend.live_markets as live_markets

    monkeypatch.setattr(live_markets, 'fetch_live_markets', fake_fetch_live_markets)

    resp = market_api.quick_combo_games(_request(), sport='football', start=t0, end=t0 + timedelta(minutes=80))
    data = resp['data']

    # 验证 SQL 条件包含 polymarket、market_available、足球联赛过滤及时间升序
    sql = str(seen_queries[0].compile(dialect=postgresql.dialect()))
    assert 'games.provider =' in sql
    assert 'games.market_available IS true' in sql
    assert 'games.starts_at >=' in sql
    assert 'games.starts_at <=' in sql
    assert 'games.league_id IN' in sql
    assert 'ORDER BY games.starts_at, games.id' in sql

    # 仅返回 g1，且只保留 moneyline、spreads 与 totals 的开放可接单盘口
    assert data['failed_count'] == 1
    assert len(data['items']) == 1
    item = data['items'][0]
    assert item['id'] == str(g1.id)
    assert [m['id'] for m in item['events'][0]['markets']] == ['m-ml', 'm-spread', 'm-tot']
    assert all(
        outcome['has_filled_order'] is False
        for market in item['events'][0]['markets']
        for outcome in market['outcomes']
    )


def test_quick_combo_nba_preserves_ascending_order_and_excludes_candidate_match(monkeypatch):
    t0 = datetime(2026, 12, 8, 2, 0, tzinfo=UTC)
    h1, a1 = _make_team('nba', 'Lakers', '湖人'), _make_team('nba', 'Celtics', '凯尔特人')
    h2, a2 = _make_team('nba', 'Warriors', '勇士'), _make_team('nba', 'Suns', '太阳')
    g1 = _make_game(sport='nba', external_id='201', starts_at=t0 + timedelta(minutes=15), home=h1, away=a1)
    g2 = _make_game(sport='nba', external_id='202', starts_at=t0 + timedelta(minutes=45), home=h2, away=a2)

    class SessionMock:
        def __init__(self, engine):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def scalars(self, query):
            return [g1, g2]

        def execute(self, *args, **kwargs):
            return SimpleNamespace(all=lambda: [])

    monkeypatch.setattr(market_api, 'Session', SessionMock)
    monkeypatch.setattr(
        market_api,
        'game_prefetch',
        lambda db, rows: ({h1.id: h1, a1.id: a1, h2.id: h2, a2.id: a2}, {}),
    )

    def fake_fetch_live_markets(client, *, source_id, sport, starts_at, home, away):
        if source_id == '201':
            return {
                'match_status': 'candidate',
                'observed_at': t0.isoformat(),
                'events': [
                    {
                        'id': 'ev-nba-1',
                        'markets': [
                            {
                                'id': 'm-nba-1',
                                'type': 'moneyline',
                                'closed': False,
                                'accepting_orders': True,
                                'outcomes': [{'label': 'Lakers', 'price': '0.5'}],
                            }
                        ],
                    }
                ],
            }
        return {
            'match_status': 'source_identity',
            'observed_at': t0.isoformat(),
            'events': [
                {
                    'id': 'ev-nba-2',
                    'markets': [
                        {
                            'id': 'm-nba-2',
                            'type': 'totals',
                            'closed': False,
                            'accepting_orders': True,
                            'outcomes': [{'label': 'Over', 'price': '0.49'}],
                        }
                    ],
                }
            ],
        }

    import backend.live_markets as live_markets

    monkeypatch.setattr(live_markets, 'fetch_live_markets', fake_fetch_live_markets)

    resp = market_api.quick_combo_games(_request(), sport='nba', start=t0, end=t0 + timedelta(minutes=80))
    data = resp['data']
    assert data['failed_count'] == 0
    assert [item['id'] for item in data['items']] == [str(g2.id)]


def test_filled_outcome_keys_compiles_all_four_postgresql_queries():
    executed = []
    cond = '0x' + 'ab' * 32

    class DbMock:
        def execute(self, stmt, params=None):
            executed.append((stmt, params))
            sql = str(stmt.compile(dialect=postgresql.dialect()))
            if 'FROM trade_intents' in sql and 'JOIN market_outcomes' in sql:
                return SimpleNamespace(all=lambda: [('m-1', cond, 0, '1001')])
            if 'FROM combo_legs' in sql:
                return SimpleNamespace(all=lambda: [('m-2', cond, 1, '1002')])
            if 'trade_intents.external_asset_id' in sql:
                return SimpleNamespace(all=lambda: [('1003',)])
            if 'wallet_combo_activity' in sql:
                return SimpleNamespace(all=lambda: [(cond, 2)])
            raise AssertionError(f'Unexpected query: {sql}')

    by_gamma, by_cond, by_asset = market_api._filled_outcome_keys(
        DbMock(),
        game_ids=[uuid.uuid4()],
        source_ids=['101'],
        condition_ids=[cond],
        asset_ids=['1003'],
    )
    assert len(executed) == 4
    wallet_sql, wallet_params = executed[3]
    assert 'CAST(:source_ids AS text[])' in str(wallet_sql)
    assert 'CAST(:condition_ids AS text[])' in str(wallet_sql)
    assert wallet_params == {'source_ids': ['101'], 'condition_ids': [cond]}
    assert by_gamma == {('m-1', 0), ('m-2', 1)}
    assert by_cond == {(cond, 0), (cond, 1), (cond, 2)}
    assert by_asset == {'1001', '1002', '1003'}


def test_quick_combo_annotates_filled_outcomes_and_does_not_mutate_live_payload(monkeypatch):
    t0 = datetime(2026, 12, 8, 1, 0, tzinfo=UTC)
    home, away = _make_team('football', 'Arsenal', '阿森纳'), _make_team('football', 'Chelsea', '切尔西')
    game = _make_game(sport='football', external_id='101', starts_at=t0 + timedelta(minutes=10), home=home, away=away)
    cond1 = '0x' + '11' * 32
    cond2 = '0x' + '22' * 32
    cond3 = '0x' + '33' * 32

    class SessionMock:
        def __init__(self, engine):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, model, ident):
            return None

        def scalars(self, query):
            return [game]

    monkeypatch.setattr(market_api, 'Session', SessionMock)
    monkeypatch.setattr(market_api, 'game_prefetch', lambda db, rows: ({home.id: home, away.id: away}, {}))

    raw_live = {
        'match_status': 'source_identity',
        'observed_at': t0.isoformat(),
        'events': [
            {
                'id': 'ev-1',
                'title': 'Arsenal vs Chelsea',
                'slug': 'arsenal-chelsea',
                'markets': [
                    {
                        'id': 'm-1',
                        'type': 'moneyline',
                        'closed': False,
                        'accepting_orders': True,
                        'condition_id': cond1,
                        'asset_ids': ['111', '112'],
                        'outcomes': [{'label': 'Yes', 'price': '0.55'}, {'label': 'No', 'price': '0.45'}],
                    },
                    {
                        'id': 'm-2',
                        'type': 'totals',
                        'closed': False,
                        'accepting_orders': True,
                        'condition_id': cond2,
                        'asset_ids': ['211', '212'],
                        'outcomes': [{'label': 'Over', 'price': '0.50'}, {'label': 'Under', 'price': '0.50'}],
                    },
                    {
                        'id': 'm-3',
                        'type': 'totals',
                        'closed': False,
                        'accepting_orders': True,
                        'condition_id': cond3,
                        'asset_ids': ['311', '312'],
                        'outcomes': [{'label': 'Over', 'price': '0.30'}, {'label': 'Under', 'price': '0.70'}],
                    },
                ],
            }
        ],
    }

    import backend.live_markets as live_markets

    monkeypatch.setattr(live_markets, 'fetch_live_markets', lambda *args, **kwargs: raw_live)
    monkeypatch.setattr(
        market_api,
        '_filled_outcome_keys',
        lambda db, **kwargs: (
            {('m-1', 0)},
            {(cond2, 1)},
            {'311'},
        ),
    )

    resp = market_api.quick_combo_games(_request(), sport='football', start=t0, end=t0 + timedelta(minutes=80))
    markets = resp['data']['items'][0]['events'][0]['markets']

    assert [o['has_filled_order'] for o in markets[0]['outcomes']] == [True, False]
    assert [o['has_filled_order'] for o in markets[1]['outcomes']] == [False, True]
    assert [o['has_filled_order'] for o in markets[2]['outcomes']] == [True, False]
    for market in markets:
        assert 'asset_ids' not in market
    # 确认没有原地污染缓存中的 raw_live 字典
    for raw_market in raw_live['events'][0]['markets']:
        assert 'asset_ids' in raw_market
        for raw_outcome in raw_market['outcomes']:
            assert 'has_filled_order' not in raw_outcome


def test_quick_combo_includes_nba_game_with_only_spreads_market(monkeypatch):
    t0 = datetime(2026, 12, 8, 2, 0, tzinfo=UTC)
    home, away = _make_team('nba', 'Warriors', '金州勇士'), _make_team('nba', 'Pacers', '印第安纳步行者')
    game = _make_game(sport='nba', external_id='301', starts_at=t0 + timedelta(minutes=20), home=home, away=away)

    class SessionMock:
        def __init__(self, engine):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def scalars(self, query):
            return [game]

        def execute(self, *args, **kwargs):
            return SimpleNamespace(all=lambda: [])

    monkeypatch.setattr(market_api, 'Session', SessionMock)
    monkeypatch.setattr(market_api, 'game_prefetch', lambda db, rows: ({home.id: home, away.id: away}, {}))

    import backend.live_markets as live_markets

    monkeypatch.setattr(
        live_markets,
        'fetch_live_markets',
        lambda *args, **kwargs: {
            'match_status': 'source_identity',
            'observed_at': t0.isoformat(),
            'events': [
                {
                    'id': 'ev-nba-spread',
                    'title': 'Warriors vs. Pacers',
                    'slug': 'warriors-pacers',
                    'markets': [
                        {
                            'id': 'm-nba-spread',
                            'type': 'spreads',
                            'closed': False,
                            'accepting_orders': True,
                            'group': 'Spread: Warriors (-1.5)',
                            'question': 'Spread: Warriors (-1.5)',
                            'outcomes': [
                                {'label': 'Warriors -1.5', 'price': '0.52'},
                                {'label': 'Pacers +1.5', 'price': '0.48'},
                            ],
                        }
                    ],
                }
            ],
        },
    )

    resp = market_api.quick_combo_games(_request(), sport='nba', start=t0, end=t0 + timedelta(minutes=80))
    data = resp['data']
    assert data['failed_count'] == 0
    assert len(data['items']) == 1
    assert [m['id'] for m in data['items'][0]['events'][0]['markets']] == ['m-nba-spread']
