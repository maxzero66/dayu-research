"""Start missing frozen website roles from the current Mac login session."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid

ROLES = ('scheduler-bridge', 'agent', 'web')


def running(root):
    """Match this installation, including roles deliberately left on an older release."""
    pattern = re.compile(
        rf'^\s*(\d+)\s+.*?({re.escape(str(root))}/(?:output/web/research|\.website-control)/release-[^/]+)/entry\.py '
        r'(web|agent|scheduler-bridge) \2/runtime\.json$')
    found = {}
    for line in subprocess.check_output(['/bin/ps', '-axww', '-o', 'pid=,command='], text=True, errors='replace').splitlines():
        match = pattern.match(line)
        if match:
            pid, release, role = match.groups()
            if role in found:
                raise RuntimeError(f'{role} 有多个进程，请先核对')
            found[role] = (int(pid), Path(release))
    return found


def check_queue(state, role):
    if role == 'web':
        return
    path = state / 'jobs/requests.sqlite3'
    if not path.exists():
        return  # The first start creates the database.
    table = 'jobs' if role == 'agent' else 'requests'
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
    try:
        rows = db.execute(f"SELECT DISTINCT status FROM {table} WHERE status IN ('queued','running','dispatching')")
        pending = [row[0] for row in rows]
    finally:
        db.close()
    if pending:
        raise RuntimeError(f'{role} 存在未核清请求 {pending}，请先按恢复规则对账')


def listener(release):
    from .network import NetworkPolicy
    host = NetworkPolicy(json.loads((release / 'config.json').read_text())).listen_host
    return host, json.loads((release / 'runtime.json').read_text())['port']


def ready(control, release, role):
    if role == 'web':
        host, port = listener(release)
        address = {'0.0.0.0': '127.0.0.1', '::': '::1'}.get(host, host)
        with socket.create_connection((address, port), timeout=1):
            return
    path = 'ipc/broker.sock' if role == 'agent' else 'scheduler-ipc/bridge.sock'
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(1)
        sock.connect(str(control / path))
        # Drain the response to a blank request without invoking a business method.
        sock.sendall(b'{}\n')
        with sock.makefile('rb') as reader:
            if not reader.readline():
                raise ConnectionError('IPC 未响应')


def spawn(control, role, receipt):
    # launchctl submit sets KeepAlive. Consume the ticket before any side effect.
    (receipt / 'ticket').unlink()
    log = control / (role.split('-')[0] + '-state') / 'service.log'
    os.umask(0o077)
    with log.open('ab') as stream:
        process = subprocess.Popen([str(control / ('start-' + role))], cwd=control.parent,
                                   stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                                   start_new_session=True)
    (receipt / 'started').write_text(str(process.pid))
    (receipt / 'started').rename(receipt / 'pid')


def launch(control, role):
    label = 'local.research.website.' + uuid.uuid4().hex
    with tempfile.TemporaryDirectory(prefix='website-start-') as directory:
        receipt = Path(directory)
        (receipt / 'ticket').touch()
        error = receipt / 'error'
        subprocess.run(['/bin/launchctl', 'submit', '-l', label, '-e', str(error), '--',
                        '/usr/bin/env', str(Path(sys.executable).resolve()), '-I', '-S', '-B',
                        str(Path(__file__).resolve()), '--spawn', str(control), role, directory], check=True)
        try:
            for _ in range(150):
                time.sleep(.1)
                pid = receipt / 'pid'
                if pid.exists():
                    return int(pid.read_text())
                if error.exists() and error.stat().st_size:
                    raise RuntimeError(f'{role} 启动失败，{error.read_text().strip()[-300:]}')
            raise RuntimeError(f'{role} 等待启动超时，请核对系统访问权限和实际进程')
        finally:
            subprocess.run(['/bin/launchctl', 'remove', label], check=True)


def start(root, roles=ROLES):
    control = root / '.website-control'
    release = Path((control / 'current').read_text().strip())
    with (control / 'start.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for role in ROLES:
            if role not in roles:
                continue
            live = running(root).get(role)
            if live:
                print(role, '已运行', live[0], live[1].name)
                continue
            state = control / (role.split('-')[0] + '-state')
            check_queue(state, role)
            script = control / ('start-' + role)
            if str(release / 'entry.py') not in script.read_text():
                raise RuntimeError(f'{script} 与 current 不一致，请核对安装')
            if role == 'web':
                host, port = listener(release)
                with socket.socket(socket.AF_INET6 if ':' in host else socket.AF_INET) as sock:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    sock.bind((host, port))
            pid = launch(control, role)
            for _ in range(100):
                time.sleep(.1)
                try:
                    os.kill(pid, 0)
                    if running(root).get(role) == (pid, release):
                        ready(control, release, role)
                        print(role, '已启动', pid, release.name)
                        break
                except ProcessLookupError:
                    raise RuntimeError(f'{role} 已退出，请检查 {state / "service.log"}') from None
                except (ConnectionError, FileNotFoundError, TimeoutError):
                    pass
            else:
                raise RuntimeError(f'{role} 未就绪，请检查进程及 {state / "service.log"}')


if __name__ == '__main__':
    if not __package__ and sys.argv[1:2] == ['--spawn']:
        if len(sys.argv) != 5 or sys.argv[3] not in ROLES:
            sys.exit(2)
        spawn(Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('roles', nargs='*', metavar='ROLE', help=', '.join(ROLES))
        roles = parser.parse_args().roles or ROLES
        if set(roles) - set(ROLES):
            parser.error('可用角色为 ' + ', '.join(ROLES))
        try:
            start(Path.cwd(), roles)
        except (OSError, RuntimeError, sqlite3.Error, subprocess.CalledProcessError) as exc:
            sys.exit(str(exc))
