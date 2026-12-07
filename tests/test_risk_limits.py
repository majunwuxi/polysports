from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from test_z_auth_integration import ORIGIN, log_in, pg  # noqa: F401

from backend.risk_limits import TZ_UTC8, check_buy_limit, effective_period_limit, period_window
from backend.trading_gateway import TradingError


@pytest.mark.parametrize(('balance', 'allowed'), [('100', '6'), ('10', '1'), ('0.5', '0.5')])
def test_percent_floor_is_capped_at_available_balance(balance, allowed):
    settings = SimpleNamespace(order_limit_percent=Decimal('6'), order_limit_floor_usd=Decimal('1'))
    check_buy_limit(settings, Decimal(allowed), balance)
    with pytest.raises(TradingError, match='超过单笔买入上限'):
        check_buy_limit(settings, Decimal(allowed) + Decimal('0.000001'), balance)


def test_enabled_limit_fails_closed_for_missing_balance():
    settings = SimpleNamespace(order_limit_percent=Decimal('6'), order_limit_floor_usd=Decimal('1'))
    with pytest.raises(TradingError, match='无法读取可用余额'):
        check_buy_limit(settings, Decimal('1'), None)


def test_period_window_splits_beijing_day_at_noon_and_midnight():
    # 北京时间 11:59:59 -> 归入 00:00~11:59 ('am')，重置点为当天 12:00
    t_am = datetime(2026, 11, 30, 11, 59, 59, tzinfo=TZ_UTC8)
    period, label, day, resets_at = period_window(t_am)
    assert (period, label, str(day)) == ('am', '00:00~11:59', '2026-11-30')
    assert resets_at == datetime(2026, 11, 30, 12, 0, 0, tzinfo=TZ_UTC8)

    # 北京时间 12:00:00 -> 归入 12:00~23:59 ('pm')，重置点为次日 00:00
    t_pm = datetime(2026, 11, 30, 12, 0, 0, tzinfo=TZ_UTC8)
    period2, label2, day2, resets_at2 = period_window(t_pm)
    assert (period2, label2, str(day2)) == ('pm', '12:00~23:59', '2026-11-30')
    assert resets_at2 == datetime(2026, 12, 1, 0, 0, 0, tzinfo=TZ_UTC8)

    # UTC 时间自动换算为北京时间（UTC 03:30 = 北京时间 11:30 -> 'am'；UTC 04:00 = 北京时间 12:00 -> 'pm'）
    assert period_window(datetime(2026, 11, 30, 3, 30, tzinfo=UTC))[0] == 'am'
    assert period_window(datetime(2026, 11, 30, 4, 0, tzinfo=UTC))[0] == 'pm'


def test_effective_period_limit_supports_independent_am_and_pm_caps():
    split = SimpleNamespace(
        order_limit_percent=Decimal('6'),
        order_limit_floor_usd=Decimal('1'),
        max_morning_usd=Decimal('15'),
        max_afternoon_usd=Decimal('40'),
        max_daily_usd=None,
    )
    assert effective_period_limit(split, 'am') == Decimal('15')
    assert effective_period_limit(split, 'pm') == Decimal('40')

    # 单时段启用、另一时段留空关闭
    only_pm = SimpleNamespace(
        order_limit_percent=None,
        order_limit_floor_usd=Decimal('1'),
        max_morning_usd=None,
        max_afternoon_usd=Decimal('30'),
        max_daily_usd=None,
    )
    from backend.models import TradeLimitSettingsRow

    row = TradeLimitSettingsRow(
        id=1,
        order_limit_percent=None,
        order_limit_floor_usd=Decimal('1'),
        max_morning_usd=only_pm.max_morning_usd,
        max_afternoon_usd=only_pm.max_afternoon_usd,
        max_daily_usd=None,
    )
    assert effective_period_limit(row, 'am') is None
    assert effective_period_limit(row, 'pm') == Decimal('30')

    legacy_row = TradeLimitSettingsRow(
        id=1,
        order_limit_percent=None,
        order_limit_floor_usd=Decimal('1'),
        max_morning_usd=None,
        max_afternoon_usd=None,
        max_daily_usd=Decimal('50'),
    )
    assert effective_period_limit(legacy_row, 'am') == Decimal('50')
    assert effective_period_limit(legacy_row, 'pm') == Decimal('50')


def test_single_and_combo_reservations_share_atomic_wallet_budget(pg):  # noqa: F811
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from uuid import uuid4

    from sqlalchemy.orm import Session

    from backend.risk_limits import limit_snapshot, release_buy_budget, reserve_buy_budget

    wallet = uuid4()
    orders = [uuid4(), uuid4()]
    settings = SimpleNamespace(
        order_limit_percent=None, order_limit_floor_usd=Decimal('1'), max_daily_usd=Decimal('10')
    )
    start = Barrier(2)

    def reserve(order):
        start.wait(timeout=5)
        try:
            with Session(pg) as db, db.begin():
                reserve_buy_budget(db, settings, wallet, order, Decimal('6'), None)
        except TradingError as exc:
            return exc.code
        return 'reserved'

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(reserve, orders)) == ['daily_limit_exceeded', 'reserved']
        with Session(pg) as db:
            assert limit_snapshot(db, settings, wallet)['remaining_daily_usd'] == Decimal('4')
    finally:
        with Session(pg) as db, db.begin():
            for order in orders:
                release_buy_budget(db, order)


def test_admin_can_update_trade_limits_without_restart(pg):  # noqa: F811
    from fastapi.testclient import TestClient

    from backend.main import create_app

    with TestClient(create_app(), base_url=ORIGIN) as client:
        login = log_in(client)
        assert login.status_code == 200
        csrf = login.json()['data']['csrf_token']
        settings = {
            'order_limit_percent': '6',
            'order_limit_floor_usd': '1',
            'max_morning_usd': '15',
            'max_afternoon_usd': '30',
        }
        assert client.put('/api/v1/system/trade-limits', json=settings).status_code == 403
        saved = client.put(
            '/api/v1/system/trade-limits', json=settings, headers={'origin': ORIGIN, 'x-csrf-token': csrf}
        )
        assert saved.status_code == 200
        expected = {**settings, 'max_daily_usd': None}
        assert client.get('/api/v1/system/trade-limits').json()['data'] == expected
