"""Offline tests for structured official announcement queries and review gates."""
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import official
import review
from common import ASSETS, read, sha, write
from fixture_scope import fixture_init


CUTOFF = '2026-12-30T21:00:00+08:00'
START = '2026-12-29T21:00:00+08:00'
CNINFO_SPEC = {'provider': 'cninfo', 'stock_code': '000001',
               'org_id': 'gssz0000001', 'column': 'szse', 'plate': 'sz'}


def response(payload, status=200):
    content = payload if isinstance(payload, bytes) else json.dumps(
        payload, ensure_ascii=False).encode('utf-8')
    return SimpleNamespace(status_code=status, content=content)


class Transport:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, *, headers, params=None, data=None,
                 json_body=None, timeout=None):
        self.calls.append(dict(method=method, url=url, headers=headers,
                               params=params, data=data, json_body=json_body,
                               timeout=timeout))
        if not self.responses:
            raise AssertionError('unexpected HTTP request')
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def ms(value):
    return int(datetime.fromisoformat(value).timestamp() * 1000)


def cninfo_row(aid='A1', title='<em>年度</em>报告', iso='2026-12-30T10:00:00+08:00',
               code='000001', org='gssz0000001'):
    return {'secCode': code, 'orgId': org, 'announcementId': aid,
            'announcementTitle': title, 'announcementTime': ms(iso),
            'adjunctUrl': f'finalpage/2026-12-30/{aid}.PDF'}


def cninfo_payload(rows, total=None, has_more=False, pages=1):
    count = len(rows) if rows is not None else 0
    return {'announcements': rows, 'totalAnnouncement': count if total is None else total,
            'totalRecordNum': count if total is None else total, 'hasMore': has_more,
            'totalpages': pages, 'totalSecurities': 0, 'categoryList': None,
            'classifiedAnnouncements': None}


def hkex_payload(rows, total=None, loaded=None, has_next=False, lang='C'):
    return {'result': json.dumps(rows, ensure_ascii=False),
            'recordCnt': len(rows) if total is None else total,
            'loadedRecord': len(rows) if loaded is None else loaded,
            'hasNextRow': has_next, 'lang': lang, 'rowRange': 500}


def hkex_row(news_id='N1', title='翌日披露报表 - 股份回购',
             date_time='30/12/2026 17:37', stock='00700',
             link='/listedco/listconews/sehk/2026/1230/N1.pdf'):
    return {'NEWS_ID': news_id, 'TITLE': title.split(' - ')[0], 'LONG_TEXT': title,
            'DATE_TIME': date_time, 'STOCK_CODE': stock, 'FILE_LINK': link}


def sse_row(num='1', title='基金合同', day='2026-12-30', code='513120'):
    return {'NUM': num, 'TITLE': title, 'SSEDATE': day, 'SECURITY_CODE': code,
            'URL': f'/disclosure/fund/announcement/c/new/{day}/{code}_{day.replace("-", "")}_{num}.pdf',
            'BULLETIN_TYPE': '其它'}


def sse_stock_row(title='关联交易公告', add='2026-12-30 16:36:25', day='2026-12-31',
                  code='600845', num='1'):
    return {'TITLE': title, 'ADDDATE': add, 'SSEDATE': day, 'SECURITY_CODE': code,
            'URL': f'/disclosure/listedinfo/announcement/c/new/{day}/{code}_{day.replace("-", "")}_{num}.pdf',
            'BULLETIN_TYPE': '其它'}


def szse_row(ann_id=1, title='基金合同', publish='2026-12-30 00:00:00', stock='159883'):
    return {'annId': ann_id, 'id': f'id-{ann_id}', 'title': title,
            'publishTime': publish, 'secCode': [stock], 'secName': ['测试ETF'],
            'attachPath': f'/disc/disk03/finalpage/2026-12-30/{ann_id}.PDF'}


class OfficialTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.base = self.root / 'news'
        self.watchlist = self.root / 'watchlist.json'
        self.sources = self.root / 'sources.json'
        self.media = self.root / 'media_sources.json'
        write(self.media, {'version': 1, 'sources': []})

    def init(self, companies, sources=None, cutoff=CUTOFF):
        write(self.watchlist, {'companies': companies})
        if sources is None:
            sources = {c['company_id']: {'search_en': 'x', 'search_zh': 'x',
                                         'official_urls': []} for c in companies}
        write(self.sources, sources)
        self.runs = getattr(self, 'runs', 0) + 1
        base = self.root / f'news-{self.runs}'
        return fixture_init(base, self.watchlist, self.sources, cutoff, [cutoff],
                            'Asia/Shanghai', media_sources=self.media,
                            official_source='structured')

    def one_company(self, cid='co', market='HK', ticker='00700', override=None, name='测试公司'):
        company = dict(company_id=cid, display_name=name, enabled=True,
                       securities=[dict(market=market, ticker=ticker)])
        seed = {'search_en': 'x', 'search_zh': 'x', 'official_urls': []}
        if override is not None:
            seed['official_announcements'] = override
        return [company], {cid: seed}

    def run_query(self, run, transport, **kwargs):
        sleeps = []
        rows = official.official_announcements(
            run, transport=transport, sleep=sleeps.append, **kwargs)
        return rows, sleeps

    def test_tracked_registry_maps_markets_and_records_gaps(self):
        registry = official.load_registry(ASSETS / 'official_sources.json')
        self.assertEqual(registry['companies']['HK:00700']['stock_id'], '7609')
        self.assertEqual(registry['companies']['SZ:000596']['column'], 'szse')
        self.assertEqual(registry['companies']['SH:600845']['provider'], 'sse_stock')
        self.assertEqual(registry['companies']['SH:600845']['security_type'], '0101')
        self.assertEqual(registry['companies']['SH:513120']['provider'], 'sse_fund')
        self.assertIn('US:SY', registry['gaps'])
        companies, sources = self.one_company()
        companies[0]['securities'].append(dict(market='US', ticker='SY'))
        run = self.init(companies, sources)
        meta = read(run / 'run.json')
        self.assertEqual(meta['official_sources_sha256'],
                         sha(run / 'workpapers/official_sources.json'))
        plan = official.plan(run)
        self.assertTrue(plan['active'])
        keys = [t['key'] for t in plan['by_company']['co']]
        self.assertEqual(keys, ['hkex-7609'])

    def test_registry_validation_rejects_bad_provider_or_key(self):
        bad = self.root / 'bad.json'
        write(bad, {'version': 1, 'companies': {'bad-key': CNINFO_SPEC}})
        with self.assertRaisesRegex(ValueError, '证券键'):
            official.load_registry(bad)
        write(bad, {'version': 1, 'companies': {'SZ:000001': {'provider': 'unknown'}}})
        with self.assertRaisesRegex(ValueError, 'provider'):
            official.load_registry(bad)
        write(bad, {'version': 1, 'companies': {'SZ:000001': CNINFO_SPEC},
                    'gaps': {'US:SY': ''}})
        with self.assertRaisesRegex(ValueError, 'gaps'):
            official.load_registry(bad)

    def test_sources_override_replaces_default_mapping(self):
        companies, sources = self.one_company(market='SZ', ticker='000596')
        override = dict(CNINFO_SPEC, stock_code='000596', org_id='gssz9999999')
        sources['co']['official_announcements'] = [override]
        run = self.init(companies, sources)
        transport = Transport(response(cninfo_payload([
            cninfo_row(aid='O1', code='000596', org='gssz9999999')])))
        rows, _ = self.run_query(run, transport)
        self.assertEqual(rows[0]['identity']['org_id'], 'gssz9999999')
        self.assertIn('000596,gssz9999999', transport.calls[0]['data']['stock'])
        self.assertEqual(rows[0]['status'], 'returned')
        self.assertEqual(rows[0]['attempts'][-1]['records'][0]['ticker'], '000596')

    def test_cninfo_success_parses_filters_snapshots_and_derives_report(self):
        companies, sources = self.one_company(market='SZ', ticker='000001',
                                              override=[CNINFO_SPEC])
        run = self.init(companies, sources)
        rows = [cninfo_row(aid='A1', iso='2026-12-30T10:00:00+08:00'),
                cninfo_row(aid='A2', title='旧闻', iso='2026-12-29T20:00:00+08:00'),
                cninfo_row(aid='A3', title='晚于截止', iso='2026-12-30T21:30:00+08:00'),
                cninfo_row(aid='A4', title='零点日期', iso='2026-12-30T00:00:00+08:00')]
        transport = Transport(response(cninfo_payload(rows)))
        output, sleeps = self.run_query(run, transport)
        row = output[0]
        self.assertEqual(row['status'], 'returned')
        self.assertTrue(row['success'] and row['complete'])
        attempt = row['attempts'][-1]
        self.assertEqual(len(attempt['records']), 2)
        record = attempt['records'][0]
        self.assertEqual(record['title'], '年度报告')
        self.assertEqual(record['published_at'], '2026-12-30T10:00:00+08:00')
        self.assertEqual(record['date_precision'], 'timestamp')
        day_record = attempt['records'][1]
        self.assertEqual(day_record['date_precision'], 'day')
        self.assertEqual(day_record['official_date'], '2026-12-30')
        self.assertIsNone(day_record['published_at'])
        self.assertEqual(record['official_url'], 'https://static.cninfo.com.cn/finalpage/2026-12-30/A1.PDF')
        self.assertEqual(record['source_interface'], official.INTERFACE['cninfo'])
        self.assertEqual(record['query_window']['start'], START)
        self.assertEqual(record['query_window']['cutoff'], CUTOFF)
        codes = [d['code'] for d in attempt['diagnostics']]
        self.assertIn('rows_outside_window_excluded', codes)
        self.assertIn('day_precision_at_window_boundary', codes)
        self.assertEqual(transport.calls[0]['data']['seDate'], '2026-12-28~2026-12-31')
        self.assertEqual(transport.calls[0]['data']['pageSize'], 30)
        self.assertEqual(sleeps, [])
        raw = run / attempt['raw_pages'][0]['path']
        parsed = run / attempt['parsed']['path']
        self.assertTrue(raw.is_file() and parsed.is_file())
        self.assertEqual(sha(raw), attempt['raw_pages'][0]['sha256'])
        self.assertEqual(sha(parsed), attempt['parsed']['sha256'])
        self.assertEqual(read(parsed)['records'][0]['announcement_id'], 'A1')
        self.assertEqual(attempt['raw_pages'][0]['path'].split('/')[0], 'originals')

    def test_cninfo_empty_response_is_recorded_but_not_absence_proof(self):
        companies, sources = self.one_company(market='SZ', ticker='000001',
                                              override=[CNINFO_SPEC])
        run = self.init(companies, sources)
        transport = Transport(response(cninfo_payload(None)))
        output, _ = self.run_query(run, transport)
        row = output[0]
        self.assertEqual(row['status'], 'empty')
        self.assertTrue(row['success'])
        attempt = row['attempts'][-1]
        self.assertEqual(attempt['records'], [])
        self.assertIn('empty_response_not_disclosure_absence',
                      [d['code'] for d in attempt['diagnostics']])
        self.assertEqual(row['gap'], '结构化官方公告查询成功但窗口内无公告')

    def test_cninfo_paginates_and_marks_truncation(self):
        companies, sources = self.one_company(market='SZ', ticker='000001',
                                              override=[CNINFO_SPEC])
        run = self.init(companies, sources)
        page1 = [cninfo_row(aid=f'P{i}', iso='2026-12-30T10:00:00+08:00') for i in range(30)]
        page2 = [cninfo_row(aid='Q1', iso='2026-12-30T11:00:00+08:00'),
                 cninfo_row(aid='Q2', iso='2026-12-30T11:01:00+08:00')]
        transport = Transport(response(cninfo_payload(page1, total=32, has_more=True, pages=2)),
                              response(cninfo_payload(page2, total=32, has_more=False, pages=2)))
        output, sleeps = self.run_query(run, transport)
        row = output[0]
        self.assertEqual(row['status'], 'returned')
        self.assertEqual(row['record_count'], 32)
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(transport.calls[1]['data']['pageNum'], 2)
        self.assertEqual(sleeps, [official.PAGE_DELAY_SECONDS])
        self.assertEqual(len(row['attempts'][-1]['raw_pages']), 2)
        self.assertEqual(read(run / row['attempts'][-1]['parsed']['path'])['pages_read'], 2)

        # A bounded page cap preserves partial rows but marks the result truncated.
        trunc_run = self.init(companies, sources, cutoff='2026-12-30T21:00:00+08:00')
        transport = Transport(response(cninfo_payload(page1, total=30, has_more=True)))
        output, _ = self.run_query(trunc_run, transport, max_pages=1)
        self.assertEqual(output[0]['status'], 'truncated')
        self.assertFalse(output[0]['success'])
        self.assertEqual(len(transport.calls), 1)
        self.assertIn('pagination_truncated',
                      [d['code'] for d in output[0]['attempts'][-1]['diagnostics']])

    def test_cninfo_http_failure_retry_backoff_and_idempotent_resume(self):
        companies, sources = self.one_company(market='SZ', ticker='000001',
                                              override=[CNINFO_SPEC])
        run = self.init(companies, sources)
        failed = Transport(*[response(b'busy', 500) for _ in range(3)])
        sleeps = []
        output = official.official_announcements(run, transport=failed,
                                                 sleep=sleeps.append, backoff_seconds=1.0)
        row = output[0]
        self.assertEqual(row['status'], 'failed')
        self.assertFalse(row['success'])
        self.assertEqual(len(failed.calls), 3)
        self.assertEqual(sleeps, [1.0, 2.0])
        self.assertEqual(len(row['attempts']), 1)
        self.assertEqual(len(row['attempts'][0]['raw_pages']), 3)
        before = (run / official.OUTPUT).read_bytes()

        # Without --retry-failed a completed failed row is left untouched.
        untouched = Transport()
        output = official.official_announcements(run, transport=untouched, sleep=lambda _: None)
        self.assertEqual(untouched.calls, [])
        self.assertEqual((run / official.OUTPUT).read_bytes(), before)

        # With --retry-failed a new attempt is appended; old attempts and files stay.
        retry = Transport(response(cninfo_payload([cninfo_row(aid='R1')])))
        output = official.official_announcements(run, retry_failed=True, transport=retry,
                                                 sleep=lambda _: None)
        row = output[0]
        self.assertEqual(row['status'], 'returned')
        self.assertEqual(len(row['attempts']), 2)
        old_raw = row['attempts'][0]['raw_pages'][0]['path']
        self.assertTrue((run / old_raw).is_file())
        self.assertEqual(sha(run / old_raw), row['attempts'][0]['raw_pages'][0]['sha256'])
        self.assertEqual(len(retry.calls), 1)

        # A successful rerun is a byte-for-byte no-op and makes no HTTP call.
        stable = (run / official.OUTPUT).read_bytes()
        noop = Transport()
        official.official_announcements(run, transport=noop, sleep=lambda _: None)
        self.assertEqual(noop.calls, [])
        self.assertEqual((run / official.OUTPUT).read_bytes(), stable)

    def test_cninfo_timeout_records_failure_without_rewriting(self):
        companies, sources = self.one_company(market='SZ', ticker='000001',
                                              override=[CNINFO_SPEC])
        run = self.init(companies, sources)
        transport = Transport(*[TimeoutError('timed out') for _ in range(3)])
        speeds = []
        output = official.official_announcements(run, transport=transport,
                                                 sleep=speeds.append, backoff_seconds=0.01)
        attempt = output[0]['attempts'][-1]
        self.assertEqual(attempt['status'], 'failed')
        self.assertTrue(attempt['timed_out'])
        self.assertEqual(attempt['error_type'], 'TimeoutError')
        self.assertEqual(attempt['raw_pages'], [])
        self.assertEqual(len(attempt['request_attempts']), 3)
        self.assertEqual(speeds, [0.01, 0.02])

    def test_hkex_success_filters_dates_and_uses_shared_parser(self):
        companies, sources = self.one_company(market='HK', ticker='00700')
        run = self.init(companies, sources)
        rows = [hkex_row('N1', date_time='30/12/2026 17:37'),
                hkex_row('N2', title='旧公告', date_time='29/12/2026 20:00'),
                hkex_row('N3', title='晚于截止', date_time='30/12/2026 21:30')]
        transport = Transport(response(hkex_payload(rows)))
        output, _ = self.run_query(run, transport)
        row = output[0]
        self.assertEqual(row['status'], 'returned')
        attempt = row['attempts'][-1]
        self.assertEqual(len(attempt['records']), 1)
        record = attempt['records'][0]
        self.assertEqual(record['title'], '翌日披露报表 - 股份回购')
        self.assertEqual(record['published_at'], '2026-12-30T17:37:00+08:00')
        self.assertEqual(record['official_url'],
                         'https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1230/N1.pdf')
        self.assertEqual(record['announcement_id'], 'N1')
        query = parse_qs(urlparse(transport.calls[0]['url']).query)
        self.assertEqual(query['stockId'], ['7609'])
        self.assertEqual(query['fromDate'], ['20261228'])
        self.assertEqual(query['toDate'], ['20261231'])
        self.assertEqual(query['lang'], ['ZH'])
        self.assertIn('rows_outside_window_excluded', [d['code'] for d in attempt['diagnostics']])

    def test_hkex_empty_truncation_and_http_failure(self):
        companies, sources = self.one_company(market='HK', ticker='00700')
        run = self.init(companies, sources)
        output, _ = self.run_query(run, Transport(response(hkex_payload([]))))
        self.assertEqual(output[0]['status'], 'empty')
        self.assertTrue(output[0]['success'])
        self.assertIn('empty_response_not_disclosure_absence',
                      [d['code'] for d in output[0]['attempts'][-1]['diagnostics']])

        trunc = self.init(companies, sources, cutoff=CUTOFF)
        transport = Transport(response(hkex_payload([hkex_row('T1')], total=2,
                                                    loaded=1, has_next=True)))
        output, _ = self.run_query(trunc, transport)
        self.assertEqual(output[0]['status'], 'truncated')
        self.assertFalse(output[0]['success'])
        self.assertIn('inconsistent_counts',
                      [d['code'] for d in output[0]['attempts'][-1]['diagnostics']])

        fail = self.init(companies, sources, cutoff=CUTOFF)
        output, _ = self.run_query(fail, Transport(response(b'forbidden', 403)))
        self.assertEqual(output[0]['status'], 'failed')
        self.assertEqual(output[0]['attempts'][-1]['error_type'], 'HTTPError')
        self.assertEqual(len(output[0]['attempts'][-1]['raw_pages']), 1)

    def test_sse_fund_success_day_filter_and_truncation(self):
        companies, sources = self.one_company(market='SH', ticker='513120')
        run = self.init(companies, sources)
        payload = {'pageHelp': {'total': 4, 'pageCount': 1, 'pageNo': 1, 'pageSize': 50,
                                'data': [sse_row('1', day='2026-12-30'),
                                         sse_row('2', day='2026-12-29'),
                                         sse_row('3', day='2026-12-28'),
                                         sse_row('4', day='2026-12-31')]}}
        transport = Transport(response(payload))
        output, _ = self.run_query(run, transport)
        row = output[0]
        self.assertEqual(row['status'], 'returned')
        attempt = row['attempts'][-1]
        self.assertEqual(len(attempt['records']), 2)
        self.assertEqual({r['date_precision'] for r in attempt['records']}, {'day'})
        self.assertEqual(attempt['records'][0]['published_at'], None)
        self.assertEqual(attempt['records'][0]['official_date'], '2026-12-30')
        self.assertTrue(attempt['records'][0]['official_url'].startswith('https://static.sse.com.cn/'))
        self.assertIn('day_precision_at_window_boundary',
                      [d['code'] for d in attempt['diagnostics']])
        params = transport.calls[0]['params']
        self.assertEqual(params['sqlId'], 'COMMON_SSE_PL_JJXX_ETFGG_L')
        self.assertEqual(params['SECURITY_CODE'], '513120')
        self.assertEqual(params['BEGIN_DATE'], '2026-12-28')
        self.assertEqual(params['END_DATE'], '2026-12-31')

        trunc = self.init(companies, sources, cutoff=CUTOFF)
        payload = {'pageHelp': {'total': 2, 'pageCount': 2, 'pageNo': 1, 'pageSize': 50,
                                'data': [sse_row('1', day='2026-12-30')]}}
        output, _ = self.run_query(trunc, Transport(response(payload)), max_pages=1)
        self.assertEqual(output[0]['status'], 'truncated')
        self.assertIn('pagination_truncated',
                      [d['code'] for d in output[0]['attempts'][-1]['diagnostics']])

    def test_sse_fund_empty_and_http_failure(self):
        companies, sources = self.one_company(market='SH', ticker='513120')
        run = self.init(companies, sources)
        output, _ = self.run_query(run, Transport(response(
            {'pageHelp': {'total': 0, 'pageCount': 0, 'data': []}})))
        self.assertEqual(output[0]['status'], 'empty')
        self.assertTrue(output[0]['success'])
        self.assertIn('empty_response_not_disclosure_absence',
                      [d['code'] for d in output[0]['attempts'][-1]['diagnostics']])

        fail = self.init(companies, sources, cutoff=CUTOFF)
        output, _ = self.run_query(fail, Transport(response(b'denied', 403)))
        self.assertEqual(output[0]['status'], 'failed')
        self.assertEqual(output[0]['attempts'][-1]['error_type'], 'HTTPError')

    def test_sse_stock_success_dates_pagination_empty_and_failure(self):
        companies, sources = self.one_company(market='SH', ticker='600845')
        run = self.init(companies, sources)
        rows = [sse_stock_row('关联交易公告', '2026-12-30 16:36:25', '2026-12-31', '600845', '1'),
                sse_stock_row('晚于截止', '2026-12-30 21:30:00', '2026-12-31', '600845', '2'),
                sse_stock_row('旧公告', '2026-12-29 20:00:00', '2026-12-29', '600845', '3'),
                {'TITLE': '仅日期公告', 'SSEDATE': '2026-12-30', 'SECURITY_CODE': '600845',
                 'URL': '/disclosure/listedinfo/announcement/c/new/2026-12-30/600845_20261230_X.pdf',
                 'BULLETIN_TYPE': '其它'}]
        payload = {'pageHelp': {'total': 4, 'pageCount': 1, 'pageNo': 1, 'pageSize': 50,
                                'data': rows}}
        transport = Transport(response(payload))
        output, _ = self.run_query(run, transport)
        row = output[0]
        self.assertEqual(row['key'], 'sse_stock-600845')
        self.assertEqual(row['provider'], 'sse_stock')
        self.assertEqual(row['status'], 'returned')
        attempt = row['attempts'][-1]
        self.assertEqual(len(attempt['records']), 2)
        first, day_record = attempt['records']
        self.assertEqual(first['title'], '关联交易公告')
        self.assertEqual(first['published_at'], '2026-12-30T16:36:25+08:00')
        self.assertEqual(first['official_date'], '2026-12-31')
        self.assertEqual(first['date_precision'], 'timestamp')
        self.assertEqual(first['official_url'],
                         'https://static.sse.com.cn/disclosure/listedinfo/announcement/c/new/'
                         '2026-12-31/600845_20261231_1.pdf')
        self.assertEqual(day_record['date_precision'], 'day')
        self.assertIsNone(day_record['published_at'])
        self.assertEqual(day_record['official_date'], '2026-12-30')
        params = transport.calls[0]['params']
        self.assertEqual(params['productId'], '600845')
        self.assertEqual(params['securityType'], '0101')
        self.assertEqual(params['reportType2'], 'LSGG')
        self.assertEqual(params['reportType'], 'ALL')
        self.assertEqual(params['beginDate'], '2026-12-28')
        self.assertEqual(params['endDate'], '2026-12-31')
        codes = [d['code'] for d in attempt['diagnostics']]
        self.assertIn('rows_outside_window_excluded', codes)
        self.assertIn('day_precision_at_window_boundary', codes)

        page_run = self.init(companies, sources, cutoff=CUTOFF)
        page1 = {'pageHelp': {'total': 2, 'pageCount': 2, 'pageNo': 1, 'pageSize': 50,
                              'data': [sse_stock_row('公告一', '2026-12-30 10:00:00',
                                                     '2026-12-30', '600845', '1')]}}
        page2 = {'pageHelp': {'total': 2, 'pageCount': 2, 'pageNo': 2, 'pageSize': 50,
                              'data': [sse_stock_row('公告二', '2026-12-30 11:00:00',
                                                     '2026-12-30', '600845', '2')]}}
        transport = Transport(response(page1), response(page2))
        output, sleeps = self.run_query(page_run, transport)
        self.assertEqual(output[0]['status'], 'returned')
        self.assertEqual(output[0]['record_count'], 2)
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(transport.calls[1]['params']['pageHelp.pageNo'], 2)
        self.assertEqual(sleeps, [official.PAGE_DELAY_SECONDS])

        trunc = self.init(companies, sources, cutoff=CUTOFF)
        output, _ = self.run_query(trunc, Transport(response(page1)), max_pages=1)
        self.assertEqual(output[0]['status'], 'truncated')
        self.assertIn('pagination_truncated',
                      [d['code'] for d in output[0]['attempts'][-1]['diagnostics']])

        empty = self.init(companies, sources, cutoff=CUTOFF)
        output, _ = self.run_query(empty, Transport(response(
            {'pageHelp': {'total': 0, 'pageCount': 0, 'data': []}})))
        self.assertEqual(output[0]['status'], 'empty')
        self.assertTrue(output[0]['success'])
        self.assertIn('empty_response_not_disclosure_absence',
                      [d['code'] for d in output[0]['attempts'][-1]['diagnostics']])

        mismatch = self.init(companies, sources, cutoff=CUTOFF)
        wrong = sse_stock_row('错误代码', '2026-12-30 10:00:00', '2026-12-30', '600000')
        output, _ = self.run_query(mismatch, Transport(response(
            {'pageHelp': {'total': 1, 'pageCount': 1, 'data': [wrong]}})))
        self.assertEqual(output[0]['status'], 'failed')
        self.assertIn('security_code_mismatch',
                      [d['code'] for d in output[0]['attempts'][-1]['diagnostics']])

        fail = self.init(companies, sources, cutoff=CUTOFF)
        output, _ = self.run_query(fail, Transport(*[response(b'busy', 503) for _ in range(2)]),
                                   attempts=2)
        self.assertEqual(output[0]['status'], 'failed')
        self.assertEqual(output[0]['attempts'][-1]['error_type'], 'HTTPError')
        self.assertEqual(len(output[0]['attempts'][-1]['raw_pages']), 2)

    def test_szse_fund_success_pagination_empty_and_failure(self):
        companies, sources = self.one_company(market='SZ', ticker='159883')
        run = self.init(companies, sources)
        rows = [szse_row(1, publish='2026-12-30 00:00:00'),
                szse_row(2, title='盘中公告', publish='2026-12-30 15:30:00'),
                szse_row(3, title='晚于截止', publish='2026-12-30 21:30:00'),
                szse_row(4, title='旧公告', publish='2026-12-20 00:00:00')]
        transport = Transport(response({'announceCount': 4, 'data': rows}))
        output, _ = self.run_query(run, transport)
        row = output[0]
        self.assertEqual(row['status'], 'returned')
        attempt = row['attempts'][-1]
        self.assertEqual(len(attempt['records']), 2)
        self.assertEqual({r['date_precision'] for r in attempt['records']}, {'day', 'timestamp'})
        self.assertEqual(attempt['records'][0]['official_url'],
                         'https://disc.static.szse.cn/download/disc/disk03/finalpage/2026-12-30/1.PDF')
        self.assertEqual(attempt['records'][1]['published_at'], '2026-12-30T15:30:00+08:00')
        body = transport.calls[0]['json_body']
        self.assertEqual(body, {'seDate': ['2026-12-28', '2026-12-31'],
                                'channelCode': ['fundinfoNotice_disc'],
                                'stock': ['159883'], 'pageSize': 50, 'pageNum': 1})

        page = self.init(companies, sources, cutoff=CUTOFF)
        transport = Transport(response({'announceCount': 2, 'data': [szse_row(1)]}),
                              response({'announceCount': 2, 'data': [szse_row(2)]}))
        output, sleeps = self.run_query(page, transport)
        self.assertEqual(output[0]['status'], 'returned')
        self.assertEqual(output[0]['record_count'], 2)
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(transport.calls[1]['json_body']['pageNum'], 2)
        self.assertEqual(sleeps, [official.PAGE_DELAY_SECONDS])

        trunc = self.init(companies, sources, cutoff=CUTOFF)
        output, _ = self.run_query(trunc, Transport(response(
            {'announceCount': 2, 'data': [szse_row(1)]})), max_pages=1)
        self.assertEqual(output[0]['status'], 'truncated')
        self.assertIn('announce_count_mismatch',
                      [d['code'] for d in output[0]['attempts'][-1]['diagnostics']])

        empty = self.init(companies, sources, cutoff=CUTOFF)
        output, _ = self.run_query(empty, Transport(response({'announceCount': 0, 'data': []})))
        self.assertEqual(output[0]['status'], 'empty')
        self.assertTrue(output[0]['success'])

        nested = self.init(companies, sources, cutoff=CUTOFF)
        output, _ = self.run_query(nested, Transport(response(
            {'payload': {'announceCount': 1, 'data': [szse_row(1)]}})))
        self.assertEqual(output[0]['status'], 'returned')

        fail = self.init(companies, sources, cutoff=CUTOFF)
        output, _ = self.run_query(fail, Transport(*[response(b'error', 503) for _ in range(2)]),
                                   attempts=2)
        self.assertEqual(output[0]['status'], 'failed')
        self.assertEqual(output[0]['attempts'][-1]['error_type'], 'HTTPError')
        self.assertEqual(len(output[0]['attempts'][-1]['raw_pages']), 2)

    def test_review_official_accepts_verified_structured_evidence(self):
        companies, sources = self.one_company(market='HK', ticker='00700')
        run = self.init(companies, sources)
        transport = Transport(response(hkex_payload([hkex_row('N1')])))
        self.run_query(run, transport)
        seeds = read(run / 'workpapers/sources.json')
        official_evidence = review._check_official(run, seeds, {'co': {}}, {'co'})
        self.assertEqual(len(official_evidence['co']), 1)
        item = official_evidence['co'][0]
        self.assertEqual(item['provider'], 'hkex')
        self.assertEqual(item['records_count'], 1)
        self.assertTrue((run / item['parsed']['path']).is_file())
        self.assertTrue((run / item['raw_pages'][0]['path']).is_file())

        packet = review.packet(run)
        index = read(run / 'workpapers/review_packet/co/index.json')
        self.assertEqual(index['official_announcements'][0]['status'], 'returned')
        self.assertEqual(index['official_announcements'][0]['key'], 'hkex-7609')
        self.assertEqual(index['official_announcements'][0]['parsed_path'], item['parsed']['path'])
        self.assertTrue(packet.is_file())

        # Finalize cache release keeps the structured raw and parsed evidence.
        from retention import release_cache
        (run / 'workpapers/audit.md').write_text('fixture audit')
        unreferenced = run / 'originals/co/unreferenced.txt'
        unreferenced.parent.mkdir(parents=True, exist_ok=True)
        unreferenced.write_text('cache candidate')
        cache = self.root / 'cache'
        release_cache(run, {'audit_path': 'workpapers/audit.md',
                            'discovery_evidence': {'official': official_evidence}}, cache)
        self.assertTrue((run / item['parsed']['path']).is_file())
        self.assertTrue((run / item['raw_pages'][0]['path']).is_file())
        self.assertTrue((cache / 'originals/co/unreferenced.txt').is_file())

    def test_review_gate_rejects_empty_failed_truncated_and_missing_mapping(self):
        companies, sources = self.one_company(market='HK', ticker='00700')
        run = self.init(companies, sources)
        self.run_query(run, Transport(response(hkex_payload([hkex_row('N1')]))))
        seeds = read(run / 'workpapers/sources.json')
        row = read(run / official.OUTPUT)[0]
        # Tampering with parsed or raw evidence invalidates the gate.
        parsed = run / row['attempts'][0]['parsed']['path']
        original = parsed.read_bytes()
        parsed.write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError, '证据或依据已改变'):
            review._check_official(run, seeds, {'co': {}}, {'co'})
        parsed.write_bytes(original)
        raw = run / row['attempts'][0]['raw_pages'][0]['path']
        raw_original = raw.read_bytes()
        raw.write_bytes(b'tampered')
        with self.assertRaisesRegex(ValueError, '证据或依据已改变'):
            review._check_official(run, seeds, {'co': {}}, {'co'})
        raw.write_bytes(raw_original)
        snapshot = run / 'workpapers/official_sources.json'
        snap_bytes = snapshot.read_bytes()
        write(snapshot, {'version': 1, 'companies': {}, 'gaps': {}})
        with self.assertRaisesRegex(ValueError, '配置快照'):
            review._check_official(run, seeds, {'co': {}}, {'co'})
        snapshot.write_bytes(snap_bytes)

        # Empty result: even valid manual evidence cannot bypass the structured gate.
        empty_run = self.init(companies, sources, cutoff=CUTOFF)
        self.run_query(empty_run, Transport(response(hkex_payload([]))))
        (empty_run / 'workpapers/audit.md').write_text('manual fallback')
        manual = {'path': 'workpapers/audit.md', 'sha256': sha(empty_run / 'workpapers/audit.md')}
        with self.assertRaisesRegex(ValueError, '无窗口内公告'):
            review._check_official(empty_run, seeds, {'co': {'official_evidence': manual}}, {'co'})

        # Failed query.
        fail_companies, fail_sources = self.one_company(
            market='SZ', ticker='000001', override=[CNINFO_SPEC])
        fail_run = self.init(fail_companies, fail_sources, cutoff=CUTOFF)
        self.run_query(fail_run, Transport(response(b'denied', 403)))
        fail_seeds = read(fail_run / 'workpapers/sources.json')
        with self.assertRaisesRegex(ValueError, '查询失败'):
            review._check_official(fail_run, fail_seeds, {'co': {}}, {'co'})

        # Truncated query.
        trunc_run = self.init(fail_companies, fail_sources, cutoff=CUTOFF)
        page1 = [cninfo_row(aid=f'P{i}') for i in range(30)]
        self.run_query(trunc_run, Transport(response(cninfo_payload(page1, total=30, has_more=True))),
                       max_pages=1)
        with self.assertRaisesRegex(ValueError, '截断'):
            review._check_official(trunc_run, fail_seeds, {'co': {}}, {'co'})

        # Unmapped security with tracked gap: manual evidence cannot bypass either.
        gap_companies, gap_sources = self.one_company(market='US', ticker='SY')
        gap_run = self.init(gap_companies, gap_sources, cutoff=CUTOFF)
        (gap_run / 'workpapers/audit.md').write_text('manual fallback')
        manual = {'path': 'workpapers/audit.md', 'sha256': sha(gap_run / 'workpapers/audit.md')}
        with self.assertRaisesRegex(ValueError, 'SEC_USER_AGENT'):
            review._check_official(gap_run, read(gap_run / 'workpapers/sources.json'),
                                   {'co': {'official_evidence': manual}}, {'co'})

        # Configured target with no query output yet.
        missing_run = self.init(companies, sources, cutoff=CUTOFF)
        with self.assertRaisesRegex(ValueError, '缺少结构化官方公告查询结果'):
            review._check_official(missing_run, seeds, {'co': {}}, {'co'})


if __name__ == '__main__':
    unittest.main()
