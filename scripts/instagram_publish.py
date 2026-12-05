"""Publish only verified production content and persist intent before calling media_publish."""

import argparse
import base64
import hashlib
import http.client
import json
import os
import re
import subprocess
import time
from urllib.parse import urlsplit

from instagram_assets import CONTENT, DIGEST, PUBLIC_PATH, ROOT, SHA, article_digest, indexed_articles, opted_in


ACCOUNT = '17841476039332021'
USERNAME = 'funky_maguro'
SITE = 'https://resonant-fairy-4cc735.netlify.app'
LEDGER_BRANCH = 'instagram-post-ledger'
NUMERIC = re.compile(r'[0-9]+')


class RequestFailure(RuntimeError):
    def __init__(self, host, status, error=None):
        self.status = status
        error = error if isinstance(error, dict) else {}
        values = [f'{key}={error[key]}' for key in ('code', 'error_subcode')
                  if type(error.get(key)) is int]
        super().__init__(' '.join([host, f'HTTP {status}', *values]))


def request(host, path, *, method='GET', token=None, data=None, raw=False, fresh=False):
    headers = {'Accept': 'application/json', 'User-Agent': 'ride-and-make-instagram'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if fresh:
        headers['Cache-Control'] = 'no-cache'
    body = None
    if data is not None:
        headers['Content-Type'] = 'application/json'
        body = json.dumps(data)
    connection = http.client.HTTPSConnection(host, timeout=20)
    try:
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        limit = 8_000_000 if raw else 2_000_000
        content = response.read(limit + 1)
        status = response.status
    except (OSError, ValueError, http.client.HTTPException):
        raise RuntimeError(f'{host}: request interrupted.') from None
    finally:
        connection.close()
    if len(content) > limit:
        raise RuntimeError(f'{host}: response exceeded size limit.')
    if raw and status == 200:
        return content
    try:
        result = json.loads(content)
    except (ValueError, UnicodeError):
        raise RequestFailure(host, status) from None
    if not isinstance(result, dict):
        raise RuntimeError(f'{host}: unexpected response.')
    if not 200 <= status < 300 or 'error' in result:
        raise RequestFailure(host, status, result.get('error'))
    return result


def object_id(response):
    value = response.get('id')
    if not isinstance(value, str) or not NUMERIC.fullmatch(value):
        raise RuntimeError('Meta returned an unexpected object ID.')
    return value


class Graph:
    def __init__(self, token):
        if not token:
            raise RuntimeError('Missing INSTAGRAM_ACCESS_TOKEN.')
        self.token = token

    def call(self, path, data=None):
        return request('graph.facebook.com', '/v27.0' + path, token=self.token,
                       method='POST' if data is not None else 'GET', data=data)

    def health(self, check_quota=False):
        accounts = self.call('/me/assigned_instagram_accounts?fields=id,username&limit=2')
        expected = {'id': ACCOUNT, 'username': USERNAME}
        if accounts.get('data') != [expected] or accounts.get('paging', {}).get('next'):
            raise RuntimeError('Instagram account assignment does not match.')
        limits = self.call(f'/{ACCOUNT}/content_publishing_limit?fields=quota_usage,config')
        rows = limits.get('data', [])
        if len(rows) != 1:
            raise RuntimeError('Instagram publishing permission could not be verified.')
        if check_quota:
            row = rows[0]
            if row['quota_usage'] >= row['config']['quota_total']:
                raise RuntimeError('Instagram publishing quota reached.')

    def create(self, photos, caption):
        endpoint = f'/{ACCOUNT}/media'
        if len(photos) == 1:
            return object_id(self.call(endpoint, {'image_url': photos[0], 'caption': caption}))
        children = [object_id(self.call(endpoint, {'image_url': url, 'is_carousel_item': True}))
                    for url in photos]
        for child in children:
            self.wait_ready(child)
        return object_id(self.call(endpoint, {
            'media_type': 'CAROUSEL', 'children': ','.join(children), 'caption': caption,
        }))

    def status(self, container):
        if not NUMERIC.fullmatch(container):
            raise RuntimeError('Invalid stored container ID.')
        return self.call(f'/{container}?fields=status_code').get('status_code')

    def wait_ready(self, container):
        for attempt in range(3):
            status = self.status(container)
            if status == 'FINISHED':
                return
            if status != 'IN_PROGRESS':
                break
            if attempt < 2:
                time.sleep(60)
        raise RuntimeError('Instagram container is not ready; publication was not attempted.')

    def publish(self, container):
        return object_id(self.call(f'/{ACCOUNT}/media_publish', {'creation_id': container}))


class Ledger:
    """GitHub Contents writes require the current blob SHA, so a stale writer stops."""

    def __init__(self, token, repository):
        if not token or repository != 'funkydog1981-code/ride-and-make':
            raise RuntimeError('Ledger requires the authorized repository and GitHub token.')
        self.token = token
        self.root = '/repos/' + repository
        self.file = '/contents/instagram-ledger.json'
        self.sha = None

    def call(self, path, method='GET', data=None):
        return request('api.github.com', self.root + path, token=self.token, method=method, data=data)

    def load(self):
        result = self.call(self.file + '?ref=' + LEDGER_BRANCH)
        self.sha = result['sha']
        return json.loads(base64.b64decode(result['content']))

    def initialize(self, state):
        # The ledger branch contains only the ledger, without workflows or site files.
        blob = self.call('/git/blobs', 'POST', {
            'encoding': 'utf-8', 'content': json.dumps(state, ensure_ascii=False),
        })
        tree = self.call('/git/trees', 'POST', {'tree': [
            {'path': 'instagram-ledger.json', 'mode': '100644', 'type': 'blob', 'sha': blob['sha']},
        ]})
        commit = self.call('/git/commits', 'POST', {
            'message': 'Initialize Instagram posting ledger', 'tree': tree['sha'], 'parents': [],
        })
        self.call('/git/refs', 'POST', {'ref': 'refs/heads/' + LEDGER_BRANCH, 'sha': commit['sha']})

    def save(self, state):
        if not self.sha:
            raise RuntimeError('Posting ledger must be loaded before updating it.')
        result = self.call(self.file, 'PUT', {
            'message': 'Update Instagram posting ledger', 'branch': LEDGER_BRANCH,
            'sha': self.sha, 'content': base64.b64encode(json.dumps(state).encode()).decode(),
        })
        self.sha = result['content']['sha']


def git(*args):
    result = subprocess.run(['git', *args], cwd=ROOT, capture_output=True, check=False)
    if result.returncode:
        raise RuntimeError('Published commit could not be verified in Git history.')
    return result.stdout


def articles_at(commit):
    return indexed_articles(json.loads(git('show', f'{commit}:{CONTENT}')))


def production():
    return request(urlsplit(SITE).hostname, PUBLIC_PATH + 'manifest.json', fresh=True)


def published_snapshot(manifest):
    commit = manifest.get('commit', '')
    if not SHA.fullmatch(commit):
        raise RuntimeError('Production manifest has no valid commit.')
    git('merge-base', '--is-ancestor', commit, 'HEAD')
    return commit, articles_at(commit)


def new_candidates(baseline, commit, articles):
    git('merge-base', '--is-ancestor', baseline, commit)
    known = set(articles_at(baseline))
    first_opted_in = []
    for revision in git('log', '--first-parent', '--reverse', '--format=%H',
                        f'{baseline}..{commit}', '--', CONTENT).decode().splitlines():
        for key, (_, article) in articles_at(revision).items():
            if key not in known:
                if opted_in(article):
                    first_opted_in.append(key)
                known.add(key)
    return [key for key in first_opted_in if key in articles and opted_in(articles[key][1])]


def verify_assets(manifest, key, article):
    package = manifest['articles'].get(key)
    if not package or package['digest'] != article_digest(article):
        raise RuntimeError('Production JPEGs are unavailable for this article revision.')
    photos = package['photos']
    if not 1 <= len(photos) <= 5 or len(set(photos)) != len(photos):
        raise RuntimeError('Production photo list is invalid.')
    urls = []
    for digest in photos:
        if not DIGEST.fullmatch(digest):
            raise RuntimeError('Production photo reference is invalid.')
        path = PUBLIC_PATH + digest + '.jpg'
        image = request(urlsplit(SITE).hostname, path, raw=True)
        if hashlib.sha256(image).hexdigest() != digest:
            raise RuntimeError('Public JPEG does not match the production manifest.')
        urls.append(SITE + path)
    return urls, package['caption']


def post(graph, ledger, state, key, commit, photos, caption, check_production):
    if state['posts'].get(key, {}).get('state') not in {None, 'retryable'}:
        raise RuntimeError('Article already has a posting record.')
    graph.health(check_quota=True)
    check_production()
    container = graph.create(photos, caption)
    graph.wait_ready(container)
    check_production()
    # A lost API response or failed ledger update leaves this durable record in place.
    entry = {'state': 'pending', 'container': container, 'commit': commit}
    state['posts'][key] = entry
    ledger.save(state)
    media = graph.publish(container)
    entry.update(state='published', media=media)
    ledger.save(state)


def reconcile(graph, ledger, state, key, *, allow_wait=False):
    entry = state['posts'].get(key, {})
    if entry.get('state') != 'pending':
        raise RuntimeError('No uncertain publication for this article.')
    status = graph.status(entry['container'])
    if status in {'EXPIRED', 'ERROR'}:
        entry['state'] = 'retryable'
        ledger.save(state)
        print('Meta confirmed the container failed or expired. Only an explicit post can retry it.')
        return
    if status != 'PUBLISHED':
        if allow_wait:
            return
        raise RuntimeError('Instagram publication could not be confirmed; record remains pending.')
    entry['state'] = 'published'
    ledger.save(state)


def main():
    started = time.perf_counter()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('health', 'inspect', 'initialize', 'auto', 'post', 'record-manual', 'reconcile'))
    parser.add_argument('--article', default='')
    parser.add_argument('--permalink', default='')
    args = parser.parse_args()
    if os.environ.get('GITHUB_REF') != 'refs/heads/main':
        raise RuntimeError('Instagram operations require the main workflow ref.')
    flags = {'auto': 'INSTAGRAM_POSTING_ENABLED', 'post': 'INSTAGRAM_MANUAL_POSTING_ENABLED'}
    if args.mode in flags and os.environ.get(flags[args.mode]) != 'true':
        raise RuntimeError('Instagram publishing is disabled.')
    if args.mode == 'health':
        Graph(os.environ.get('INSTAGRAM_ACCESS_TOKEN')).health()
        print('Instagram account and posting access verified.')
        return

    ledger = Ledger(os.environ.get('GITHUB_TOKEN'), os.environ.get('GITHUB_REPOSITORY'))
    if args.mode == 'reconcile':
        reconcile(Graph(os.environ.get('INSTAGRAM_ACCESS_TOKEN')), ledger, ledger.load(), args.article)
        print('Instagram container reconciliation recorded.')
        return

    manifest = production()
    commit, articles = published_snapshot(manifest)
    if args.mode == 'initialize':
        ledger.initialize({'baseline': commit, 'posts': {}})
        print('Instagram posting ledger initialized from the current production snapshot.')
        return

    state = ledger.load()
    if args.mode == 'inspect':
        eligible = sum(key not in state['posts'] for key in new_candidates(state['baseline'], commit, articles))
        print(f'Production eligibility check: {eligible} eligible article(s), '
              f'{time.perf_counter() - started:.2f} seconds.')
        return
    if args.mode == 'record-manual':
        if args.article not in articles or args.article in state['posts']:
            raise RuntimeError('Article is unknown or already has a posting record.')
        if not re.fullmatch(r'https://www\.instagram\.com/p/[A-Za-z0-9_-]+/?', args.permalink):
            raise RuntimeError('Enter a canonical Instagram post permalink.')
        state['posts'][args.article] = {'state': 'manual', 'permalink': args.permalink}
        ledger.save(state)
        print('Manual Instagram publication recorded.')
        return

    if args.mode == 'auto':
        graph = Graph(os.environ.get('INSTAGRAM_ACCESS_TOKEN'))
        for pending, entry in state['posts'].items():
            if entry['state'] == 'pending':
                reconcile(graph, ledger, state, pending, allow_wait=True)
        keys = new_candidates(state['baseline'], commit, articles)
        keys = [key for key in keys if key not in state['posts']]
        if not keys:
            print('No new Instagram article is eligible.')
            return
        key = next((key for key in keys if key in manifest['articles']), None)
        if key is None:
            raise RuntimeError('Eligible articles have no verified production JPEGs.')
    else:
        graph = Graph(os.environ.get('INSTAGRAM_ACCESS_TOKEN'))
        key = args.article
        if key not in articles or state['posts'].get(key, {}).get('state') not in {None, 'retryable'}:
            raise RuntimeError('Article is unknown or already has a posting record.')

    def check_production():
        if production() != manifest:
            raise RuntimeError('Production changed during preparation. Publication was stopped.')

    photos, caption = verify_assets(manifest, key, articles[key][1])
    post(graph, ledger, state, key, commit, photos, caption, check_production)
    print(f'Instagram publication recorded for article {key}.')


if __name__ == '__main__':
    try:
        main()
    except RequestFailure as error:
        raise SystemExit(str(error)) from None
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
    except Exception:
        # External responses and exception context may contain credentials or signed URLs.
        raise SystemExit('Instagram operation failed: unexpected data or local error.') from None
