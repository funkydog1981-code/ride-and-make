import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from preview_instagram import (
    PUBLIC, ArticleMarkup, convert_photos, make_caption, photo_path, select_photos,
)
from seo_markdown import render


class InstagramPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        site = json.loads((PUBLIC / 'content/site.json').read_text(encoding='utf-8'))
        cls.ride = next(a for a in site['journeys'] if a['slug'] == 'tanba-kuromame-ride')
        cls.making = next(a for a in site['making_articles'] if a['slug'] == 'saddlebag-radar-adapter')

    def test_captions_use_registered_values_and_limit_tags(self):
        for group, article, lines, specific in (
            ('journeys', self.ride, ['📏 走行距離：91.61 km', '⛰️ 獲得標高：830 m'], '#清住コスモス園'),
            ('making_articles', self.making, ['💰 費用：PETG約3g＝5円程度', '⏱️ 制作時間：1時間'],
             '#リアビューレーダー'),
        ):
            caption, tags = make_caption(group, article, ArticleMarkup(render(article['body'])))
            self.assertTrue(all(line in caption for line in lines))
            self.assertIn(specific, tags)
            self.assertIn('#走ってつくって', tags)
            self.assertLessEqual(len(tags), 5)
            self.assertEqual(caption.count('#'), len(set(tags)))
        caption, _ = make_caption('journeys', {'title': '短い記事'}, ArticleMarkup('<p>本文</p>'))
        self.assertIn('本文', caption)
        self.assertNotIn('獲得標高', caption)

    def test_auto_evenly_covers_article_and_filters_non_photos(self):
        valid = ['departure.webp', 'cabin.webp', 'atrium.webp', 'dinner.webp', 'view.webp']
        photos = ''.join(f'<img src="/assets/{name}">' for name in valid)
        body = ArticleMarkup(render(
            '<div class="product-card"><img src="/assets/hero.webp"></div>\n\n'
            '<div class="advertisement"><img src="/assets/lunch.webp"></div>\n\n'
            '<video poster="/assets/lunch.webp"><img src="/assets/lunch.webp"></video>\n\n'
            '<p><img src="/assets/%64eparture.webp"><img src="https://example.org/photo.jpg">'
            + photos + '</p>'))
        selected = select_photos({'hero_image': '/assets/hero.webp'}, body)
        self.assertEqual([path.name for path, _ in selected],
                         ['hero.webp', 'departure.webp', 'cabin.webp', 'dinner.webp', 'view.webp'])

    def test_manual_round_trip_mode_switch_and_article_edits(self):
        body = ArticleMarkup(render(self.ride['body']))
        chosen = ['/assets/uploads/コスモス全景.jpg', '/assets/uploads/ライド中.jpg']
        saved = json.loads(json.dumps({**self.ride, 'instagram': {
            'enabled': False, 'photo_mode': 'manual', 'selected_photos': chosen,
        }}))
        expected = [photo_path(saved['hero_image']), *map(photo_path, chosen)]
        self.assertEqual([path for path, _ in select_photos(saved, body)], expected)
        self.assertEqual(len(select_photos(saved, body, {'photo_mode': 'auto'})), 5)
        self.assertEqual([path for path, _ in select_photos(saved, body)], expected)
        with self.assertRaisesRegex(ValueError, '投稿を保留'):
            select_photos(saved, ArticleMarkup(''))
        with self.assertRaisesRegex(ValueError, '投稿を保留'):
            select_photos({**saved, 'hero_image': chosen[0]}, body)
        changed = {**saved, 'hero_image': '/assets/hero.webp'}
        self.assertEqual(select_photos(changed, body)[0][0], photo_path(changed['hero_image']))
        self.assertEqual(len(select_photos(saved, body, {'photo_mode': 'manual'})), 1)

    def test_cms_empty_rows_and_invalid_saved_selections(self):
        body = ArticleMarkup(render(self.ride['body']))
        existing = '/assets/uploads/ライド中.jpg'
        settings = {'photo_mode': 'manual', 'selected_photos': [None, '', existing, ' ']}
        self.assertEqual(select_photos(self.ride, body, settings)[1][0], photo_path(existing))
        self.assertEqual(len(select_photos(self.ride, body, {
            'photo_mode': 'manual', 'selected_photos': [None, ''],
        })), 1)
        for invalid in ([existing, existing], ['/assets/hero.webp'], ['/assets/uploads/missing.jpg']):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, '投稿を保留'):
                select_photos(self.ride, body, {'photo_mode': 'manual', 'selected_photos': invalid})
        with self.assertRaisesRegex(ValueError, '最大4枚'):
            select_photos(self.ride, body, {'photo_mode': 'manual', 'selected_photos': [existing] * 5})

    def test_jpegs_use_same_canvas_and_pass_privacy_check(self):
        body = ArticleMarkup(render(self.making['body']))
        settings = {'photo_mode': 'manual', 'selected_photos': [
            '/assets/uploads/サドルバッグへの取り付け写真.png',
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            results = convert_photos(select_photos(self.making, body, settings), directory)
            self.assertEqual(len(results), 2)
            self.assertTrue(all(item['size'] == (1080, 1080) for item in results))
            self.assertTrue(results[1]['padding'])
            for item in results:
                with Image.open(directory / item['file']) as photo:
                    self.assertEqual(photo.format, 'JPEG')
                    self.assertFalse(photo.getexif())
                    self.assertEqual(photo.size, (1080, 1080))

    def test_blurred_background_is_independent_of_order_and_skips_square(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            selected = []
            for name, size in [('wide', (1200, 800)), ('tall', (800, 1200)), ('square', (1080, 1080))]:
                source = root / f'{name}.png'
                Image.new('RGB', size, (32, 128, 64)).save(source)
                selected.append((source, name))
            first, second = root / 'first', root / 'second'
            first.mkdir()
            second.mkdir()
            with patch('preview_instagram.PUBLIC', root):
                results = convert_photos(selected, first)
                reversed_results = convert_photos(reversed(selected), second)
            self.assertEqual([item['photo_size'] for item in results],
                             [(1080, 720), (720, 1080), (1080, 1080)])
            self.assertEqual([item['padding'] for item in results], [True, True, False])
            for item, opposite in zip(results, reversed(reversed_results)):
                jpeg = first / item['file']
                self.assertEqual(jpeg.read_bytes(), (second / opposite['file']).read_bytes())
                with Image.open(jpeg) as photo:
                    self.assertEqual(photo.getpixel((10, 10)), photo.getpixel((540, 540)))


if __name__ == '__main__':
    unittest.main()
