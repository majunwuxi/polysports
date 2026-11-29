"""登录原子配额预占、并发验密保护与 Agent 只读令牌固定开销限流测试。"""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from backend import auth, main
from backend.config import get_settings
from backend.main import create_app

MOCK_AUTH_SECRET = "mock-only-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
MOCK_DATABASE_URL = "postgresql+psycopg://mock_user:mock_password@127.0.0.1:5432/polysports_test_mock"
MOCK_AGENT_TOKEN = "mock-agent-read-token-xxxxxxxxxxxxxxxxxxxx"
ORIGIN = "https://example.test"


class _FakeRateLimitEngine:
    """线程安全的内存连接模拟，验证 login 在进入 Argon2 前已提交配额预占且验密期间不持有连接。"""

    def __init__(self, user=None):
        self._lock = threading.Lock()
        self.buckets: dict[str, dict] = {}
        self.audit_actions: list[str] = []
        self.sessions_created = 0
        self.active_connections = 0
        self.max_connections_during_verify = 0
        self.user = user

    def connect(self):
        return _FakeConn(self, transactional=False)

    def begin(self):
        return _FakeConn(self, transactional=True)

    def dispose(self):
        return None


class _FakeResult:
    def __init__(self, scalar_val=None, row=None):
        self._scalar = scalar_val
        self._row = row

    def scalar_one_or_none(self):
        return self._scalar

    def mappings(self):
        return self

    def first(self):
        return self._row


class _FakeConn:
    def __init__(self, engine: _FakeRateLimitEngine, transactional: bool):
        self.engine = engine
        self.transactional = transactional
        self._held_locks: list[str] = []

    def __enter__(self):
        with self.engine._lock:
            self.engine.active_connections += 1
        return self

    def __exit__(self, exc_type, exc, tb):
        with self.engine._lock:
            self.engine.active_connections -= 1
        return False

    def execute(self, statement, params=None):
        sql = str(statement)
        params = params or {}
        now = time.monotonic()
        with self.engine._lock:
            if "pg_advisory_xact_lock" in sql:
                return _FakeResult()
            if "DELETE FROM auth_rate_limits" in sql:
                self.engine.buckets.pop(params["key"], None)
                return _FakeResult()
            if "FROM auth_rate_limits WHERE bucket_key" in sql:
                bucket = self.engine.buckets.get(params["key"])
                if not bucket:
                    return _FakeResult(0)
                in_window = bucket["window_start"] > now - params["window"]
                blocked = (bucket["blocked_until"] or 0) > now or bucket["attempt_count"] >= params["limit"]
                if in_window and blocked:
                    end = max(bucket["blocked_until"] or now, bucket["window_start"] + params["window"])
                    return _FakeResult(max(1, int(end - now + 0.999)))
                return _FakeResult(0)
            if "INSERT INTO auth_rate_limits" in sql:
                key = params["key"]
                window = params["window"]
                limit = params["limit"]
                bucket = self.engine.buckets.get(key)
                if bucket is None or bucket["window_start"] <= now - window:
                    self.engine.buckets[key] = {
                        "window_start": now,
                        "attempt_count": 1,
                        "blocked_until": None,
                    }
                else:
                    bucket["attempt_count"] += 1
                    if bucket["attempt_count"] >= limit:
                        bucket["blocked_until"] = max(bucket["blocked_until"] or now, bucket["window_start"] + window)
                return _FakeResult()
            if "UPDATE auth_rate_limits SET" in sql:
                bucket = self.engine.buckets.get(params["key"])
                if bucket and bucket["window_start"] > now - params["window"]:
                    bucket["attempt_count"] = max(0, bucket["attempt_count"] - 1)
                    if bucket["attempt_count"] < params["limit"]:
                        bucket["blocked_until"] = None
                return _FakeResult()
            if "FROM admin_users" in sql:
                return _FakeResult(row=self.engine.user)
            if "INSERT INTO audit_events" in sql:
                self.engine.audit_actions.append("login_succeeded" if "login_succeeded" in sql else "login_failed")
                return _FakeResult()
            if "INSERT INTO admin_sessions" in sql:
                self.engine.sessions_created += 1
                return _FakeResult()
            if "UPDATE admin_sessions" in sql:
                return _FakeResult()
        raise AssertionError(f"Unexpected SQL: {sql}")


@pytest.fixture
def isolated_app(monkeypatch):
    monkeypatch.setenv("POLYSPORTS_DATABASE_URL", MOCK_DATABASE_URL)
    monkeypatch.setenv("POLYSPORTS_AUTH_SECRET", MOCK_AUTH_SECRET)
    monkeypatch.setenv("POLYSPORTS_PUBLIC_ORIGIN", ORIGIN)
    monkeypatch.setenv("POLYSPORTS_AGENT_READ_TOKEN", MOCK_AGENT_TOKEN)
    monkeypatch.setenv("POLYSPORTS_ENVIRONMENT", "test")
    get_settings.cache_clear()
    main._agent_token_failures.clear()
    try:
        yield create_app()
    finally:
        main._agent_token_failures.clear()
        get_settings.cache_clear()


def test_concurrent_logins_cannot_bypass_rate_limit_before_argon2(isolated_app, monkeypatch):
    fake_engine = _FakeRateLimitEngine(user=None)
    verify_calls = 0
    verify_lock = threading.Lock()
    barrier = threading.Barrier(auth.VERIFY_CONCURRENCY)

    class _SlowHasher:
        def verify(self, password_hash: str, password: str) -> bool:
            nonlocal verify_calls
            with fake_engine._lock:
                fake_engine.max_connections_during_verify = max(
                    fake_engine.max_connections_during_verify, fake_engine.active_connections
                )
            with verify_lock:
                verify_calls += 1
            try:
                barrier.wait(timeout=0.15)
            except threading.BrokenBarrierError:
                pass
            time.sleep(0.05)
            return False

    monkeypatch.setattr(auth, "hasher", _SlowHasher())

    with TestClient(isolated_app, base_url=ORIGIN) as client:
        isolated_app.state.engine = fake_engine
        csrf_resp = client.get("/api/v1/auth/csrf")
        csrf_token = csrf_resp.json()["data"]["csrf_token"]

        def attempt(idx: int) -> int:
            resp = client.post(
                "/api/v1/auth/login",
                json={"username": f"unknown-{idx}", "password": "wrong-password"},
                headers={"origin": ORIGIN, "x-csrf-token": csrf_token},
            )
            return resp.status_code

        with ThreadPoolExecutor(max_workers=12) as pool:
            statuses = list(pool.map(attempt, range(12)))

    # 同一来源 IP 即使使用不同未知用户名并发请求，进入 Argon2 的总次数也绝不超过 RATE_LIMIT (5)
    assert verify_calls <= auth.RATE_LIMIT
    assert statuses.count(401) == verify_calls
    assert statuses.count(429) == 12 - verify_calls
    # 验密执行期间不得持有任何数据库连接
    assert fake_engine.max_connections_during_verify == 0


def test_login_verify_slot_exhaustion_releases_reserved_quota(isolated_app, monkeypatch):
    correct_hash = auth.hasher.hash("correct-password-123")
    fake_engine = _FakeRateLimitEngine(
        user={"id": "00000000-0000-4000-8000-000000000099", "username": "admin", "password_hash": correct_hash, "disabled": False}
    )
    saturated_slots = threading.BoundedSemaphore(1)
    saturated_slots.acquire()
    monkeypatch.setattr(auth, "_verify_slots", saturated_slots)
    monkeypatch.setattr(auth, "VERIFY_WAIT_SECONDS", 0.01)

    with TestClient(isolated_app, base_url=ORIGIN) as client:
        isolated_app.state.engine = fake_engine
        csrf_token = client.get("/api/v1/auth/csrf").json()["data"]["csrf_token"]
        busy = client.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "wrong-password"},
            headers={"origin": ORIGIN, "x-csrf-token": csrf_token},
        )
        assert busy.status_code == 429
        assert int(busy.headers["Retry-After"]) == auth.VERIFY_RETRY_SECONDS
        # 因并发槽位满被拒绝的请求应归还预占计数，不消耗用户的 5 次尝试配额
        assert all(b["attempt_count"] == 0 for b in fake_engine.buckets.values())

        saturated_slots.release()
        ok = client.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "correct-password-123"},
            headers={"origin": ORIGIN, "x-csrf-token": csrf_token},
        )
        assert ok.status_code == 200
        assert fake_engine.buckets == {}


def test_agent_token_limiter_short_circuits_and_summarizes_logs(isolated_app, monkeypatch, caplog):
    clock = [1000.0]
    monkeypatch.setattr(main.time, "monotonic", lambda: clock[0])
    caplog.set_level("WARNING", logger="polysports")

    with TestClient(isolated_app, base_url=ORIGIN) as client:
        # 前 20 次失败返回 401，逐次记录 agent_token_rejected
        for _ in range(main._AGENT_FAILURE_LIMIT):
            resp = client.get("/api/v1/wallets", headers={"Authorization": "Bearer wrong-token"})
            assert resp.status_code == 401

        assert len(caplog.records) == main._AGENT_FAILURE_LIMIT

        # 第 21 次进入限流，返回 429 并记录 1 条 agent_token_rate_limited
        limited = client.get("/api/v1/wallets", headers={"Authorization": "Bearer wrong-token"})
        assert limited.status_code == 429
        assert int(limited.headers["Retry-After"]) == 60
        assert len(caplog.records) == main._AGENT_FAILURE_LIMIT + 1
        assert json.loads(caplog.records[-1].message)["event"] == "agent_token_rate_limited"

        # 后续 200 次高频失败请求直接短路返回 429，既不增长列表也不再逐条刷日志
        for _ in range(200):
            resp = client.get("/api/v1/wallets", headers={"Authorization": "Bearer wrong-token"})
            assert resp.status_code == 429

        assert len(caplog.records) == main._AGENT_FAILURE_LIMIT + 1
        bucket = main._agent_token_failures["testclient"]
        assert bucket.attempts == main._AGENT_FAILURE_LIMIT + 1
        assert bucket.suppressed == 200

        # 窗口过期后的下一次请求输出上一窗口的汇总日志并重置计数
        clock[0] += main._AGENT_FAILURE_WINDOW + 1
        after_window = client.get("/api/v1/wallets", headers={"Authorization": "Bearer wrong-token"})
        assert after_window.status_code == 401

        events = [json.loads(r.message) for r in caplog.records[-2:]]
        assert events[0] == {
            "event": "agent_token_rate_limit_summary",
            "source": "testclient",
            "window_seconds": main._AGENT_FAILURE_WINDOW,
            "suppressed_attempts": 200,
        }
        assert events[1]["event"] == "agent_token_rejected"
        assert events[1]["attempts"] == 1


def test_agent_token_limiter_bounds_tracked_sources(monkeypatch):
    now = 2000.0
    monkeypatch.setattr(main.time, "monotonic", lambda: now)
    main._agent_token_failures.clear()

    class _DummyClient:
        def __init__(self, host: str):
            self.host = host

    class _DummyURL:
        path = "/api/v1/wallets"

    class _DummyRequest:
        method = "GET"
        url = _DummyURL()

        def __init__(self, host: str):
            self.client = _DummyClient(host)

    try:
        for idx in range(main._AGENT_FAILURE_MAX_SOURCES + 50):
            assert main.agent_token_failure(_DummyRequest(f"198.51.100.{idx}")) == 0
        assert len(main._agent_token_failures) <= main._AGENT_FAILURE_MAX_SOURCES
        assert "198.51.100.0" not in main._agent_token_failures
    finally:
        main._agent_token_failures.clear()
