"""Prepare only referenced new uploads, or verify files selected for a local release."""
import argparse
import json
from pathlib import Path
import subprocess

from build_seo import ArticleImages, ROOT, local_image, validate_images, verify_article_images
from check_image_privacy import inspect
from seo_markdown import markdown_image_urls, render
from collections import Counter

CONTENT = 'public/content/site.json'
UPLOADS = 'public/assets/uploads'


def git(*args, **options):
    return subprocess.check_output(['git', *args], cwd=ROOT, **options)


def names(raw):
    return set(raw.decode('utf-8').split('\0')) - {''}


def references(data):
    result = {}
    for group in ('journeys', 'making_articles'):
        for article in data.get(group, []):
            slug = article['slug']
            body = article.get('body') or ''
            markup = render(body)
            expected = Counter(path for url in markdown_image_urls(body) if (path := local_image(url)))
            verify_article_images(slug, expected, markup)
            parser = ArticleImages()
            parser.feed(markup)
            urls = set(parser.images)
            urls.update(local_image(article.get(key) or '') for key in ('image', 'hero_image'))
            for path in urls:
                if path and path.startswith('/assets/uploads/'):
                    result.setdefault('public' + path, set()).add(slug)
    return result


def check_privacy(paths, clean=False):
    results = inspect([ROOT / path for path in paths], clean=clean)
    failed = [r['path'] for r in results if r.get('error') or (not clean and r.get('dirty'))]
    if failed:
        raise ValueError('画像の非公開メタデータ検査に失敗しました:\n' + '\n'.join(failed))
    return sum(bool(r.get('dirty')) for r in results)


def prepare(stage):
    data = json.loads((ROOT / CONTENT).read_bytes())
    validate_images(data)
    refs = references(data)
    previous = references(json.loads(git('show', 'HEAD:' + CONTENT)))
    head = names(git('ls-tree', '-r', '--name-only', '-z', 'HEAD', '--', UPLOADS))
    index = names(git('ls-files', '-z', '--', UPLOADS))
    disk = {p.relative_to(ROOT).as_posix() for p in (ROOT / UPLOADS).rglob('*') if p.is_file()}
    unstaged = names(git('diff', '--name-only', '-z', '--', UPLOADS))
    changed = unstaged | names(git('diff', '--cached', '--name-only', '-z', 'HEAD', '--', UPLOADS))
    overwrites = sorted(changed & head & (refs.keys() | previous.keys()))
    if overwrites:
        raise ValueError('既存記事の画像が変更されています。上書きの有無を確認してください:\n' + '\n'.join(overwrites))
    spelling = {}
    for path in sorted(head | index | disk):
        key = path.casefold()
        if key in spelling and spelling[key] != path:
            raise ValueError(f'大小文字だけが異なる画像の衝突: {spelling[key]} / {path}')
        spelling[key] = path
    for path, articles in refs.items():
        full = ROOT / path
        if path not in disk or full.is_symlink() or not full.resolve().is_relative_to(ROOT / UPLOADS):
            raise ValueError(f'{", ".join(sorted(articles))}: 不正な画像参照 {path}')
    ignored = names(git('ls-files', '--others', '--ignored', '--exclude-standard', '-z', '--', UPLOADS))
    if refs.keys() & ignored:
        raise ValueError('記事に使う画像がGitの無視対象です:\n' + '\n'.join(sorted(refs.keys() & ignored)))
    new = sorted(refs.keys() - head)
    pending = sorted(refs.keys() - index)
    if not stage and pending:
        raise ValueError('Git未登録の参照画像です。--stage で対象だけを検査・登録できます:\n' + '\n'.join(pending))
    if stage and new:
        removed = check_privacy(new, clean=True)
        check_privacy(new)
        git('--literal-pathspecs', 'add', '--pathspec-from-file=-', '--pathspec-file-nul',
            input=('\0'.join(new) + '\0').encode('utf-8'))
        for path in new:
            print('画像登録: ' + path)
        print(f'新規参照画像 {len(new)}件を検査・登録、除去 {removed}件。')
    else:
        check_privacy(sorted(refs))
        if unstaged & refs.keys():
            raise ValueError('Git登録後に参照画像が変更されています。内容を確認してください。')
        print(f'参照画像 {len(refs)}件のGit登録とメタデータを確認しました。')


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--stage', action='store_true', help='記事に使う新規画像だけを除去・再検査してGit登録')
    try:
        prepare(cli.parse_args().stage)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        cli.exit(1, f'公開前画像検査で停止しました。{error}\n')
