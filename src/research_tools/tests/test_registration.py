import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from src.research_tools.registration import claim_registration, record_registration


class RegistrationTest(unittest.TestCase):
    def test_one_claim_across_tasks_and_restart(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            def claim(owner):
                return claim_registration('Example', 'event', owner, root=root)

            with ThreadPoolExecutor(2) as pool:
                claims = list(pool.map(claim, ['news', 'ir']))
            token, = filter(None, claims)
            self.assertIsNone(claim('ir'))
            self.assertTrue(claim_registration('example', 'other', 'ir', root=root))
            record_registration('example', 'event', token, 'unknown', root=root)
            self.assertIsNone(claim('news'))
            record_registration('example', 'event', token, 'not_submitted', root=root)
            fresh = claim('ir')
            self.assertTrue(fresh)
            with self.assertRaises(ValueError):
                record_registration('example', 'event', token, 'not_submitted', root=root)
            record_registration('example', 'event', fresh, 'submitted', root=root)
            with self.assertRaises(ValueError):
                record_registration('example', 'event', fresh, 'not_submitted', root=root)
            self.assertIsNone(claim('news'))
