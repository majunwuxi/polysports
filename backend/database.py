from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase

from .config import Settings


class Base(DeclarativeBase):
    pass


def make_engine(settings: Settings, *, pool_size: int = 3, max_overflow: int = 5) -> Engine:
    url = settings.database_url.get_secret_value()
    kwargs: dict = {'pool_pre_ping': True}
    if url.startswith('postgresql'):
        kwargs.update(
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_recycle=1800,
            connect_args={'connect_timeout': 10, 'options': '-c statement_timeout=30000'},
        )
    return create_engine(url, **kwargs)
