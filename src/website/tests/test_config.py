import json
import unittest

from src.website.config import Settings
from src.website.tests.helpers import fixture
from src.website.files import Files


class ConfigGatewayTests(unittest.TestCase):
    def setUp(self):
        self.temp, self.settings = fixture()
        self.addCleanup(self.temp.cleanup)

    def build(self, gateway):
        data = json.loads(json.dumps(self.settings.data))
        data['gateway'] = gateway
        return Settings(self.settings.root, data)

    def test_default_gateway_is_disabled_with_empty_base_path(self):
        self.assertFalse(self.settings.gateway_enabled)
        self.assertEqual(self.settings.base_path, '')
        self.assertEqual(self.settings.gateway_allowed_origins, [])
        self.assertEqual(self.settings.gateway, {'enabled': False, 'base_path': '/dayu', 'allowed_origins': []})
        legacy = json.loads(json.dumps(self.settings.data))
        legacy.pop('gateway', None)
        self.assertEqual(Settings(self.settings.root, legacy).base_path, '')
        report = self.settings.root / 'output/report/example.md'
        report.write_text('# 示例')
        self.assertEqual(Files(self.settings.root, ['output/report'], secret=b's').url('output/report/example.md').split('?')[0], '/read')

    def test_enabled_gateway_accepts_http_and_https_origins(self):
        settings = self.build({'enabled': True, 'base_path': '/dayu',
                               'allowed_origins': ['http://21.130.194.216:8788', 'https://cloud-02.tail830d10.ts.net:9444']})
        self.assertTrue(settings.gateway_enabled)
        self.assertEqual(settings.base_path, '/dayu')
        self.assertEqual(settings.gateway_allowed_origins,
                         ['http://21.130.194.216:8788', 'https://cloud-02.tail830d10.ts.net:9444'])
        report = self.settings.root / 'output/report/example.md'
        report.write_text('# 示例')
        files = Files(self.settings.root, ['output/report'], secret=b's', base_path=settings.base_path)
        self.assertTrue(files.url('output/report/example.md').startswith('/dayu/read?'))

    def test_invalid_gateway_sections_are_rejected(self):
        invalid = [
            None, [], 'yes', {'enabled': True}, {'enabled': 1, 'allowed_origins': ['http://127.0.0.1:8765']},
            {'enabled': True, 'base_path': '/other', 'allowed_origins': ['http://127.0.0.1:8765']},
            {'enabled': True, 'allowed_origins': []}, {'enabled': False, 'allowed_origins': 'x'},
            {'enabled': False, 'allowed_origins': [1]}, {'enabled': False, 'typo': True},
            {'enabled': False, 'allowed_origins': ['http://127.0.0.1:8765/']},
            {'enabled': False, 'allowed_origins': ['http://127.0.0.1:8765/path']},
            {'enabled': False, 'allowed_origins': ['http://127.0.0.1:8765?x']},
            {'enabled': False, 'allowed_origins': ['http://127.0.0.1:8765#x']},
            {'enabled': False, 'allowed_origins': ['http://user@127.0.0.1:8765']},
            {'enabled': False, 'allowed_origins': ['ftp://127.0.0.1:8765']},
            {'enabled': False, 'allowed_origins': ['http://127.0.0.1:abc']},
            {'enabled': False, 'allowed_origins': ['http://127.0.0.1:8765 ']},
            {'enabled': False, 'allowed_origins': ['http://127.0.0.1:8765\n']},
            {'enabled': False, 'allowed_origins': ['http://']},
        ]
        for gateway in invalid:
            with self.subTest(gateway=gateway), self.assertRaises(ValueError):
                self.build(gateway)


if __name__ == '__main__':
    unittest.main()
