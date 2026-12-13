from __future__ import annotations

import uuid
from datetime import date, datetime, time
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Table,
    Text,
    Time,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


class AdminUser(Base):
    __tablename__ = "admin_users"
    __table_args__ = (
        CheckConstraint("singleton", name="ck_admin_singleton_true"),
        UniqueConstraint("singleton", name="uq_admin_singleton"),
        UniqueConstraint("username", name="uq_admin_username"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    singleton: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    username: Mapped[str] = mapped_column(String(100), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    disabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AdminSession(Base):
    __tablename__ = "admin_sessions"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_session_token_hash"),
        Index("ix_admin_sessions_admin_expiry", "admin_id", "expires_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    admin_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("admin_users.id", ondelete="RESTRICT"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    csrf_secret_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuthRateLimit(Base):
    __tablename__ = "auth_rate_limits"
    __table_args__ = (
        CheckConstraint("attempt_count >= 0", name="ck_auth_attempt_count"),
        Index("ix_auth_rate_limits_updated_at", "updated_at"),
    )
    bucket_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    blocked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_created_at", text("created_at DESC")),
        Index("ix_audit_events_entity", "entity_type", "entity_id", text("created_at DESC")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("admin_users.id", ondelete="RESTRICT"), nullable=True
    )
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_type: Mapped[str | None] = mapped_column(String(80), nullable=True)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    correlation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    details: Mapped[dict] = mapped_column(
        __import__("sqlalchemy").dialects.postgresql.JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Team(Base):
    __tablename__ = 'teams'
    __table_args__ = (
        CheckConstraint("sport IN ('football','nba')", name='ck_teams_sport'),
        CheckConstraint(
            "translation_status IN ('verified','missing') AND (translation_status != 'verified' OR (name_zh IS NOT NULL AND length(trim(name_zh)) > 0))",
            name='ck_teams_translation',
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    sport: Mapped[str] = mapped_column(String(16), nullable=False)
    source_name: Mapped[str] = mapped_column(Text, nullable=False)
    name_zh: Mapped[str | None] = mapped_column(Text)
    translation_status: Mapped[str] = mapped_column(String(16), nullable=False, server_default='missing')
    logo_url: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TeamSourceId(Base):
    __tablename__ = 'team_source_ids'
    __table_args__ = (
        UniqueConstraint('provider', 'external_id', name='uq_team_source'),
        Index('ix_team_source_team', 'team_id'),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('teams.id', ondelete='RESTRICT'), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)


class TeamAlias(Base):
    __tablename__ = 'team_aliases'
    __table_args__ = (
        UniqueConstraint('team_id', 'normalized_alias', 'language', name='uq_team_alias'),
        Index('ix_team_alias_normalized', 'normalized_alias'),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('teams.id', ondelete='RESTRICT'), nullable=False
    )
    alias: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_alias: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text('false'))


class League(Base):
    __tablename__ = 'leagues'
    __table_args__ = (
        UniqueConstraint('provider', 'external_id', name='uq_league_source'),
        CheckConstraint("sport IN ('football','nba')", name='ck_leagues_sport'),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    sport: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    name_zh: Mapped[str | None] = mapped_column(Text)
    logo_url: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class SyncRun(Base):
    __tablename__ = 'sync_runs'
    __table_args__ = (
        Index('ix_sync_runs_provider_started', 'provider', text('started_at DESC')),
        Index(
            'uq_sync_schedule_occurrence',
            'schedule_id',
            'scheduled_for',
            unique=True,
            postgresql_where=text('schedule_id IS NOT NULL'),
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    sport: Mapped[str] = mapped_column(String(16), nullable=False)
    trigger_type: Mapped[str] = mapped_column(String(16), nullable=False)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    schedule_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey('sync_schedules.id', ondelete='RESTRICT')
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pages_fetched: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    items_received: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    items_upserted: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_summary: Mapped[str | None] = mapped_column(Text)


class Game(Base):
    __tablename__ = 'games'
    __table_args__ = (
        UniqueConstraint('provider', 'external_id', name='uq_game_source'),
        CheckConstraint("sport IN ('football','nba')", name='ck_games_sport'),
        CheckConstraint('home_team_id <> away_team_id', name='ck_games_distinct_teams'),
        CheckConstraint(
            '(home_score IS NULL OR home_score >= 0) AND (away_score IS NULL OR away_score >= 0)',
            name='ck_games_scores',
        ),
        Index('ix_games_sport_starts', 'sport', 'starts_at', 'id'),
        Index('ix_games_status_starts', 'status', 'starts_at'),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    sport: Mapped[str] = mapped_column(String(16), nullable=False)
    league_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey('leagues.id', ondelete='RESTRICT')
    )
    home_team_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('teams.id', ondelete='RESTRICT'), nullable=False
    )
    away_team_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('teams.id', ondelete='RESTRICT'), nullable=False
    )
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    provider_status: Mapped[str | None] = mapped_column(String(100))
    market_available: Mapped[bool | None] = mapped_column(Boolean)
    home_score: Mapped[int | None] = mapped_column(Integer)
    away_score: Mapped[int | None] = mapped_column(Integer)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class GameRevision(Base):
    __tablename__ = 'game_revisions'
    __table_args__ = (Index('ix_game_revisions_game_observed', 'game_id', text('observed_at DESC')),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    game_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('games.id', ondelete='RESTRICT'), nullable=False
    )
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    provider_status: Mapped[str | None] = mapped_column(String(100))
    old_starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    new_starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    old_status: Mapped[str | None] = mapped_column(String(24))
    new_status: Mapped[str | None] = mapped_column(String(24))
    home_score: Mapped[int | None] = mapped_column(Integer)
    away_score: Mapped[int | None] = mapped_column(Integer)
    source_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey('sync_runs.id', ondelete='RESTRICT')
    )
    change_reason: Mapped[str] = mapped_column(String(80), nullable=False)


class SyncSchedule(Base):
    __tablename__ = 'sync_schedules'
    __table_args__ = (UniqueConstraint('provider', 'sport', 'utc_time', name='uq_sync_schedule'),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    sport: Mapped[str] = mapped_column(String(16), nullable=False)
    utc_time: Mapped[time] = mapped_column(Time, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text('true'))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ScheduleRevision(Base):
    __tablename__ = 'schedule_revisions'
    __table_args__ = (CheckConstraint('id = 1', name='ck_schedule_revision_singleton'),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default='1')


class WatchedGame(Base):
    __tablename__ = 'watched_games'
    __table_args__ = (
        UniqueConstraint('game_id', name='uq_watched_game'),
        CheckConstraint("state IN ('active','completed','paused')", name='ck_watched_state'),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    game_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('games.id', ondelete='RESTRICT'), nullable=False
    )
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    watched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    first_due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Job(Base):
    __tablename__ = 'jobs'
    __table_args__ = (
        UniqueConstraint('dedupe_key', name='uq_jobs_dedupe'),
        CheckConstraint(
            "kind IN ('sync','result_poll','trade_reconcile','combo_reconcile','cleanup','combo_watchdog','ou45_snapshot')",
            name='ck_jobs_kind',
        ),
        CheckConstraint("status IN ('pending','leased','done','cancelled','failed')", name='ck_jobs_status'),
        CheckConstraint(
            "(status = 'leased' AND lease_owner IS NOT NULL AND lease_until IS NOT NULL AND lease_token IS NOT NULL) OR (status <> 'leased' AND lease_owner IS NULL AND lease_until IS NULL AND lease_token IS NULL)",
            name='ck_jobs_lease',
        ),
        CheckConstraint(
            "(kind = 'result_poll' AND watched_game_id IS NOT NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND combo_rfq_id IS NULL) OR (kind = 'sync' AND watched_game_id IS NULL AND sync_run_id IS NOT NULL AND trade_intent_id IS NULL AND combo_rfq_id IS NULL) OR (kind = 'trade_reconcile' AND trade_intent_id IS NOT NULL AND watched_game_id IS NULL AND sync_run_id IS NULL AND combo_rfq_id IS NULL) OR (kind = 'combo_reconcile' AND combo_rfq_id IS NOT NULL AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL) OR (kind = 'cleanup' AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND combo_rfq_id IS NULL AND schedule_id IS NULL) OR (kind = 'combo_watchdog' AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND combo_rfq_id IS NULL AND schedule_id IS NULL) OR (kind = 'ou45_snapshot' AND watched_game_id IS NULL AND sync_run_id IS NULL AND trade_intent_id IS NULL AND combo_rfq_id IS NULL AND schedule_id IS NULL)",
            name='ck_jobs_target',
        ),
        Index('ix_jobs_pending_due', 'due_at', 'id', postgresql_where=text("status = 'pending'")),
        Index('ix_jobs_leased_until', 'lease_until', 'id', postgresql_where=text("status = 'leased'")),
        Index('ix_jobs_due_id', 'due_at', 'id'),
        Index('ix_jobs_watched', 'watched_game_id'),
        Index(
            'uq_jobs_trade_intent', 'trade_intent_id', unique=True, postgresql_where=text('trade_intent_id IS NOT NULL')
        ),
        Index('uq_jobs_combo_rfq', 'combo_rfq_id', unique=True, postgresql_where=text('combo_rfq_id IS NOT NULL')),
        Index('uq_jobs_sync_run', 'sync_run_id', unique=True, postgresql_where=text('sync_run_id IS NOT NULL')),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(255), nullable=False)
    watched_game_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey('watched_games.id', ondelete='RESTRICT')
    )
    schedule_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey('sync_schedules.id', ondelete='RESTRICT')
    )
    sync_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey('sync_runs.id', ondelete='RESTRICT')
    )
    trade_intent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey('trade_intents.id', ondelete='RESTRICT')
    )
    combo_rfq_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey('combo_rfqs.id', ondelete='RESTRICT', name='fk_jobs_combo_rfq')
    )
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(String(128))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    failure_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default='0')
    last_error_code: Mapped[str | None] = mapped_column(String(80))
    last_error_summary: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class JobRun(Base):
    __tablename__ = 'job_runs'
    __table_args__ = (
        UniqueConstraint('job_id', 'attempt_no', name='uq_job_attempt'),
        Index('ix_job_runs_job_started', 'job_id', text('started_at DESC')),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('jobs.id', ondelete='RESTRICT'), nullable=False
    )
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    lease_token: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[str] = mapped_column(String(20), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_summary: Mapped[str | None] = mapped_column(Text)


class WorkerHeartbeat(Base):
    __tablename__ = 'worker_heartbeats'
    worker_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    worker_version: Mapped[str | None] = mapped_column(String(80))
    state: Mapped[str] = mapped_column(String(16), nullable=False)


class PolyEvent(Base):
    __tablename__ = 'poly_events'
    __table_args__ = (
        UniqueConstraint('gamma_event_id', name='uq_poly_event_gamma'),
        CheckConstraint("sport IN ('football','nba')", name='ck_poly_event_sport'),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    gamma_event_id: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    sport: Mapped[str] = mapped_column(String(16), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    home_name: Mapped[str] = mapped_column(Text, nullable=False)
    away_name: Mapped[str] = mapped_column(Text, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PolyMarket(Base):
    __tablename__ = 'poly_markets'
    __table_args__ = (
        UniqueConstraint('gamma_market_id', name='uq_poly_market_gamma'),
        UniqueConstraint('condition_id', name='uq_poly_market_condition'),
        CheckConstraint("condition_id ~ '^0x[0-9a-f]{64}$'", name='ck_poly_market_condition'),
        CheckConstraint("protocol_version IS NULL OR protocol_version IN ('v1','v2')", name='ck_poly_market_version'),
        Index('ix_poly_markets_event', 'poly_event_id'),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    gamma_market_id: Mapped[str] = mapped_column(String(255), nullable=False)
    poly_event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('poly_events.id', ondelete='RESTRICT'), nullable=False
    )
    condition_id: Mapped[str] = mapped_column(String(66), nullable=False)
    protocol_version: Mapped[str | None] = mapped_column(String(8))
    slug: Mapped[str | None] = mapped_column(Text)
    question: Mapped[str | None] = mapped_column(Text)
    accepting_orders: Mapped[bool | None] = mapped_column(Boolean)
    combo_enabled: Mapped[bool | None] = mapped_column(Boolean)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    last_verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class MarketOutcome(Base):
    __tablename__ = 'market_outcomes'
    __table_args__ = (
        UniqueConstraint('market_id', 'outcome_index', name='uq_market_outcome_index'),
        UniqueConstraint('asset_id', name='uq_market_outcome_asset'),
        CheckConstraint('outcome_index >= 0', name='ck_market_outcome_index'),
        CheckConstraint("asset_id ~ '^(0|[1-9][0-9]{0,77})$'", name='ck_market_outcome_asset'),
        CheckConstraint("asset_kind IN ('ctf_token','position')", name='ck_market_outcome_kind'),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    market_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('poly_markets.id', ondelete='RESTRICT'), nullable=False
    )
    outcome_index: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    asset_id: Mapped[str] = mapped_column(String(78), nullable=False)
    asset_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    combo_leg_id: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class MarketLink(Base):
    __tablename__ = 'market_links'
    __table_args__ = (
        UniqueConstraint('game_id', 'market_id', name='uq_market_link_game_market'),
        CheckConstraint("state IN ('candidate','confirmed','rejected','stale')", name='ck_market_link_state'),
        Index('ix_market_links_market_state', 'market_id', 'state'),
        Index('ix_market_links_game_state', 'game_id', 'state'),
        Index('uq_market_confirmed_market', 'market_id', unique=True, postgresql_where=text("state = 'confirmed'")),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    game_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('games.id', ondelete='RESTRICT'), nullable=False
    )
    market_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('poly_markets.id', ondelete='RESTRICT'), nullable=False
    )
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    match_method: Mapped[str] = mapped_column(String(24), nullable=False)
    evidence: Mapped[dict] = mapped_column(
        __import__('sqlalchemy').dialects.postgresql.JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    confirmed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey('admin_users.id', ondelete='RESTRICT')
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class MarketRefresh(Base):
    __tablename__ = 'market_refreshes'
    game_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('games.id', ondelete='RESTRICT'), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))


class FootballDisplaySettings(Base):
    __tablename__ = 'football_display_settings'
    __table_args__ = (CheckConstraint('id = 1', name='ck_football_display_singleton'),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    competition_ids: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))


class TradeLimitSettingsRow(Base):
    __tablename__ = 'trade_limit_settings'
    __table_args__ = (CheckConstraint('id = 1', name='ck_trade_limit_settings_singleton'),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_limit_percent: Mapped[Decimal | None] = mapped_column(Numeric)
    order_limit_floor_usd: Mapped[Decimal] = mapped_column(Numeric)
    max_daily_usd: Mapped[Decimal | None] = mapped_column(Numeric)
    max_morning_usd: Mapped[Decimal | None] = mapped_column(Numeric)
    max_afternoon_usd: Mapped[Decimal | None] = mapped_column(Numeric)


class EmailNotificationSettings(Base):
    __tablename__ = 'email_notification_settings'
    __table_args__ = (
        CheckConstraint('id = 1', name='ck_email_notification_singleton'),
        CheckConstraint("smtp_security IN ('ssl','starttls','none')", name='ck_email_notification_security'),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text('false'))
    recipient_email: Mapped[str | None] = mapped_column(String(320))
    smtp_host: Mapped[str | None] = mapped_column(String(255))
    smtp_port: Mapped[int] = mapped_column(Integer, nullable=False, server_default='465')
    smtp_security: Mapped[str] = mapped_column(String(16), nullable=False, server_default='ssl')
    smtp_username: Mapped[str | None] = mapped_column(String(320))
    smtp_password_enc: Mapped[str | None] = mapped_column(Text)
    from_email: Mapped[str | None] = mapped_column(String(320))
    from_name: Mapped[str | None] = mapped_column(String(120))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TradeBudgetReservation(Base):
    __tablename__ = 'trade_budget_reservations'
    __table_args__ = (
        CheckConstraint('amount > 0', name='ck_trade_budget_positive'),
        CheckConstraint("period IN ('am','pm')", name='ck_trade_budget_period'),
        Index('ix_trade_budget_wallet_day_period', 'wallet_id', 'day', 'period'),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    wallet_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    day: Mapped[date] = mapped_column(Date)
    period: Mapped[str] = mapped_column(String(2), nullable=False, server_default='pm')
    amount: Mapped[Decimal] = mapped_column(Numeric)


class TradeIntent(Base):
    __tablename__ = 'trade_intents'
    __table_args__ = (
        UniqueConstraint('wallet_id', 'client_request_id', name='uq_trade_wallet_request'),
        UniqueConstraint('external_order_id', name='uq_trade_external_order'),
        Index(
            'uq_trade_unresolved_fingerprint',
            'wallet_id',
            'request_fingerprint',
            unique=True,
            postgresql_where=text("state IN ('submitting','pending','partially_filled','unknown')"),
        ),
        Index('ix_trade_intents_game_id', 'game_id'),
        Index('ix_trade_created', 'created_at', 'id'),
        Index('ix_trade_intents_parent_trade', 'parent_trade_id'),
        CheckConstraint(
            "state IN ('submitting','pending','partially_filled','filled','rejected','cancelled','unknown')",
            name='ck_trade_state',
        ),
        CheckConstraint("side IN ('BUY','SELL')", name='ck_trade_side'),
        CheckConstraint(
            'limit_price > 0 AND limit_price < 1 AND requested_size > 0 AND (matched_size IS NULL OR (matched_size >= 0 AND matched_size <= requested_size))',
            name='ck_trade_amounts',
        ),
        CheckConstraint(
            "(order_type='GTC' AND parent_trade_id IS NULL) OR (order_type='FOK' AND side='SELL' AND parent_trade_id IS NOT NULL)",
            name='ck_trade_order_type',
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    wallet_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    wallet_address: Mapped[str] = mapped_column(String(42), nullable=False)
    client_request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    game_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey('games.id', ondelete='RESTRICT'), nullable=True
    )
    market_link_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey('market_links.id', ondelete='RESTRICT'), nullable=True
    )
    outcome_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey('market_outcomes.id', ondelete='RESTRICT'), nullable=True
    )
    side: Mapped[str] = mapped_column(String(4), nullable=False)
    parent_trade_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey('trade_intents.id', ondelete='RESTRICT')
    )
    order_type: Mapped[str] = mapped_column(String(3), nullable=False, server_default='GTC')
    limit_price: Mapped[__import__('decimal').Decimal] = mapped_column(
        __import__('sqlalchemy').Numeric(38, 18), nullable=False
    )
    requested_size: Mapped[__import__('decimal').Decimal] = mapped_column(
        __import__('sqlalchemy').Numeric(38, 18), nullable=False
    )
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    external_order_id: Mapped[str | None] = mapped_column(String(255))
    external_asset_id: Mapped[str | None] = mapped_column(String(78))
    external_condition_id: Mapped[str | None] = mapped_column(String(66))
    matched_size: Mapped[__import__('decimal').Decimal | None] = mapped_column(__import__('sqlalchemy').Numeric(38, 18))
    cancel_state: Mapped[str | None] = mapped_column(String(24))
    error_code: Mapped[str | None] = mapped_column(String(80))
    retry_after_seconds: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ResultBindingRequest(Base):
    """已确认订单对应的外部赛果绑定请求。"""

    __tablename__ = 'result_binding_requests'
    __table_args__ = (
        UniqueConstraint('game_id', name='uq_result_binding_game'),
        UniqueConstraint('provider', 'fixture_id', name='uq_result_binding_fixture'),
        Index('ix_result_binding_state_next', 'state', 'next_attempt_at'),
        CheckConstraint(
            "provider IN ('api_football','espn_football','balldontlie')",
            name='ck_result_binding_provider',
        ),
        CheckConstraint("state IN ('pending','bound','needs_review')", name='ck_result_binding_state'),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    game_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('games.id', ondelete='RESTRICT'), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False, server_default='pending')
    candidates: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    fixture_id: Mapped[str | None] = mapped_column(String(255))
    last_error_code: Mapped[str | None] = mapped_column(String(80))
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TradeSubmission(Base):
    __tablename__ = 'trade_submissions'
    __table_args__ = (UniqueConstraint('intent_id', name='uq_trade_submission_intent'),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    intent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('trade_intents.id', ondelete='RESTRICT'), nullable=False
    )
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))


class TradeStateEvent(Base):
    __tablename__ = 'trade_state_events'
    __table_args__ = (Index('ix_trade_state_intent', 'intent_id', 'created_at'),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    intent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('trade_intents.id', ondelete='RESTRICT'), nullable=False
    )
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    code: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TradeFill(Base):
    __tablename__ = 'trade_fills'
    __table_args__ = (
        UniqueConstraint('intent_id', 'external_trade_id', name='uq_trade_fill_external'),
        CheckConstraint('size > 0 AND price > 0 AND price < 1', name='ck_trade_fill_amounts'),
        Index('ix_trade_fills_intent_time', 'intent_id', 'matched_at'),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    intent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('trade_intents.id', ondelete='RESTRICT'), nullable=False
    )
    external_trade_id: Mapped[str] = mapped_column(String(255), nullable=False)
    size: Mapped[__import__('decimal').Decimal] = mapped_column(
        __import__('sqlalchemy').Numeric(38, 18), nullable=False
    )
    price: Mapped[__import__('decimal').Decimal] = mapped_column(
        __import__('sqlalchemy').Numeric(38, 18), nullable=False
    )
    status: Mapped[str] = mapped_column(String(40), nullable=False)
    matched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ComboRFQ(Base):
    __tablename__ = 'combo_rfqs'
    __table_args__ = (
        UniqueConstraint('wallet_id', 'client_request_id', name='uq_combo_wallet_request'),
        UniqueConstraint('external_rfq_id', name='uq_combo_external_rfq'),
        Index(
            'uq_combo_unresolved',
            'wallet_id',
            'fingerprint',
            unique=True,
            postgresql_where=text("state IN ('requesting','quoted','accepting','executing','unknown')"),
        ),
        Index('ix_combo_rfqs_parent_combo', 'parent_combo_id'),
        Index('ix_combo_rfqs_created_id', 'created_at', 'id'),
        Index('ix_combo_rfqs_state_created', 'state', 'created_at', 'id'),
        CheckConstraint(
            "state IN ('requesting','quoted','accepting','executing','confirmed','expired','rejected','failed','unknown')",
            name='ck_combo_state',
        ),
        CheckConstraint("direction IN ('BUY','SELL') AND quantity > 0", name='ck_combo_quantity'),
        CheckConstraint("parent_combo_id IS NULL OR direction='SELL'", name='ck_combo_close_direction'),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    wallet_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    wallet_address: Mapped[str] = mapped_column(String(42), nullable=False)
    client_request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    direction: Mapped[str] = mapped_column(String(4), nullable=False)
    quantity: Mapped[__import__('decimal').Decimal] = mapped_column(
        __import__('sqlalchemy').Numeric(38, 18), nullable=False
    )
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    external_rfq_id: Mapped[str | None] = mapped_column(String(255))
    gateway_mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default='builder')
    combo_position_id: Mapped[str | None] = mapped_column(String(78))
    parent_combo_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey('combo_rfqs.id', ondelete='RESTRICT')
    )
    quote_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    quote_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    quote_price: Mapped[__import__('decimal').Decimal | None] = mapped_column(__import__('sqlalchemy').Numeric(38, 18))
    quote_required: Mapped[__import__('decimal').Decimal | None] = mapped_column(
        __import__('sqlalchemy').Numeric(38, 18)
    )
    quote_receive: Mapped[__import__('decimal').Decimal | None] = mapped_column(
        __import__('sqlalchemy').Numeric(38, 18)
    )
    error_code: Mapped[str | None] = mapped_column(String(80))
    tx_hash: Mapped[str | None] = mapped_column(String(255))
    accept_order_hash: Mapped[str | None] = mapped_column(String(255))
    accept_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    position_closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ComboLeg(Base):
    __tablename__ = 'combo_legs'
    __table_args__ = (
        UniqueConstraint('rfq_id', 'outcome_id', name='uq_combo_leg_outcome'),
        UniqueConstraint('rfq_id', 'position_id', name='uq_combo_leg_position'),
        Index('ix_combo_legs_game_id', 'game_id'),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    rfq_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('combo_rfqs.id', ondelete='RESTRICT'), nullable=False
    )
    game_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('games.id', ondelete='RESTRICT'), nullable=False
    )
    market_link_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('market_links.id', ondelete='RESTRICT'), nullable=False
    )
    outcome_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('market_outcomes.id', ondelete='RESTRICT'), nullable=False
    )
    position_id: Mapped[str] = mapped_column(String(78), nullable=False)
    reference_price: Mapped[Decimal | None] = mapped_column(Numeric)


class ComboFill(Base):
    """已确认组合成交明细：成本与份额来自链上签名接受订单，不来自预算或余额要求。

    BUY 时 cost 为 makerAmount（实际支出的抵押品）、size 为 takerAmount（实际收到的
    组合份额）。source='signed_order' 表示接受报价时直接落库；'quote_rebuilt' 表示
    从已落库的官方签名报价 blended_price × taker_amount 按 micro-USDC 精度重建。
    只有 state='confirmed' 的明细才用于计算不带「约」的确定盈亏。
    """

    __tablename__ = 'combo_fills'
    __table_args__ = (
        UniqueConstraint('rfq_id', name='uq_combo_fill_rfq'),
        CheckConstraint("direction IN ('BUY','SELL')", name='ck_combo_fill_direction'),
        CheckConstraint("state IN ('pending','confirmed','void')", name='ck_combo_fill_state'),
        CheckConstraint("source IN ('signed_order','quote_rebuilt')", name='ck_combo_fill_source'),
        CheckConstraint('cost > 0 AND size > 0', name='ck_combo_fill_amounts'),
        Index('ix_combo_fills_state', 'state'),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    rfq_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('combo_rfqs.id', ondelete='RESTRICT'), nullable=False
    )
    quote_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    direction: Mapped[str] = mapped_column(String(4), nullable=False)
    cost: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    size: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    source: Mapped[str] = mapped_column(String(24), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    tx_hash: Mapped[str | None] = mapped_column(String(255))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ComboEvent(Base):
    __tablename__ = 'combo_events'
    __table_args__ = (Index('ix_combo_events_rfq_time', 'rfq_id', 'created_at'),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    rfq_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('combo_rfqs.id', ondelete='RESTRICT'), nullable=False
    )
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    code: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class RedeemRequest(Base):
    """整仓赎回记录；同一钱包同一 condition 或组合 position 只允许一条。"""

    __tablename__ = 'redeem_requests'
    __table_args__ = (
        UniqueConstraint('wallet_id', 'target_type', 'target_ref', name='uq_redeem_target'),
        UniqueConstraint('tx_hash', name='uq_redeem_tx'),
        CheckConstraint("target_type IN ('single','combo')", name='ck_redeem_target_type'),
        CheckConstraint("state IN ('submitting','confirmed','rejected','unknown')", name='ck_redeem_state'),
        CheckConstraint("wallet_address ~ '^0x[0-9a-fA-F]{40}$'", name='ck_redeem_wallet'),
        CheckConstraint("tx_hash IS NULL OR tx_hash ~ '^0x[0-9a-f]{64}$'", name='ck_redeem_tx_hash'),
        CheckConstraint("condition_id IS NULL OR condition_id ~ '^0x[0-9a-fA-F]{64}$'", name='ck_redeem_condition'),
        CheckConstraint('shares > 0', name='ck_redeem_shares'),
        Index('ix_redeem_state_created', 'state', text('created_at DESC')),
        Index('ix_redeem_intent', 'intent_id'),
        Index('ix_redeem_combo', 'combo_rfq_id'),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    wallet_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    wallet_address: Mapped[str] = mapped_column(String(42), nullable=False)
    target_type: Mapped[str] = mapped_column(String(16), nullable=False)
    target_ref: Mapped[str] = mapped_column(String(78), nullable=False)
    intent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey('trade_intents.id', ondelete='RESTRICT')
    )
    combo_rfq_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey('combo_rfqs.id', ondelete='RESTRICT')
    )
    condition_id: Mapped[str | None] = mapped_column(String(66))
    outcome_index: Mapped[int | None] = mapped_column(Integer)
    position_id: Mapped[str | None] = mapped_column(String(78))
    shares: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    client_request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    tx_hash: Mapped[str | None] = mapped_column(String(66))
    transaction_id: Mapped[str | None] = mapped_column(String(128))
    payout: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    collateral_before: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    collateral_balance: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    error_code: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FootballOu45Snapshot(Base):
    """每日北京时间 19:00 / 20:00 / 21:00 足球赛事【全场总进球大小】O/U 4.5 价格快照。"""

    __tablename__ = 'football_ou45_snapshots'
    __table_args__ = (
        UniqueConstraint('game_id', 'snapshot_date', 'slot_hour', name='uq_football_ou45_game_slot'),
        CheckConstraint('slot_hour IN (19, 20, 21)', name='ck_football_ou45_slot_hour'),
        CheckConstraint("status IN ('recorded','market_missing','source_error')", name='ck_football_ou45_status'),
        Index('ix_football_ou45_date_slot', 'snapshot_date', 'slot_hour', 'captured_at'),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    game_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey('games.id', ondelete='RESTRICT'), nullable=False
    )
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    slot_hour: Mapped[int] = mapped_column(Integer, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    line: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False, server_default='4.5')
    market_question: Mapped[str | None] = mapped_column(Text)
    over_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))
    under_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 6))
    accepting_orders: Mapped[bool | None] = mapped_column(Boolean)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(80))


# These tables are queried with SQL, but are also part of Alembic's schema metadata.
_wallet_combo_activity = Table(
    'wallet_combo_activity', Base.metadata,
    Column('wallet', Text, primary_key=True),
    Column('tx', Text, primary_key=True),
    Column('token', Text, primary_key=True),
    Column('side', Text, primary_key=True),
    Column('traded_at', DateTime(timezone=True), nullable=False),
    Column('title', Text, nullable=False),
    Column('size', Numeric, nullable=False),
    Column('amount', Numeric, nullable=False),
    Column('legs', JSONB, nullable=False),
)
Index('ix_wallet_combo_activity_time', _wallet_combo_activity.c.traded_at.desc())
Table(
    'wallet_combo_sync', Base.metadata,
    Column('wallet', Text, primary_key=True),
    Column('succeeded_at', DateTime(timezone=True), nullable=False),
)
Table(
    'external_order_sync', Base.metadata,
    Column('wallet_id', UUID(as_uuid=True), primary_key=True),
    Column('attempted_at', DateTime(timezone=True)),
    Column('succeeded_at', DateTime(timezone=True)),
    Column('error', String(80)),
)
