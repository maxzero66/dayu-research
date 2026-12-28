import hashlib
import hmac
import html
import json
import time
import unittest
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
from starlette.datastructures import Headers

from src.website.app import HubAuthFailure, create_app, verify_hub
from src.website.auth import AuthStore
from src.website.config import Settings
from src.website.tests.helpers import ScopeClient, example_activity, fixture


ORIGIN = 'https://cloud-02.tail830d10.ts.net:9444'
OTHER_ORIGIN = 'http://21.130.194.216:8788'
SECRET = bytes(range(32))


class FakeA(ScopeClient):
    def __init__(self, settings):
        super().__init__(settings)
        self.calls = []

    def call(self, method, **arguments):
        if method == 'company_scope':
            return super().call(method, **arguments)
        if method == 'activities':
            from src.website.activities import activities
            return activities(self.settings)
        self.calls.append((method, arguments))
        return [] if method == 'jobs' else {'ok': True}


def signed_headers(user='alice', exp=None, csrf='csrf-token-1', origin=ORIGIN,
                   prefix='/dayu', secret=SECRET, host=None):
    exp_text = str(int(time.time()) + 60 if exp is None else exp)
    message = f'{user}\n{exp_text}\n{csrf}\n{origin}\n{prefix}'.encode('utf-8')
    signature = hmac.new(secret, message, hashlib.sha256).hexdigest()
    headers = {
        'X-Hub-User': user, 'X-Hub-Exp': exp_text, 'X-Hub-Csrf': csrf,
        'X-Hub-Origin': origin, 'X-Hub-Prefix': prefix, 'X-Hub-Sig': signature,
    }
    if host is not None:
        headers['Host'] = host
    return headers


def header_map(values):
    return Headers(values)


class HubTests(unittest.TestCase):
    def setUp(self):
        self.temp, self.base_settings = fixture()
        self.addCleanup(self.temp.cleanup)
        data = json.loads(json.dumps(self.base_settings.data))
        data['gateway'] = {'enabled': True, 'base_path': '/dayu', 'allowed_origins': [ORIGIN, OTHER_ORIGIN]}
        self.settings = Settings(self.base_settings.root, data)
        self.auth = AuthStore.initialize(self.settings.root / 'auth/auth.sqlite3', 'local-secret')
        with self.auth.db(write=True) as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('hub_secret', ?)", (SECRET,))
        self.broker = FakeA(self.settings)
        self.app = create_app(self.settings, self.auth, self.broker)
        self.client = TestClient(self.app, base_url=ORIGIN, client=('127.0.0.1', 50000))
        self.addCleanup(self.client.close)

    def test_native_off_and_emergency_login_behavior(self):
        disabled = Settings(self.base_settings.root, json.loads(json.dumps(self.base_settings.data)))
        self.assertEqual(disabled.base_path, '')
        client = TestClient(create_app(disabled, AuthStore.initialize(disabled.root / 'auth/off.sqlite3', 'local-secret'), FakeA(disabled)),
                            base_url='http://127.0.0.1:8765', client=('127.0.0.1', 50000))
        self.addCleanup(client.close)
        response = client.get('/', follow_redirects=False)
        self.assertEqual((response.status_code, response.headers['location']), (303, '/login'))
        login_page = client.get('/login')
        self.assertIn('name="base-path" content=""', login_page.text)
        self.assertNotIn('/__hub/shell', login_page.text)
        login = client.post('/login', json={'username': 'user', 'password': 'local-secret'},
                            headers={'Origin': 'http://127.0.0.1:8765'})
        self.assertEqual(login.status_code, 200)

        native = TestClient(self.app, base_url='http://127.0.0.1:8765', client=('127.0.0.1', 50000))
        self.addCleanup(native.close)
        self.assertEqual(native.get('/login').status_code, 200)
        self.assertEqual(native.get('/', follow_redirects=False).headers.get('location'), '/dayu/login')
        self.assertEqual(native.post('/login', json={'username': 'user', 'password': 'local-secret'},
                                     headers={'Origin': 'http://127.0.0.1:8765'}).status_code, 200)
        self.assertEqual(native.get('/api/companies').status_code, 200)

    def test_signed_request_renders_hub_shell_and_prefixes(self):
        headers = signed_headers(user='alice', csrf='csrf-meta')
        response = self.client.get('/', headers=headers)
        self.assertEqual(response.status_code, 200)
        body = response.text
        self.assertIn('<meta name="base-path" content="/dayu">', body)
        self.assertIn('href="/dayu/static/theme.css"', body)
        self.assertIn('src="/dayu/static/site.js"', body)
        self.assertIn('href="/dayu/"', body)
        self.assertIn('<meta name="csrf-token" content="csrf-meta">', body)
        self.assertIn('/__hub/shell.css', body)
        self.assertIn('/__hub/shell.js', body)
        self.assertIn('hub-mode', body)
        self.assertIn('data-hub-app="dayu"', body)
        self.assertIn('alice', body)
        # The hub identity never needs a local account lookup or cookie.
        self.assertEqual(self.client.get('/api/companies', headers=headers).status_code, 200)

        # Native pages keep no hub shell markup.
        native = TestClient(self.app, base_url='http://127.0.0.1:8765', client=('127.0.0.1', 50000))
        self.addCleanup(native.close)
        login_page = native.get('/login')
        self.assertNotIn('/__hub/shell', login_page.text)

    def test_hmac_and_header_rejections_do_not_fall_back_to_cookie(self):
        native = TestClient(self.app, base_url='http://127.0.0.1:8765', client=('127.0.0.1', 50000))
        self.addCleanup(native.close)
        login = native.post('/login', json={'username': 'user', 'password': 'local-secret'},
                            headers={'Origin': 'http://127.0.0.1:8765'})
        self.assertEqual(login.status_code, 200)
        cookie = login.headers['set-cookie'].split(';')[0]

        wrong = signed_headers(secret=b'x' * 32)
        response = self.client.get('/api/companies', headers={**wrong, 'Cookie': cookie})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.client.get('/api/companies', headers=signed_headers(exp=int(time.time()) - 1000)).status_code, 401)
        self.assertEqual(self.client.get('/api/companies', headers=signed_headers(prefix='/other')).status_code, 403)
        missing = signed_headers()
        missing.pop('X-Hub-User')
        self.assertEqual(self.client.get('/', headers=missing).status_code, 401)
        control = signed_headers()
        control['X-Hub-User'] = 'alice\nmallory'
        self.assertEqual(self.client.get('/', headers=control).status_code, 401)

        mismatched_host = TestClient(self.app, base_url='http://evil.invalid:9444', client=('127.0.0.1', 50000))
        self.addCleanup(mismatched_host.close)
        self.assertEqual(mismatched_host.get('/', headers=signed_headers()).status_code, 403)

        disallowed = TestClient(self.app, base_url='https://evil.invalid', client=('127.0.0.1', 50000))
        self.addCleanup(disallowed.close)
        self.assertEqual(disallowed.get('/', headers=signed_headers(origin='https://evil.invalid')).status_code, 403)

        # Direct verification covers non-loopback peers and duplicate headers.
        valid = signed_headers(host=urlsplit(ORIGIN).netloc)
        with self.assertRaises(HubAuthFailure) as caught:
            verify_hub(header_map(valid), '192.0.2.9', SECRET, [ORIGIN], '/dayu')
        self.assertEqual(caught.exception.status, 403)
        duplicate = Headers(raw=[(b'x-hub-sig', valid['X-Hub-Sig'].encode()), (b'x-hub-sig', valid['X-Hub-Sig'].encode()),
                                 (b'x-hub-user', b'alice'), (b'x-hub-exp', valid['X-Hub-Exp'].encode()),
                                 (b'x-hub-csrf', b'csrf-token-1'), (b'x-hub-origin', ORIGIN.encode()),
                                 (b'x-hub-prefix', b'/dayu'), (b'host', urlsplit(ORIGIN).netloc.encode())])
        with self.assertRaises(HubAuthFailure) as caught:
            verify_hub(duplicate, '127.0.0.1', SECRET, [ORIGIN], '/dayu')
        self.assertEqual(caught.exception.status, 401)
        duplicate_host = Headers(raw=[(k.lower().encode(), v.encode()) for k, v in valid.items()]
                                 + [(b'host', urlsplit(ORIGIN).netloc.encode())])
        with self.assertRaises(HubAuthFailure) as caught:
            verify_hub(duplicate_host, '127.0.0.1', SECRET, [ORIGIN], '/dayu')
        self.assertEqual(caught.exception.status, 403)
        principal = verify_hub(header_map(valid), '127.0.0.1', SECRET, [ORIGIN], '/dayu')
        self.assertEqual(principal, {'account': {'username': 'alice', 'id': 0, 'csrf': 'csrf-token-1'}, 'origin': ORIGIN})

    def test_non_loopback_and_missing_secret_fail_closed(self):
        # A gateway-enabled app started without hub_secret rejects hub traffic.
        missing_auth = AuthStore.initialize(self.settings.root / 'auth/no-secret.sqlite3', 'local-secret')
        self.assertIsNone(missing_auth.hub_secret())
        app = create_app(self.settings, missing_auth, FakeA(self.settings))
        client = TestClient(app, base_url=ORIGIN, client=('127.0.0.1', 50000))
        self.addCleanup(client.close)
        self.assertEqual(client.get('/', headers=signed_headers()).status_code, 401)

        # Even when network policy admits a LAN peer, gateway mode rejects it without a hub signature.
        data = json.loads(json.dumps(self.settings.data))
        data['network'] = {'listen_host': '0.0.0.0', 'allowed_cidrs': ['127.0.0.1/32', '192.0.2.0/24']}
        lan_settings = Settings(self.settings.root, data)
        lan_app = create_app(lan_settings, self.auth, FakeA(lan_settings))
        lan = TestClient(lan_app, base_url='http://192.0.2.10:8788', client=('192.0.2.9', 50000))
        self.addCleanup(lan.close)
        self.assertEqual(lan.get('/', follow_redirects=False).status_code, 403)
        self.assertEqual(lan.get('/', headers=signed_headers(origin='http://192.0.2.10:8788', host='192.0.2.10:8788')).status_code, 403)

    def test_hub_csrf_post_allowed_and_control_posts_blocked(self):
        headers = signed_headers(csrf='hub-csrf')
        current = self.client.get('/api/companies', headers=headers)
        self.assertEqual(current.status_code, 200)
        version = current.json()['version']
        post_headers = {**headers, 'Origin': ORIGIN, 'X-CSRF-Token': 'hub-csrf'}
        self.assertEqual(self.client.post('/api/companies', json={'name': '示例公司', 'enabled': False, 'version': version},
                                          headers={**headers, 'Origin': ORIGIN}).status_code, 403)
        self.assertEqual(self.client.post('/api/companies', json={'name': '示例公司', 'enabled': False, 'version': version},
                                          headers={**headers, 'Origin': 'https://evil.invalid', 'X-CSRF-Token': 'hub-csrf'}).status_code, 403)
        toggled = self.client.post('/api/companies', json={'name': '示例公司', 'enabled': False, 'version': version}, headers=post_headers)
        self.assertEqual(toggled.status_code, 200)
        for path in ('/login', '/api/logout', '/api/password'):
            response = self.client.post(path, json={}, headers=post_headers)
            self.assertEqual(response.status_code, 403, path)
            self.assertIn('error', response.json())

    def test_login_redirect_and_document_urls_use_base_path(self):
        response = self.client.get('/login', headers=signed_headers(), follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers['location'], '/auth/login?next=/dayu/')
        query = parse_qs(urlsplit(self.client.get('/login?next=/dayu/?view=reports', headers=signed_headers(), follow_redirects=False)
                                  .headers['location']).query)
        self.assertEqual(query['next'], ['/dayu/?view=reports'])
        bad = self.client.get('/login?next=//evil.invalid/x', headers=signed_headers(), follow_redirects=False)
        self.assertEqual(parse_qs(urlsplit(bad.headers['location']).query)['next'], ['/dayu/'])

        root = self.settings.root
        report = root / 'output/report/example.md'
        quarter = root / 'output/transcript/EXAMPLE/EXAMPLE-Q1.md'
        quarter.parent.mkdir(parents=True, exist_ok=True)
        report.write_text('[季度](../transcript/EXAMPLE/EXAMPLE-Q1.md)')
        quarter.write_text('# 示例季度\n内容')
        documents = self.client.get('/api/documents/reports', headers=signed_headers())
        self.assertEqual(documents.status_code, 200)
        url = documents.json()[0]['url']
        self.assertTrue(url.startswith('/dayu/read?'), url)
        page = self.client.get(url[len('/dayu'):], headers=signed_headers())
        self.assertEqual(page.status_code, 200)
        self.assertIn('/dayu/read?', html.unescape(page.text))

        plan_path = self.settings.path('disclosure_plan')
        plan = json.loads(plan_path.read_text())
        plan['items'][0]['references'] = ['output/report/example.md']
        plan_path.write_text(json.dumps(plan, ensure_ascii=False))
        plan_response = self.client.get('/api/plan', headers=signed_headers())
        self.assertEqual(plan_response.status_code, 200)
        self.assertTrue(plan_response.json()['items'][0]['links'][0]['url'].startswith('/dayu/read?'))

        # Activity source links are also returned with the deployment prefix.
        example_activity(root)
        activities = self.client.get('/api/activities', headers=signed_headers())
        self.assertEqual(activities.status_code, 200)
        self.assertTrue(activities.json()['items'][0]['materials'][0]['url'].startswith('/dayu/activity-source/'))

    def test_hub_secret_only_accepts_32_bytes(self):
        path = self.settings.root / 'auth/secret-length.sqlite3'
        auth = AuthStore.initialize(path, 'local-secret')
        self.assertIsNone(auth.hub_secret())
        with auth.db(write=True) as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('hub_secret', ?)", (b'a' * 31,))
        self.assertIsNone(auth.hub_secret())
        with auth.db(write=True) as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('hub_secret', ?)", (b'a' * 32,))
        self.assertEqual(auth.hub_secret(), b'a' * 32)


if __name__ == '__main__':
    unittest.main()
