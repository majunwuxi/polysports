"""用户维护的球队资料：用于显示和赛果候选的精确别名扩展，不参与交易身份自动确认。"""

from __future__ import annotations

import json
import unicodedata
from functools import lru_cache
from pathlib import Path

# Polymarket NBA 比赛使用球队简称；仅映射到用户提供目录中的明确全名。
NBA_SHORT_NAMES = {
    'Hawks': 'Atlanta Hawks',
    'Celtics': 'Boston Celtics',
    'Nets': 'Brooklyn Nets',
    'Hornets': 'Charlotte Hornets',
    'Bulls': 'Chicago Bulls',
    'Cavaliers': 'Cleveland Cavaliers',
    'Mavericks': 'Dallas Mavericks',
    'Nuggets': 'Denver Nuggets',
    'Pistons': 'Detroit Pistons',
    'Warriors': 'Golden State Warriors',
    'Rockets': 'Houston Rockets',
    'Pacers': 'Indiana Pacers',
    'Clippers': 'Los Angeles Clippers',
    'Lakers': 'Los Angeles Lakers',
    'Grizzlies': 'Memphis Grizzlies',
    'Heat': 'Miami Heat',
    'Bucks': 'Milwaukee Bucks',
    'Timberwolves': 'Minnesota Timberwolves',
    'Pelicans': 'New Orleans Pelicans',
    'Knicks': 'New York Knicks',
    'Thunder': 'Oklahoma City Thunder',
    'Magic': 'Orlando Magic',
    '76ers': 'Philadelphia 76ers',
    'Suns': 'Phoenix Suns',
    'Trail Blazers': 'Portland Trail Blazers',
    'Kings': 'Sacramento Kings',
    'Spurs': 'San Antonio Spurs',
    'Raptors': 'Toronto Raptors',
    'Jazz': 'Utah Jazz',
    'Wizards': 'Washington Wizards',
}


def _normal(value: str) -> str:
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def _match_normal(value: str) -> str:
    return ' '.join(''.join(c if c.isalnum() else ' ' for c in unicodedata.normalize('NFKC', value).casefold()).split())


def _football_records():
    root = Path(__file__).parent / 'team_data'
    return json.loads((root / 'football.json').read_text(encoding='utf-8'))


@lru_cache(maxsize=1)
def _football_alias_indexes():
    variants_by_name: dict[str, frozenset[str] | None] = {}
    alias_targets: dict[str, str | None] = {}
    for item in _football_records().values():
        if not isinstance(item, dict):
            continue
        name = item.get('name_en')
        if not isinstance(name, str) or not name.strip():
            continue
        primary = _match_normal(name)
        raw_aliases = item.get('aliases')
        aliases = raw_aliases if isinstance(raw_aliases, list) else []
        variants = frozenset(
            value
            for candidate in [name, *aliases]
            if isinstance(candidate, str) and (value := _match_normal(candidate))
        )
        if primary in variants_by_name and variants_by_name[primary] != variants:
            variants_by_name[primary] = None
        else:
            variants_by_name[primary] = variants
        for key in variants:
            if key in alias_targets and alias_targets[key] != primary:
                alias_targets[key] = None
            else:
                alias_targets[key] = primary
    return variants_by_name, alias_targets


def football_name_variants(name: str) -> set[str]:
    """Return exact normalized aliases for one unambiguous football team."""
    variants_by_name, alias_targets = _football_alias_indexes()
    target = alias_targets.get(_match_normal(name))
    if target is None:
        return set()
    variants = variants_by_name.get(target)
    return set(variants) if variants else set()


def build_index(sport: str, records, *, include_aliases: bool = False) -> dict[str, dict | None]:
    index: dict[str, dict | None] = {}
    for item in records:
        if not isinstance(item, dict) or (sport == 'nba' and item.get('league') != 'nba'):
            continue
        name = item.get('name_en')
        if not isinstance(name, str) or not name.strip():
            continue
        keys = [_normal(name)]
        if include_aliases:
            aliases = item.get('aliases')
            if isinstance(aliases, list):
                keys.extend(_normal(value) for value in aliases if isinstance(value, str) and value.strip())
        # 同名记录不根据模糊线索猜测球队身份；同一记录的重复键不视为冲突。
        for key in keys:
            if key in index and index[key] is not item:
                index[key] = None
            else:
                index[key] = item
    return index


@lru_cache(maxsize=1)
def _nba_alias_indexes():
    """Map each normalized NBA name/alias to its authoritative English name.

    balldontlie reports ``LA Clippers`` while Polymarket reports ``Clippers``;
    both resolve to ``Los Angeles Clippers`` here. Any alias shared by two
    teams is dropped instead of guessed.
    """
    basketball = json.loads((Path(__file__).parent / 'team_data' / 'basketball.json').read_text(encoding='utf-8'))
    variants_by_name: dict[str, frozenset[str] | None] = {}
    alias_targets: dict[str, str | None] = {}
    for item in basketball:
        if not isinstance(item, dict) or item.get('league') != 'nba':
            continue
        name = item.get('name_en')
        if not isinstance(name, str) or not name.strip():
            continue
        primary = _normal(name)
        raw_aliases = item.get('aliases')
        aliases = raw_aliases if isinstance(raw_aliases, list) else []
        variants = frozenset(
            value for candidate in [name, *aliases] if isinstance(candidate, str) and (value := _normal(candidate))
        )
        if not variants:
            continue
        if primary in variants_by_name and variants_by_name[primary] != variants:
            variants_by_name[primary] = None
        else:
            variants_by_name[primary] = variants
        for key in variants:
            if key in alias_targets and alias_targets[key] != primary:
                alias_targets[key] = None
            else:
                alias_targets[key] = primary
    return variants_by_name, alias_targets


def nba_name_variants(name: str) -> set[str]:
    """Return exact normalized aliases for one unambiguous NBA team."""
    variants_by_name, alias_targets = _nba_alias_indexes()
    target = alias_targets.get(_normal(name))
    if target is None:
        return set()
    variants = variants_by_name.get(target)
    return set(variants) if variants else set()


def _slim_directory(entries: dict[str, dict | None]) -> dict[str, tuple[str | None, str | None] | None]:
    slim: dict[str, tuple[str | None, str | None] | None] = {}
    for key, item in entries.items():
        if item is None:
            slim[key] = None
            continue
        raw_name = item.get('name_zh')
        name_zh = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None
        raw_logo = item.get('logo')
        logo = raw_logo if isinstance(raw_logo, str) and raw_logo.startswith('https://') else None
        slim[key] = (name_zh, logo)
    return slim


@lru_cache(maxsize=1)
def _directories():
    root = Path(__file__).parent / 'team_data'
    basketball = json.loads((root / 'basketball.json').read_text(encoding='utf-8'))
    nba = _slim_directory(build_index('nba', basketball))
    for short, full in NBA_SHORT_NAMES.items():
        key, full_key = _normal(short), _normal(full)
        if key not in nba and nba.get(full_key):
            nba[key] = nba[full_key]
    football = _slim_directory(build_index('football', _football_records().values(), include_aliases=True))
    return {'football': football, 'nba': nba}


def display_team(team) -> dict:
    match = _directories().get(team.sport, {}).get(_normal(team.source_name))
    name_zh, logo, name_source = team.name_zh, team.logo_url, 'manual' if team.name_zh else None
    if match:
        candidate_name, candidate_logo = match
        if not name_zh and candidate_name:
            name_zh, name_source = candidate_name, 'sportsmatch'
        placeholder = logo == 'https://polymarket-upload.s3.us-east-2.amazonaws.com/soccer-ball.png'
        if (not logo or placeholder) and candidate_logo:
            logo = candidate_logo
    return {
        'id': str(team.id),
        'sport': team.sport,
        'source_name': team.source_name,
        'name_zh': name_zh,
        'name_zh_source': name_source,
        'translation_status': team.translation_status,
        'logo_url': logo,
    }
