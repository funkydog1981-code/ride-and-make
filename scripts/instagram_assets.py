"""Prepare content-addressed, privacy-checked JPEGs in the normal production build."""

import hashlib
import json
import os
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

ROOT = Path(__file__).resolve().parent.parent
CONTENT = 'public/content/site.json'
GROUPS = ('journeys', 'making_articles')
PUBLIC_PATH = '/instagram-assets/'
SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'[0-9a-f]{64}')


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


def prepare(data, commit, output):
    from preview_instagram import ArticleMarkup, convert_photos, make_caption, select_photos
    from seo_markdown import render

    manifest = {'commit': commit, 'articles': {}}
    articles = indexed_articles(data)
    output.mkdir()
    for key, (group, article) in articles.items():
        if not opted_in(article):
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
    # Stage the entire manifest and all output so a failed preparation cannot advertise partial assets.
    with TemporaryDirectory(dir=ROOT) as staging:
        prepared = Path(staging) / 'instagram-assets'
        prepare(json.loads((ROOT / CONTENT).read_text(encoding='utf-8')), commit, prepared)
        prepared.rename(site / 'instagram-assets')
    with (site / '_headers').open('a', encoding='utf-8') as headers:
        headers.write('\n/instagram-assets/*\n  X-Robots-Tag: noindex\n'
                      '/instagram-assets/manifest.json\n  Cache-Control: no-store\n')


if __name__ == '__main__':
    main()
