"""Read-only health of the T3 Code scheduler thread behind the website bridge."""
import json
import os
import subprocess
from pathlib import Path


def _t3_bin(config):
    if config.get('t3_bin'):
        return str(config['t3_bin'])
    versions = Path('/data/t3/runtime/versions')
    for child in sorted(versions.iterdir(), reverse=True) if versions.is_dir() else []:
        candidate = child / 't3'
        if candidate.is_file():
            return str(candidate)
    raise FileNotFoundError('T3 binary not found')


def _load_config(root):
    return json.loads((Path(root) / '.website-control/t3-agent.json').read_text())


class Scheduler:
    def __init__(self, settings):
        self.settings = settings

    def status(self):
        info = self.settings.data['execution']['scheduler']
        if not info['remote'] or not info['thread']:
            return {'available': False, 'state': 'unconfigured',
                    'message': '尚未配置原调度 Agent 的 T3 线程，请完成网站调度连接配置。'}
        try:
            config = _load_config(self.settings.root)
            thread_id = config.get('scheduler_thread_id')
            if not thread_id:
                return {'available': False, 'state': 'unconfigured',
                        'message': '调度线程尚未在 T3 中创建，请重新运行安装器。'}
            env = dict(os.environ)
            env['T3CODE_HOME'] = str(config.get('t3_base_dir', '/data/t3'))
            env['PYTHONDONTWRITEBYTECODE'] = '1'
            proc = subprocess.run([_t3_bin(config), 'thread', 'show', str(thread_id), '--json'],
                                  cwd=str(self.settings.root), capture_output=True, text=True,
                                  timeout=10, env=env)
            if proc.returncode != 0:
                raise ValueError((proc.stderr or proc.stdout).strip()[:300] or 'thread show failed')
            data = json.loads(proc.stdout)
            thread = data.get('thread') or {}
            project_id = config.get('project_id')
            if project_id and thread.get('projectId') != project_id:
                raise ValueError('调度线程不属于已登记的 dayu-research T3 项目')
            status = thread.get('status')
            if status not in ('completed', 'failed', 'idle', 'running', 'active', 'waiting', 'queued'):
                raise ValueError(f'调度线程状态异常：{status!r}')
            return {'available': True, 'state': 'connected',
                    'message': f'已连接 T3 Code 调度线程（{status}）',
                    'thread_id': thread_id, 'thread_status': status}
        except ValueError as error:
            return {'available': False, 'state': 'unavailable', 'message': str(error)}
        except (OSError, TimeoutError, subprocess.SubprocessError, KeyError, TypeError, json.JSONDecodeError):
            return {'available': False, 'state': 'offline',
                    'message': '无法连接 T3 Code 调度线程，请检查 T3 服务与调度配置后刷新。'}
