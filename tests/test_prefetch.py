from sqlalchemy import Column, Integer, MetaData, Table, create_engine
from sqlalchemy.orm import Session, registry

from backend.prefetch import rows_by_attr


def test_rows_by_attr_orders_each_market_by_outcome_index():
    engine = create_engine('sqlite://')
    metadata = MetaData()
    table = Table(
        'outcomes', metadata, Column('id', Integer, primary_key=True),
        Column('market_id', Integer), Column('outcome_index', Integer),
    )

    class Outcome:
        pass

    registry().map_imperatively(Outcome, table)
    metadata.create_all(engine)
    with Session(engine) as db:
        db.execute(table.insert(), [
            {'id': 1, 'market_id': 10, 'outcome_index': 1},
            {'id': 2, 'market_id': 20, 'outcome_index': 0},
            {'id': 3, 'market_id': 10, 'outcome_index': 0},
        ])
        rows = rows_by_attr(db, Outcome, 'market_id', [10, 20], order_by=Outcome.outcome_index)
        assert {key: [row.outcome_index for row in group] for key, group in rows.items()} == {
            10: [0, 1], 20: [0],
        }
