import argparse
import os
import shutil
import requests
import socket
from dotenv import load_dotenv
load_dotenv()
import scixplorer
from scixplorer import Document
from bs4 import BeautifulSoup
from geopy.geocoders import OpenCage
import sqlite3
import json
import sys
import time
import html
import re
from datetime import datetime, timezone, timedelta, date
from collections import Counter


def configure_proxy():
    """Choose the network route used for SciX, OpenCage and arXiv.

    Those services are reachable directly from most networks, but not from
    mainland China, where the local xray/V2rayU client is required. Set
    USE_PROXY=1 in .env to route through it, leave USE_PROXY=0 to connect
    directly, and set PROXY_URL to point at a different endpoint.
    """
    proxy_url = os.getenv('PROXY_URL', 'http://127.0.0.1:1080').strip()
    use_proxy = os.getenv('USE_PROXY', '0').strip().lower() in ('1', 'true', 'yes', 'on')

    if not use_proxy:
        for var in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY',
                    'http_proxy', 'https_proxy', 'all_proxy'):
            os.environ.pop(var, None)
        return

    host, _, port = proxy_url.split('://', 1)[-1].partition(':')
    try:
        socket.create_connection((host, int(port or 80)), timeout=3).close()
    except (OSError, ValueError) as exc:
        sys.exit(f'USE_PROXY=1 but {proxy_url} is unreachable ({exc}).\n'
                 'Start V2rayU/xray, or set USE_PROXY=0 in .env to connect directly.')

    for var in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        os.environ[var] = proxy_url
    print(f'Routing API requests through {proxy_url}')


DEBUG = False

# SciX library holding this site's papers of record.
LIBRARY_ID = 'YerdvMdJT0OSANk-sClvaw'

# Papers where I share first authorship although ADS lists another author first.
# Every author except me counts as a collaborator; the value is my position in
# the ADS author list, which is also the index of my affiliation entry.
CO_FIRST_AUTHOR_INDEX = {
    # A Disappearing Act: Constraints From "Missing" Flares of Repeating
    # Partial TDE Candidates.
    '2026arXiv260606578H': 1,
}

scixplorer.config.token = os.getenv('ADS_DEV_KEY')

db_path = os.path.join(os.path.dirname(__file__), 'papers.db')
conn = sqlite3.connect(db_path)
cursor = conn.cursor()

cursor.execute('''
    CREATE TABLE IF NOT EXISTS papers (
        bibcode TEXT PRIMARY KEY,
        title TEXT,
        affiliations TEXT,
        arxiv_id TEXT
    )
''')
try:
    cursor.execute('ALTER TABLE papers ADD COLUMN arxiv_id TEXT')
except sqlite3.OperationalError:
    pass

cursor.execute('''
    CREATE TABLE IF NOT EXISTS meta (
        key TEXT PRIMARY KEY,
        value TEXT
    )
''')
cursor.execute('''
    CREATE TABLE IF NOT EXISTS paper_institutes (
        bibcode TEXT,
        institute TEXT,
        category TEXT,
        source TEXT
    )
''')
cursor.execute('''
    CREATE TABLE IF NOT EXISTS citing_institutes (
        institute TEXT PRIMARY KEY,
        count INTEGER
    )
''')
cursor.execute('''
    CREATE TABLE IF NOT EXISTS collaborator_institutes (
        institute TEXT PRIMARY KEY,
        count INTEGER
    )
''')
cursor.execute('''
    CREATE TABLE IF NOT EXISTS geocache (
        institute TEXT PRIMARY KEY,
        lat REAL,
        lon REAL
    )
''')
cursor.execute('''
    CREATE TABLE IF NOT EXISTS manual_affiliations (
        bibcode TEXT,
        category TEXT,
        institute TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (bibcode, category)
    )
''')
cursor.execute('''
    CREATE TABLE IF NOT EXISTS citation_records (
        citing_bibcode TEXT,
        cited_bibcode TEXT,
        citing_title TEXT,
        cited_title TEXT,
        citing_date TEXT,
        citing_pubdate TEXT,
        citing_year TEXT,
        ads_entry_date TEXT,
        ads_update_date TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (citing_bibcode, cited_bibcode)
    )
''')
cursor.execute('''
    CREATE TABLE IF NOT EXISTS paper_aliases (
        alias_bibcode TEXT PRIMARY KEY,
        canonical_bibcode TEXT NOT NULL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )
''')
for column, coltype in (
    ('citing_title', 'TEXT'),
    ('cited_title', 'TEXT'),
    ('citing_date', 'TEXT'),
    ('citing_pubdate', 'TEXT'),
    ('citing_year', 'TEXT'),
    ('ads_entry_date', 'TEXT'),
    ('ads_update_date', 'TEXT'),
    ('created_at', 'TEXT DEFAULT CURRENT_TIMESTAMP'),
):
    try:
        cursor.execute(f'ALTER TABLE citation_records ADD COLUMN {column} {coltype}')
    except sqlite3.OperationalError:
        pass

_NON_AFFILIATION = {
    'Authors contributed equally.',
    'Authors contributed equally',
    'These authors contributed equally to this work.',
    'These authors contributed equally to this work',
    'CCAPP Fellow',
    'and',
    'Affiliations are listed at the end of the paper',
    'Affiliations are listed at the end of the paper.',
    'Affiliations can be found after the references',
    'Affiliations can be found after the references.',
}

_EMAIL_RE = re.compile(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$')
_LEADING_NUM = re.compile(r'^\d+')
_AFFIL_PREFIX = re.compile(r'^\d*affiliation:', re.IGNORECASE)
_LATEX_MACRO = re.compile(r'\\[a-zA-Z]+')
# Placeholder telling the reader that the real affiliations live elsewhere.
_AFTER_REFS_RE = re.compile(
    r'affiliations? (?:can be found|are listed|are given|are provided|are shown|'
    r'are available|appear|follow|are at the end)\b',
    re.IGNORECASE,
)
_COLLAB_LABEL = re.compile(r'^\([A-Z][A-Za-z ]+ Collaboration\)$')
_FELLOWSHIP_RE = re.compile(r'\b(?:finesst|fellows?|fellowships?)\b', re.IGNORECASE)
_CONCATENATED_AFF_RE = re.compile(r'[A-Za-z]{2,}\d{1,2}[A-Z][a-z]')
_MAX_AFFILIATION_LEN = 400

_AFF_KEYWORDS = (
    'university', 'universität', 'université', 'college', 'institute', 'institut',
    'laboratory', 'laboratoire', 'observatory', 'department', 'département',
    'center', 'centre', 'faculty', 'school', 'academy', 'hospital',
    'campus', 'corporation', 'foundation', 'agency', 'authority',
    'committee', 'consortium', 'society', 'division', 'section',
    'bureau', 'office', 'ministry',
)


def clean_aff(aff_str):
    if not aff_str or aff_str == '-' or aff_str == '[' or aff_str.strip() == '':
        return None
    stripped = aff_str.strip()
    stripped = _AFFIL_PREFIX.sub('', stripped).strip()
    stripped = _LEADING_NUM.sub('', stripped).strip()
    stripped = _LATEX_MACRO.sub('', stripped).strip()
    stripped = ' '.join(stripped.split())
    if len(stripped) > _MAX_AFFILIATION_LEN:
        return None
    if _CONCATENATED_AFF_RE.search(stripped):
        return None
    if stripped in _NON_AFFILIATION:
        return None
    if _AFTER_REFS_RE.search(stripped):
        return None
    if _EMAIL_RE.match(stripped):
        return None
    if _COLLAB_LABEL.match(stripped):
        return None
    lowered = stripped.lower()
    if len(stripped) <= 20 and not any(kw in lowered for kw in _AFF_KEYWORDS):
        return None
    return stripped


def is_fellowship_label(aff_str):
    return bool(aff_str and _FELLOWSHIP_RE.search(aff_str))


def _get_arxiv_id(paper):
    if paper.identifier:
        for ident in paper.identifier:
            if ident.startswith('arXiv:'):
                return ident[len('arXiv:'):]
    return None


def fetch_arxiv_affiliations(arxiv_id):
    """Per-author affiliations from the arXiv HTML rendering.

    Returns (affiliations, http_status). The list is aligned with the author
    order; entries can be None. Nothing is read from the LaTeX source: when the
    HTML page is missing or lists no affiliations the caller falls back to a
    manual entry.
    """
    try:
        resp = requests.get(f'https://arxiv.org/html/{arxiv_id}', timeout=20)
    except requests.RequestException:
        return None, None
    if resp.status_code != 200:
        return None, resp.status_code

    try:
        soup = BeautifulSoup(resp.text, 'lxml')
    except Exception:
        soup = BeautifulSoup(resp.text, 'html.parser')

    creators = soup.select('.ltx_authors .ltx_creator')
    if not creators:
        return None, resp.status_code

    affiliations = []
    for creator in creators:
        nodes = creator.select('.ltx_role_affiliation')
        text = ''
        for node in nodes:
            text = node.get_text(' ', strip=True)
            if text:
                break
        affiliations.append(text or None)

    return (affiliations if any(affiliations) else None), resp.status_code


COUNTRY_KEYWORDS = sorted([
    ("People's Republic of China", "cn"),
    ("P.R. China", "cn"),
    ("United States of America", "us"),
    ("United States", "us"),
    ("United Kingdom", "gb"),
    ("South Korea", "kr"),
    ("Australia", "au"),
    ("New Zealand", "nz"),
    ("Netherlands", "nl"),
    ("Switzerland", "ch"),
    ("South Africa", "za"),
    ("Saudi Arabia", "sa"),
    ("China", "cn"),
    ("Japan", "jp"),
    ("Germany", "de"),
    ("Deutschland", "de"),
    ("France", "fr"),
    ("Italy", "it"),
    ("Spain", "es"),
    ("Canada", "ca"),
    ("Korea", "kr"),
    ("India", "in"),
    ("Russia", "ru"),
    ("Taiwan", "tw"),
    ("Ireland", "ie"),
    ("Sweden", "se"),
    ("Israel", "il"),
    ("Poland", "pl"),
    ("Portugal", "pt"),
    ("Denmark", "dk"),
    ("Norway", "no"),
    ("Finland", "fi"),
    ("Belgium", "be"),
    ("Austria", "at"),
    ("Turkey", "tr"),
    ("Brazil", "br"),
    ("Mexico", "mx"),
    ("Argentina", "ar"),
    ("Chile", "cl"),
    ("U.S.A.", "us"),
    ("U.S.", "us"),
    ("USA", "us"),
    ("NASA", "us"),
], key=lambda x: len(x[0]), reverse=True)

COUNTRY_BOUNDS = {
    'cn': (18, 54, 73, 135),
    'jp': (30, 46, 129, 146),
    'de': (47, 55, 5, 16),
    'gb': (49, 61, -8, 2),
    'ca': (42, 83, -141, -52),
    'us': (18, 72, -180, -66),
    'au': (-44, -10, 112, 155),
    'kr': (33, 39, 124, 132),
    'in': (7, 37, 68, 97),
    'fr': (42, 51, -5, 10),
    'it': (37, 47, 7, 19),
    'es': [
        (36, 44, -10, 5),       # Mainland Spain and Balearic Islands
        (27, 30, -19, -13),      # Canary Islands
    ],
    'se': (55, 69, 11, 25),
    'ch': (46, 48, 6, 11),
    'nl': (50, 54, 3, 8),
    'ru': (41, 82, 19, 190),
    'tw': (22, 26, 120, 122),
    'ie': (51, 56, -11, -5),
    'nz': (-48, -34, 166, 179),
    'za': (-35, -22, 16, 33),
    'sa': (16, 33, 35, 56),
    'il': (30, 34, 34, 36),
    'pl': (49, 55, 14, 24),
    'pt': (37, 43, -10, -6),
    'dk': (55, 58, 8, 15),
    'no': (57, 71, 4, 31),
    'fi': (60, 70, 19, 31),
    'be': (50, 52, 3, 6),
    'at': (46, 49, 10, 17),
    'tr': (36, 42, 26, 45),
    'br': (-34, 6, -74, -34),
    'mx': (15, 33, -119, -86),
    'ar': (-55, -22, -74, -53),
    'cl': (-56, -18, -76, -66),
}

MANUAL_GEOCODES = [
    ('marshall space flight center', 34.65083, -86.67278),
]


def detect_country(aff_str):
    for keyword, code in COUNTRY_KEYWORDS:
        if keyword in aff_str:
            return code
    return None


def in_bounds(lat, lon, bounds):
    if bounds and isinstance(bounds[0], (list, tuple)):
        return any(in_bounds(lat, lon, region) for region in bounds)
    lat_min, lat_max, lon_min, lon_max = bounds
    return lat_min <= lat <= lat_max and lon_min <= lon <= lon_max


def normalize_institute_name(institute: str) -> str:
    name = institute.split('<')[0].strip()
    name = name.split('orcid')[0].strip()
    name = name.split('ORCID')[0].strip()
    name = re.sub(r'\$\|\$', ' | ', name)
    name = re.sub(r'\$\\\|\$', ' | ', name)
    name = re.sub(r'\|\|', ' | ', name)
    name = re.sub(r'[∣│]', ' | ', name)
    name = re.sub(r'(?:\s*\|\s*)+', ' | ', name)
    name = re.sub(r'\\?\$[^$]*\\?\$', '', name)
    name = name.replace('$', '')
    name = re.sub(r'\\([&_~$%#:])', r'\1', name)
    name = re.sub(r'\\', '', name)
    name = re.sub(r'\S+@\S+', '', name)
    name = ' '.join(name.split())
    return name


_STOP_TOKENS = frozenset({'the', 'of', 'for', 'at', 'and', 'in', 'a', 'an', 'on', 'by', 'to', '&', '|'})


def _significant_tokens(name: str) -> set:
    tokens = set()
    for t in name.split():
        t = t.strip('.,;:!?()[]{}"\'')
        if len(t) >= 3 and t.lower() not in _STOP_TOKENS:
            tokens.add(t.lower())
    return tokens


def _is_manual_institute(cursor, institute):
    cursor.execute(
        "SELECT 1 FROM paper_institutes WHERE source = 'manual' AND institute = ? LIMIT 1",
        (institute,))
    return cursor.fetchone() is not None


def get_coordinates(institute, geolocator, cursor, conn):
    normalized = normalize_institute_name(institute)
    if not normalized:
        return None, None, False
    if _is_manual_institute(cursor, normalized):
        country_code = detect_country(normalized)
    else:
        if clean_aff(normalized) is None:
            cursor.execute('DELETE FROM geocache WHERE institute = ?', (normalized,))
            conn.commit()
            return None, None, True
        if is_fellowship_label(normalized):
            cursor.execute('DELETE FROM geocache WHERE institute = ?', (normalized,))
            conn.commit()
            return None, None, True
        country_code = detect_country(normalized)

    normalized_lower = normalized.lower()
    for key, lat, lon in MANUAL_GEOCODES:
        if key in normalized_lower:
            cursor.execute('INSERT OR REPLACE INTO geocache (institute, lat, lon) VALUES (?, ?, ?)',
                           (normalized, lat, lon))
            conn.commit()
            return lat, lon, True

    cursor.execute('SELECT lat, lon FROM geocache WHERE institute = ?', (normalized,))
    row = cursor.fetchone()
    if row:
        if country_code and country_code in COUNTRY_BOUNDS and not in_bounds(row[0], row[1], COUNTRY_BOUNDS[country_code]):
            print(f"  [!] Cached coordinates for '{normalized}' are outside {country_code} bounds; refreshing.")
            cursor.execute('DELETE FROM geocache WHERE institute = ?', (normalized,))
            conn.commit()
        else:
            return row[0], row[1], True

    if country_code and country_code not in COUNTRY_BOUNDS:
        print(f"  [!] No bounds defined for '{country_code}'; consider adding to COUNTRY_BOUNDS")

    country_bounds = COUNTRY_BOUNDS.get(country_code)

    input_tokens = _significant_tokens(normalized)
    if len(input_tokens) >= 2:
        cursor.execute('SELECT institute, lat, lon FROM geocache')
        best_match = None
        best_score = 0.0
        for raw, lat, lon in cursor.fetchall():
            if country_bounds and not in_bounds(lat, lon, country_bounds):
                continue
            cached_tokens = _significant_tokens(normalize_institute_name(raw))
            if not cached_tokens:
                continue
            overlap = len(input_tokens & cached_tokens) / len(input_tokens)
            if overlap > best_score and overlap >= 0.80:
                best_score = overlap
                best_match = (lat, lon)
        if best_match:
            cursor.execute('INSERT OR IGNORE INTO geocache (institute, lat, lon) VALUES (?, ?, ?)',
                           (normalized, best_match[0], best_match[1]))
            conn.commit()
            return best_match[0], best_match[1], True

    print(f"  Geocoding (API Call): '{institute}'")
    try:
        geo_kwargs = {'timeout': 10}
        if country_code:
            geo_kwargs['country'] = country_code

        loc = geolocator.geocode(normalized, **geo_kwargs)

        used_fallback = False
        parts = normalized.split(',')
        while (not loc or loc.raw.get('confidence', 10) < 4) and len(parts) > 1:
            parts.pop(0)
            simpler_institute = ','.join(parts).strip()
            simpler_loc = geolocator.geocode(simpler_institute, **geo_kwargs)
            if simpler_loc and simpler_loc.raw.get('confidence', 10) >= 4:
                loc = simpler_loc
                used_fallback = True
                break
            elif simpler_loc and (not loc or simpler_loc.raw.get('confidence', 0) > loc.raw.get('confidence', 0)):
                loc = simpler_loc
                used_fallback = True

        if loc:
            if country_bounds:
                if not in_bounds(loc.latitude, loc.longitude, country_bounds):
                    print(f"  [!] Geocoded '{normalized}' to ({loc.latitude}, {loc.longitude}) which is outside {country_code} bounds; discarding.")
                    return None, None, False

            US_INDICATORS = ['USA', 'United States', 'IL', 'IN', 'OH', 'MI', 'WI', 'MN', 'IA', 'MO',
                             'PA', 'NY', 'MA', 'CA', 'TX', 'FL', 'AZ', 'CO', 'WA', 'OR', 'Chicago',
                             'Evanston', 'Berkeley', 'Pasadena', 'Cambridge', 'Pittsburgh', 'Madison',
                             'Minneapolis', 'Columbus', 'Urbana', 'Syracuse', 'New York', 'Los Angeles',
                             'San Francisco', 'Boston', 'Seattle', 'Atlanta', 'Houston', 'Denver',
                             'Ann Arbor', 'Princeton', 'New Haven', 'Baltimore', 'Durham']
            US_CENTER_LAT, US_CENTER_LON = 37.12, -93.48
            if (abs(loc.latitude - US_CENTER_LAT) < 1.0
                    and abs(loc.longitude - US_CENTER_LON) < 1.0
                    and not any(ind in institute for ind in US_INDICATORS)):
                print(f"  [!] Result at center-of-US ({loc.latitude}, {loc.longitude}) for non-US address; discarding.")
                return None, None, False

            if used_fallback:
                print(f"  [!] Fallback used for '{normalized}' — resolved via '{simpler_institute}'")

            cursor.execute('INSERT OR IGNORE INTO geocache (institute, lat, lon) VALUES (?, ?, ?)',
                           (normalized, loc.latitude, loc.longitude))
            conn.commit()
            print(f"  Geocoded '{normalized}' to ({loc.latitude}, {loc.longitude})")
            return loc.latitude, loc.longitude, False
        else:
            print(f"  [!] Geocoding failed for '{normalized}'.")
            return None, None, False
    except Exception as e:
        print(f"  [!] Error geocoding '{normalized}': {e}")
        return None, None, False


def _ads_has_valid_aff(paper):
    if not paper.aff:
        return False
    for aff_str in paper.aff:
        aff_str = html.unescape(aff_str)
        if clean_aff(aff_str.split(';')[0]):
            return True
    return False


def _cached_aff_valid(cursor, bibcode, category):
    """True if the cached institute(s) still pass the affiliation filter."""
    cursor.execute(
        'SELECT institute FROM paper_institutes WHERE bibcode=? AND category=?',
        (bibcode, category))
    for row in cursor.fetchall():
        institute = row[0]
        if len(institute) > _MAX_AFFILIATION_LEN:
            continue
        if clean_aff(institute):
            return True
    return False


def _process_citing_affiliations(paper, cursor):
    bibcode = paper.bibcode

    # A hand-entered affiliation is authoritative: no ADS or arXiv lookup, and
    # the row is restored if an earlier run dropped it.
    manual = _find_manual_affiliation(cursor, bibcode, 'citing')
    if manual is not None:
        _store_affiliations(cursor, bibcode, 'citing', _parse_manual_answer(manual), 'manual')
        return 'manual'

    cursor.execute('SELECT source FROM paper_institutes WHERE bibcode=? AND category=?', (bibcode, 'citing'))
    existing = cursor.fetchone()

    if existing:
        old_source = existing[0]
        if not _cached_aff_valid(cursor, bibcode, 'citing'):
            if DEBUG:
                print(f"\n  [debug] {bibcode}: discarding invalid cached {old_source} affiliation(s)")
        elif old_source == 'ads':
            return 'ads'
        elif old_source == 'arxiv' and not _ads_has_valid_aff(paper):
            return 'arxiv'

    cursor.execute('DELETE FROM paper_institutes WHERE bibcode=? AND category=?', (bibcode, 'citing'))

    if paper.aff:
        for aff_str in paper.aff:
            aff_str = html.unescape(aff_str)
            first_aff = aff_str.split(';')[0]
            cleaned = clean_aff(first_aff)
            if cleaned:
                cursor.execute(
                    'INSERT INTO paper_institutes (bibcode, institute, category, source) VALUES (?, ?, ?, ?)',
                    (bibcode, cleaned, 'citing', 'ads'))
                return 'ads'

    arxiv_id = _get_arxiv_id(paper)
    if arxiv_id:
        affs, status = fetch_arxiv_affiliations(arxiv_id)
        if affs:
            for aff_text in affs:
                cleaned = clean_aff(aff_text) if aff_text else None
                if cleaned:
                    cursor.execute(
                        'INSERT INTO paper_institutes (bibcode, institute, category, source) VALUES (?, ?, ?, ?)',
                        (bibcode, cleaned, 'citing', 'arxiv'))
                    return 'arxiv'
        if DEBUG:
            if status is None:
                print(f"\n  [debug] {bibcode}: arXiv {arxiv_id}: request failed")
            elif status != 200:
                print(f"\n  [debug] {bibcode}: arXiv {arxiv_id}: HTTP {status}")
            else:
                print(f"\n  [debug] {bibcode}: arXiv {arxiv_id}: no affiliation data in HTML")

    if DEBUG:
        print(f"\n  [debug] {bibcode}: no usable affiliation; needs a manual entry")

    return None


def _process_collaborator_affiliations(paper, is_first_author, cursor):
    bibcode = paper.bibcode
    co_first_index = CO_FIRST_AUTHOR_INDEX.get(bibcode)

    # A hand-entered affiliation is authoritative and needs no lookup.
    manual = _find_manual_affiliation(cursor, bibcode, 'collaborator')
    if manual is not None:
        _store_affiliations(cursor, bibcode, 'collaborator',
                            _parse_manual_answer(manual), 'manual')
        return 'manual'

    cursor.execute('SELECT source FROM paper_institutes WHERE bibcode=? AND category=? LIMIT 1', (bibcode, 'collaborator'))
    existing = cursor.fetchone()

    # The override below is re-applied on every run, so it skips the cache.
    if existing and co_first_index is None:
        old_source = existing[0]
        if not _cached_aff_valid(cursor, bibcode, 'collaborator'):
            if DEBUG:
                print(f"\n  [debug] {bibcode}: discarding invalid cached {old_source} affiliation(s)")
        elif old_source == 'ads':
            # The cache is authoritative here: _load_own_paper_affiliations only
            # reads `aff` for papers whose ADS affiliation is not cached yet.
            return 'ads'
        elif old_source == 'arxiv' and not _ads_has_valid_aff(paper):
            return 'arxiv'

    cursor.execute('DELETE FROM paper_institutes WHERE bibcode=? AND category=?', (bibcode, 'collaborator'))

    def store(cleaned, source, added):
        if cleaned and cleaned not in added:
            added.add(cleaned)
            cursor.execute(
                'INSERT INTO paper_institutes (bibcode, institute, category, source) VALUES (?, ?, ?, ?)',
                (bibcode, cleaned, 'collaborator', source))

    if paper.aff:
        if co_first_index is not None:
            # Co-first authorship: every author except me is a collaborator.
            added = set()
            for index, aff_str in enumerate(paper.aff):
                if index == co_first_index:
                    continue
                store(clean_aff(html.unescape(aff_str).split(';')[0]), 'ads', added)
            if added:
                return 'ads'
        elif is_first_author:
            count = 0
            for aff_str in paper.aff[1:]:
                aff_str = html.unescape(aff_str)
                first_aff = aff_str.split(';')[0]
                cleaned = clean_aff(first_aff)
                if cleaned:
                    cursor.execute(
                        'INSERT INTO paper_institutes (bibcode, institute, category, source) VALUES (?, ?, ?, ?)',
                        (bibcode, cleaned, 'collaborator', 'ads'))
                    count += 1
            if count > 0:
                return 'ads'
        else:
            aff_str = html.unescape(paper.aff[0])
            first_aff = aff_str.split(';')[0]
            cleaned = clean_aff(first_aff)
            if cleaned:
                cursor.execute(
                    'INSERT INTO paper_institutes (bibcode, institute, category, source) VALUES (?, ?, ?, ?)',
                    (bibcode, cleaned, 'collaborator', 'ads'))
                return 'ads'

    arxiv_id = _get_arxiv_id(paper)
    if arxiv_id:
        affs, _ = fetch_arxiv_affiliations(arxiv_id)
        if affs:
            if co_first_index is not None:
                added = set()
                for index, aff_text in enumerate(affs):
                    if index == co_first_index:
                        continue
                    store(clean_aff(aff_text) if aff_text else None, 'arxiv', added)
                if added:
                    return 'arxiv'
            elif is_first_author:
                for aff_text in affs[1:]:
                    if aff_text:
                        cleaned = clean_aff(aff_text)
                        if cleaned:
                            cursor.execute(
                                'INSERT INTO paper_institutes (bibcode, institute, category, source) VALUES (?, ?, ?, ?)',
                                (bibcode, cleaned, 'collaborator', 'arxiv'))
                return 'arxiv'
            else:
                for aff_text in affs:
                    if aff_text:
                        cleaned = clean_aff(aff_text)
                        if cleaned:
                            cursor.execute(
                                'INSERT INTO paper_institutes (bibcode, institute, category, source) VALUES (?, ?, ?, ?)',
                                (bibcode, cleaned, 'collaborator', 'arxiv'))
                            return 'arxiv'

    if DEBUG:
        print(f"\n  [debug] {bibcode}: no usable affiliation; needs a manual entry")

    return None


def _rebuild_aggregates(cursor):
    cursor.execute('DELETE FROM citing_institutes')
    cursor.execute('''
        INSERT INTO citing_institutes (institute, count)
        SELECT institute, COUNT(*) FROM paper_institutes
        WHERE category = 'citing' GROUP BY institute
    ''')
    cursor.execute('DELETE FROM collaborator_institutes')
    cursor.execute('''
        INSERT INTO collaborator_institutes (institute, count)
        SELECT institute, COUNT(*) FROM paper_institutes
        WHERE category = 'collaborator' GROUP BY institute
    ''')


def _format_paper_label(bibcode, title):
    if title:
        return f"{title} ({bibcode})"
    return bibcode


def _print_new_citation_histogram(cursor):
    now = datetime.now(timezone.utc)
    this_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    last_month = (this_month - timedelta(days=1)).replace(day=1)

    this_label = this_month.strftime('%Y-%m')
    last_label = last_month.strftime('%Y-%m')

    cursor.execute(
        '''
        SELECT cited_bibcode, cited_title, COUNT(*) AS total,
               SUM(CASE WHEN pub_month = ? THEN 1 ELSE 0 END) AS this_month
        FROM (
            SELECT cited_bibcode, cited_title,
                   substr(COALESCE(NULLIF(citing_date, ''),
                                   NULLIF(citing_pubdate, '')), 1, 7) AS pub_month
            FROM citation_records
        )
        WHERE pub_month IN (?, ?)
        GROUP BY cited_bibcode
        ORDER BY total DESC, this_month DESC, cited_title
        ''',
        (this_label, last_label, this_label))
    rows = cursor.fetchall()

    print(f"\nNew citations by publication month "
          f"(# = {last_label}, * = {this_label}):")
    if not rows:
        print("  (none)")
        return

    term_width = shutil.get_terminal_size((100, 24)).columns
    prefix_len = len("  ") + 4 + len(" | ")
    bar_width = max(10, min(40, term_width // 4))
    label_max = max(20, term_width - prefix_len - bar_width - 1)

    total = sum(row[2] for row in rows)
    this_total = sum(row[3] for row in rows)
    last_total = total - this_total
    max_total = max(row[2] for row in rows)
    for bibcode, title, count, this_count in rows:
        last_count = count - this_count
        last_len = 0 if not last_count else max(1, round(last_count / max_total * bar_width))
        this_len = 0 if not this_count else max(1, round(this_count / max_total * bar_width))
        bar = ('#' * last_len + '*' * this_len)[:bar_width].ljust(bar_width)
        label = (title or bibcode).strip()
        if len(label) > label_max:
            label = label[:label_max - 3] + '...'
        print(f"  {count:4d} | {bar} {label}")

    cursor.execute(
        '''
        SELECT COUNT(DISTINCT citing_bibcode),
               COUNT(DISTINCT CASE WHEN pub_month = ?
                                   THEN citing_bibcode END)
        FROM (
            SELECT citing_bibcode,
                   substr(COALESCE(NULLIF(citing_date, ''),
                                   NULLIF(citing_pubdate, '')), 1, 7) AS pub_month
            FROM citation_records
        )
        WHERE pub_month IN (?, ?)
        ''',
        (this_label, last_label, this_label))
    articles_total, articles_this = cursor.fetchone()
    articles_last = articles_total - articles_this

    print(f"  Total: {total} new citation(s) across {len(rows)} cited paper(s) "
          f"({last_total} published in {last_label}, "
          f"{this_total} published in {this_label}); "
          f"{articles_total} new citing article(s) "
          f"({articles_last} in {last_label}, {articles_this} in {this_label}).")


def _paper_field(paper, field):
    value = getattr(paper, field, None)
    if isinstance(value, list):
        value = value[0] if value else None
    return _stored_field_text(field, value)


def _stored_field_text(field, value):
    """Render a SciX value in the form the ADS client used to store.

    SciX returns typed dates and a numeric year, while every existing row holds
    the strings the ADS API produced, so convert before writing.
    """
    if value is None:
        return None
    if field in ('date', 'entry_date') and isinstance(value, datetime):
        value = value.astimezone(timezone.utc)
        if value.microsecond:
            return value.strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'
        return value.strftime('%Y-%m-%dT%H:%M:%SZ')
    if field == 'pubdate':
        if isinstance(value, datetime):
            value = value.date()
        if isinstance(value, date):
            return f'{value.year:04d}-{value.month:02d}-00'
    if field == 'year':
        return str(value)
    return value


def _is_arxiv_bibcode(bibcode):
    return 'arXiv' in bibcode


def _find_duplicate_arxiv_sources(cursor):
    cursor.execute(
        '''
        SELECT DISTINCT arxiv.bibcode
        FROM papers arxiv
        JOIN papers published ON published.arxiv_id = arxiv.arxiv_id
        WHERE arxiv.arxiv_id IS NOT NULL
          AND arxiv.bibcode LIKE '%arXiv%'
          AND published.bibcode NOT LIKE '%arXiv%'
        ''')
    return {row[0] for row in cursor.fetchall()}


def _delete_duplicate_arxiv_source_records(cursor, duplicate_bibcodes):
    if not duplicate_bibcodes:
        return 0, 0

    placeholders = ','.join('?' for _ in duplicate_bibcodes)
    params = tuple(sorted(duplicate_bibcodes))

    cursor.execute(
        f'DELETE FROM citation_records WHERE citing_bibcode IN ({placeholders})',
        params)
    citation_rows = cursor.rowcount

    cursor.execute(
        f"DELETE FROM paper_institutes WHERE category = 'citing' AND bibcode IN ({placeholders})",
        params)
    affiliation_rows = cursor.rowcount

    return citation_rows, affiliation_rows


def _prune_stale_affiliations(cursor, valid_citing_bibcodes, valid_collaborator_bibcodes):
    removed = 0

    if valid_citing_bibcodes:
        placeholders = ','.join('?' for _ in valid_citing_bibcodes)
        cursor.execute(
            f"DELETE FROM paper_institutes WHERE category = 'citing' AND bibcode NOT IN ({placeholders})",
            tuple(sorted(valid_citing_bibcodes)))
        removed += cursor.rowcount

    if valid_collaborator_bibcodes:
        placeholders = ','.join('?' for _ in valid_collaborator_bibcodes)
        cursor.execute(
            f"DELETE FROM paper_institutes WHERE category = 'collaborator' AND bibcode NOT IN ({placeholders})",
            tuple(sorted(valid_collaborator_bibcodes)))
        removed += cursor.rowcount

    return removed


def _prune_stale_manual_affiliations(cursor, valid_citing_bibcodes, own_bibcodes):
    removed = 0
    for category, valid in (('citing', valid_citing_bibcodes),
                            ('collaborator', own_bibcodes)):
        if not valid:
            continue
        placeholders = ','.join('?' for _ in valid)
        cursor.execute(
            f"DELETE FROM manual_affiliations WHERE category = ? AND bibcode NOT IN ({placeholders})",
            (category,) + tuple(sorted(valid)))
        removed += cursor.rowcount
    return removed


def _normalise_title(title):
    return ' '.join((title or '').casefold().split()).rstrip('.')


def _rebuild_paper_aliases(cursor, own_papers):
    """Record which retired arXiv bibcode stands for which published paper.

    ADS does not always merge an arXiv record with its published version -- the
    published record can carry no arXiv identifier at all -- so the association
    cannot be recovered once the arXiv entry leaves the library. It is captured
    here while both are still present, by arXiv identifier and, where ADS left
    them unlinked, by an unambiguous title match within the library.

    Returns the alias map and the number of aliases recorded.
    """
    if not own_papers:
        return {}, 0

    placeholders = ','.join('?' for _ in own_papers)

    # An alias is only useful while its published paper is in the library.
    cursor.execute(
        f'DELETE FROM paper_aliases WHERE canonical_bibcode NOT IN ({placeholders})',
        tuple(own_papers))

    cursor.execute(
        f'SELECT bibcode, arxiv_id, title FROM papers WHERE bibcode IN ({placeholders})',
        tuple(own_papers))

    published = []
    arxiv_entries = []
    for bibcode, arxiv_id, title in cursor.fetchall():
        (arxiv_entries if _is_arxiv_bibcode(bibcode) else published).append(
            (bibcode, arxiv_id, title))

    published_by_arxiv = {a: b for b, a, _ in published if a}

    published_by_title = {}
    ambiguous = set()
    for bibcode, _, title in published:
        key = _normalise_title(title)
        if not key:
            continue
        if key in published_by_title:
            ambiguous.add(key)
        published_by_title[key] = bibcode
    for key in ambiguous:
        published_by_title.pop(key, None)

    created_at = datetime.now(timezone.utc).isoformat(timespec='seconds')
    recorded = 0
    for bibcode, arxiv_id, title in arxiv_entries:
        canonical = published_by_arxiv.get(arxiv_id) if arxiv_id else None
        if not canonical:
            canonical = published_by_title.get(_normalise_title(title))
        if not canonical:
            continue
        cursor.execute(
            'INSERT OR IGNORE INTO paper_aliases '
            '(alias_bibcode, canonical_bibcode, created_at) VALUES (?, ?, ?)',
            (bibcode, canonical, created_at))
        recorded += cursor.rowcount

    return _load_paper_aliases(cursor), recorded


def _load_paper_aliases(cursor):
    return dict(cursor.execute(
        'SELECT alias_bibcode, canonical_bibcode FROM paper_aliases'))


def _reconcile_cited_bibcodes(cursor, own_papers, aliases):
    """Retire citation rows whose cited paper is no longer in the library.

    The library drops an arXiv entry once the published version is added, but
    the rows recorded against the old bibcode would otherwise survive and list
    the same paper twice. Rows move to the canonical bibcode recorded in
    paper_aliases. A retired bibcode with no alias is left alone and reported:
    dropping it would lose a citation rather than a duplicate.

    Returns the number of rows moved, the number of duplicate rows dropped, and
    the retired bibcodes that were left in place.
    """
    if not own_papers:
        return 0, 0, []

    placeholders = ','.join('?' for _ in own_papers)
    cursor.execute(
        f'SELECT DISTINCT cited_bibcode FROM citation_records '
        f'WHERE cited_bibcode NOT IN ({placeholders})',
        tuple(own_papers))
    retired = [row[0] for row in cursor.fetchall()]

    moved = 0
    dropped = 0
    orphans = []
    for old_bibcode in retired:
        new_bibcode = aliases.get(old_bibcode)
        if new_bibcode is None:
            orphans.append(old_bibcode)
            continue

        cursor.execute(
            '''
            DELETE FROM citation_records
            WHERE cited_bibcode = ?
              AND citing_bibcode IN (
                  SELECT citing_bibcode FROM citation_records WHERE cited_bibcode = ?)
            ''',
            (old_bibcode, new_bibcode))
        dropped += cursor.rowcount
        cursor.execute(
            'UPDATE citation_records SET cited_bibcode = ?, cited_title = ? '
            'WHERE cited_bibcode = ?',
            (new_bibcode, own_papers[new_bibcode], old_bibcode))
        moved += cursor.rowcount

    return moved, dropped, orphans


def _find_replaced_arxiv_source(paper, cited_bibcode, cursor):
    arxiv_id = _get_arxiv_id(paper)
    if not arxiv_id or _is_arxiv_bibcode(paper.bibcode):
        return None

    cursor.execute(
        '''
        SELECT p.bibcode, p.title
        FROM papers p
        JOIN citation_records cr ON cr.citing_bibcode = p.bibcode
        WHERE p.arxiv_id = ?
          AND p.bibcode != ?
          AND p.bibcode LIKE '%arXiv%'
          AND cr.cited_bibcode = ?
        ORDER BY p.bibcode
        LIMIT 1
        ''',
        (arxiv_id, paper.bibcode, cited_bibcode))
    return cursor.fetchone()


def _record_citation_pairs(paper, own_papers, cursor, aliases, references=None):
    if references is None:
        references = getattr(paper, 'reference', None) or []
    cited_bibcodes = sorted({
        canonical for canonical in (aliases.get(ref, ref) for ref in references)
        if canonical in own_papers
    })
    new_records = 0
    replaced_source_records = 0
    citing_title = paper.title[0] if paper.title else None
    created_at = datetime.now(timezone.utc).isoformat(timespec='seconds')

    for cited_bibcode in cited_bibcodes:
        replaced_source = _find_replaced_arxiv_source(paper, cited_bibcode, cursor)
        already_recorded = cursor.execute(
            'SELECT 1 FROM citation_records WHERE citing_bibcode = ? AND cited_bibcode = ?',
            (paper.bibcode, cited_bibcode)).fetchone() is not None

        # Re-recording an existing pair refreshes its dates: ADS advances
        # entry_date when it re-ingests a record, so a frozen copy goes stale.
        # created_at and the titles stay as first written.
        cursor.execute(
            '''
            INSERT INTO citation_records (
                citing_bibcode, cited_bibcode, citing_title, cited_title,
                citing_date, citing_pubdate, citing_year, ads_entry_date,
                ads_update_date, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (citing_bibcode, cited_bibcode) DO UPDATE SET
                citing_date     = excluded.citing_date,
                citing_pubdate  = excluded.citing_pubdate,
                citing_year     = excluded.citing_year,
                ads_entry_date  = excluded.ads_entry_date,
                ads_update_date = excluded.ads_update_date
            ''',
            (
                paper.bibcode,
                cited_bibcode,
                citing_title,
                own_papers[cited_bibcode],
                _paper_field(paper, 'date'),
                _paper_field(paper, 'pubdate'),
                _paper_field(paper, 'year'),
                _paper_field(paper, 'entry_date'),
                _paper_field(paper, 'update_date'),
                created_at,
            ))
        if not already_recorded:
            cited_title = own_papers[cited_bibcode]
            if replaced_source:
                print("\nNew citation record (replaced source):")
                replaced_source_records += 1
            else:
                print("\nNew citation record:")
                new_records += 1
            print(f"  Citing: {_format_paper_label(paper.bibcode, citing_title)}")
            print(f"  Cited:  {_format_paper_label(cited_bibcode, cited_title)}")

    return new_records, replaced_source_records


def _find_manual_affiliation(cursor, bibcode, category):
    cursor.execute(
        'SELECT institute FROM manual_affiliations WHERE bibcode=? AND category=?',
        (bibcode, category))
    row = cursor.fetchone()
    return row[0] if row else None


def _parse_manual_answer(text):
    """Split one manual answer into institute names; separate several with ';'."""
    institutes = []
    for piece in text.split(';'):
        normalized = normalize_institute_name(piece)
        if normalized:
            institutes.append(normalized)
    return institutes


def _store_affiliations(cursor, bibcode, category, institutes, source):
    cursor.execute('DELETE FROM paper_institutes WHERE bibcode=? AND category=?',
                   (bibcode, category))
    for institute in institutes:
        cursor.execute(
            'INSERT INTO paper_institutes (bibcode, institute, category, source) VALUES (?, ?, ?, ?)',
            (bibcode, institute, category, source))


def _prompt_manual_affiliations(queue, cursor, conn, prompts_enabled):
    if not queue:
        return 0, 0

    applied = 0
    unresolved = []
    for paper, category in queue:
        stored = _find_manual_affiliation(cursor, paper.bibcode, category)
        if stored is not None:
            _store_affiliations(cursor, paper.bibcode, category,
                                _parse_manual_answer(stored), 'manual')
            applied += 1
        else:
            unresolved.append((paper, category))
    if applied:
        conn.commit()
        if DEBUG:
            print(f"\n  [debug] re-applied {applied} stored manual affiliation(s)")

    if not unresolved:
        return applied, 0

    if not prompts_enabled:
        print(f"\n{len(unresolved)} paper(s) still lack affiliations; "
              f"run in an interactive terminal to enter them, "
              f"or add them to manual_affiliations by hand.")
        return applied, len(unresolved)

    print(f"\n{len(unresolved)} paper(s) lack affiliations. Enter an affiliation/address "
          f"manually, or press Enter to skip.")
    skipped = 0
    total = len(unresolved)
    for i, (paper, category) in enumerate(unresolved, 1):
        bibcode = paper.bibcode
        title = paper.title[0] if paper.title else None
        print(f"\n[{i}/{total}] ({category}) {_format_paper_label(bibcode, title)}")
        print(f"  ADS: https://ui.adsabs.harvard.edu/abs/{bibcode}")
        try:
            answer = input("  Affiliation/address, ';' between several "
                       "[Enter=skip, q=quit]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if answer.lower() in ('q', 'quit'):
            break
        if not answer:
            skipped += 1
            continue
        institutes = _parse_manual_answer(answer)
        if not institutes:
            print("  [!] Empty after normalization; skipping.")
            skipped += 1
            continue
        cursor.execute(
            'INSERT OR REPLACE INTO manual_affiliations (bibcode, category, institute, created_at) '
            'VALUES (?, ?, ?, ?)',
            (bibcode, category, '; '.join(institutes),
             datetime.now(timezone.utc).isoformat(timespec='seconds')))
        _store_affiliations(cursor, bibcode, category, institutes, 'manual')
        conn.commit()
        applied += 1

    print(f"\nApplied {applied} manual affiliation(s) ({skipped} skipped).")
    return applied, skipped


# One large page is both faster and far less exposed to deep-pagination
# failures than many 200-row requests.
CITING_PAGE = 2000
CITING_RETRIES = 4

# 'reference' and 'aff' are deliberately absent: they turn the response into
# megabytes and cost minutes on the server. Both are fetched only for the papers
# that actually need them.
CITING_FIELDS = ('bibcode', 'title', 'identifier',
                 'date', 'pubdate', 'year', 'entry_date')

# The own-paper query carries everything the collaborator map and the CV read.
# 'aff' is left out for the same reason as above: it is the author-affiliation
# join and costs about twenty seconds whatever the number of rows.
OWN_PAPER_FIELDS = ('bibcode', 'title', 'author', 'identifier', 'bibstem',
                    'volume', 'page', 'year', 'pubdate', 'doi',
                    'citation_count', 'orcid_pub')

REFERENCE_BATCH = 40
AFFILIATION_BATCH = 40


def _citing_query():
    return f'citations(docs(library/{LIBRARY_ID}))'


def _fetch_citing_page(start, rows, query_string):
    """One page of citing papers, retried rather than truncated.

    Deep pages of the citation join intermittently answer 500, and an empty page
    would silently end the scan. Both are retried so a short run is never
    mistaken for a smaller citation graph.
    """
    last_error = None
    for attempt in range(CITING_RETRIES):
        try:
            page = list(
                Document.select(*CITING_FIELDS)
                .where(Document.raw(query_string))
                # Relevance scoring makes this join slow and its deep pages
                # intermittently fail; a bibcode order is cheap and stable.
                .order_by('bibcode')
                .offset(start)
                .limit(rows)
                .all()
            )
        except Exception as exc:
            last_error = exc
        else:
            if page:
                return page
            last_error = RuntimeError(f'empty page at offset {start}')
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f'citing papers unavailable at offset {start}: {last_error}')


def _fetch_citing_papers():
    """Every paper citing the library, paged with retries and length checked."""
    query_string = _citing_query()
    # A hung deep page otherwise costs the full client timeout on every retry.
    previous_timeout = scixplorer.config.timeout
    previous_page = scixplorer.config.page_size
    scixplorer.config.timeout = min(previous_timeout, 30.0)
    scixplorer.config.page_size = max(previous_page, CITING_PAGE)
    try:
        papers = []
        start = 0
        while True:
            page = _fetch_citing_page(start, CITING_PAGE, query_string)
            papers.extend(page)
            start += len(page)
            sys.stdout.write(f"\rFetched {start} citing papers...")
            sys.stdout.flush()
            if len(page) < CITING_PAGE:
                break

        expected = Document.select('bibcode').where(Document.raw(query_string)).count()
    finally:
        scixplorer.config.timeout = previous_timeout
        scixplorer.config.page_size = previous_page

    print(f"\rFetched {len(papers)} of {expected} citing papers...")
    if len(papers) < expected:
        raise RuntimeError(
            f'only {len(papers)} of {expected} citing papers could be fetched; '
            f'the API kept failing, so this run would have produced a short list')
    return papers


def _load_citing_affiliations(citing_papers, cursor):
    """Attach ADS affiliations only to the citing papers that still need them.

    Reading `aff` for every citing paper costs about two minutes on the server,
    while a solved paper returns from its cached row without ever touching the
    field.
    """
    known = dict(cursor.execute(
        "SELECT bibcode, MIN(source) FROM paper_institutes "
        "WHERE category = 'citing' GROUP BY bibcode"))
    targets = [paper for paper in citing_papers
               if known.get(paper.bibcode) not in ('ads', 'manual')]
    for paper in citing_papers:
        paper.aff = None
    if not targets:
        return 0

    print(f"Reading ADS affiliations for {len(targets)} citing paper(s)...")
    for start in range(0, len(targets), AFFILIATION_BATCH):
        chunk = targets[start:start + AFFILIATION_BATCH]
        expression = 'bibcode:(' + ' OR '.join(p.bibcode for p in chunk) + ')'
        rows = (Document.select('bibcode', 'aff')
                .where(Document.raw(expression))
                .order_by('bibcode')
                .limit(len(chunk))
                .all())
        for row in rows:
            row_aff = getattr(row, 'aff', None)
            for paper in chunk:
                if paper.bibcode == row.bibcode:
                    paper.aff = row_aff
                    cursor.execute(
                        'UPDATE papers SET affiliations = ? WHERE bibcode = ?',
                        (json.dumps(row_aff) if row_aff else None, paper.bibcode))
        sys.stdout.write(f"\rAffiliations {min(start + AFFILIATION_BATCH, len(targets))}/{len(targets)}...")
        sys.stdout.flush()
    print()
    return len(targets)


def _load_own_paper_affiliations(my_papers, cursor):
    """Attach ADS affiliations only to the own papers that still need them.

    Reading `aff` for the whole library costs about twenty seconds on the
    server, roughly the same as the entire citing-paper request, and the cost
    barely moves with the row count. The main query therefore leaves it out and
    the unsolved papers are read in one batched request; a run where every own
    paper is already resolved from ADS or entered by hand skips it entirely.
    """
    cached = dict(cursor.execute(
        "SELECT bibcode, MIN(source) FROM paper_institutes "
        "WHERE category = 'collaborator' GROUP BY bibcode"))
    manual = {row[0] for row in cursor.execute(
        "SELECT bibcode FROM manual_affiliations WHERE category = 'collaborator'")}

    targets = []
    for paper in my_papers:
        # `aff` was not selected; without this an attribute read would trigger
        # one lazy request per paper.
        paper.aff = None
        if paper.bibcode in manual:
            continue
        if paper.bibcode in CO_FIRST_AUTHOR_INDEX:
            # The co-first override re-derives its institutes on every run.
            targets.append(paper)
            continue
        if (cached.get(paper.bibcode) == 'ads'
                and _cached_aff_valid(cursor, paper.bibcode, 'collaborator')):
            continue
        targets.append(paper)

    if not targets:
        return 0

    print(f"Reading ADS affiliations for {len(targets)} own paper(s)...")
    for start in range(0, len(targets), AFFILIATION_BATCH):
        chunk = targets[start:start + AFFILIATION_BATCH]
        expression = 'bibcode:(' + ' OR '.join(p.bibcode for p in chunk) + ')'
        rows = (Document.select('bibcode', 'aff')
                .where(Document.raw(expression))
                .order_by('bibcode')
                .limit(len(chunk))
                .all())
        for row in rows:
            row_aff = getattr(row, 'aff', None)
            for paper in chunk:
                if paper.bibcode == row.bibcode:
                    paper.aff = row_aff
        sys.stdout.write(
            f"\rAffiliations {min(start + AFFILIATION_BATCH, len(targets))}/{len(targets)}...")
        sys.stdout.flush()
    print()
    return len(targets)


def _own_paper_signature(cursor):
    cursor.execute("SELECT value FROM meta WHERE key = 'own_paper_count'")
    row = cursor.fetchone()
    return row[0] if row else None


def _store_own_paper_signature(cursor, count):
    cursor.execute(
        "INSERT OR REPLACE INTO meta (key, value) VALUES ('own_paper_count', ?)",
        (str(count),))


def _load_citation_references(citing_papers, own_bibcodes, cursor):
    """References for the citing papers whose pairs are not recorded yet.

    The pair set is already in citation_records, so the expensive reference
    field is only needed for citing papers seen for the first time. When the
    library itself changed, every citing paper is rescanned: an older citing
    paper may reference a paper that only recently joined the library.

    Returns (references_by_bibcode, rescanned_everything).
    """
    signature = _own_paper_signature(cursor)
    full_scan = signature != str(len(own_bibcodes))
    known = {row[0] for row in cursor.execute('SELECT DISTINCT citing_bibcode FROM citation_records')}
    targets = [paper for paper in citing_papers
               if full_scan or paper.bibcode not in known]
    if not targets:
        return {}, full_scan

    print(f"Reading reference lists for {len(targets)} citing paper(s)"
          f"{' (library changed)' if full_scan else ''}...")
    references = {}
    for start in range(0, len(targets), REFERENCE_BATCH):
        chunk = targets[start:start + REFERENCE_BATCH]
        expression = 'bibcode:(' + ' OR '.join(p.bibcode for p in chunk) + ')'
        rows = (Document.select('bibcode', 'reference')
                .where(Document.raw(expression))
                .limit(len(chunk))
                .all())
        for row in rows:
            references[row.bibcode] = getattr(row, 'reference', None) or []
        sys.stdout.write(f"\rReferences {min(start + REFERENCE_BATCH, len(targets))}/{len(targets)}...")
        sys.stdout.flush()
    print()
    return references, full_scan


def _refresh_citation_dates(paper, cursor):
    """Refresh the dates on existing pairs without re-reading the references."""
    cursor.execute(
        '''UPDATE citation_records
           SET citing_date = ?, citing_pubdate = ?, citing_year = ?,
               ads_entry_date = ?, ads_update_date = ?
           WHERE citing_bibcode = ?''',
        (_paper_field(paper, 'date'), _paper_field(paper, 'pubdate'),
         _paper_field(paper, 'year'), _paper_field(paper, 'entry_date'),
         _paper_field(paper, 'update_date'), paper.bibcode))
    return cursor.rowcount


def main():
    global DEBUG
    configure_proxy()
    parser = argparse.ArgumentParser()
    parser.add_argument('--debug', action='store_true')
    parser.add_argument('--no-manual', action='store_true',
                        help='skip the interactive manual affiliation prompt')
    parser.add_argument('--selected-co-author', type=int, metavar='N',
                        help='list only the N most cited co-author papers in the CV')
    args = parser.parse_args()
    DEBUG = args.debug
    prompts_enabled = not args.no_manual and sys.stdin.isatty()

    # ==========================================
    # 1. Query own papers (collaborators)
    # ==========================================
    print("Fetching your own papers from SciX API...")
    # One request serves both the collaborator map and the CV below, so the
    # bibliographic fields the CV needs are fetched here as well. `aff` is not
    # among them: it is read below for the papers that still lack one.
    my_papers = list(
        Document.select(*OWN_PAPER_FIELDS)
        .where(Document.raw(f'docs(library/{LIBRARY_ID})'))
    )

    author_parts = os.getenv('AUTHOR_NAME', '').strip().lower().split()

    def match_author(full_name):
        return all(part in full_name.lower() for part in author_parts)

    collab_sources = Counter()
    collab_total = 0
    own_papers = {}
    manual_queue = []

    _load_own_paper_affiliations(my_papers, cursor)

    for i, paper in enumerate(my_papers):
        sys.stdout.write(f"\rFetched {i+1} own papers...")
        sys.stdout.flush()

        title = paper.title[0] if paper.title else None
        own_papers[paper.bibcode] = title
        aff_json = json.dumps(paper.aff) if paper.aff else None
        arxiv_id = _get_arxiv_id(paper)
        cursor.execute(
            'INSERT INTO papers (bibcode, title, affiliations, arxiv_id) '
            'VALUES (?, ?, ?, ?) '
            'ON CONFLICT(bibcode) DO UPDATE SET '
            'title = excluded.title, '
            'arxiv_id = excluded.arxiv_id, '
            'affiliations = COALESCE(excluded.affiliations, papers.affiliations)',
            (paper.bibcode, title, aff_json, arxiv_id))

        is_first_author = (
            paper.author
            and len(paper.author) > 0
            and match_author(paper.author[0])
        )

        source = _process_collaborator_affiliations(paper, is_first_author, cursor)
        if source:
            collab_sources[source] += 1
        else:
            manual_queue.append((paper, 'collaborator'))

    conn.commit()

    cursor.execute('SELECT COUNT(*) FROM paper_institutes WHERE category = ?', ('collaborator',))
    collab_total = cursor.fetchone()[0]
    print(f"\nSuccessfully fetched collaborator affiliations for "
          f"{sum(collab_sources.values())} of {len(own_papers)} own papers "
          f"(ADS: {collab_sources.get('ads', 0)}, arXiv: {collab_sources.get('arxiv', 0)}, "
          f"manual: {collab_sources.get('manual', 0)}); "
          f"{collab_total} institute row(s).")

    aliases, new_aliases = _rebuild_paper_aliases(cursor, own_papers)
    conn.commit()
    if new_aliases:
        print(f"Recorded {new_aliases} arXiv-to-published alias(es) for papers "
              f"still held in both forms.")

    moved, dropped, orphans = _reconcile_cited_bibcodes(cursor, own_papers, aliases)
    if moved or dropped:
        conn.commit()
        print(f"Reconciled retired library entries: {moved} citation row(s) moved "
              f"to the published bibcode, {dropped} duplicate row(s) dropped.")
    if orphans:
        print(f"{len(orphans)} cited paper(s) are not in the library and have no "
              f"recorded alias: {', '.join(sorted(orphans))}")

    # ==========================================
    # 2. Query the citing papers
    # ==========================================
    # SciX exposes no update_date field; ads_update_date stays empty, as it
    # already was under the ADS client.
    citing_papers = _fetch_citing_papers()
    for paper in citing_papers:
        title = paper.title[0] if paper.title else None
        # aff is not part of the bulk fetch; it is cached for the papers that
        # need it when _load_citing_affiliations reads it below.
        aff_json = None
        arxiv_id = _get_arxiv_id(paper)
        cursor.execute(
            'INSERT OR REPLACE INTO papers (bibcode, title, affiliations, arxiv_id) VALUES (?, ?, ?, ?)',
            (paper.bibcode, title, aff_json, arxiv_id))

    duplicate_arxiv_sources = _find_duplicate_arxiv_sources(cursor)

    _load_citing_affiliations(citing_papers, cursor)

    references, full_reference_scan = _load_citation_references(
        citing_papers, own_papers, cursor)

    citing_sources = Counter()
    citing_skipped = 0
    new_citation_records = 0
    replaced_source_records = 0
    filtered_duplicate_sources = 0
    for i, paper in enumerate(citing_papers):
        sys.stdout.write(f"\rProcessed {i+1} citing papers...")
        sys.stdout.flush()

        if paper.bibcode in duplicate_arxiv_sources:
            filtered_duplicate_sources += 1
            continue

        if paper.bibcode in references:
            new_records, replaced_records = _record_citation_pairs(
                paper, own_papers, cursor, aliases, references=references[paper.bibcode])
        else:
            # Pairs are already recorded; only their dates can have moved.
            _refresh_citation_dates(paper, cursor)
            new_records, replaced_records = 0, 0
        new_citation_records += new_records
        replaced_source_records += replaced_records

        source = _process_citing_affiliations(paper, cursor)
        if source:
            citing_sources[source] += 1
        else:
            citing_skipped += 1
            manual_queue.append((paper, 'citing'))

    _store_own_paper_signature(cursor, len(own_papers))

    deleted_citation_rows, deleted_affiliation_rows = _delete_duplicate_arxiv_source_records(
        cursor, duplicate_arxiv_sources)

    citing_fetched = len(citing_papers)
    citing_non_duplicate = citing_fetched - filtered_duplicate_sources
    conn.commit()
    print(f"\nSuccessfully fetched affiliations for {citing_non_duplicate - citing_skipped} of {citing_non_duplicate} non-duplicate citing papers "
          f"(ADS: {citing_sources.get('ads', 0)}, arXiv: {citing_sources.get('arxiv', 0)}, "
          f"manual: {citing_sources.get('manual', 0)}).")
    if filtered_duplicate_sources:
        print(f"Filtered {filtered_duplicate_sources} duplicated arXiv citing sources with published ADS records.")
    if deleted_citation_rows or deleted_affiliation_rows:
        print(f"Removed {deleted_citation_rows} duplicate arXiv citation rows and {deleted_affiliation_rows} duplicate arXiv affiliation rows.")
    print(f"Recorded {new_citation_records} new citation records.")
    if replaced_source_records:
        print(f"Recorded {replaced_source_records} replaced-source citation records.")

    # ==========================================
    # 2b. Manual affiliation entry
    # ==========================================
    _prompt_manual_affiliations(manual_queue, cursor, conn, prompts_enabled)

    # ==========================================
    # 3. Prune stale affiliation records
    # ==========================================
    valid_citing_bibcodes = {
        paper.bibcode for paper in citing_papers
        if paper.bibcode not in duplicate_arxiv_sources
    }
    stale_affiliations = _prune_stale_affiliations(
        cursor, valid_citing_bibcodes, set(own_papers))
    stale_manual_affiliations = _prune_stale_manual_affiliations(
        cursor, valid_citing_bibcodes, set(own_papers))
    conn.commit()
    if stale_affiliations:
        print(f"Removed {stale_affiliations} stale affiliation record(s).")
    if stale_manual_affiliations:
        print(f"Removed {stale_manual_affiliations} stale manual affiliation record(s).")

    # ==========================================
    # 4. Rebuild aggregate tables
    # ==========================================
    _rebuild_aggregates(cursor)
    conn.commit()

    # ==========================================
    # 4b. Histogram of recent new citations
    # ==========================================
    _print_new_citation_histogram(cursor)

    # ==========================================
    # 5. Normalize existing geocache keys
    # ==========================================
    cursor.execute('SELECT institute, lat, lon FROM geocache')
    migrated = 0
    for raw, lat, lon in cursor.fetchall():
        norm = normalize_institute_name(raw)
        if norm != raw:
            cursor.execute('INSERT OR IGNORE INTO geocache (institute, lat, lon) VALUES (?, ?, ?)',
                           (norm, lat, lon))
            migrated += 1
    conn.commit()
    if migrated:
        print(f"Normalized {migrated} geocache keys")

    # ==========================================
    # 6. Geocode and Cache Locations
    # ==========================================
    geolocator = OpenCage(api_key=os.getenv('OpenCage_KEY'))

    cursor.execute('SELECT institute, count FROM citing_institutes')
    citing_counts = dict(cursor.fetchall())

    cursor.execute('SELECT institute, count FROM collaborator_institutes')
    collab_counts = dict(cursor.fetchall())

    print(f"Geocoding {len(citing_counts)} citing institutes (using cache if available)...")
    for inst in citing_counts:
        lat, lon, cached = get_coordinates(inst, geolocator, cursor, conn)
        if not cached:
            time.sleep(1.0)

    print(f"Geocoding {len(collab_counts)} collaborator institutes (using cache if available)...")
    for inst in collab_counts:
        lat, lon, cached = get_coordinates(inst, geolocator, cursor, conn)
        if not cached:
            time.sleep(1.0)

    print(f"\nTotal data points — Citations: {sum(citing_counts.values())} (from {len(citing_counts)} unique institutes), "
          f"Collaborators: {sum(collab_counts.values())} (from {len(collab_counts)} unique institutes)")
    print("Query and geocoding complete. Data saved to database.")

    conn.close()

    # ==========================================
    # 6. Regenerate the CV publication list
    # ==========================================
    print("\nSyncing the CV publication list...")
    try:
        _sync_publications(args.selected_co_author, my_papers)
    except Exception as exc:
        print(f"  [!] publication list left untouched: {exc}")


def _sync_publications(selected_co_author=None, docs=None):
    """Rewrite cv/cv-sections/publications.tex from the SciX library.

    `docs` is the library query main() already ran; passing it keeps a refresh
    down to one ADS request.
    """
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        '..', 'cv', 'build_publications.py')
    spec = importlib.util.spec_from_file_location('build_publications', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.build(selected_co_author=selected_co_author, docs=docs)


if __name__ == "__main__":
    main()
