import csv
import io
from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from openpyxl import load_workbook

import backend.history_api as history_api
from backend.history_api import OU45_HEADERS, export_ou45_row, safe_row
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


def _ou45_test_client() -> TestClient:
    app = FastAPI()

    @app.middleware("http")
    async def add_request_id(request: Request, call_next):
        request.state.request_id = "test-req"
        return await call_next(request)

    app.state.engine = object()
    app.include_router(history_api.router)
    return TestClient(app)


def test_export_ou45_snapshots_accepts_slot_hour_19_20_21(monkeypatch):
    captured = []
    sample = safe_row(
        export_ou45_row(
            {
                "id": "snap-19",
                "snapshot_date": "2026-12-10",
                "slot_hour": 19,
                "captured_at": "2026-12-10T11:00:05+00:00",
                "league": "欧协联",
                "home": "FC Thun",
                "away": "KAA Gent",
                "starts_at": "2026-12-10T20:00:00+00:00",
                "line": "4.5",
                "over_price": "0.205000",
                "under_price": "0.795000",
                "accepting_orders": True,
                "status": "recorded",
                "error_code": None,
                "market_question": "FC Thun vs. KAA Gent: O/U 4.5",
            }
        )
    )

    def fake_output_ou45_rows(engine, start, end, slot_hour):
        captured.append((start, end, slot_hour, type(slot_hour)))
        yield sample

    monkeypatch.setattr(history_api, "output_ou45_rows", fake_output_ou45_rows)
    client = _ou45_test_client()

    for hour in (19, 20, 21):
        res = client.get(f"/api/v1/exports/ou45-snapshots.csv?slot_hour={hour}")
        assert res.status_code == 200
        rows = list(csv.reader(io.StringIO(res.content.decode("utf-8-sig"))))
        assert rows[0] == OU45_HEADERS
        assert rows[1][0] == "snap-19"
        assert captured[-1][2:] == (hour, int)

    xlsx_res = client.get("/api/v1/exports/ou45-snapshots.xlsx?slot_hour=20")
    assert xlsx_res.status_code == 200
    assert captured[-1][2:] == (20, int)
    wb = load_workbook(io.BytesIO(xlsx_res.content), read_only=True, data_only=False)
    sheet_rows = list(wb.active.values)
    assert list(sheet_rows[0]) == OU45_HEADERS
    assert sheet_rows[1][0] == "snap-19"

    all_res = client.get("/api/v1/exports/ou45-snapshots.csv")
    assert all_res.status_code == 200
    assert captured[-1][2] is None


def test_history_ou45_snapshots_accepts_slot_hour_and_rejects_invalid(monkeypatch):
    seen_slots = []

    class _DummyQuery:
        def order_by(self, *args):
            return self

        def limit(self, *args):
            return self

    class _DummySession:
        def __init__(self, engine):
            self.engine = engine

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def scalars(self, query):
            return []

    def fake_ou45_query(start, end, slot_hour=None):
        seen_slots.append((slot_hour, type(slot_hour)))
        return _DummyQuery()

    monkeypatch.setattr(history_api, "Session", _DummySession)
    monkeypatch.setattr(history_api, "ou45_query", fake_ou45_query)
    monkeypatch.setattr(history_api, "ou45_prefetch", lambda db, items: ({}, {}, {}))

    client = _ou45_test_client()
    ok = client.get("/api/v1/history/ou45-snapshots?slot_hour=21")
    assert ok.status_code == 200
    assert ok.json()["data"] == {"items": [], "next_cursor": None}
    assert seen_slots == [(21, int)]

    for bad in ("18", "22", "abc"):
        assert client.get(f"/api/v1/history/ou45-snapshots?slot_hour={bad}").status_code == 422
        assert client.get(f"/api/v1/exports/ou45-snapshots.csv?slot_hour={bad}").status_code == 422
        assert client.get(f"/api/v1/exports/ou45-snapshots.xlsx?slot_hour={bad}").status_code == 422
