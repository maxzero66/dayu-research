import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from jsonschema import ValidationError

from src.tasks import material_catalog
from src.tasks.ir_public_events import catalog as c
from src.web_transcript import events


class CatalogTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.view = self.root / c.VIEW
        self.catalog = self.root / c.CATALOG
        self.tracking = self.root / c.FOLLOWUP
        review = 'records/reviews/sample/check.md'
        self.put(review, '已核')
        audio = self.asset('audio', '源录音 (1).m4a', '官方回放')
        first = self.asset('reading', '发言.md', '公司稿')
        other = self.asset('reading', '另一份.md', '第三方稿')
        first.update(preferred=True, preference_basis='公司发布', audio_sha256=audio['sha256'])
        other.update(preferred=False, audio_sha256=audio['sha256'])
        self.event = dict(event_id='a', company='示例', display_name='示例公司', ticker=None,
                          title='对谈', event_date='2025-12-31', latest_added_date='2026-01-01',
                          source_url=None, source_label=None, limitations='有异读', review_paths=[review],
                          materials=[first, other, audio])
        self.data = dict(schema_version='1.0.0', updated_on='2026-01-01', summary_md='三份',
                         events=[self.event], notes_md='')
        self.track()

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def asset(self, kind, name, label):
        path = self.put('1财报/示例/' + name, label)
        return dict(kind=kind, label=label, source=None, version=None, preferred=None,
                    preference_basis=None, path=path.relative_to(self.root).as_posix(), sha256=c.digest(path))

    def track(self):
        entries = {e['event_id']: dict(e, event_date_original=e['event_date']) for e in self.data['events']}
        self.put(c.FOLLOWUP, json.dumps({'events': entries}))

    def test_tracking_key_is_sufficient_but_conflicting_echo_fails(self):
        row = dict(self.event)
        del row['event_id']
        self.put(c.FOLLOWUP, json.dumps(dict(events={'a': row})))
        c.publish(self.data, 'new', self.root)
        self.put(c.FOLLOWUP, json.dumps(dict(events={'a': dict(row, event_id='other')})))
        with self.assertRaisesRegex(ValueError, '跟进身份'):
            c.read_catalog(self.root)

    def test_bootstrap_exact_then_idempotent(self):
        self.put(c.VIEW, c.render(self.data).decode())
        before = self.view.stat().st_mtime_ns
        with self.assertRaisesRegex(ValueError, '复现'):
            c.publish(dict(self.data, summary_md='不一致'), c.digest(self.view), self.root)
        self.assertFalse(self.catalog.exists())
        result = c.publish(self.data, c.digest(self.view), self.root)
        self.assertEqual(c.read_catalog(self.root), (self.data, result))
        self.assertEqual(result['local_links'], 3)
        text = self.view.read_text()
        self.assertIn('2025 年 12 月 31 日', text)
        self.assertIn('源录音%20%281%29.m4a', text)
        with patch('src.tasks.material_catalog.write_json', side_effect=AssertionError):
            self.assertEqual(c.publish(self.data, result['json_sha256'], self.root), result)
        self.assertEqual(before, self.view.stat().st_mtime_ns)

    def test_relocation_stale_writes_and_history(self):
        base = c.publish(self.data, 'new', self.root)['json_sha256']
        item = self.event['materials'][0]
        new = '1财报/示例/迁址后.md'
        (self.root / item['path']).rename(self.root / new)
        item['path'] = new
        self.track()
        self.data['updated_on'] = '2026-01-02'
        self.event['latest_added_date'] = '2026-01-02'
        with self.assertRaisesRegex(ValueError, '新增日'):
            c.publish(self.data, base, self.root)
        self.event['latest_added_date'] = '2026-01-01'
        new_base = c.publish(self.data, base, self.root)['json_sha256']
        self.assertIn(new, self.view.read_text())
        with self.assertRaisesRegex(ValueError, '重读'):
            c.publish(self.data, base, self.root)
        with self.assertRaisesRegex(ValueError, '历史'):
            c.publish(dict(self.data, events=[]), new_base, self.root)
        self.assertEqual(c.read_catalog(self.root)[0]['events'][0]['event_id'], 'a')

    def test_select_only_follows_requested_rows_but_verifies_both_catalog_files(self):
        path = self.put('1财报/乙/原件.md', '乙')
        other = dict(self.event['materials'][0], path='1财报/乙/原件.md', sha256=c.digest(path),
                     audio_sha256=None)
        self.data['events'].append(dict(self.event, event_id='b', company='乙', materials=[other]))
        self.track()
        version = c.publish(self.data, 'new', self.root)['json_sha256']
        with patch.object(material_catalog, 'digest', wraps=c.digest) as digest:
            checks, rows = events.select(self.root, ['a'])
            self.assertEqual(checks['json_sha256'], version)
            self.assertEqual(checks['verified_event_ids'], ['a'])
            self.assertEqual([e['event_id'] for e in rows], ['a'])
            self.assertNotIn(path, [call.args[0] for call in digest.call_args_list])
        path.write_text('乙的未核改版')
        self.assertEqual(c.read_catalog(self.root, event_ids=['a'])[0]['events'], [self.event])
        for action in (lambda: events.select(self.root, ['b']), lambda: c.read_catalog(self.root),
                       lambda: c.publish(self.data, version, self.root)):
            with self.assertRaisesRegex(ValueError, '文件版本'):
                action()
        with self.assertRaisesRegex(ValueError, '没有活动'):
            events.select(self.root, ['unknown'])
        path.unlink()
        self.assertEqual(events.select(self.root, ['a'])[0]['materials'], 3)
        self.view.write_text('另一版本')
        with self.assertRaisesRegex(ValueError, '不一致'):
            events.select(self.root, ['a'])

    def test_invalid_inputs_before_publish(self):
        for changes in [dict(event_date='2026-02-30'), dict(company='错配'), dict(event_id='未知'),
                        dict(event_date='2026-01-01'), dict(review_paths=['records/reviews/../x'])]:
            with self.subTest(changes=changes), self.assertRaises((ValidationError, ValueError)):
                c.publish(dict(self.data, events=[dict(self.event, **changes)]), 'new', self.root)
        for changes in [dict(preference_basis=None), dict(audio_sha256='b' * 64),
                        dict(path='1财报/../config/x'), dict(sha256='c' * 64)]:
            bad = copy.deepcopy(self.data)
            bad['events'][0]['materials'][0].update(changes)
            with self.subTest(changes=changes), self.assertRaises((ValidationError, ValueError)):
                c.publish(bad, 'new', self.root)
        with self.assertRaisesRegex(ValueError, '重复'):
            c.publish(dict(self.data, events=[self.event] * 2), 'new', self.root)
        self.assertFalse(self.catalog.exists())
        self.assertFalse(self.view.exists())

    def test_governance_only_historical_and_unknown_dates(self):
        self.event.update(meeting_kind='年度股东大会', event_date=None, latest_added_date=None)
        self.track()
        del self.event['meeting_kind']
        with self.assertRaisesRegex(ValueError, '股东大会'):
            c.publish(self.data, 'new', self.root)
        self.put(c.VIEW, c.render(self.data).decode())
        c.publish(self.data, c.digest(self.view), self.root)
        self.assertIn('待核', self.view.read_text())

    def test_interrupted_publish_and_content_drift(self):
        base = c.publish(self.data, 'new', self.root)['json_sha256']
        self.event['limitations'] = '补核'
        with patch('src.tasks.material_catalog.write_json', side_effect=OSError), self.assertRaises(OSError):
            c.publish(self.data, base, self.root)
        with self.assertRaisesRegex(ValueError, '不一致'):
            c.read_catalog(self.root)
        c.publish(self.data, base, self.root)
        self.put(self.event['materials'][0]['path'], '未核修订')
        with self.assertRaisesRegex(ValueError, '版本不符'):
            c.read_catalog(self.root)

    def test_same_day_distinct_events_and_verified_order(self):
        base = c.publish(self.data, 'new', self.root)['json_sha256']
        different = self.asset('reading', '会后采访.md', '仅有文字')
        second = dict(self.event, event_id='b', materials=[different], title='同日采访',
                      latest_added_date='2026-01-02')
        self.data.update(updated_on='2026-01-02', summary_md='四份')
        self.data['events'].append(second)
        self.track()
        with self.assertRaisesRegex(ValueError, '倒序'):
            c.publish(self.data, base, self.root)
        self.data['events'].reverse()
        result = c.publish(self.data, base, self.root)
        self.assertEqual((result['companies'], result['events'], result['materials']), (1, 2, 4))
        self.assertNotIn('均有阅读稿和录音', self.view.read_text())
        second['materials'] = self.event['materials']
        with self.assertRaisesRegex(ValueError, '未关联同场'):
            c.publish(self.data, result['json_sha256'], self.root)
