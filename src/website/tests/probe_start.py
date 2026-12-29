"""Real launchctl and Seatbelt on a disposable site without a provider or scheduler."""
import http.client
import json
from pathlib import Path
import signal
import os
import socket
import subprocess
import sys
import time

from src.website import start
from src.website.launch import install
from src.website.tests.helpers import fixture


def stop(root, role):
    live = start.running(root).get(role)
    if live:
        pid, release = live
        if release.parent != root / 'output/web/research':
            raise RuntimeError('拒绝停止合成站以外的进程')
        os.kill(pid, signal.SIGTERM)
        for _ in range(80):
            time.sleep(.1)
            if role not in start.running(root):
                return
        raise RuntimeError(f'{role} 未退出')


def main():
    temp, settings = fixture()
    root = settings.root
    control = root / '.website-control'
    (root / '.venv').symlink_to(Path(sys.prefix).resolve())
    control.mkdir(mode=0o700)
    (control / 'web-token').write_text('SYNTHETIC_ONLY_PASSWORD')
    config = root / 'config/website.json'
    config.write_text(json.dumps(settings.data))
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    runtime = install(root, config, port)

    def check(*args):
        # Give the caller a real temporary terminal and close it before probing.
        subprocess.run(['/usr/bin/script', '-q', '/dev/null', sys.executable, '-B', '-m',
                        'src.website.start', *args], cwd=root, stdin=subprocess.DEVNULL,
                       env={**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[3])}, check=True)
        live = start.running(root)
        assert set(live) == set(start.ROLES)
        assert all(release == Path(runtime['release']) for _, release in live.values())
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        try:
            conn.request('GET', '/login')
            assert conn.getresponse().status == 200
        finally:
            conn.close()
        return live

    try:
        before = check()
        repeated = check()
        assert repeated == before
        stop(root, 'agent')
        after = check('agent')
        assert after['agent'] != before['agent']
        assert all(after[r] == before[r] for r in ('web', 'scheduler-bridge'))
        print('后台启动、临时终端关闭、重复调用和单角色补启通过')
    finally:
        for role in reversed(start.ROLES):
            stop(root, role)
        temp.cleanup()


if __name__ == '__main__':
    main()
