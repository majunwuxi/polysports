import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

import backend.sports_api as sports_api


def test_wallet_combo_filled_game_ids_skips_empty_inputs():
    class _FailSession:
        def scalars(self, *args, **kwargs):
            raise AssertionError('Should not query DB when ids or wallets are empty')

    assert sports_api._wallet_combo_filled_game_ids(_FailSession(), [], ['0xabc']) == set()
    assert sports_api._wallet_combo_filled_game_ids(_FailSession(), [uuid.uuid4()], []) == set()


def test_wallet_combo_filled_game_ids_queries_expected_sql():
    g1 = uuid.uuid4()
    g2 = uuid.uuid4()
    captured = []

    class _Session:
        def scalars(self, stmt, params):
            captured.append((str(stmt), params))
            return [g1]

    result = sports_api._wallet_combo_filled_game_ids(_Session(), [g1, g2], ['0xabc'])

    assert result == {g1}
    assert len(captured) == 1
    sql, params = captured[0]
    assert 'wallet_combo_activity' in sql
    assert "l.state = 'confirmed'" in sql
    assert "g.provider = 'polymarket' AND g.external_id = leg->>'game'" in sql
    assert params == {'ids': [g1, g2], 'wallets': ['0xabc']}


def test_games_endpoint_marks_wallet_combo_game_has_matched_order(monkeypatch):
    g_wallet_combo = uuid.uuid4()
    g_plain = uuid.uuid4()
    items = [
        SimpleNamespace(id=g_wallet_combo, starts_at=datetime(2026, 12, 13, 3, 0, tzinfo=UTC)),
        SimpleNamespace(id=g_plain, starts_at=datetime(2026, 12, 13, 4, 0, tzinfo=UTC)),
    ]

    class _ExecResult:
        def all(self):
            return []

    class _FakeSession:
        def __init__(self, engine):
            self.call_idx = 0

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def scalars(self, query, params=None):
            self.call_idx += 1
            if self.call_idx == 1:
                return items
            return []

        def execute(self, query):
            return _ExecResult()

    seen_wallets = []

    def fake_wallet_combo_ids(db, ids, wallets):
        seen_wallets.append((ids, wallets))
        return {g_wallet_combo}

    monkeypatch.setattr(sports_api, 'Session', _FakeSession)
    monkeypatch.setattr(sports_api, '_wallet_combo_filled_game_ids', fake_wallet_combo_ids)
    monkeypatch.setattr(sports_api, 'result_detected_at', lambda db, ids: {})
    monkeypatch.setattr(sports_api, 'result_check_at', lambda db, ids: {})
    monkeypatch.setattr(sports_api, 'game_prefetch', lambda db, rows: {})
    monkeypatch.setattr(sports_api, 'game_data', lambda db, item, related=None: {'id': str(item.id)})

    app = FastAPI()

    @app.middleware('http')
    async def add_request_id(request: Request, call_next):
        request.state.request_id = 'test-req'
        return await call_next(request)

    app.state.engine = object()
    app.state.settings = SimpleNamespace(
        wallets=[SimpleNamespace(wallet_address='0xFFEA2D11F6652C631D936970D18D33B2ACBD2298')]
    )
    app.include_router(sports_api.router)

    client = TestClient(app)
    res = client.get('/api/v1/games?sport=nba')
    assert res.status_code == 200
    body = res.json()['data']['items']
    assert body == [
        {
            'id': str(g_wallet_combo),
            'result_binding_state': None,
            'has_matched_order': True,
            'result_detected_at': None,
            'result_check_at': None,
        },
        {
            'id': str(g_plain),
            'result_binding_state': None,
            'has_matched_order': False,
            'result_detected_at': None,
            'result_check_at': None,
        },
    ]
    assert seen_wallets == [([g_wallet_combo, g_plain], ['0xffea2d11f6652c631d936970d18d33b2acbd2298'])]
