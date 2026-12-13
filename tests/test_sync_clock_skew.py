from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import backend.external_order_sync as external_order_sync
import backend.wallet_combo_activity as wallet_combo_activity


class _NestedCtx:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _ExecuteResult:
    def __init__(self, row=None):
        self._row = row

    def one_or_none(self):
        return self._row


class _ScalarsResult:
    def __init__(self, items):
        self._items = items

    def all(self):
        return list(self._items)


class _FakeComboSession:
    def __init__(self, state):
        self.state = state

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def begin(self):
        return self

    def scalar(self, query, params=None):
        sql = str(query)
        if 'pg_try_advisory_xact_lock' in sql:
            return True
        if 'SELECT succeeded_at FROM wallet_combo_sync' in sql:
            return self.state['last_succeeded_at']
        raise AssertionError(f'Unexpected scalar query: {sql}')

    def execute(self, query, params=None):
        sql = str(query)
        if 'INSERT INTO wallet_combo_sync' in sql:
            self.state['written'].append(params)
            self.state['last_succeeded_at'] = params['now']
            return _ExecuteResult()
        raise AssertionError(f'Unexpected execute query: {sql}')


class _FakeExternalSession:
    def __init__(self, state):
        self.state = state

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def begin(self):
        return self

    def begin_nested(self):
        return _NestedCtx()

    def scalar(self, query, params=None):
        sql = str(query)
        if 'pg_try_advisory_xact_lock' in sql:
            return True
        raise AssertionError(f'Unexpected scalar query: {sql}')

    def scalars(self, query):
        return _ScalarsResult([])

    def execute(self, query, params=None):
        sql = str(query)
        if 'SELECT attempted_at, succeeded_at FROM external_order_sync' in sql:
            return _ExecuteResult(self.state['previous'])
        if 'INSERT INTO external_order_sync' in sql:
            self.state['written'].append((sql, params))
            self.state['previous'] = SimpleNamespace(
                attempted_at=params['now'],
                succeeded_at=params['success'],
            )
            return _ExecuteResult()
        raise AssertionError(f'Unexpected execute query: {sql}')


class _FakeGateway:
    def __init__(self, settings, wallet):
        self.wallet = wallet

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _patch_combo(monkeypatch, now, last_succeeded_at):
    state = {'last_succeeded_at': last_succeeded_at, 'written': []}
    windows = []

    monkeypatch.setattr(wallet_combo_activity, 'Session', lambda engine: _FakeComboSession(state))
    monkeypatch.setattr(wallet_combo_activity, 'db_now', lambda db: now)

    def fake_fetch(client, wallet, start, end):
        windows.append((wallet, start, end))
        return []

    monkeypatch.setattr(wallet_combo_activity, '_fetch_wallet_combo_records', fake_fetch)
    return state, windows


def test_sync_wallet_recovers_from_future_timestamp(monkeypatch):
    now = datetime(2026, 12, 13, 4, 5, 0, tzinfo=UTC)
    state, windows = _patch_combo(monkeypatch, now, now + timedelta(hours=3))
    db = _FakeComboSession(state)

    wallet_combo_activity.sync_wallet(db, object(), '0xabc')

    assert windows == [('0xabc', now - timedelta(hours=8), now)]
    assert state['written'] == [{'wallet': '0xabc', 'now': now}]


def test_sync_wallet_throttles_recent_sync(monkeypatch):
    now = datetime(2026, 12, 13, 4, 5, 0, tzinfo=UTC)
    state, windows = _patch_combo(monkeypatch, now, now - timedelta(seconds=30))
    db = _FakeComboSession(state)

    wallet_combo_activity.sync_wallet(db, object(), '0xabc')

    assert windows == []
    assert state['written'] == []


def test_sync_wallet_combos_recovers_from_future_timestamp(monkeypatch):
    now = datetime(2026, 12, 13, 4, 5, 0, tzinfo=UTC)
    state, windows = _patch_combo(monkeypatch, now, now + timedelta(hours=3))
    settings = SimpleNamespace(wallets=[SimpleNamespace(wallet_address='0xAbC')])

    wallet_combo_activity.sync_wallet_combos(object(), settings, client=object())

    assert windows == [('0xabc', now - timedelta(hours=8), now)]
    assert state['written'] == [{'wallet': '0xabc', 'now': now}]


def test_sync_wallet_combos_throttles_recent_sync(monkeypatch):
    now = datetime(2026, 12, 13, 4, 5, 0, tzinfo=UTC)
    state, windows = _patch_combo(monkeypatch, now, now - timedelta(seconds=30))
    settings = SimpleNamespace(wallets=[SimpleNamespace(wallet_address='0xAbC')])

    wallet_combo_activity.sync_wallet_combos(object(), settings, client=object())

    assert windows == []
    assert state['written'] == []


def test_external_order_sync_recovers_from_future_timestamp(monkeypatch):
    now = datetime(2026, 12, 13, 4, 5, 0, tzinfo=UTC)
    future = now + timedelta(hours=3)
    state = {'previous': SimpleNamespace(attempted_at=future, succeeded_at=future), 'written': []}
    windows = []

    monkeypatch.setattr(external_order_sync, 'Session', lambda engine: _FakeExternalSession(state))
    monkeypatch.setattr(external_order_sync, 'db_now', lambda db: now)
    monkeypatch.setattr(
        external_order_sync,
        'discover_open',
        lambda gw, start, end, counts: windows.append(('open', start, end)) or {},
    )
    monkeypatch.setattr(
        external_order_sync,
        'discover_history',
        lambda gw, addr, start, end, tracked, orders, counts: windows.append(('history', start, end)),
    )

    wallet = SimpleNamespace(
        wallet_address='0xffea2d11f6652c631d936970d18d33b2acbd2298',
        credential_ref='cred-1',
    )
    settings = SimpleNamespace(wallets=[wallet])

    external_order_sync.sync_external_orders(object(), settings, gateway_cls=_FakeGateway)

    assert windows == [
        ('open', now - timedelta(hours=8), now),
        ('history', now - timedelta(hours=8), now),
    ]
    assert len(state['written']) == 1
    sql, params = state['written'][0]
    assert 'external_order_sync.succeeded_at > excluded.attempted_at' in sql
    assert params['now'] == now
    assert params['success'] == now
    assert params['error'] is None


def test_external_order_sync_throttles_recent_attempt(monkeypatch):
    now = datetime(2026, 12, 13, 4, 5, 0, tzinfo=UTC)
    recent = now - timedelta(seconds=30)
    state = {'previous': SimpleNamespace(attempted_at=recent, succeeded_at=recent), 'written': []}
    windows = []

    monkeypatch.setattr(external_order_sync, 'Session', lambda engine: _FakeExternalSession(state))
    monkeypatch.setattr(external_order_sync, 'db_now', lambda db: now)
    monkeypatch.setattr(
        external_order_sync,
        'discover_open',
        lambda gw, start, end, counts: windows.append(('open', start, end)) or {},
    )

    wallet = SimpleNamespace(
        wallet_address='0xffea2d11f6652c631d936970d18d33b2acbd2298',
        credential_ref='cred-1',
    )
    settings = SimpleNamespace(wallets=[wallet])

    external_order_sync.sync_external_orders(object(), settings, gateway_cls=_FakeGateway)

    assert windows == []
    assert state['written'] == []
