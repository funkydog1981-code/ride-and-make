"""Prepare content-addressed, privacy-checked JPEGs in the normal production build."""

import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

ROOT = Path(__file__).resolve().parent.parent
CONTENT = 'public/content/site.json'
GROUPS = ('journeys', 'making_articles')
PUBLIC_PATH = '/instagram-assets/'
SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'[0-9a-f]{64}')
LEDGER_FETCH_TIMEOUT = 3
LEDGER_MAX_BYTES = 1_000_000
LEDGER_STATES = {'published', 'manual', 'pending', 'retryable'}


def fetch_ledger(commit):
    """Run in a child process so the deadline also covers DNS, TLS, and slow reads."""
    if not SHA.fullmatch(commit):
        raise ValueError('Invalid build commit.')
    connection = http.client.HTTPSConnection('raw.githubusercontent.com', timeout=LEDGER_FETCH_TIMEOUT)
    try:
        connection.request(
            'GET',
            '/funkydog1981-code/ride-and-make/refs/heads/instagram-post-ledger/instagram-ledger.json'
            f'?build={commit}',
            headers={'Cache-Control': 'no-cache', 'Accept': 'application/json'},
        )
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError('Public posting ledger is unavailable.')
        body = response.read(LEDGER_MAX_BYTES + 1)
        if len(body) > LEDGER_MAX_BYTES:
            raise ValueError('Public posting ledger exceeds size limit.')
        sys.stdout.buffer.write(body)
    finally:
        connection.close()


def completed_ids(body):
    ledger = json.loads(body)
    if not isinstance(ledger, dict) or not SHA.fullmatch(ledger.get('baseline', '')):
        raise ValueError('Invalid posting ledger baseline.')
    posts = ledger.get('posts')
    if not isinstance(posts, dict):
        raise ValueError('Invalid posting ledger records.')
    done = set()
    for key, entry in posts.items():
        if str(UUID(key)) != key or not isinstance(entry, dict) or entry.get('state') not in LEDGER_STATES:
            raise ValueError('Invalid posting ledger entry.')
        if entry['state'] in {'published', 'manual'}:
            done.add(key)
    return done


def load_completed_ids(commit):
    started = time.perf_counter()
    status = 'ok'
    try:
        child = subprocess.run(
            [sys.executable, '-B', __file__, '--fetch-ledger', commit], capture_output=True,
            check=True, timeout=LEDGER_FETCH_TIMEOUT,
        )
        done = completed_ids(child.stdout)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, RecursionError):
        status, done = 'fallback', set()
    return done, {'status': status, 'elapsed_ms': round((time.perf_counter() - started) * 1000)}


def article_digest(article):
    encoded = json.dumps(article, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def indexed_articles(data):
    articles = {}
    for group in GROUPS:
        for article in data.get(group, []):
            key = article.get('instagram_article_id')
            if not key:
                continue
            if str(UUID(key)) != key or key in articles:
                raise ValueError('Invalid or duplicate Instagram article ID.')
            articles[key] = (group, article)
    return articles


def opted_in(article):
    return (article.get('instagram') or {}).get('enabled') is True


def prepare(data, commit, output, *, completed=(), ledger_check=None):
    from preview_instagram import ArticleMarkup, convert_photos, make_caption, select_photos
    from seo_markdown import render

    manifest = {'commit': commit, 'articles': {}}
    if ledger_check is not None:
        manifest['ledger_check'] = {**ledger_check, 'excluded_articles': 0}
    articles = indexed_articles(data)
    output.mkdir()
    for key, (group, article) in articles.items():
        if not opted_in(article):
            continue
        if key in completed:
            if ledger_check is not None:
                manifest['ledger_check']['excluded_articles'] += 1
            continue
        try:
            body = ArticleMarkup(render(article.get('body')))
            caption, _ = make_caption(group, article, body)
            with TemporaryDirectory() as staging:
                directory = Path(staging)
                images = convert_photos(select_photos(article, body), directory)
                files = {}
                for image in images:
                    file = directory / image['file']
                    if file.stat().st_size > 8_000_000:
                        raise ValueError('Instagram JPEG exceeds size limit.')
                    digest = hashlib.sha256(file.read_bytes()).hexdigest()
                    if digest in files:
                        raise ValueError('Duplicate Instagram JPEG.')
                    files[digest] = file
                for digest, file in files.items():
                    shutil.copyfile(file, output / f'{digest}.jpg')
            manifest['articles'][key] = {
                'digest': article_digest(article), 'caption': caption, 'photos': list(files),
            }
        except (OSError, ValueError, RuntimeError):
            print(f'Instagram asset preparation skipped for article {key}.')
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')


def main():
    commit = os.environ.get('COMMIT_REF', '')
    if os.environ.get('CONTEXT') != 'production' or not SHA.fullmatch(commit):
        return
    site = ROOT / '_site'
    completed, ledger_check = load_completed_ids(commit)
    print(f'Instagram ledger check: {ledger_check["status"]}, {ledger_check["elapsed_ms"]} ms.')
    # Stage the entire manifest and all output so a failed preparation cannot advertise partial assets.
    with TemporaryDirectory(dir=ROOT) as staging:
        prepared = Path(staging) / 'instagram-assets'
        prepare(json.loads((ROOT / CONTENT).read_text(encoding='utf-8')), commit, prepared,
                completed=completed, ledger_check=ledger_check)
        prepared.rename(site / 'instagram-assets')
    with (site / '_headers').open('a', encoding='utf-8') as headers:
        headers.write('\n/instagram-assets/*\n  X-Robots-Tag: noindex\n'
                      '/instagram-assets/manifest.json\n  Cache-Control: no-store\n')


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--fetch-ledger':
        try:
            fetch_ledger(sys.argv[2])
        except (OSError, ValueError, http.client.HTTPException):
            raise SystemExit(1) from None
    else:
        main()
