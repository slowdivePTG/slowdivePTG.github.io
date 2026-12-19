#!/usr/bin/env python3
"""Render cv/cv-sections/publications.tex from the SciX library.

The publication list is generated rather than hand-maintained: author order,
titles and journal references all come from ADS, so the CV cannot drift from the
library. citation_map/query.py calls this module at the end of every run, which
is also when the visitor and citation maps are refreshed.

    python build_publications.py                    # rewrite the section
    python build_publications.py --selected-co-author 20  # top-20 co-author papers
    python build_publications.py --check            # report staleness, write nothing
"""

import argparse
import json
import os
import re
import sys

import scixplorer
from scixplorer import Document

HERE = os.path.dirname(os.path.abspath(__file__))
SECTION = os.path.join(HERE, 'cv-sections', 'publications.tex')
RECORDS = os.path.join(HERE, 'publications.json')

# SciX library holding the papers of record. Keep in sync with query.py.
LIBRARY_ID = 'YerdvMdJT0OSANk-sClvaw'

# My ORCID, used to locate my own entry in the ADS author list.
MY_ORCID = '0000-0002-7866-4531'

# Papers where I share first authorship although ADS lists another author first.
# Values are my position in the ADS author list.
CO_FIRST_AUTHOR_INDEX = {
    '2026arXiv260606578H': 1,
}

# Names shown before "et al." on a paper I lead.
LEAD_AUTHORS = 3

# Papers I supervised as a teacher, and review articles I was invited to write.
# Fill these in once such entries join the library; each renders as its own
# group, in the order below.
STUDENT_LED_PAPERS = set()
INVITED_REVIEWS = {'2026arXiv261224714B'}

# Rendering order and the heading each group uses, plain and when truncated.
GROUPS = [
    ('first', 'First-author Publications', 'Selected First-author Publications'),
    ('student', 'Student-led Publications', 'Selected Student-led Publications'),
    ('review', 'Invited Reviews', 'Selected Invited Reviews'),
    ('coauthor', 'Co-author Publications', 'Selected Co-author Publications'),
]

# arXiv identifiers carry the submission month: 2607.00081 -> 2026-07.
ARXIV_ID = re.compile(r'^(\d{2})(\d{2})\.(\d{4,5})')

GREEK = {
    'α': r'\alpha', 'β': r'\beta', 'γ': r'\gamma', 'δ': r'\delta',
    'ε': r'\epsilon', 'ζ': r'\zeta', 'η': r'\eta', 'θ': r'\theta',
    'ι': r'\iota', 'κ': r'\kappa', 'λ': r'\lambda', 'μ': r'\mu',
    'ν': r'\nu', 'ξ': r'\xi', 'π': r'\pi', 'ρ': r'\rho', 'σ': r'\sigma',
    'τ': r'\tau', 'υ': r'\upsilon', 'φ': r'\phi', 'χ': r'\chi',
    'ψ': r'\psi', 'ω': r'\omega',
}
DASHES = {
    '\u2010': '-', '\u2011': '-', '\u2012': '--', '\u2013': '--', '\u2014': '---',
    '\u2015': '--', '\u2500': '--', '\u2212': '-',
}


def latex_escape(text):
    """Escape text-mode LaTeX specials and normalise typographic characters.

    The CV is built with XeLaTeX, so accented Latin letters the body font
    provides can stay as they are. Only characters with a LaTeX meaning, glyphs
    the font lacks, and typographic punctuation are rewritten.
    """
    text = text.replace('\\', r'\textbackslash{}')
    for char, replacement in (('&', r'\&'), ('%', r'\%'), ('$', r'\$'),
                              ('#', r'\#'), ('_', r'\_')):
        text = text.replace(char, replacement)
    for char, replacement in DASHES.items():
        text = text.replace(char, replacement)
    for char, replacement in GREEK.items():
        text = text.replace(char, ' $%s$' % replacement)
    text = re.sub(r'"([^"]*)"', r"``\1''", text)
    return re.sub(r'\s+', ' ', text).strip()


def initials(given):
    """'Adam A.' -> 'A.~A.~'; a hyphenated given name keeps its hyphen."""
    parts = []
    for token in given.split():
        pieces = [piece for piece in token.split('-') if piece]
        if len(pieces) > 1:
            parts.append('.-'.join(piece[0].upper() for piece in pieces) + '.')
        elif pieces:
            parts.append(pieces[0][0].upper() + '.')
    return '~'.join(parts)


def format_author(name):
    """'Miller, Adam A.' -> 'A.~A.~Miller'."""
    surname, _, given = name.partition(',')
    surname = latex_escape(surname.strip())
    given = given.strip()
    if not given:
        return surname
    return '%s~%s' % (initials(given), surname)


def my_index(doc):
    """Position of my author entry, preferring the ORCID over the name."""
    for index, orcid in enumerate(getattr(doc, 'orcid_pub', None) or []):
        if orcid == MY_ORCID:
            return index
    for index, name in enumerate(doc.author):
        lowered = name.lower()
        if 'liu' in lowered and ('chang' in lowered or lowered.strip() in ('liu, c.', 'liu, c')):
            return index
    return None


def join_names(names, truncated):
    """Join an author list the way the CV writes it."""
    if truncated:
        return ', '.join(names) + ', et al.'
    if len(names) == 1:
        return names[0] + '.'
    if len(names) == 2:
        # \Cliu is a control word: the space after it would be swallowed.
        return r'%s\ \& %s.' % (names[0], names[1])
    return r'%s, \& %s.' % (', '.join(names[:-1]), names[-1])


def author_line(doc, index, cofirst, kind):
    """Author string for one entry.

    An invited review lists every author. A paper I lead opens with me and two
    co-authors. On a co-first paper the partner leads the line and I follow.
    Any other paper is written as its first author plus "et al."; my position
    there is not worth spelling out.
    """
    authors = doc.author

    if kind == 'review':
        names = [r'\Cliu' if position == index else format_author(name)
                 for position, name in enumerate(authors)]
        return join_names(names, False)

    if index is None:
        return join_names([format_author(authors[0])], True)

    if index == 0:
        shown = [r'\Cliu'] + [format_author(name) for name in authors[1:LEAD_AUTHORS]]
        return join_names(shown, len(authors) > LEAD_AUTHORS)

    first = format_author(authors[0])
    if cofirst:
        shown = [r'{\textbf{\color{darktext}%s}}' % first, r'\Cliu']
        return join_names(shown, len(authors) > 2)
    return first + ' et al.'


def arxiv_id(doc):
    for ident in getattr(doc, 'identifier', None) or []:
        if ident.startswith('arXiv:'):
            return ident[len('arXiv:'):]
    return None


def journal_line(doc):
    """'2026, ApJ, 1009, 152.' for published work, 'arXiv: 2607.00075.' otherwise."""
    page = (doc.page or [None])[0]
    volume = doc.volume
    stem = (doc.bibstem or [None])[0]
    if volume and page:
        return '%s, %s, %s, %s.' % (doc.year, stem, volume, page)
    if volume:
        return '%s, %s, %s.' % (doc.year, stem, volume)
    arxiv = arxiv_id(doc)
    return 'arXiv: %s.' % arxiv if arxiv else 'ADS: %s.' % doc.bibcode


def link_for(doc):
    for doi in getattr(doc, 'doi', None) or []:
        if not doi.startswith('10.48550/'):
            return 'https://doi.org/' + doi
    arxiv = arxiv_id(doc)
    if arxiv:
        return 'https://arxiv.org/abs/' + arxiv
    return 'https://ui.adsabs.harvard.edu/abs/' + doc.bibcode


def classify(doc, index):
    """Which group a record belongs to."""
    if doc.bibcode in STUDENT_LED_PAPERS:
        return 'student'
    if doc.bibcode in INVITED_REVIEWS:
        return 'review'
    if index == 0 or doc.bibcode in CO_FIRST_AUTHOR_INDEX:
        return 'first'
    return 'coauthor'


def collect(docs=None):
    """Turn ADS documents into records.

    `docs` lets a caller hand over a library query it already ran, so a refresh
    of the maps and the CV needs one ADS request rather than two.
    """
    if docs is None:
        scixplorer.config.token = os.environ['ADS_DEV_KEY']
        docs = Document.select(
            'bibcode', 'title', 'author', 'bibstem', 'volume', 'page', 'year',
            'pubdate', 'doi', 'citation_count', 'identifier', 'orcid_pub',
        ).where(Document.raw('docs(library/%s)' % LIBRARY_ID))

    records = []
    for doc in docs:
        index = my_index(doc)
        cofirst = doc.bibcode in CO_FIRST_AUTHOR_INDEX
        kind = classify(doc, index)
        records.append({
            'bibcode': doc.bibcode,
            'title': doc.title[0],
            'authors': author_line(doc, index, cofirst, kind),
            'my_index': index,
            'kind': kind,
            'journal': journal_line(doc),
            'link': link_for(doc),
            'pubdate': doc.pubdate.isoformat() if hasattr(doc.pubdate, 'isoformat') else doc.pubdate,
            'citations': doc.citation_count or 0,
            'arxiv': arxiv_id(doc),
            'doi': (doc.doi or [None])[0],
        })

    records.sort(key=lambda record: (date_key(record), record['bibcode']), reverse=True)
    return records


def date_key(record):
    """Chronological sort key.

    Published papers use the ADS publication date. Preprints fall back to the
    month and sequence in their arXiv identifier, which is finer grained than
    the announcement date ADS reports for them.
    """
    if record['journal'].startswith('arXiv: '):
        match = ARXIV_ID.match(record['arxiv'] or '')
        if match:
            year, month, number = match.groups()
            return '20%s-%s-%s' % (year, month, number.zfill(5))
    return record['pubdate'] or ''


def h_index(records):
    counts = sorted((record['citations'] for record in records), reverse=True)
    return sum(1 for position, count in enumerate(counts) if count >= position + 1)


def render(displayed, all_records, selected=False):
    """LaTeX for the section: `displayed` entries, counts from `all_records`."""
    first = [r for r in all_records if r['kind'] == 'first']
    cofirst = sum(1 for r in all_records if r['bibcode'] in CO_FIRST_AUTHOR_INDEX)

    summary = r'{\bf %d} first-author papers' % len(first)
    if cofirst:
        summary += r' (including {\bf %d} co-first authorship)' % cofirst
    summary += r' among {\bf %d} total publications (h-index: {\bf %d})' % (
        len(all_records), h_index(all_records))

    rule = '%' + '-' * 88
    lines = [
        rule,
        '%\tSECTION TITLE',
        rule,
        r'\cvsection{Publication List}',
        '',
        rule,
        '%\tSECTION CONTENT',
        '%',
        '%\tGenerated by build_publications.py from the SciX library.',
        '%\tDo not edit by hand: rerun the generator instead.',
        rule,
        '',
        '',
        r'\begin{cvpubs}',
        '',
        '%------------------------------------------------',
        r'\cvpub',
        '{ % Description(s)',
        summary,
        '}',
        '',
        '%------------------------------------------------',
        '',
    ]

    for kind, heading, selected_heading in GROUPS:
        items = [record for record in displayed if record['kind'] == kind]
        if not items:
            continue
        title = selected_heading if (selected and kind == 'coauthor') else heading
        lines += [
            r'\cvpub',
            '{ % Description(s)',
            r'{\simpentrypositionstyle{%s}}' % title,
            '}',
            '',
            r'\begin{cvpubitems}',
            '',
        ]
        for record in items:
            lines += [
                r'\cvpubitem{%s}' % record['authors'],
                '{}',
                '{%s}' % record['link'],
                '{%s}' % latex_escape(record['title']),
                '{%s}' % latex_escape(record['journal']),
                '',
            ]
        lines += [r'\end{cvpubitems}', '']

    lines += [r'\end{cvpubs}', '']
    return '\n'.join(lines)


def select_for_display(records, limit):
    """Keep the most cited co-author papers, still ordered by date."""
    if not limit:
        return records
    others = [r for r in records if r['kind'] != 'coauthor']
    ranked = sorted((r for r in records if r['kind'] == 'coauthor'),
                    key=lambda r: (r['citations'], r['bibcode']), reverse=True)[:limit]
    ranked.sort(key=lambda r: (date_key(r), r['bibcode']), reverse=True)
    return others + ranked


def build(selected_co_author=None, docs=None):
    """Regenerate the section; safe to call from other scripts."""
    records = collect(docs)
    displayed = select_for_display(records, selected_co_author)
    section = render(displayed, records, selected=bool(selected_co_author))

    with open(RECORDS, 'w') as handle:
        json.dump(records, handle, indent=2, ensure_ascii=False)
        handle.write('\n')
    with open(SECTION, 'w') as handle:
        handle.write(section)

    first = sum(1 for record in records if record['kind'] == 'first')
    print('publications: %d total, %d listed, %d first-author (h-index %d)'
          % (len(records), len(displayed), first, h_index(records)))
    return records


def main():
    parser = argparse.ArgumentParser(description='Render the CV publication list from ADS.')
    parser.add_argument('--check', action='store_true',
                        help='report staleness without writing anything')
    parser.add_argument('--selected-co-author', type=int, metavar='N',
                        help='list only the N most cited co-author papers')
    args = parser.parse_args()

    if args.check:
        records = collect()
        section = render(select_for_display(records, args.selected_co_author),
                         records, selected=bool(args.selected_co_author))
        current = open(SECTION).read() if os.path.exists(SECTION) else ''
        print('publication list is %s' % (
            'up to date' if current.rstrip('\n') == section.rstrip('\n') else 'stale'))
        return 0

    build(args.selected_co_author)
    print('wrote %s' % os.path.relpath(SECTION, HERE))
    return 0


if __name__ == '__main__':
    sys.exit(main())
