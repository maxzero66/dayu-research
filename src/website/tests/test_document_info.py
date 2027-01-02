import unittest

from src.website.document_info import HEADER_BYTES, batch_time, describe, matches_glob
from src.website.data import Repository
from src.website.tests.helpers import fixture


class DocumentInfoTests(unittest.TestCase):
    def info(self, text, kind='news', path='output/news/20261103T200133004648+0800/自选股新闻汇总.md', batch='20261103T200133004648+0800'):
        return describe(path, text, kind, batch)

    def test_news_readable_title_source_cutoff_and_count(self):
        result = self.info('# 自选股新闻\n\n截至 2026年11月03日 20:01（UTC+08:00）\n\n本期收录 **21 家公司** 的相关新闻。\n\n## 示例')
        self.assertEqual(result['title'], '11月3日 · 晚间新闻')
        self.assertEqual(result['subtitle'], '信息截至 20:01 · 收录 21 家公司')
        self.assertEqual(result['group_date'], '2026-11-03')
        fields = {row['label']: row['value'] for row in result['details']}
        self.assertEqual(fields['生成时间'], '未能从导语识别')
        self.assertIn('20:01:33', fields['批次标识时间'])
        self.assertNotIn('20:01:33', fields['信息截至'])

    def test_legacy_uses_adopted_companies_not_coverage_or_gap_count(self):
        result = self.info('# 自选公司新闻汇总\n\n信息截止：2026-10-25T20:01:05.433665+08:00。\n\n本轮覆盖56家公司，32家有采纳新闻，15家检索不完整。')
        self.assertEqual(result['subtitle'], '信息截至 20:01 · 收录 32 家公司')
        self.assertEqual(result['group_date'], '2026-10-25')

    def test_cutoff_and_generation_are_independently_labelled(self):
        result = self.info('# 新闻\n\n信息截止：2026-11-02T20:00:00+08:00\n\n生成时间：2026-11-03T01:00:00+08:00')
        fields = {row['label']: row['value'] for row in result['details']}
        self.assertIn('11月2日', fields['信息截至'])
        self.assertIn('11月3日', fields['生成时间'])
        self.assertEqual(result['group_date'], '2026-11-02')

    def test_timezone_conversion_and_full_year_grouping(self):
        result = self.info('# 新闻\n\n信息截止：2025-12-31T20:00:00Z')
        self.assertEqual(result['group_date'], '2026-01-01')
        self.assertEqual(result['title'], '1月1日 · 早间新闻')
        self.assertIn('2026年', result['group_label'])

    def test_unknown_and_invalid_time_never_become_generated_facts(self):
        for value in ('信息截止：2026-02-30T20:00:00+08:00', '截至 2026年11月3日 20:01', '信息截止：2026-11-03T20:00:00+08:75'):
            with self.subTest(value=value):
                result = self.info('# 新闻\n\n' + value)
                self.assertIn('信息截至时间未能识别', result['subtitle'])
                self.assertIn('批次日期', result['subtitle'])
                self.assertEqual(result['group_label'], '2026年11月3日')
        result = self.info('# 新闻', batch='unknown')
        self.assertIsNone(result['group_date'])
        self.assertIsNone(batch_time('20261103T200000+0860'))

    def test_extreme_timezone_dates_degrade_instead_of_breaking_the_index(self):
        for value, batch in [('9999-12-31T20:00:00Z', '99991231T200000+0000'), ('0001-01-01T00:00:00+23:00', '00010101T000000+2300')]:
            with self.subTest(value=value):
                result = self.info('# 新闻\n\n信息截止：' + value, batch=batch)
                self.assertIsNone(result['group_date'])
                self.assertTrue(result['subtitle'].startswith('信息截至时间未能识别'))

    def test_metadata_does_not_use_comments_code_or_body_dates(self):
        text = '# 新闻\n\n<!-- 信息截止：2026-11-03T20:00:00+08:00 -->\n\n```text\n信息截止：2026-11-04T20:00:00+08:00\n```\n\n## 正文\n\n信息截止：2026-11-05T20:00:00+08:00'
        self.assertTrue(self.info(text)['subtitle'].startswith('信息截至时间未能识别'))

    def test_report_baseline_is_separate_from_cutoff_and_file_date(self):
        result = self.info('# 美的集团公司定性分析\n\n000333.SZ｜研究基准日：2026-10-31。信息截止：2026-10-30。', kind='reports', path='output/report/000333-公司定性分析-20261101.md')
        self.assertEqual(result['title'], '美的集团 · SZ:000333 · 公司定性分析')
        self.assertEqual(result['subtitle'], '基准日 2026年10月31日')
        fields = {row['label']: row['value'] for row in result['details']}
        self.assertIn('10月30日', fields['信息截至'])
        self.assertIn('11月1日', fields['文件标注日期'])
        self.assertEqual(result['sort_key'], '2026-10-31')

    def test_report_filename_contract_is_baseline_not_generation(self):
        result = self.info('# Booking Holdings（BKNG）公司定性分析\n\n信息截止：2026年10月30日。', kind='reports', path='output/report/BKNG-公司定性分析-2026-10-31.md')
        self.assertEqual(result['title'], 'Booking Holdings · US:BKNG · 公司定性分析')
        self.assertIn('10月31日', result['subtitle'])
        self.assertIn('协议文件命名约定', next(row['value'] for row in result['details'] if row['label'] == '研究基准日'))

    def test_security_display_and_title_suffix_use_unified_market_code_format(self):
        result = self.info('# 亚盛医药（06855.HK）｜定性研究报告\n\n公司与证券：代码06855。研究基准日：2026-12-30。',
                           kind='reports', path='output/report/06855-公司定性分析-2026-12-30.md')
        self.assertEqual(result['title'], '亚盛医药 · HK:06855 · 公司定性分析')
        self.assertEqual(result['subtitle'], '基准日 2026年12月30日')
        self.assertNotIn('HK:06855', result['subtitle'])
        for ticker, path, expected in [('09992', 'output/report/09992-公司定性分析-2026-12-30.md', 'HK:09992'),
                                       ('000408', 'output/report/000408-公司定性分析-2026-12-30.md', 'SZ:000408'),
                                       ('600845', 'output/report/600845-公司定性分析-2026-12-30.md', 'SH:600845'),
                                       ('SY', 'output/report/SY-公司定性分析-2026-12-30.md', 'US:SY')]:
            with self.subTest(ticker=ticker):
                info = self.info('# 示例｜定性研究报告\n\n研究基准日：2026-12-30。', kind='reports', path=path)
                self.assertIn(expected, info['title'])
                self.assertNotIn(expected, info['subtitle'])

    def test_report_cutoff_day_label_stays_separate_from_baseline(self):
        path = 'output/report/X-公司定性分析-2026-12-01.md'
        intro = '# 示例｜定性研究报告\n\n研究基准日：2026-12-01。'
        for text, expected in [('信息截止日：2026-11-20。', '2026年11月20日'),
                               ('信息截止日：2026-11-31。', None),
                               ('\n\n## 正文\n\n信息截止日：2026-11-20。', None)]:
            with self.subTest(text=text):
                result = self.info(intro + text, kind='reports', path=path)
                fields = {r['label']: r['value'] for r in result['details']}
                self.assertEqual(fields.get('信息截至'), expected)
                self.assertEqual(result['sort_key'], '2026-12-01')

    def test_revision_and_group_identity_are_conservative(self):
        first = self.info('# 示例｜公司定性分析\n\n0700.HK', kind='reports', path='output/report/0700-公司定性分析-20261031-v10.md')
        same = self.info('# 示例｜公司定性分析\n\n00700.HK', kind='reports', path='output/report/00700-公司定性分析-2026-10-30-v2.md')
        other = self.info('# 其他公司｜公司定性分析\n\n0700.US', kind='reports', path='output/report/0700-公司定性分析-20261031.md')
        self.assertEqual(first['version_group'], same['version_group'])
        self.assertNotEqual(first['version_group'], other['version_group'])
        self.assertEqual(first['revision'], 10)
        unknown = self.info('# 未识别标题', kind='reports', path='output/report/0700-公司定性分析-20261031.md')
        self.assertIsNone(unknown['version_group'])
        undated = self.info('# 示例公司定性分析', kind='reports', path='output/report/0700-公司定性分析-20269999.md')
        self.assertIsNone(undated['version_group'])

    def test_reader_and_list_share_the_same_bounded_header(self):
        temp, settings = fixture(); self.addCleanup(temp.cleanup)
        repo = Repository(settings, b'synthetic')
        rel = 'output/report/EXAMPLE-公司定性分析-20261031.md'
        raw = ('# 示例公司定性分析\n\n' + '说明' * HEADER_BYTES + '\n\n研究基准日：2030-01-01').encode()
        (settings.root / rel).write_bytes(raw)
        listed = repo.documents('reports')[0]['display']
        self.assertEqual(listed, repo.document_info(rel, raw))
        self.assertEqual(listed['sort_key'], '2026-10-31')

    def test_current_template_title_preserves_company_and_version_identity(self):
        temp, settings = fixture(); self.addCleanup(temp.cleanup)
        repo = Repository(settings, b'synthetic')
        for stamp, title in [('20261030', '示例｜公司定性分析'),
                             ('20261031', '示例｜定性研究报告')]:
            (settings.root / f'output/report/EXAMPLE-公司定性分析-{stamp}.md').write_text(
                f'# {title}\n\nEXAMPLE.US\n\n研究基准日：2026-10-31')
        docs = repo.documents('reports')
        self.assertEqual(len(docs), 2)
        for doc in docs:
            self.assertEqual(doc['display']['title'], '示例 · US:EXAMPLE · 公司定性分析')
            self.assertIsNotNone(doc['display']['version_group'])
            raw = (settings.root / doc['path']).read_bytes()
            self.assertEqual(doc['display'], repo.document_info(doc['path'], raw))
        self.assertEqual(docs[0]['display']['version_group'], docs[1]['display']['version_group'])

    def test_sorting_is_date_then_numeric_revision_and_all_files_survive(self):
        temp, settings = fixture(); self.addCleanup(temp.cleanup)
        repo = Repository(settings, b'synthetic')
        for stamp in ('2026-10-29', '20261031-v2', '20261031-v10'):
            (settings.root / f'output/report/EXAMPLE-公司定性分析-{stamp}.md').write_text('# 示例公司定性分析')
        docs = repo.documents('reports')
        self.assertEqual([doc['display']['revision'] for doc in docs], [10, 2, 1])
        self.assertEqual(len({doc['url'] for doc in docs}), 3)

    def test_configurable_glob_classification_matches_index_shape(self):
        for path, pattern, expected in [('a.md', '**/*.md', True), ('sub/a.md', '*.md', False), ('a/sub/x.md', '**/sub/*.md', True), ('sub/x.md', '**/sub/*.md', True), ('x.txt', '**/*.md', False)]:
            with self.subTest(path=path, pattern=pattern):
                self.assertEqual(matches_glob(path, pattern), expected)

    def test_overlapping_configured_indexes_use_the_same_reader_metadata(self):
        temp, settings = fixture(); self.addCleanup(temp.cleanup)
        settings.data['reports']['directory'] = 'output/news'
        path = settings.root / 'output/news/20261103T200000+0800/自选股新闻汇总.md'
        path.parent.mkdir()
        raw = '# 自选股新闻\n\n截至 2026年11月03日 20:00（UTC+08:00）'.encode()
        path.write_bytes(raw)
        repo = Repository(settings, b'synthetic')
        listed = repo.documents('reports')[0]
        self.assertEqual(listed['display'], repo.document_info(listed['path'], raw))
        self.assertEqual(listed['display']['kind'], 'news')

    def test_report_and_timeline_titles_use_company_security_type_and_period(self):
        names = {'600845': '宝信软件', '00700': '腾讯控股', '200596': '古井贡酒'}
        cases = [
            ('output/report/600845/600845-估值-2026-12-19.md', '# 上海宝信软件股份有限公司｜估值报告',
             '宝信软件 · SH:600845 · 估值报告 · 2026-12-19'),
            ('output/report/600845/600845-2026Q3-业绩摘要-2026-12-28.md', '# 宝信软件｜2026年第三季度业绩摘要',
             '宝信软件 · SH:600845 · 业绩摘要 · 2026Q3'),
            ('output/report/600845/600845-IDC产能与利润测算-2026-12-19.md', '# 宝信软件 IDC 测算',
             '宝信软件 · SH:600845 · IDC产能与利润测算 · 2026-12-19'),
            ('output/report/600845/600845-当前估值速览-2026-12-19.md', '# 宝信软件｜当前估值速览',
             '宝信软件 · SH:600845 · 当前估值速览 · 2026-12-19'),
            ('output/transcript/600845-2025Q1-2026Q3-电话会说法脉络.md', '# 宝信软件（600845）电话会跨季度脉络',
             '宝信软件 · SH:600845 · 电话会说法脉络 · 2025Q1–2026Q3'),
            ('output/transcript/600845-2025Q1-2026Q3-电话会说法脉络-v2.md', '# 宝信软件（600845）电话会跨季度脉络',
             '宝信软件 · SH:600845 · 电话会说法脉络 · 2025Q1–2026Q3 · v2'),
            ('output/report/00700/00700-估值-2026-12-28.md', '# 腾讯控股（00700.HK）｜十年估值研究报告',
             '腾讯控股 · HK:00700 · 估值报告 · 2026-12-28'),
        ]
        for path, text, expected in cases:
            kind = 'transcript' if path.startswith('output/transcript/') else 'reports'
            with self.subTest(path=path):
                info = describe(path, text, kind, company_names=names)
                self.assertEqual(info['title'], expected)
                self.assertTrue(info['friendly'])
                self.assertEqual(info['subtitle'], '')
        missing = describe('output/report/600845/600845-估值-2026-12-19.md', '# 估值', 'reports', company_names={})
        self.assertEqual(missing['title'], 'SH:600845 · 估值报告 · 2026-12-19')
        plain = describe('output/report/plain.md', '# 原文标题', 'reports', company_names=names)
        self.assertFalse(plain['friendly'])
        self.assertEqual(plain['title'], 'plain')

    def test_qualitative_title_uses_registered_short_name_and_keeps_version_group(self):
        names = {'600845': '宝信软件', '06855': '亚盛医药'}
        on = describe('output/report/600845/600845-公司定性分析-2026-12-19.md',
                      '# 上海宝信软件股份有限公司｜定性研究报告\n\n研究基准日：2026-12-19。',
                      'reports', company_names=names)
        old = describe('output/report/600845/600845-公司定性分析-2026-12-19-v2.md',
                       '# 宝信软件｜公司定性分析\n\n研究基准日：2026-12-19。',
                       'reports', company_names=names)
        overseas = describe('output/report/06855/06855-公司定性分析-2026-12-30.md',
                            '# 亚盛医药（06855.HK）｜定性研究报告\n\n研究基准日：2026-12-30。',
                            'reports', company_names=names)
        self.assertEqual(on['title'], '宝信软件 · SH:600845 · 公司定性分析')
        self.assertEqual(on['subtitle'], '基准日 2026年12月19日')
        self.assertEqual(old['title'], '宝信软件 · SH:600845 · 公司定性分析')
        self.assertEqual(old['subtitle'], '基准日 2026年12月19日 · v2')
        self.assertEqual(on['version_group'], old['version_group'])
        self.assertEqual(overseas['title'], '亚盛医药 · HK:06855 · 公司定性分析')
        self.assertNotEqual(on['version_group'], overseas['version_group'])


class TranscriptRevisionTests(unittest.TestCase):
    def test_canonical_revision_respects_configured_patterns(self):
        from pathlib import PurePosixPath as Path
        from src.website.data import is_listed
        pattern = '*-电话会说法脉络.md'
        for suffix in ('.md', '-v2.md', '-v10.md'):
            self.assertTrue(is_listed(Path('01234-电话会说法脉络' + suffix), 'transcript', pattern))
        for suffix in ('-v1.md', '-v2草稿.md', '-v02.md'):
            self.assertFalse(is_listed(Path('01234-电话会说法脉络' + suffix), 'transcript', pattern))
        self.assertFalse(is_listed(Path('01234-电话会说法脉络-v2.md'), 'transcript', 'ABC-*.md'))
        self.assertFalse(is_listed(Path('01234-电话会说法脉络-v2.md'), 'transcript', '01234-电话会说法脉络.md'))
