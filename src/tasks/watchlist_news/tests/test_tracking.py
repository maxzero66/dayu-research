"""Offline tests for consuming announcement tracking records in watchlist news."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import official
import review
import tracking
from common import read, write
from fixture_scope import fixture_init


CUTOFF = '2026-12-30T12:00:00+08:00'
STATE = {
    'schema': 'announcement-track-state.v1',
    'checked_at': '2026-12-30T11:05:00+08:00',
    'window_start': '2026-12-29T11:00:00+08:00',
    'watermarks': {
        '腾讯控股': {
            'checked_until': '2026-12-30T11:05:00+08:00',
            'window_start': '2026-12-29T11:00:00+08:00',
            'new_material_count': 1,
            'latest_seen': {'id': 'DOC1', 'date': '2026-12-30', 'title': '测试公告'},
            'source_entry': 'HKEX titleSearchServlet stockId=7609',
            'evidence': 'orch/workpapers/announcement-track-20261230/evidence/hkex.json',
        },
    },
}
TASK = {
    'schema': 'task.v1',
    'task_id': 'announcement-track-20261230',
    'run_at': '2026-12-30T11:00:00+08:00',
    'checked_at': '2026-12-30T11:05:00+08:00',
    'new_material_announcements': [],
    'new_fund_quarterly_reports': [],
    'prior_rounds': [{
        'run_at': '2026-12-30T08:00:00+08:00',
        'new_material_announcements': [{
            'company': '腾讯控股',
            'title': '测试重大公告',
            'official_date': '2026-12-30',
            'official_url': 'https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1230/DOC1.pdf',
            'document_id': 'DOC1',
            'market': 'HK',
            'local_path': '1财报/腾讯控股/公司治理/2026-12-30/DOC1.pdf',
            'material_reason': '测试重大事项',
        }],
        'new_fund_quarterly_reports': [],
    }],
}


class TrackingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.tracking_root = self.root / 'records/reviews'
        self.base = self.root / 'news'
        self.watchlist = self.root / 'watchlist.json'
        self.sources = self.root / 'sources.json'
        self.media = self.root / 'media_sources.json'
        write(self.media, {'version': 1, 'sources': []})
        patcher = patch.object(tracking, 'TRACKING_ROOT', self.tracking_root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def round_files(self, day='20261230', task=None, state=None):
        folder = self.tracking_root / f'announcement-track-{day}'
        write(folder / 'task.json', TASK if task is None else task)
        write(folder / 'state.json', STATE if state is None else state)
        return folder

    def init(self, cutoff=CUTOFF, name='腾讯控股', market='HK', ticker='00700', cid='co'):
        write(self.watchlist, {'companies': [dict(
            company_id=cid, display_name=name, name=name, enabled=True,
            securities=[dict(market=market, ticker=ticker)])]})
        write(self.sources, {cid: dict(search_en=name, search_zh=name, official_urls=[])})
        self.runs = getattr(self, 'runs', 0) + 1
        base = self.root / f'news-{self.runs}'
        return fixture_init(base, self.watchlist, self.sources, cutoff, [cutoff],
                            'Asia/Shanghai', media_sources=self.media)

    def test_consumes_tracking_without_network_and_review_gate_verifies_snapshots(self):
        self.round_files()
        run = self.init()

        def forbidden(*args, **kwargs):
            raise AssertionError('tracking mode must not call exchange endpoints')

        rows = official.official_announcements(run, transport=forbidden, sleep=forbidden)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['status'], 'returned')
        self.assertEqual(rows[0]['data_source'], 'announcement_tracking')
        attempt = rows[0]['attempts'][-1]
        self.assertEqual(attempt['record_count'], 1)
        self.assertEqual(attempt['records'][0]['title'], '测试重大公告')
        self.assertEqual(attempt['records'][0]['announcement_id'], 'DOC1')
        for page in attempt['raw_pages']:
            self.assertTrue((run / page['path']).is_file())
        self.assertTrue((run / attempt['parsed']['path']).is_file())
        self.assertTrue((run / tracking.EVIDENCE).is_file())

        seeds = read(run / 'workpapers/sources.json')
        evidence = review._check_official(run, seeds, {'co': {}}, {'co'})
        self.assertEqual(len(evidence['co']), 1)
        self.assertEqual(evidence['co'][0]['records_count'], 1)
        self.assertEqual(evidence['co'][0]['provider'], 'hkex')

        review.packet(run)
        index = read(run / 'workpapers/review_packet/co/index.json')
        self.assertEqual(index['announcement_tracking']['items'][0]['title'], '测试重大公告')
        self.assertEqual(index['announcement_tracking']['coverage']['checked_until'],
                         '2026-12-30T11:05:00+08:00')

        parsed_path = run / attempt['parsed']['path']
        original = parsed_path.read_bytes()
        parsed_path.write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError, '证据或依据已改变'):
            review._check_official(run, seeds, {'co': {}}, {'co'})
        parsed_path.write_bytes(original)

        raw_path = run / attempt['raw_pages'][0]['path']
        raw_original = raw_path.read_bytes()
        raw_path.write_bytes(b'tampered')
        with self.assertRaisesRegex(ValueError, '证据或依据已改变'):
            review._check_official(run, seeds, {'co': {}}, {'co'})

    def test_window_filters_items_and_empty_result_is_normal_coverage(self):
        task = json.loads(json.dumps(TASK))
        task['prior_rounds'][0]['new_material_announcements'][0]['official_date'] = '2026-12-28'
        self.round_files(task=task)
        run = self.init()
        rows = official.official_announcements(run)
        self.assertEqual(rows[0]['status'], 'empty')
        self.assertTrue(rows[0]['complete'])
        self.assertEqual(rows[0]['attempts'][-1]['record_count'], 0)
        self.assertNotIn('gap', rows[0])
        seeds = read(run / 'workpapers/sources.json')
        evidence = review._check_official(run, seeds, {'co': {}}, {'co'})
        self.assertEqual(len(evidence['co']), 1)
        self.assertEqual(evidence['co'][0]['records_count'], 0)
        attempt = rows[0]['attempts'][-1]
        parsed_path = run / attempt['parsed']['path']
        original = parsed_path.read_bytes()
        parsed_path.write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError, '证据或依据已改变'):
            review._check_official(run, seeds, {'co': {}}, {'co'})
        parsed_path.write_bytes(original)

    def test_missing_or_stale_watermark_fails_closed(self):
        missing = json.loads(json.dumps(STATE))
        missing['watermarks'] = {'其他公司': missing['watermarks']['腾讯控股']}
        self.round_files(task=TASK, state=missing)
        run = self.init()
        rows = official.official_announcements(run)
        self.assertEqual(rows[0]['status'], 'failed')
        self.assertEqual(rows[0]['attempts'][-1]['error_type'], 'TrackingWatermarkMissing')
        self.assertIn('gap', rows[0])
        with self.assertRaisesRegex(ValueError, '查询失败'):
            review._check_official(run, read(run / 'workpapers/sources.json'), {'co': {}}, {'co'})

        self.setUp()
        stale = json.loads(json.dumps(STATE))
        stale['watermarks']['腾讯控股']['checked_until'] = '2026-12-28T11:00:00+08:00'
        self.round_files(state=stale)
        run = self.init()
        rows = official.official_announcements(run)
        self.assertEqual(rows[0]['status'], 'failed')
        self.assertEqual(rows[0]['attempts'][-1]['error_type'], 'TrackingWatermarkStale')
        self.assertIn('gap', rows[0])
        with self.assertRaisesRegex(ValueError, '查询失败'):
            review._check_official(run, read(run / 'workpapers/sources.json'), {'co': {}}, {'co'})

    def test_future_round_after_cutoff_is_not_consumed(self):
        future_task = json.loads(json.dumps(TASK))
        future_task['run_at'] = '2026-12-30T13:00:00+08:00'
        future_state = json.loads(json.dumps(STATE))
        future_state['checked_at'] = '2026-12-30T13:05:00+08:00'
        self.round_files(day='20261231', task=future_task, state=future_state)
        run = self.init()
        rows = official.official_announcements(run)
        self.assertEqual(rows[0]['status'], 'failed')
        self.assertEqual(rows[0]['attempts'][-1]['error_type'], 'TrackingMissing')

    def test_etf_notice_company_derived_from_local_path(self):
        etf_state = json.loads(json.dumps(STATE))
        etf_state['watermarks'] = {
            '港股创新药ETF': dict(STATE['watermarks']['腾讯控股'],
                               source_entry='SSE commonQuery 513120')}
        etf_task = {
            'run_at': '2026-12-30T11:00:00+08:00',
            'checked_at': '2026-12-30T11:05:00+08:00',
            'new_etf_material_notices': [{
                'title': '基金合同更新公告',
                'official_date': '2026-12-30',
                'official_url': 'https://static.sse.com.cn/disclosure/fund/513120.pdf',
                'document_id': '513120_20261230_1',
                'market': 'SH',
                'local_path': '1财报/港股创新药ETF/基金合同与公告/2026-12-30/513120.pdf',
            }],
        }
        self.round_files(task=etf_task, state=etf_state)
        run = self.init(name='港股创新药ETF', market='SH', ticker='513120')
        rows = official.official_announcements(run)
        self.assertEqual(rows[0]['status'], 'returned')
        record = rows[0]['attempts'][-1]['records'][0]
        self.assertEqual(record['category'], '基金公告')
        self.assertEqual(record['title'], '基金合同更新公告')


if __name__ == '__main__':
    unittest.main()
