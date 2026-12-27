import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 't3_runtime'))

import common
import t3_codex_shim


class T3ShimTests(unittest.TestCase):
    def test_parse_queue_accepts_supported_forms(self):
        self.assertEqual(
            t3_codex_shim.parse_queue(['queue', '--thread', 't1', '--message', 'hello', '--resume']),
            ('t1', 'hello'))
        self.assertEqual(
            t3_codex_shim.parse_queue(['queue', '--thread=t2', '--message=hi']),
            ('t2', 'hi'))

    def test_parse_queue_rejects_unknown_arguments(self):
        with self.assertRaises(ValueError):
            t3_codex_shim.parse_queue(['queue', '--thread', 't1', '--message', 'x', '--extra'])
        with self.assertRaises(ValueError):
            t3_codex_shim.parse_queue(['thread', 'send'])
        with self.assertRaises(ValueError):
            t3_codex_shim.parse_queue(['queue', '--thread', 't1'])

    def test_resolve_thread_maps_logical_uuid(self):
        config = {
            'scheduler_logical_thread': 'logical',
            'scheduler_thread_id': 'mcp:real',
            'thread_map': {'other': 'mcp:other'},
        }
        self.assertEqual(t3_codex_shim.resolve_thread(config, 'logical'), 'mcp:real')
        self.assertEqual(t3_codex_shim.resolve_thread(config, 'other'), 'mcp:other')
        self.assertEqual(t3_codex_shim.resolve_thread(config, 'mcp:unknown'), 'mcp:unknown')

    def test_find_t3_bin_honours_configured_path(self):
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / 't3'
            binary.write_text('#!/bin/sh\n')
            self.assertEqual(common.find_t3_bin(str(binary)), str(binary))
            with self.assertRaises(FileNotFoundError):
                common.find_t3_bin(str(Path(directory) / 'missing'))


if __name__ == '__main__':
    unittest.main()
