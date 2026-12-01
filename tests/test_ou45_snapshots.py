from datetime import date
from decimal import Decimal

import pytest

from backend.history_api import export_ou45_row
from backend.ou45_snapshots import (
    extract_ou45_market,
    parse_snapshot_dedupe_key,
    snapshot_dedupe_key,
)


def test_snapshot_dedupe_key_roundtrip():
    key = snapshot_dedupe_key(date(2026, 12, 1), 19)
    assert key == "snapshot:ou45:2026-12-01:19"
    assert parse_snapshot_dedupe_key(key) == (date(2026, 12, 1), 19)
    assert parse_snapshot_dedupe_key("snapshot:ou45:2026-12-01:20") == (date(2026, 12, 1), 20)
    assert parse_snapshot_dedupe_key("snapshot:ou45:2026-12-01:21") == (date(2026, 12, 1), 21)


def test_parse_snapshot_dedupe_key_rejects_invalid():
    for bad in ("snapshot:ou45:2026-12-01:18", "snapshot:ou45:bad-date:19", "other:key"):
        with pytest.raises(ValueError):
            parse_snapshot_dedupe_key(bad)


def test_extract_ou45_market_matches_totals_4_5():
    live_data = {
        "events": [
            {
                "markets": [
                    {
                        "type": "totals",
                        "label": "O/U 2.5",
                        "question": "Team A vs. Team B: O/U 2.5",
                        "accepting_orders": True,
                        "outcomes": [
                            {"label": "Over", "price": 0.765},
                            {"label": "Under", "price": 0.235},
                        ],
                    },
                    {
                        "type": "totals",
                        "label": "O/U 14.5",
                        "question": "Team A vs. Team B: O/U 14.5",
                        "accepting_orders": True,
                        "outcomes": [
                            {"label": "Over", "price": 0.01},
                            {"label": "Under", "price": 0.99},
                        ],
                    },
                    {
                        "type": "totals",
                        "label": "O/U 4.5",
                        "question": "Team A vs. Team B: O/U 4.5",
                        "accepting_orders": True,
                        "outcomes": [
                            {"label": "Over", "price": 0.215},
                            {"label": "Under", "price": 0.785},
                        ],
                    },
                ]
            }
        ]
    }
    found = extract_ou45_market(live_data)
    assert found is not None
    assert found["market_question"] == "Team A vs. Team B: O/U 4.5"
    assert found["over_price"] == Decimal("0.215")
    assert found["under_price"] == Decimal("0.785")
    assert found["accepting_orders"] is True


def test_extract_ou45_market_ignores_non_totals():
    live_data = {
        "events": [
            {
                "markets": [
                    {
                        "type": "moneyline",
                        "label": "O/U 4.5",
                        "question": "Not a totals market 4.5",
                        "accepting_orders": True,
                        "outcomes": [
                            {"label": "Over", "price": 0.5},
                            {"label": "Under", "price": 0.5},
                        ],
                    }
                ]
            }
        ]
    }
    assert extract_ou45_market(live_data) is None


def test_export_ou45_row_formats_fields():
    data = {
        "id": "snap-42",
        "snapshot_date": "2026-12-01",
        "slot_hour": 19,
        "captured_at": "2026-12-01T11:00:05+00:00",
        "league": "亚冠精英",
        "home": "神户胜利船",
        "away": "纽卡斯尔喷气机",
        "starts_at": "2026-12-01T10:00:00+00:00",
        "line": "4.5",
        "over_price": "0.215000",
        "under_price": "0.785000",
        "accepting_orders": True,
        "status": "recorded",
        "error_code": None,
        "market_question": "Vissel Kobe vs. Newcastle United Jets: O/U 4.5",
    }
    row = export_ou45_row(data)
    assert row[0] == "snap-42"
    assert row[1] == "2026-12-01"
    assert row[2] == "19:00"
    assert row[9] == "0.215000"
    assert row[10] == "0.785000"
    assert row[11] == "是"
    assert row[12] == "recorded"
