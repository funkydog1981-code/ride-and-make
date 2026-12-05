import copy
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import instagram_assets as assets
import instagram_publish as worker


COMMIT = '1' * 40
ARTICLE = '8e4cd76e-30db-4d9a-b6e5-96050fa21438'


class MemoryLedger:
    def __init__(self):
        self.saved = []

    def save(self, state):
        self.saved.append(copy.deepcopy(state))


class InstagramPublishingTests(unittest.TestCase):
    def setUp(self):
        self.state = {'baseline': COMMIT, 'posts': {}}
        self.graph = Mock()
        self.graph.create.return_value = '123'
        self.graph.publish.return_value = '456'
        self.ledger = MemoryLedger()
        self.check = Mock()

    def post(self):
        worker.post(self.graph, self.ledger, self.state, ARTICLE, COMMIT,
                    ['https://example.test/photo.jpg'], 'Caption', self.check)

    def test_post_records_pending_before_publish_and_skips_after_edit(self):
        def publish(container):
            self.assertEqual(self.ledger.saved[-1]['posts'][ARTICLE]['state'], 'pending')
            return '456'
        self.graph.publish.side_effect = publish
        self.post()
        self.assertEqual(self.ledger.saved[-1]['posts'][ARTICLE]['media'], '456')
        with self.assertRaisesRegex(RuntimeError, 'already'):
            self.post()
        self.graph.publish.assert_called_once_with('123')

    def test_publish_timeout_holds_and_reconciles_without_reposting(self):
        self.graph.publish.side_effect = RuntimeError('interrupted')
        with self.assertRaisesRegex(RuntimeError, 'interrupted'):
            self.post()
        self.assertEqual(self.ledger.saved[-1]['posts'][ARTICLE]['state'], 'pending')
        self.graph.status.return_value = 'FINISHED'
        with self.assertRaisesRegex(RuntimeError, 'remains pending'):
            worker.reconcile(self.graph, self.ledger, self.state, ARTICLE)
        self.graph.status.return_value = 'PUBLISHED'
        worker.reconcile(self.graph, self.ledger, self.state, ARTICLE)
        self.assertEqual(self.ledger.saved[-1]['posts'][ARTICLE]['state'], 'published')
        self.graph.publish.assert_called_once()

    def test_ledger_conflict_prevents_publish(self):
        with patch.object(self.ledger, 'save', side_effect=worker.RequestFailure('api.github.com', 409)):
            with self.assertRaises(worker.RequestFailure):
                self.post()
        self.graph.publish.assert_not_called()

    def test_authentication_failure_prevents_containers(self):
        self.graph.health.side_effect = worker.RequestFailure('graph.facebook.com', 400, {'code': 190})
        with self.assertRaisesRegex(RuntimeError, 'code=190'):
            self.post()
        self.graph.create.assert_not_called()

    def test_production_failure_or_change_blocks_publishing(self):
        self.check.side_effect = [None, RuntimeError('changed')]
        with self.assertRaisesRegex(RuntimeError, 'changed'):
            self.post()
        self.graph.publish.assert_not_called()
        self.assertEqual(self.state['posts'], {})
        with patch.object(worker, 'git', side_effect=RuntimeError('not in main')):
            with self.assertRaisesRegex(RuntimeError, 'main'):
                worker.published_snapshot({'commit': COMMIT})

    def test_graph_single_and_carousel_payloads_and_permission_probe(self):
        graph = worker.Graph('fake-token')
        urls = ['https://example.test/a.jpg', 'https://example.test/b.jpg']
        with patch.object(graph, 'call', return_value={'id': '1'}) as call:
            self.assertEqual(graph.create(urls[:1], 'caption'), '1')
            self.assertEqual(call.call_args.args[1], {'image_url': urls[0], 'caption': 'caption'})
        responses = [{'id': '1'}, {'id': '2'}, {'status_code': 'FINISHED'},
                     {'status_code': 'FINISHED'}, {'id': '3'}]
        with patch.object(graph, 'call', side_effect=responses) as call:
            self.assertEqual(graph.create(urls, 'caption'), '3')
            self.assertTrue(call.call_args_list[0].args[1]['is_carousel_item'])
            self.assertEqual(call.call_args.args[1]['children'], '1,2')
        with patch.object(graph, 'call', side_effect=[
            {'data': [{'id': worker.ACCOUNT, 'username': worker.USERNAME}]},
            worker.RequestFailure('graph.facebook.com', 403, {'code': 200}),
        ]):
            with self.assertRaisesRegex(RuntimeError, 'code=200'):
                graph.health()

    def test_existing_or_later_enabled_articles_do_not_enter_auto_queue(self):
        enabled = {'instagram': {'enabled': True}}
        disabled = {'instagram': {'enabled': False}}
        initial = {'old': ('journeys', enabled)}
        first = {**initial, 'new': ('journeys', enabled), 'later': ('making_articles', disabled)}
        latest = {**first, 'later': ('making_articles', enabled)}
        with patch.object(worker, 'git', side_effect=[b'', b'a\nb\n']), patch.object(
            worker, 'articles_at', side_effect=[initial, first, latest],
        ):
            self.assertEqual(worker.new_candidates(COMMIT, '2' * 40, latest), ['new'])

    def test_manual_record_blocks_automatic_and_explicit_reposts(self):
        self.state['posts'][ARTICLE] = {'state': 'manual', 'permalink': 'https://www.instagram.com/p/abc/'}
        with self.assertRaisesRegex(RuntimeError, 'already'):
            self.post()
        self.graph.create.assert_not_called()

    def test_manual_command_disabled_without_opt_in(self):
        with patch.dict(os.environ, {'GITHUB_REF': 'refs/heads/main'}, clear=True), patch(
            'sys.argv', ['instagram_publish.py', 'post', '--article', ARTICLE],
        ):
            with self.assertRaisesRegex(RuntimeError, 'disabled'):
                worker.main()

    def test_manual_entry_point_does_not_require_automatic_posting(self):
        store = Mock()
        store.load.return_value = self.state
        article = {'instagram': {'enabled': True}}
        manifest = {'commit': COMMIT}
        with patch.dict(os.environ, {
            'GITHUB_REF': 'refs/heads/main', 'INSTAGRAM_MANUAL_POSTING_ENABLED': 'true',
        }, clear=True), patch('sys.argv', ['instagram_publish.py', 'post', '--article', ARTICLE]), patch.object(
            worker, 'Ledger', return_value=store,
        ), patch.object(worker, 'Graph', return_value=self.graph), patch.object(
            worker, 'production', return_value=manifest,
        ), patch.object(worker, 'published_snapshot', return_value=(COMMIT, {ARTICLE: ('journeys', article)})), patch.object(
            worker, 'verify_assets', return_value=(['https://example.test/photo.jpg'], 'caption'),
        ):
            worker.main()
        self.graph.publish.assert_called_once_with('123')
        self.assertEqual(self.state['posts'][ARTICLE]['state'], 'published')

    def test_jpeg_manifest_contains_only_prepared_eligible_articles(self):
        data = json.loads((assets.ROOT / assets.CONTENT).read_text(encoding='utf-8'))
        first, second = data['journeys'][:2]
        first['instagram'] = {'enabled': True, 'photo_mode': 'manual', 'selected_photos': []}
        second['instagram'] = {'enabled': True, 'photo_mode': 'manual',
                               'selected_photos': ['/assets/uploads/deleted.jpg']}
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'photos'
            assets.prepare(data, COMMIT, output)
            manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(manifest['commit'], COMMIT)
            self.assertEqual(list(manifest['articles']), [first['instagram_article_id']])
            digest, = manifest['articles'][first['instagram_article_id']]['photos']
            jpeg = (output / (digest + '.jpg')).read_bytes()
            self.assertEqual(hashlib.sha256(jpeg).hexdigest(), digest)
            with patch.object(worker, 'request', return_value=jpeg):
                urls, _ = worker.verify_assets(manifest, first['instagram_article_id'], first)
                self.assertEqual(len(urls), 1)
            with patch.object(worker, 'request', return_value=b'changed'):
                with self.assertRaisesRegex(RuntimeError, 'does not match'):
                    worker.verify_assets(manifest, first['instagram_article_id'], first)


if __name__ == '__main__':
    unittest.main()
