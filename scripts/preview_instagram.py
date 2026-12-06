"""Generate a local Instagram preview for exactly one article."""

import argparse
import hashlib
import html
import json
import re
import time
import unicodedata
from html.parser import HTMLParser
from io import BytesIO
from math import gcd
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from PIL import Image, ImageCms, ImageFilter, ImageOps

from check_image_privacy import assert_clean
from seo_markdown import render


ROOT = Path(__file__).resolve().parent.parent
PUBLIC = ROOT / 'public'
GROUPS = {'journeys': '旅の記録', 'making_articles': '道具とものづくり'}
MAKING_TAGS = {'3Dプリンター・自作パーツ': ['3Dプリンター', '自作パーツ']}
MAKING_DETAILS = {
    '制作物': '🛠️ 制作物', '使用した道具・機材': '⚙️ 機材',
    '費用': '💰 費用', '制作時間': '⏱️ 制作時間',
}
ARTICLE_TAGS = {
    'journeys': ('清住コスモス園', 'いきいきパークみさき', '蜻蛉池公園', '神於寺', 'やまなみハイウェイ'),
    'making_articles': ('リアビューレーダー', 'サドルバッグ', '3Dプリンター'),
}
IMAGE_FORMATS = {'JPEG', 'PNG', 'WEBP'}
PHOTO_LIMIT = 5
CANVAS_SIZE = (1080, 1080)
BACKGROUND_SIZE = (270, 270)
BACKGROUND_BLUR_RADIUS = 18


class ArticleMarkup(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.photos = []
        self.paragraphs = []
        self.paragraph = None
        self.excluded_tags = []
        self.feed(markup)
        self.close()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        classes = set((values.get('class') or '').split())
        excluded = tag in {'video', 'iframe'} or classes & {'product-card', 'advertisement', 'ad'}
        if (excluded or self.excluded_tags) and tag not in {'br', 'hr', 'img', 'source'}:
            self.excluded_tags.append(tag)
        if excluded or self.excluded_tags:
            return
        if tag == 'img' and values.get('src'):
            self.photos.append((values['src'], values.get('alt', '')))
        if tag == 'p':
            self.paragraph = []
        if tag == 'br' and self.paragraph is not None:
            self.paragraph.append(' ')

    def handle_data(self, data):
        if not self.excluded_tags and self.paragraph is not None:
            self.paragraph.append(data)

    def handle_endtag(self, tag):
        if self.excluded_tags:
            if tag == self.excluded_tags[-1]:
                self.excluded_tags.pop()
            return
        if tag == 'p' and self.paragraph is not None:
            self.paragraphs.append(' '.join(''.join(self.paragraph).split()))
            self.paragraph = None


def make_caption(group, article, body):
    summary = next((' '.join(value.split()) for value in
                    [article.get('summary', ''), article.get('intro', ''), *body.paragraphs]
                    if value and value.strip()), '')
    if len(summary) > 220:
        end = summary.rfind('。', 120, 220)
        summary = summary[:end + 1] if end >= 0 else summary[:219].rstrip() + '…'

    if group == 'journeys':
        category = (article.get('ride_category') or '').strip()
        details = [(label, article.get(key)) for label, key in (
            ('📍 地域', 'region'), ('📏 走行距離', 'distance'), ('⛰️ 獲得標高', 'ascent'),
        )]
        heading = f'🚴 {article["title"]}'
        category_tags = [category]
        specific_tags = [article.get('region')]
        fallback_tags = ['ロードバイク']
        link = '🔗 続きはプロフィールのリンクから「走って、つくって。」へ。'
    else:
        info = article.get('making_info') or {}
        category = ''
        values = {row.get('label'): row.get('value') for row in info.get('production_data') or []}
        details = [(label, values.get(key)) for key, label in MAKING_DETAILS.items()]
        heading = f'🛠️ {article["title"]}'
        category_tags = MAKING_TAGS.get(info.get('category'), [info.get('category')])
        specific_tags = [values.get('制作物')]
        fallback_tags = ['ものづくり']
        link = '🔗 制作記事はプロフィールのリンクから「走って、つくって。」へ。'

    text = ' '.join([article['title'], summary, *(value or '' for _, value in details), *body.paragraphs])
    keywords = [keyword for keyword in ARTICLE_TAGS[group] if keyword in text]
    if group == 'making_articles' and any(word in (specific_tags[0] or '') for word in keywords):
        specific_tags = []
    tags = ['走ってつくって', *category_tags, *specific_tags, *keywords, *fallback_tags]
    # Count tags already present in article copy toward the same budget.
    hashtags = {}
    for value in [*tags, *re.findall(r'[#＃](\w+)', heading + '\n' + summary)]:
        tag = re.sub(r'[^\w]', '', unicodedata.normalize('NFKC', value or ''))
        if tag:
            hashtags.setdefault(tag.casefold(), '#' + tag)
    inline_tags = re.compile(r'[#＃](?=\w)')
    heading, summary = (inline_tags.sub('', value) for value in (heading, summary))
    lines = [f'{label}：{value.strip()}' for label, value in details if value and value.strip()]
    if category:
        lines.append(f'🚴 {category}')
    detail = inline_tags.sub('', '\n'.join(lines))
    hashtags = list(hashtags.values())[:5]
    caption = '\n\n'.join(filter(None, (heading, summary, detail, link, ' '.join(hashtags))))
    if len(caption.encode('utf-16-le')) // 2 > 2200:
        raise ValueError('キャプションが2,200文字を超えています。')
    return caption, hashtags


def photo_path(url):
    parts = urlsplit(url or '')
    path = unquote(parts.path)
    file = (PUBLIC / path.lstrip('/')).resolve()
    if (not parts.scheme and not parts.netloc and path.startswith('/assets/')
            and file.is_relative_to(PUBLIC / 'assets')
            and file.suffix.lower() in {'.jpg', '.jpeg', '.png', '.webp'}):
        return file
    return None


def select_photos(article, body, settings=None):
    if settings is None:
        settings = article.get('instagram') or {}
    mode = settings.get('photo_mode') or 'auto'
    manual = settings.get('selected_photos')
    if manual is None:
        manual = []
    if mode not in {'auto', 'manual'}:
        raise ValueError(f'Instagram写真モードが無効です。 {mode}')
    if mode == 'manual':
        if not isinstance(manual, list) or any(path is not None and not isinstance(path, str)
                                               for path in manual):
            raise ValueError('手動選択には本文写真のパスを指定してください。')
        manual = [path.strip() for path in manual if path and path.strip()]
        if len(manual) >= PHOTO_LIMIT:
            raise ValueError('手動選択には本文写真を最大4枚指定してください。')

    candidates = [(article.get('hero_image'), article.get('hero_image_alt', '')), *body.photos]
    paths, digests, eligible = set(), set(), {}
    for index, (url, alt) in enumerate(candidates):
        file = photo_path(url)
        if file is None or not file.is_file():
            if index == 0:
                raise ValueError('記事トップ画像にはサイト内のJPEG・PNG・WebPを指定してください。')
            continue
        if file in paths:
            continue
        paths.add(file)
        if mode == 'manual' and index > 0:
            eligible[file] = alt or ''
            continue
        with file.open('rb') as original:
            digest = hashlib.file_digest(original, 'sha256').digest()
        if digest in digests:
            continue
        digests.add(digest)
        eligible[file] = alt or ''

    hero, *photos = eligible
    if mode == 'manual':
        ordered = []
        for url in manual:
            file = photo_path(url)
            if file is None or file == hero or file not in eligible:
                raise ValueError(f'Instagram投稿を保留しました。本文の選択写真を確認してください。 {url}')
            with file.open('rb') as original:
                digest = hashlib.file_digest(original, 'sha256').digest()
            if digest in digests:
                raise ValueError(f'Instagram投稿を保留しました。同じ写真が選択されています。 {url}')
            digests.add(digest)
            ordered.append(file)
        photos = ordered
    elif len(photos) >= PHOTO_LIMIT:
        photos = [photos[round(index * (len(photos) - 1) / (PHOTO_LIMIT - 2))]
                  for index in range(PHOTO_LIMIT - 1)]
    return [(file, eligible[file]) for file in [hero, *photos]]


def load_photo(path):
    with Image.open(path) as source:
        if source.format not in IMAGE_FORMATS or getattr(source, 'is_animated', False):
            raise ValueError(f'静止画のJPEG・PNG・WebPが必要です。 {path.name}')
        oriented = ImageOps.exif_transpose(source)
        alpha = oriented.convert('RGBA').getchannel('A')
        color = oriented.convert('RGB') if oriented.mode not in {'RGB', 'CMYK', 'L'} else oriented
        if profile := source.info.get('icc_profile'):
            color = ImageCms.profileToProfile(color, BytesIO(profile), ImageCms.createProfile('sRGB'),
                                              outputMode='RGB')
        color = color.convert('RGB')
        color.putalpha(alpha)
        return color


def convert_photos(selected, directory):
    results = []
    size = CANVAS_SIZE
    for index, (source, alt) in enumerate(selected, start=1):
        photo = load_photo(source)
        resized = ImageOps.contain(photo, size, Image.Resampling.LANCZOS)
        if resized.size == size:
            canvas = Image.new('RGB', size, 'white')
        else:
            # ぼかしは縮小画像にだけ適用し、中央の写真を別レイヤーとして載せる。
            background = ImageOps.fit(photo, BACKGROUND_SIZE, Image.Resampling.LANCZOS)
            opaque = Image.new('RGB', BACKGROUND_SIZE, 'white')
            opaque.paste(background, mask=background.getchannel('A'))
            canvas = opaque.filter(ImageFilter.GaussianBlur(BACKGROUND_BLUR_RADIUS)).resize(
                size, Image.Resampling.BICUBIC)
        offset = tuple((outer - inner) // 2 for outer, inner in zip(size, resized.size))
        canvas.paste(resized, offset, resized.getchannel('A'))
        output = directory / f'{index:02d}.jpg'
        canvas.save(output, format='JPEG', quality=87, optimize=True)
        results.append({
            'file': output.name, 'source': '/' + source.relative_to(PUBLIC).as_posix(),
            'alt': alt, 'source_size': photo.size, 'photo_size': resized.size,
            'size': size, 'padding': resized.size != size, 'bytes': output.stat().st_size,
        })
    assert_clean(directory)
    return results


def write_preview(directory, report):
    caption = report['caption']
    (directory / 'caption.txt').write_text(caption + '\n', encoding='utf-8')
    (directory / 'preview.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    cards = []
    for number, image in enumerate(report['images'], start=1):
        width, height = image['size']
        padding = '、ぼかし背景あり' if image['padding'] else ''
        cards.append(
            f'<figure><img src="{image["file"]}" width="{width}" height="{height}" '
            f'alt="{html.escape(image["alt"], quote=True)}"><figcaption>'
            f'{number}. {html.escape(image["source"].rsplit("/", 1)[-1])}<br>'
            f'{width} × {height} px{padding} · {image["bytes"] / 1024:.0f} KiB'
            '</figcaption></figure>')
    kind = '単写真' if len(cards) == 1 else 'カルーセル'
    width, height = report['images'][0]['size']
    divisor = gcd(width, height)
    ratio = f'{width // divisor}:{height // divisor}'
    (directory / 'index.html').write_text(f'''<!doctype html>
<html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Instagramプレビュー</title>
<style>
body {{font: 16px/1.6 system-ui,sans-serif; margin: 2rem auto; padding: 0 1rem; max-width: 70rem}}
pre {{white-space: pre-wrap; overflow-wrap: anywhere; font: inherit; background: #f4f4f4; padding: 1rem}}
section {{display: grid; grid-template-columns: repeat(auto-fit,minmax(min(17rem,100%),1fr)); gap: 1rem}}
figure {{margin: 0; border: 1px solid #ddd; overflow-wrap: anywhere}}
img {{display: block; width: 100%; height: auto}}
figcaption {{padding: .65rem}}
</style>
<h1>Instagramプレビュー</h1>
<p>{'手動選択' if report['photo_mode'] == 'manual' else '自動選択'} · {kind} · {len(cards)}枚
 · 縦横比 {ratio} · JPEG合計 {report["jpeg_bytes"] / 1024:.0f} KiB</p>
<pre>{html.escape(caption)}</pre>
<section>{''.join(cards)}</section>
</html>
''', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('group', choices=GROUPS)
    parser.add_argument('slug')
    parser.add_argument('output', type=Path, help='新規の出力ディレクトリ（例 .audit-work/instagram-preview）')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--auto', action='store_true', help='保存設定を上書きして自動選択を試す')
    mode.add_argument('--manual', nargs='*', metavar='画像パス',
                      help='保存設定を上書きして指定順で試す。パスを省略するとトップ画像のみ')
    args = parser.parse_args()
    output = args.output.resolve()
    started = time.perf_counter()
    try:
        if output.exists() or output.is_relative_to(PUBLIC) or output.is_relative_to(ROOT / '_site'):
            raise ValueError('公開ディレクトリ外に新しい出力先を指定してください。')
        site = json.loads((PUBLIC / 'content/site.json').read_text(encoding='utf-8'))
        matches = [article for article in site[args.group] if article.get('slug') == args.slug]
        if len(matches) != 1:
            raise ValueError('指定した記事を一件に特定できません。')
        article = matches[0]
        settings = article.get('instagram') or {}
        if args.auto:
            settings = {'photo_mode': 'auto'}
        if args.manual is not None:
            settings = {'photo_mode': 'manual', 'selected_photos': args.manual}
        body = ArticleMarkup(render(article.get('body')))
        caption, hashtags = make_caption(args.group, article, body)
        output.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=output.parent) as staging:
            directory = Path(staging) / 'preview'
            directory.mkdir()
            images = convert_photos(select_photos(article, body, settings), directory)
            report = {
                'group': args.group, 'slug': args.slug,
                'photo_mode': settings.get('photo_mode') or 'auto',
                'post_type': 'single' if len(images) == 1 else 'carousel',
                'caption': caption, 'hashtags': hashtags, 'images': images,
                'jpeg_bytes': sum(item['bytes'] for item in images),
                'generation_seconds': round(time.perf_counter() - started, 2),
            }
            write_preview(directory, report)
            directory.rename(output)
    except (OSError, ValueError, ImageCms.PyCMSError) as error:
        parser.exit(1, f'{error}\n')
    print(output / 'index.html')


if __name__ == '__main__':
    main()
