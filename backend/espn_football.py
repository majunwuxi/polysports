"""Public ESPN soccer scoreboard fallback when API-Football daily quota is exhausted."""

from __future__ import annotations

import time
import unicodedata
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

from .gamma import normal
from .result_binding import _team_names
from .sports_sources import SourceError, SourceGame, SourceTeam, network_error_code, retry_delay, timestamp

COMPETITION_TO_ESPN_SLUG = {
    '306': 'eng.1',
    '1494': 'ger.1',
    '101962': 'ita.1',
    '780': 'esp.1',
    '102070': 'fra.1',
    '101735': 'ned.1',
    '101772': 'por.1',
    '104930': 'swe.1',
    '102651': 'nor.1',
    '105243': 'fin.1',
    '1234': 'uefa.champions',
    '100977': 'uefa.champions',
    '101787': 'uefa.europa',
    '102763': 'uefa.europa.conf',
    '104937': 'afc.champions',
    '102232': 'fifa.world',
    '102544': 'fifa.worldq.uefa',
    '102540': 'fifa.worldq.caf',
    '101680': 'fifa.worldq.afc',
    '101280': 'fifa.worldq.concacaf',
    '100787': 'fifa.worldq.conmebol',
    '104327': 'fifa.worldq.ofc',
    '104316': 'uefa.euro',
    '100816': 'uefa.nations',
    '102648': 'bra.1',
    '102561': 'arg.1',
    '100100': 'usa.1',
}

ESPN_SCOREBOARD_CACHE_TTL_SECONDS = 150
ESPN_SCOREBOARD_CACHE_MAX_ENTRIES = 32
_espn_scoreboard_cache: dict[tuple[str, str], tuple[float, list[dict]]] = {}
_espn_league_names: dict[tuple[str, str], str | None] = {}

_ESPN_STATUS_MAP = {
    'STATUS_FULL_TIME': ('finished', 'FT'),
    'STATUS_FINAL': ('finished', 'FT'),
    'STATUS_FINAL_AET': ('finished', 'AET'),
    'STATUS_FINAL_PEN': ('finished', 'PEN'),
    'STATUS_SCHEDULED': ('scheduled', 'NS'),
    'STATUS_FIRST_HALF': ('live', 'STATUS_FIRST_HALF'),
    'STATUS_HALFTIME': ('live', 'STATUS_HALFTIME'),
    'STATUS_SECOND_HALF': ('live', 'STATUS_SECOND_HALF'),
    'STATUS_IN_PROGRESS': ('live', 'STATUS_IN_PROGRESS'),
    'STATUS_OVERTIME': ('live', 'STATUS_OVERTIME'),
    'STATUS_END_OF_REGULATION': ('live', 'STATUS_END_OF_REGULATION'),
    'STATUS_POSTPONED': ('postponed', 'PST'),
    'STATUS_CANCELED': ('cancelled', 'CANC'),
    'STATUS_ABANDONED': ('cancelled', 'CANC'),
    'STATUS_SUSPENDED': ('cancelled', 'CANC'),
}


def clear_espn_scoreboard_cache() -> None:
    _espn_scoreboard_cache.clear()
    _espn_league_names.clear()


_CLUB_AFFIXES = frozenset({
    'fc', 'cf', 'sc', 'afc', 'ac', 'as', 'fk', 'sk', 'bk', 'sv', 'bv',
    'vfl', 'vfb', 'tsg', 'fsv', 'rc', 'cd', 'ca', 'ud', 'us', 'ss', 'ssc',
    'uc', 'sd', 'rcd', 'ogc', 'osc', 'kv', 'vv', 'if', 'ik', 'ff', 'gf',
    'hnk', 'kf', 'nk', 'cs', 'rsc', 'krc', 'acf', 'fbc', 'srl',
    'club', 'calcio', 'fotball', 'futbol', 'fodbold', 'football', 'sport',
})


def _ascii_fold(value: str) -> str:
    stripped = ''.join(ch for ch in unicodedata.normalize('NFKD', value) if not unicodedata.combining(ch))
    return normal(stripped)


def _strip_club_affixes(value: str) -> str:
    folded = _ascii_fold(value)
    cleaned = ''.join(ch if ch.isalnum() else ' ' for ch in folded)
    tokens = [
        tok for tok in cleaned.split()
        if tok not in _CLUB_AFFIXES and not (len(tok) == 4 and tok.isdecimal() and 1850 <= int(tok) <= 2029)
    ]
    result = ' '.join(tokens)
    return result if len(result) >= 3 else ''


def fetch_espn_scoreboard(client: httpx.Client, slug: str, day: date) -> list[dict]:
    date_token = day.strftime('%Y%m%d')
    cache_key = (slug, date_token)
    now_mono = time.monotonic()
    cached = _espn_scoreboard_cache.get(cache_key)
    if cached and now_mono < cached[0]:
        return cached[1]
    url = f'https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard'
    try:
        response = client.get(url, params={'dates': date_token}, timeout=15.0, follow_redirects=False)
        if response.status_code != 200:
            raise SourceError('http_' + str(response.status_code), retry_delay(response))
        body = response.json()
    except httpx.TimeoutException as exc:
        raise SourceError('timeout') from exc
    except httpx.RequestError as exc:
        raise SourceError(network_error_code(exc)) from exc
    except ValueError as exc:
        raise SourceError('invalid_json') from exc
    if not isinstance(body, dict):
        raise SourceError('invalid_response')
    raw_events = body.get('events')
    events = [item for item in raw_events if isinstance(item, dict)] if isinstance(raw_events, list) else []
    leagues = body.get('leagues')
    default_league = None
    if isinstance(leagues, list) and leagues and isinstance(leagues[0], dict):
        raw_name = leagues[0].get('name') or leagues[0].get('abbreviation')
        if isinstance(raw_name, str) and raw_name.strip():
            default_league = raw_name.strip()
    if len(_espn_scoreboard_cache) >= ESPN_SCOREBOARD_CACHE_MAX_ENTRIES and cache_key not in _espn_scoreboard_cache:
        oldest = min(_espn_scoreboard_cache, key=lambda item: _espn_scoreboard_cache[item][0])
        _espn_scoreboard_cache.pop(oldest, None)
        _espn_league_names.pop(oldest, None)
    _espn_scoreboard_cache[cache_key] = (now_mono + ESPN_SCOREBOARD_CACHE_TTL_SECONDS, events)
    _espn_league_names[cache_key] = default_league
    return events


def _competitor_names(team_obj: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for field in ('displayName', 'shortDisplayName', 'name', 'location'):
        value = team_obj.get(field)
        if isinstance(value, str) and value.strip():
            names.add(value.strip())
    return names


def _parse_espn_score(raw: Any) -> int | None:
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    if isinstance(raw, str) and raw.strip().isdecimal():
        return int(raw.strip())
    return None


def _parse_espn_event(
    event: dict[str, Any], *, default_league_name: str | None = None
) -> tuple[SourceGame, set[str], set[str]] | None:
    event_id = event.get('id')
    competitions = event.get('competitions')
    if not event_id or not isinstance(competitions, list) or not competitions or not isinstance(competitions[0], dict):
        return None
    comp = competitions[0]
    raw_date = comp.get('date') or event.get('date')
    try:
        starts_at = timestamp(raw_date)
    except SourceError:
        return None
    status_name = str(((comp.get('status') or {}).get('type') or {}).get('name') or '')
    status, provider_status = _ESPN_STATUS_MAP.get(status_name, ('unknown', status_name or 'UNKNOWN'))

    competitors = comp.get('competitors')
    if not isinstance(competitors, list):
        return None
    home_row = next((c for c in competitors if isinstance(c, dict) and c.get('homeAway') == 'home'), None)
    away_row = next((c for c in competitors if isinstance(c, dict) and c.get('homeAway') == 'away'), None)
    if not home_row or not away_row:
        return None
    home_team = home_row.get('team') if isinstance(home_row.get('team'), dict) else {}
    away_team = away_row.get('team') if isinstance(away_row.get('team'), dict) else {}
    home_label = str(home_team.get('displayName') or home_team.get('name') or '').strip()
    away_label = str(away_team.get('displayName') or away_team.get('name') or '').strip()
    if not home_label or not away_label:
        return None

    home_score = away_score = None
    if status in ('live', 'finished'):
        home_score = _parse_espn_score(home_row.get('score'))
        away_score = _parse_espn_score(away_row.get('score'))
        if status == 'finished' and (home_score is None or away_score is None):
            return None

    home_candidates = _competitor_names(home_team)
    away_candidates = _competitor_names(away_team)
    league_info = event.get('league') if isinstance(event.get('league'), dict) else None
    raw_league_name = (league_info or {}).get('name') or (league_info or {}).get('abbreviation') or default_league_name
    league_name = raw_league_name.strip() if isinstance(raw_league_name, str) and raw_league_name.strip() else None
    game = SourceGame(
        provider='espn_football',
        sport='football',
        external_id=str(event_id),
        starts_at=starts_at,
        status=status,
        provider_status=provider_status,
        home=SourceTeam(str(home_team.get('id') or home_label), home_label, None),
        away=SourceTeam(str(away_team.get('id') or away_label), away_label, None),
        league_id=None,
        league_name=league_name,
        league_logo=None,
        home_score=home_score,
        away_score=away_score,
    )
    return game, home_candidates, away_candidates


def _espn_dates_for(starts_at: datetime) -> tuple[datetime, list[date]]:
    utc_start = starts_at.astimezone(UTC) if starts_at.tzinfo else starts_at.replace(tzinfo=UTC)
    # ESPN scoreboard dates follow US Eastern calendar days (UTC-5/UTC-4), so matches
    # kicking off in early UTC hours (e.g. MLS / Americas evening games) appear under
    # the previous calendar date.
    days = sorted({
        (utc_start - timedelta(hours=8)).date(),
        utc_start.date(),
        (utc_start + timedelta(hours=2)).date(),
    })
    return utc_start, days


def _espn_slugs_for(league_external_id: str | None) -> list[str]:
    slugs: list[str] = []
    mapped_slug = COMPETITION_TO_ESPN_SLUG.get(str(league_external_id)) if league_external_id else None
    if mapped_slug:
        slugs.append(mapped_slug)
    slugs.append('all')
    return slugs


def find_espn_football_candidates(
    client: httpx.Client,
    starts_at: datetime,
    home_name: str,
    away_name: str,
    *,
    league_external_id: str | None = None,
    home_aliases: set[str] | None = None,
    away_aliases: set[str] | None = None,
    diagnostics: dict | None = None,
) -> list[SourceGame]:
    home_exact = _team_names('football', home_name, home_aliases)
    away_exact = _team_names('football', away_name, away_aliases)
    home_folded = {folded for val in home_exact if (folded := _ascii_fold(val))}
    away_folded = {folded for val in away_exact if (folded := _ascii_fold(val))}
    home_stripped = {stripped for val in home_exact if (stripped := _strip_club_affixes(val))}
    away_stripped = {stripped for val in away_exact if (stripped := _strip_club_affixes(val))}
    utc_start, days = _espn_dates_for(starts_at)

    for slug in _espn_slugs_for(league_external_id):
        exact_matched: dict[str, SourceGame] = {}
        stripped_matched: dict[str, SourceGame] = {}
        for day in days:
            events = fetch_espn_scoreboard(client, slug, day)
            default_league = _espn_league_names.get((slug, day.strftime('%Y%m%d')))
            for event in events:
                parsed = _parse_espn_event(event, default_league_name=default_league)
                if not parsed:
                    continue
                game, ev_home_names, ev_away_names = parsed
                if not game.external_id.isdecimal():
                    continue
                if abs((game.starts_at - utc_start).total_seconds()) > 7200:
                    continue
                home_ok = any(normal(c) in home_exact or _ascii_fold(c) in home_folded for c in ev_home_names)
                away_ok = any(normal(c) in away_exact or _ascii_fold(c) in away_folded for c in ev_away_names)
                if home_ok and away_ok:
                    exact_matched[game.external_id] = game
                    continue
                if home_stripped and away_stripped:
                    home_s = any((s := _strip_club_affixes(c)) and s in home_stripped for c in ev_home_names)
                    away_s = any((s := _strip_club_affixes(c)) and s in away_stripped for c in ev_away_names)
                    if home_s and away_s:
                        stripped_matched[game.external_id] = game
        if exact_matched:
            if diagnostics is not None:
                diagnostics['matched_slug'] = slug
                diagnostics['match_mode'] = 'exact'
            return sorted(exact_matched.values(), key=lambda item: (item.starts_at, item.external_id))
        if stripped_matched:
            if diagnostics is not None:
                diagnostics['matched_slug'] = slug
                diagnostics['match_mode'] = 'affix_stripped'
            return sorted(stripped_matched.values(), key=lambda item: (item.starts_at, item.external_id))
    return []


def fetch_espn_football_result(
    client: httpx.Client,
    starts_at: datetime,
    home_name: str,
    away_name: str,
    *,
    league_external_id: str | None = None,
    home_aliases: set[str] | None = None,
    away_aliases: set[str] | None = None,
) -> SourceGame | None:
    matches = find_espn_football_candidates(
        client,
        starts_at,
        home_name,
        away_name,
        league_external_id=league_external_id,
        home_aliases=home_aliases,
        away_aliases=away_aliases,
    )
    return matches[0] if len(matches) == 1 else None


def fetch_espn_football_by_id(
    client: httpx.Client,
    event_id: str,
    starts_at: datetime,
    *,
    league_external_id: str | None = None,
) -> SourceGame:
    if not isinstance(event_id, str) or not event_id.isdecimal():
        raise SourceError('invalid_identity')
    _, days = _espn_dates_for(starts_at)
    for slug in _espn_slugs_for(league_external_id):
        for day in days:
            events = fetch_espn_scoreboard(client, slug, day)
            default_league = _espn_league_names.get((slug, day.strftime('%Y%m%d')))
            for event in events:
                if str(event.get('id') or '') != event_id:
                    continue
                parsed = _parse_espn_event(event, default_league_name=default_league)
                if parsed:
                    return parsed[0]
    raise SourceError('fixture_unavailable')
