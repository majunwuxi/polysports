"""服务器内存、连接池与后台限频优化的单元测试（不连接真实网络或外部数据库）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from backend import combo_catalog, database, market_api, team_directory, worker

BJ_TZ = timezone(timedelta(hours=8))


def test_make_engine_uses_compact_default_and_worker_pool_sizes(monkeypatch):
    captured = []

    def fake_create_engine(url, **kwargs):
        captured.append((url, kwargs))
        return object()

    monkeypatch.setattr(database, 'create_engine', fake_create_engine)
    settings = SimpleNamespace(database_url=SecretStr('postgresql+psycopg://user:pass@127.0.0.1:5432/db'))

    database.make_engine(settings)
    database.make_engine(settings, pool_size=2, max_overflow=2)

    assert captured[0][1]['pool_size'] == 3
    assert captured[0][1]['max_overflow'] == 5
    assert captured[1][1]['pool_size'] == 2
    assert captured[1][1]['max_overflow'] == 2


@pytest.mark.parametrize(
    'hour,minute,expected_quiet,expected_interval',
    [
        (23, 59, False, worker.EXTERNAL_SYNC_ACTIVE_SECONDS),
        (0, 0, True, worker.EXTERNAL_SYNC_QUIET_SECONDS),
        (4, 59, True, worker.EXTERNAL_SYNC_QUIET_SECONDS),
        (5, 0, False, worker.EXTERNAL_SYNC_ACTIVE_SECONDS),
        (13, 59, False, worker.EXTERNAL_SYNC_ACTIVE_SECONDS),
        (14, 0, True, worker.EXTERNAL_SYNC_QUIET_SECONDS),
        (18, 29, True, worker.EXTERNAL_SYNC_QUIET_SECONDS),
        (18, 30, False, worker.EXTERNAL_SYNC_ACTIVE_SECONDS),
    ],
)
def test_worker_quiet_hours_and_sync_interval(hour, minute, expected_quiet, expected_interval):
    bj_time = datetime(2026, 12, 8, hour, minute, tzinfo=BJ_TZ)
    utc_time = bj_time.astimezone(timezone.utc)
    assert worker.is_quiet_hours(utc_time) is expected_quiet
    assert worker.external_sync_interval(utc_time) == expected_interval


def test_wallet_summary_cache_hit_fresh_bypass_and_invalidation(monkeypatch):
    market_api.invalidate_wallet_summary_cache()
    calls = {'bal': 0, 'db': 0}

    class SessionMock:
        def __init__(self, engine):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def fake_unsettled(db):
        calls['db'] += 1
        return Decimal('15.5')

    def fake_balance(settings, wallet):
        calls['bal'] += 1
        return Decimal('100')

    monkeypatch.setattr(market_api, 'Session', SessionMock)
    monkeypatch.setattr(market_api, '_unsettled_stake_total', fake_unsettled)
    monkeypatch.setattr(market_api, '_wallet_collateral_balance', fake_balance)

    wallet = SimpleNamespace(
        label='w1',
        wallet_address='0x1111111111111111111111111111111111111111',
        signer_address='0x1111111111111111111111111111111111111111',
        wallet_type='DEPOSIT_WALLET',
        credential_ref='w1',
    )
    req = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(engine=object(), settings=SimpleNamespace(wallets=[wallet]))),
        state=SimpleNamespace(request_id='req-cache'),
    )

    first = market_api.wallets_summary(req)
    second = market_api.wallets_summary(req)
    assert first['data']['total_assets'] == '115.5'
    assert second['data']['total_assets'] == '115.5'
    assert calls == {'bal': 1, 'db': 1}

    # fresh=True 穿透缓存
    market_api.wallets_summary(req, fresh=True)
    assert calls == {'bal': 2, 'db': 2}

    # invalidate_wallet_summary_cache() 后再次触发重算
    market_api.invalidate_wallet_summary_cache()
    market_api.wallets_summary(req)
    assert calls == {'bal': 3, 'db': 3}


def test_team_directory_uses_slim_tuple_entries_and_close_public_client():
    dirs = team_directory._directories()
    sample = dirs['football']['manchester united']
    assert isinstance(sample, tuple) and len(sample) == 2
    assert sample[0] == '曼联'

    closed = {'ok': False}

    class DummyClient:
        def close(self):
            closed['ok'] = True

    combo_catalog._PUBLIC_CLIENT = DummyClient()
    combo_catalog._MARKET_CACHE['m1'] = (9999999999.0, object())
    combo_catalog.close_public_client()
    assert closed['ok'] is True
    assert combo_catalog._PUBLIC_CLIENT is None
    assert combo_catalog._MARKET_CACHE == {}
