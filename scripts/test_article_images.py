import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

import build_seo as build
import prepare_article_images as prepare
from optimize_images import candidate
from seo_markdown import markdown_image_urls, render


class ArticleImageTests(unittest.TestCase):
    def test_jpeg_encoder_fallback_keeps_quality_check(self):
        image = Image.new('RGB', (32, 32), 'red')
        save = Image.Image.save

        def reject_progressive(instance, output, format, **options):
            if options.get('progressive'):
                raise OSError('encoder')
            return save(instance, output, format, **options)

        with patch.object(Image.Image, 'save', reject_progressive):
            jpeg, score = candidate(image, 'JPEG')
        self.assertTrue(jpeg.startswith(b'\xff\xd8'))
        self.assertGreaterEqual(score, 38)

    def test_markdown_paths_and_comments(self):
        body = (
            '![紅葉](</assets/uploads/日本 語.JPG>)\n'
            '![道](/assets/uploads/林道%20写真.jpg)\n'
            '<!-- ![未採用](/assets/uploads/未採用.JPG) -->\n'
            '![unsafe](<javascript:alert(1)>)'
        )
        self.assertEqual(markdown_image_urls(body)[:2], [
            '/assets/uploads/日本%20語.JPG', '/assets/uploads/林道%20写真.jpg',
        ])
        expected = {'/assets/uploads/日本 語.JPG': 1, '/assets/uploads/林道 写真.jpg': 1}
        markup = render(body)
        build.verify_article_images('test', expected, markup)
        self.assertNotIn('javascript:', markup)
        with self.assertRaisesRegex(ValueError, 'Markdown変換後'):
            build.verify_article_images('test', expected, '<p>画像なし</p>')
        optimized = {source: {'defaultSrc': f'/assets/optimized/{n}.webp'}
                     for n, source in enumerate(expected)}
        optimized_page = '<article id="article-body">' + ''.join(
            f'<img src="{record["defaultSrc"]}">' for record in optimized.values()) + '</article>'
        build.verify_article_images('test', expected, optimized_page, optimized)
        with self.assertRaisesRegex(ValueError, '画像最適化後'):
            build.verify_article_images('test', expected, optimized_page.replace('1.webp','2.webp'), optimized)

    def test_git_preflight_checks_and_targeted_add(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            uploads = root / prepare.UPLOADS
            uploads.mkdir(parents=True)
            content = root / prepare.CONTENT
            content.parent.mkdir()
            def save(body, image=None):
                content.write_text(json.dumps({'journeys': [
                    {'slug': 'fixture', 'body': body, 'image': image}
                ]}), encoding='utf-8')

            old = uploads / 'old.JPG'
            old.write_bytes(b'original')
            save('![旧](/assets/uploads/old.JPG)')
            with patch.object(prepare, 'ROOT', root), patch.object(build, 'PUBLIC', root / 'public'):
                prepare.git('init', '-q')
                prepare.git('add', '--', prepare.CONTENT, prepare.UPLOADS)
                prepare.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                            '-c', 'commit.gpgsign=false', 'commit', '-qm', 'baseline')
                for wrong in ('missing.JPG', 'old.jpg'):
                    save(f'![写真](</assets/uploads/{wrong}>)')
                    with self.assertRaisesRegex(ValueError, '存在しないか、大文字小文字'):
                        prepare.prepare(False)
                candidate = uploads / 'new.JPG'
                candidate.write_bytes(b'new')
                (uploads / 'unrelated.JPG').write_bytes(b'unrelated')
                save('![新](/assets/uploads/new.JPG)')
                with self.assertRaisesRegex(ValueError, 'Git未登録'):
                    prepare.prepare(False)
                ignore = root / '.gitignore'
                ignore.write_text('new.JPG\n', encoding='utf-8')
                with self.assertRaisesRegex(ValueError, '無視対象'):
                    prepare.prepare(True)
                ignore.write_text('', encoding='utf-8')
                save('![新](/assets/uploads/new.JPG)', '/assets/uploads/unrelated.JPG')
                with self.assertRaisesRegex(ValueError, 'unrelated.JPG'):
                    prepare.prepare(False)
                save('![新](/assets/uploads/new.JPG)')
                with patch.object(prepare, 'inspect', return_value=[{'error': True, 'path': str(candidate)}]):
                    with self.assertRaisesRegex(ValueError, 'メタデータ検査に失敗'):
                        prepare.prepare(True)
                with patch.object(prepare, 'check_privacy', return_value=0):
                    prepare.prepare(True)
                    prepare.prepare(False)
                self.assertEqual(prepare.names(prepare.git('diff', '--cached', '--name-only', '-z')),
                                 {prepare.UPLOADS + '/new.JPG'})
                old.write_bytes(b'accidental overwrite')
                with self.assertRaisesRegex(ValueError, '上書き'):
                    prepare.prepare(False)


if __name__ == '__main__':
    unittest.main()
