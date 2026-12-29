import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from jsonschema import ValidationError

from src.tasks import material_catalog
from src.tasks.financial_reports import meeting_catalog as c
from src.tasks.ir_public_events import catalog as public


class MeetingCatalogTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.record = dict(company='示例', title='2026 年第一次临时股东会', kind='临时股东大会',
                           meeting_date='2026-10-15', eligible_at=None, status='待补',
                           evidence='records/reviews/demo/check.json')
        self.track()
        self.put(self.record['evidence'], {})
        self.asset = dict(kind='reading', label='发言', path='1财报/示例/公司治理/2026-10-15_临时股东大会_1/发言.md',
                          source='公司', version='发布稿', preferred=True, preference_basis='公司发布')
        self.asset['sha256'] = material_catalog.digest(self.put(self.asset['path'], '正文'))
        self.event = dict(event_id='local-demo', company='示例', display_name='示例', ticker=None,
                          title=self.record['title'], meeting_kind=self.record['kind'], event_date='2026-10-15',
                          source_url=None, source_label=None, latest_added_date='2026-10-18',
                          limitations='未得回放', review_paths=[self.record['evidence']], materials=[self.asset])
        self.data = dict(schema_version='1.0.0', updated_on='2026-10-20', summary_md='',
                         events=[self.event], notes_md='')

    def put(self, name, value):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(json.dumps(value))
        return path

    def track(self, **changes):
        self.put(c.FOLLOWUP, dict(schema_version='0.1.0', companies={},
                                  events={'local-demo': dict(self.record, **changes)}))

    def test_preserve_history_and_resume_interrupted_pair(self):
        saved = c.publish(self.data, 'new', self.root)
        self.assertEqual(c.read_catalog(self.root), (self.data, saved))
        self.assertIn('10 月 15 日', (self.root / c.VIEW).read_text())
        self.assertFalse((self.root / public.VIEW).exists())
        base = saved['json_sha256']
        with self.assertRaisesRegex(ValueError, '历史'):
            c.publish(dict(self.data, events=[]), base, self.root)
        with patch.object(material_catalog, 'write_json', side_effect=OSError), self.assertRaises(OSError):
            self.data['notes_md'] = '补充说明'
            c.publish(self.data, base, self.root)
        with self.assertRaisesRegex(ValueError, '不一致'):
            c.read_catalog(self.root)
        c.publish(self.data, base, self.root)
        with self.assertRaisesRegex(ValueError, '重读'):
            c.publish(self.data, base, self.root)
        self.put(self.asset['path'], '不同版本')
        with self.assertRaisesRegex(ValueError, '文件版本'):
            c.read_catalog(self.root)

    def test_title_delimiters_only_escaped_in_view(self):
        title = '股东会 | 2026\r\n下午场'
        self.event['title'] = title
        self.track(title=title)
        c.publish(self.data, 'new', self.root)
        self.assertIn('股东会 &#124; 2026<br>下午场', (self.root / c.VIEW).read_text())
        self.assertEqual(c.read_catalog(self.root)[0]['events'][0]['title'], title)

    def test_reject_wrong_meeting_and_unheld(self):
        for changes in [dict(company='乙'), dict(kind='年度股东大会'), dict(meeting_date='2026-09-10'),
                        dict(title='其他会议'), dict(status='已取消'),
                        dict(status='待召开', eligible_at='2026-10-15T00:00:00+08:00')]:
            self.track(**changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                c.publish(self.data, 'new', self.root)
        self.track()
        self.asset['path'] = self.asset['path'].replace('10-15', '10-14')
        self.put(self.asset['path'], '正文')
        with self.assertRaisesRegex(ValueError, '目录'):
            c.publish(self.data, 'new', self.root)
        self.asset['path'] = self.asset['path'].replace('公司治理', '研究参考')
        with self.assertRaises(ValidationError):
            c.publish(self.data, 'new', self.root)
        self.assertFalse((self.root / c.CATALOG).exists())

    def test_no_shared_ids_in_either_direction(self):
        self.put(public.CATALOG, self.data)
        with self.assertRaisesRegex(ValueError, 'ID 冲突'):
            c.publish(self.data, 'new', self.root)
        self.assertFalse((self.root / c.VIEW).exists())
        (self.root / public.CATALOG).unlink()
        c.publish(self.data, 'new', self.root)
        entry = dict(self.event)
        del entry['meeting_kind']
        self.put(public.FOLLOWUP, dict(events={'local-demo': entry}))
        with self.assertRaisesRegex(ValueError, 'ID 冲突'):
            public.publish(dict(self.data, events=[entry]), 'new', self.root)
        self.assertFalse((self.root / public.CATALOG).exists())

    def test_history_requires_verified_version_without_creating_followup(self):
        self.event['event_id'] = 'historical'
        with self.assertRaises(ValueError):
            c.publish(self.data, 'new', self.root)
        path = self.record['evidence']
        self.event['history_receipt'] = path
        self.put(path, dict(historical_meetings={'historical': dict(self.record, files={
            self.asset['path']: self.asset['sha256']})}))
        before = (self.root / c.FOLLOWUP).read_bytes()
        base = c.publish(self.data, 'new', self.root)['json_sha256']
        self.asset['sha256'] = material_catalog.digest(self.put(self.asset['path'], '未审核'))
        with self.assertRaisesRegex(ValueError, '接续版本'):
            c.publish(self.data, base, self.root)
        self.assertEqual(before, (self.root / c.FOLLOWUP).read_bytes())

    def prepare_transfer(self):
        old = dict(self.event)
        old.pop('meeting_kind')
        other = dict(old, event_id='keep', title='其他已核活动')
        self.put(public.FOLLOWUP, dict(events={'local-demo': old, 'keep': other}))
        source = public.publish(dict(self.data, events=[old, other]), 'new', self.root)
        self.put(public.FOLLOWUP, dict(events={'local-demo': self.event, 'keep': other}))
        existing = dict(self.event, event_id='existing')
        self.put(c.FOLLOWUP, dict(schema_version='0.1.0', companies={},
                                  events={'local-demo': self.record, 'existing': self.record}))
        target = c.publish(dict(self.data, events=[existing]), 'new', self.root)
        path = 'records/reviews/demo/transfer.json'
        decision = dict(user_instruction='将示例 local-demo 移交股东大会', public_event=old,
                        meeting_event=dict(self.event, review_paths=[self.record['evidence'], path]),
                        public_sha256=source['json_sha256'], meetings_sha256=target['json_sha256'],
                        updated_on='2026-10-21')
        self.put(path, decision)
        return path, decision

    def test_transfer_follows_unique_alias_and_prevents_double_listing(self):
        path, decision = self.prepare_transfer()
        state = json.loads((self.root / c.FOLLOWUP).read_bytes())
        state['events']['meeting'] = dict(state['events'].pop('local-demo'), ir_event_id='local-demo')
        self.put(c.FOLLOWUP, state)
        target, checks = c.read_catalog(self.root)
        duplicate = dict(decision['meeting_event'], event_id='meeting')
        target['events'].append(duplicate)
        with self.assertRaisesRegex(ValueError, 'ID 冲突'):
            c.publish(target, checks['json_sha256'], self.root)
        c.transfer(path, root=self.root)
        target, checks = c.read_catalog(self.root)
        self.assertIn(decision['meeting_event'], target['events'])
        self.assertEqual(json.loads((self.root / c.FOLLOWUP).read_bytes()), state)
        target['events'].append(duplicate)
        with self.assertRaisesRegex(ValueError, 'ID 冲突'):
            c.publish(target, checks['json_sha256'], self.root)
        state['events']['local-demo'] = dict(self.record, ir_event_id='ambiguous')
        with self.assertRaisesRegex(ValueError, '重复关联'):
            c.meetings.validate(state)

    def test_transfer_requires_decision_same_event_versions_and_both_baselines(self):
        path, decision = self.prepare_transfer()
        new = decision['meeting_event']
        wrong = dict(self.asset, sha256='0' * 64)
        for change in (dict(user_instruction=' '), dict(public_sha256='f' * 64),
                       dict(meetings_sha256='new'), dict(updated_on='2025-10-10'),
                       dict(public_event=dict(decision['public_event'], title='未核版本')),
                       dict(meeting_event=dict(new, materials=[wrong])),
                       dict(meeting_event=dict(new, event_id='different')),
                       dict(meeting_event=dict(new, review_paths=[self.record['evidence']]))):
            self.put(path, dict(decision, **change))
            with self.subTest(change=change), self.assertRaises(ValueError):
                c.transfer(path, root=self.root)
            self.assertFalse((self.root / material_catalog.TRANSFER).exists())
        self.put(path, decision)
        self.put(c.FOLLOWUP, dict(schema_version='0.1.0', companies={},
                                  events={'local-demo': dict(self.record, ir_event_id='other'),
                                          'existing': self.record}))
        with self.assertRaisesRegex(ValueError, '同一场股东大会'):
            c.transfer(path, root=self.root)
        self.assertEqual(material_catalog.digest(self.root / public.CATALOG), decision['public_sha256'])
        self.assertEqual(material_catalog.digest(self.root / c.CATALOG), decision['meetings_sha256'])

    def test_transfer_resumes_after_each_replacement_and_preserves_unrelated_events(self):
        path, decision = self.prepare_transfer()
        prior = {p: (self.root / p).read_bytes() for p in (c.FOLLOWUP, public.FOLLOWUP, path, self.record['evidence'])}
        replaced = []

        def interrupt(file, content):
            material_catalog.write_bytes(file, content)
            replaced.append(file.relative_to(self.root.resolve()))
            raise OSError('中断')

        for expected in (public.VIEW, public.CATALOG, c.VIEW, c.CATALOG):
            with patch.object(c, 'write_bytes', interrupt), self.assertRaises(OSError):
                c.transfer(path, root=self.root)
            self.assertEqual(replaced[-1], expected)
            for module in (public, c):
                with self.assertRaisesRegex(ValueError, '移交未完成'):
                    module.read_catalog(self.root)
                with self.assertRaisesRegex(ValueError, '移交未完成'):
                    module.publish(self.data, 'new', self.root)
            self.put(path, dict(decision, updated_on='2026-10-22'))
            with self.assertRaisesRegex(ValueError, '原移交'):
                c.transfer(path, root=self.root)
            self.put(path, decision)
        view = self.root / c.VIEW
        original = view.read_bytes()
        view.write_bytes(original + b' ')
        with self.assertRaisesRegex(ValueError, '另行变更'):
            c.transfer(path, root=self.root)
        view.write_bytes(original)
        result = c.transfer(path, root=self.root)
        self.assertFalse((self.root / material_catalog.TRANSFER).exists())
        for module, name, ids in ((public, 'public', ['keep']), (c, 'meetings', ['existing', 'local-demo'])):
            data, checks = module.read_catalog(self.root)
            self.assertEqual(checks, result[name])
            self.assertEqual([e['event_id'] for e in data['events']], ids)
        self.assertEqual(c.read_catalog(self.root, event_ids=['local-demo'])[0]['events'], [decision['meeting_event']])
        for p, raw in prior.items():
            self.assertEqual((self.root / p).read_bytes(), raw)
