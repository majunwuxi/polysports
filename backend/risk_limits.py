from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext

from sqlalchemy import text

from .models import TradeLimitSettingsRow
from .trading_gateway import TradingError

TZ_UTC8 = timezone(timedelta(hours=8))
PERIOD_LABELS = {
    'am': '00:00~11:59',
    'pm': '12:00~23:59',
}


def configured_limits(db, defaults):
    return db.get(TradeLimitSettingsRow, 1) or defaults


def period_window(now_utc8: datetime):
    """按北京时间划分为 00:00~11:59 ('am') 与 12:00~23:59 ('pm') 两个独立 12 小时时段。"""
    local = now_utc8.astimezone(TZ_UTC8)
    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    noon = day_start.replace(hour=12)
    if local.hour < 12:
        return 'am', PERIOD_LABELS['am'], day_start.date(), noon
    return 'pm', PERIOD_LABELS['pm'], day_start.date(), day_start + timedelta(days=1)


def effective_period_limit(settings, period: str) -> Decimal | None:
    """读取指定时段的买入上限；若数据库行为旧版配置行（尚未显式设定分时段字段），回退到 max_daily_usd。"""
    attr = 'max_morning_usd' if period == 'am' else 'max_afternoon_usd'
    has_split_fields = hasattr(settings, 'max_morning_usd') or hasattr(settings, 'max_afternoon_usd')
    if has_split_fields:
        value = getattr(settings, attr, None)
        if value is not None:
            return value
        # 若两个时段字段均为 None，但旧版环境变量或旧版数据库配置行仅设置了 max_daily_usd，兼容回退
        if (
            getattr(settings, 'max_morning_usd', None) is None
            and getattr(settings, 'max_afternoon_usd', None) is None
        ):
            return getattr(settings, 'max_daily_usd', None)
        return None
    return getattr(settings, 'max_daily_usd', None)


def limit_snapshot(db, settings, wallet_id, now=None):
    current = (now or db.execute(text('SELECT clock_timestamp()')).scalar_one()).astimezone(TZ_UTC8)
    period, label, day, resets_at = period_window(current)
    cap = effective_period_limit(settings, period)
    used = Decimal(0)
    if cap is not None:
        used = db.execute(
            text('''SELECT COALESCE(SUM(amount), 0) FROM trade_budget_reservations
                    WHERE wallet_id = :wallet_id AND day = :day AND period = :period'''),
            {'wallet_id': wallet_id, 'day': day, 'period': period},
        ).scalar_one()
    remaining = max(Decimal(0), cap - used) if cap is not None else None
    return {
        'order_limit_percent': settings.order_limit_percent,
        'order_limit_floor_usd': settings.order_limit_floor_usd,
        'period': period,
        'period_label': label,
        'max_morning_usd': getattr(settings, 'max_morning_usd', None),
        'max_afternoon_usd': getattr(settings, 'max_afternoon_usd', None),
        'max_daily_usd': cap,
        'remaining_daily_usd': remaining,
        'resets_at': resets_at,
        'day': day,
    }


def check_buy_limit(settings, amount, available):
    percent = settings.order_limit_percent
    if percent is None:
        return
    if available is None:
        raise TradingError('balance_unavailable', '无法读取可用余额，不能校验单笔上限')
    try:
        balance = Decimal(str(available))
    except InvalidOperation as exc:
        raise TradingError('balance_unavailable', '可用余额无效，不能校验单笔上限') from exc
    if not balance.is_finite() or balance < 0:
        raise TradingError('balance_unavailable', '可用余额无效，不能校验单笔上限')
    with localcontext() as ctx:
        ctx.prec = 80
        ceiling = min(balance, max(settings.order_limit_floor_usd, balance * percent / 100))
    if amount > ceiling:
        formatted = format(ceiling, 'f')
        if '.' in formatted:
            formatted = formatted.rstrip('0').rstrip('.')
        raise TradingError('order_limit_exceeded', f'超过单笔买入上限 {formatted} pUSD')


def reserve_buy_budget(db, defaults, wallet_id, order_id, amount, available, now=None):
    db.execute(text("SELECT pg_advisory_xact_lock_shared(hashtextextended('polysports:trade-limit-settings', 0))"))
    settings = configured_limits(db, defaults)
    check_buy_limit(settings, amount, available)
    # Shared lock across single and combo orders, held until the intent and reservation commit.
    db.execute(
        text('SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))'), {'key': f'polysports:buy-budget:{wallet_id}'}
    )
    limits = limit_snapshot(db, settings, wallet_id, now=now)
    remaining = limits['remaining_daily_usd']
    if remaining is not None and amount > remaining:
        raise TradingError(
            'daily_limit_exceeded',
            f"超过当前时段（北京时间 {limits['period_label']}）买入剩余额度 {remaining} pUSD",
        )
    db.execute(
        text('''INSERT INTO trade_budget_reservations (order_id, wallet_id, day, period, amount)
                VALUES (:order_id, :wallet_id, :day, :period, :amount)'''),
        {
            'order_id': order_id,
            'wallet_id': wallet_id,
            'day': limits['day'],
            'period': limits['period'],
            'amount': amount,
        },
    )


def release_buy_budget(db, order_id):
    db.execute(text('DELETE FROM trade_budget_reservations WHERE order_id = :order_id'), {'order_id': order_id})


def adjust_buy_budget(db, order_id, amount):
    if amount <= 0:
        release_buy_budget(db, order_id)
        return
    db.execute(
        text('UPDATE trade_budget_reservations SET amount = :amount WHERE order_id = :order_id'),
        {'order_id': order_id, 'amount': amount},
    )
