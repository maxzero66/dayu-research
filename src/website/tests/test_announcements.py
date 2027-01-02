import json
from pathlib import Path
import re
import unittest
from fastapi.testclient import TestClient

from src.website.app import create_app
from src.website.auth import AuthStore
from src.website.data import Repository
from src.website.tests.helpers import ScopeClient, fixture


class AnnouncementTests(unittest.TestCase):
    def setUp(self):
        self.temp, self.settings = fixture()
        self.addCleanup(self.temp.cleanup)
        self.root = self.settings.root
        self.repo = Repository(self.settings, b'test-secret', ScopeClient(self.settings))
        day = self.root / 'records/reviews/announcement-track-20261230'
        day.mkdir(parents=True)
        local = self.root / '1财报/宝信软件/公司治理/2026-12-31/公告.pdf'
        local.parent.mkdir(parents=True)
        local.write_bytes(b'%PDF-1.4 test')
        fund = self.root / '1财报/港股创新药ETF/基金合同与公告/2026-12-29/基金公告.pdf'
        fund.parent.mkdir(parents=True)
        fund.write_bytes(b'%PDF-1.4 fund')
        task = {
            'task_id': 'announcement-track-20261230',
            'run_at': '2026-12-30T22:45:05+08:00',
            'new_material_announcements': [],
            'new_etf_material_notices': [{
                'title': '基金公告测试', 'official_date': '2026-12-29', 'document_id': 'etf-1',
                'official_url': 'javascript:alert(1)',
                'local_path': '1财报/港股创新药ETF/基金合同与公告/2026-12-29/基金公告.pdf',
            }],
            'prior_rounds': [{
                'run_at': '2026-12-30T20:30:06+08:00',
                'lookback_start': '2026-12-29T20:30:11+08:00',
                'lookback_end': '2026-12-30T20:30:06+08:00',
                'new_material_announcements': [{
                    'company': '宝信软件', 'market': 'SSE', 'title': '关于测试的公告',
                    'official_date': '2026-12-30', 'document_id': 'doc-1',
                    'official_url': 'https://example.com/a.pdf',
                    'local_path': '1财报/宝信软件/公司治理/2026-12-31/公告.pdf',
                }, {
                    'company': '宝信软件', 'title': '不应开放本地路径',
                    'local_path': 'config/setting.json',
                }],
            }],
            'failures_and_gaps': ['SEC_USER_AGENT 未配置'],
        }
        state = {
            'checked_at': '2026-12-30T22:45:05+08:00',
            'window_start': '2026-12-30T20:30:06+08:00',
            'window_end': '2026-12-30T22:45:05+08:00',
            'watermarks': {'宝信软件': {
                'checked_until': '2026-12-30T22:45:05+08:00', 'new_material_count': 0,
                'latest_seen': {'id': 'doc-1', 'date': '2026-12-30', 'title': '关于测试的公告'},
            }},
        }
        (day / 'task.json').write_text(json.dumps(task, ensure_ascii=False))
        (day / 'state.json').write_text(json.dumps(state, ensure_ascii=False))

    def test_announcement_items_links_and_coverage(self):
        data = self.repo.announcements()
        self.assertEqual(data['updated_at'], '2026-12-30T22:45:05+08:00')
        self.assertEqual(data['window_start'], '2026-12-30T20:30:06+08:00')
        self.assertEqual(data['gaps'], ['SEC_USER_AGENT 未配置'])
        items = {item['title']: item for item in data['items']}
        self.assertEqual(set(items), {'关于测试的公告', '基金公告测试', '不应开放本地路径'})
        main = items['关于测试的公告']
        self.assertEqual(main['category'], '公告')
        self.assertEqual(main['company'], '宝信软件')
        self.assertTrue(main['local_url'].startswith('/read?'))
        self.assertEqual(main['official_url'], 'https://example.com/a.pdf')
        fund = items['基金公告测试']
        self.assertEqual(fund['category'], '基金公告')
        self.assertEqual(fund['company'], '港股创新药ETF')
        self.assertTrue(fund['local_url'])
        self.assertIsNone(fund['official_url'])
        self.assertIsNone(items['不应开放本地路径']['local_url'])
        self.assertEqual([row['name'] for row in data['coverage']], ['宝信软件'])

    def test_announcement_route_serves_items_and_links(self):
        client = TestClient(create_app(self.settings, AuthStore.initialize(self.root/'auth/auth.sqlite3', 'local-secret'), ScopeClient(self.settings)), base_url='http://127.0.0.1:8765', client=('127.0.0.1', 50000))
        self.addCleanup(client.close)
        origin = {'Origin': 'http://127.0.0.1:8765'}
        self.assertEqual(client.post('/login', json={'username': 'user', 'password': 'local-secret'}, headers=origin).status_code, 200)
        response = client.get('/api/announcements')
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(len(payload['items']), 3)
        url = next(item['local_url'] for item in payload['items'] if item['title'] == '关于测试的公告')
        page = client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers['content-type'], 'application/pdf')
        self.assertIn('data-page="announcements"', client.get('/').text)

    def test_announcement_security_uses_ticker_and_registered_short_name(self):
        day = self.root / 'records/reviews/announcement-track-20261231'
        day.mkdir(parents=True)
        task = {
            'task_id': 'announcement-track-20261231',
            'run_at': '2026-12-31T23:00:00+08:00',
            'new_material_announcements': [{
                'company': '示例公司（全称）', 'market': 'NASDAQ', 'title': '示例公告',
                'official_date': '2026-12-31', 'document_id': 'EXAMPLE_20261231_ABC',
                'local_path': '1财报/示例公司/公告/EXAMPLE-示例公司-公告-20261231.pdf',
            }, {
                'company': '宝信软件', 'market': 'SSE', 'title': '宝信公告',
                'official_date': '2026-12-30', 'document_id': '600845_20261230_XYZ',
                'local_path': '1财报/宝信软件/公司治理/2026-12-30/600845-宝信软件-公告-20261230.pdf',
            }],
        }
        (day / 'task.json').write_text(json.dumps(task, ensure_ascii=False))
        items = {item['title']: item for item in self.repo.announcements()['items']}
        registered = items['示例公告']
        self.assertEqual(registered['company'], '示例公司')
        self.assertEqual(registered['ticker'], 'EXAMPLE')
        self.assertEqual(registered['security'], 'US:EXAMPLE')
        unregistered = items['宝信公告']
        self.assertEqual(unregistered['company'], '宝信软件')
        self.assertEqual(unregistered['ticker'], '600845')
        self.assertEqual(unregistered['security'], 'SH:600845')

    def test_malformed_record_is_reported_as_warning(self):
        path = self.root / 'records/reviews/announcement-track-20261231/task.json'
        path.parent.mkdir(parents=True)
        path.write_text('{"task_id": "x", "task_id": "y"}')
        data = self.repo.announcements()
        self.assertTrue(any('无法解析' in warning for warning in data['warnings']))
        self.assertEqual(len(data['items']), 3)
