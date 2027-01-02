"""Source-owned contracts, watchlist transactions and final-output indexing."""
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
from datetime import datetime
from urllib.parse import urlsplit
import uuid

from .config import unique_json
from .files import Files
from .document_info import HEADER_BYTES, describe, matches_glob, ticker_keys
from .securities import market_code, security_label


def _timestamp(value):
    if not isinstance(value, str):
        return 0.0
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except ValueError:
        return 0.0


def transcript_revision_pattern(kind, pattern):
    if kind == 'transcript' and pattern == '*-电话会说法脉络.md':
        return pattern[:-3] + '-v[0-9]*.md'
    return None


def is_listed(path, kind, pattern):
    if matches_glob(path, pattern):
        return True
    if transcript_revision_pattern(kind, pattern):
        revision = re.fullmatch(r'(.+)-v([2-9]|[1-9]\d+)\.md', path.name)
        return bool(revision and matches_glob(path.with_name(revision[1] + '.md'), pattern))
    return False


def digest(content):
    return hashlib.sha256(content).hexdigest()


def contract(settings, section):
    path = settings.contracts / settings.data[section]['contract_directory'] / 'validate.py'
    spec = importlib.util.spec_from_file_location('website_' + section, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Only the standard fresh-install locations are optional. Missing overrides
# indicate a configuration error. The sentinel cannot equal a SHA-256 digest.
DEFAULT_OUTPUTS = {'news': 'output/news', 'reports': 'output/report', 'transcript': 'output/transcript'}
MISSING_VERSION = 'absent'


class Conflict(ValueError):
    pass


def publish_new(parent, temporary, target):
    # A link/unlink pair can strand two names for the same file after a crash.
    # Readers deliberately reject such files. Keep first creation exclusive.
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == 'darwin':
        rename, exclusive = libc.renameatx_np, 0x00000004  # RENAME_EXCL
    else:
        rename, exclusive = libc.renameat2, 1  # Linux RENAME_NOREPLACE
    if rename(parent, os.fsencode(temporary), parent, os.fsencode(target), exclusive):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


class Repository:
    def __init__(self, settings, secret, client=None):
        self.client = client
        self.settings = settings
        self.watch_contract = contract(settings, 'watchlist')
        self.plan_contract = contract(settings, 'disclosure_plan')
        self.files = Files(settings.root, settings.public_roots, [settings.data['disclosure_plan']['path']], secret, base_path=settings.base_path)
        self.config_files = Files(settings.root, exact=[settings.data['watchlist']['path']], base_path=settings.base_path)

    def _scope(self):
        try:
            return self.client.call('company_scope')
        except OSError:
            raise ValueError('无法读取登记公司，请检查执行启动器 A 是否在线。') from None

    def _scope_companies(self):
        if self.client is None:
            return []
        try:
            return self._scope().get('companies') or []
        except (OSError, ValueError, AttributeError):
            return []

    def _company_names(self, companies=None):
        names = {}
        for company in self._scope_companies() if companies is None else companies:
            short = company.get('display_name') or company.get('company_id')
            if not isinstance(short, str) or not short.strip():
                continue
            for security in company.get('securities') or []:
                ticker = security.get('ticker') if isinstance(security, dict) else None
                for key in ticker_keys(ticker):
                    names.setdefault(key, short)
        return names

    def _display_plan(self, data):
        companies = self._scope_companies()
        names = self._company_names(companies)
        directory_names = {company.get('company_id'): company.get('display_name') or company.get('company_id')
                           for company in companies}
        for item in data.get('items') or []:
            if not isinstance(item, dict) or not isinstance(item.get('company'), dict):
                continue
            company = item['company']
            short = ''
            for security in company.get('securities') or []:
                if not isinstance(security, dict):
                    continue
                ticker, market = security.get('ticker'), security.get('market')
                security['security'] = security_label(ticker, market)
                if not short:
                    for key in ticker_keys(ticker):
                        if key in names:
                            short = names[key]
                            break
            if not short and isinstance(company.get('directory'), str):
                folder = PurePosixPath(company['directory']).name
                if folder in directory_names:
                    short = directory_names[folder]
            if not short and isinstance(company.get('name'), str):
                short = company['name']
            if isinstance(short, str) and short.strip():
                company['display_name'] = short.strip()
        return data

    @staticmethod
    def _version(scope):
        return scope['registry_version'] + ':' + (scope['config_version'] or MISSING_VERSION)

    def watchlist(self, enabled=True):
        scope = self._scope()
        rows = [c for c in scope['companies'] if c['enabled'] is enabled]
        return {'value': {'companies': rows}, 'version': self._version(scope),
                'unmatched_count': scope['unmatched_count'], 'editable': self.settings.shared_watchlist}

    def _config(self):
        rel = self.settings.data['watchlist']['path']
        try:
            raw = self.config_files.read(rel)
        except FileNotFoundError:
            if not self.settings.shared_watchlist:
                raise
            return {'disabled': []}, None
        self.watch_contract.parse_watchlist(raw)
        # Preserve the document shape even when the validator supplies defaults.
        return json.loads(raw), digest(raw)

    def set_enabled(self, name, enabled, version):
        if not isinstance(name, str) or type(enabled) is not bool or not isinstance(version, str):
            raise ValueError('请指定登记公司、启停状态及名单版本。')
        if not self.settings.shared_watchlist:
            raise ValueError('自定义名单只读。请切回任务共用的停用设置后修改。')
        path = self.settings.path('watchlist')
        self._config()  # Reject redirected parents before creating a lock.
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        lockname = '.' + path.name + '.lock'
        lock = os.open(lockname, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        temp = '.' + path.name + '.website-' + uuid.uuid4().hex
        try:
            with os.fdopen(lock, 'w') as holder:
                fcntl.flock(holder, fcntl.LOCK_EX)
                scope = self._scope()
                if version != self._version(scope):
                    raise Conflict('公司登记或停用设置已变化，请刷新后重新修改。')
                row = next((c for c in scope['companies'] if c['company_id'] == name), None)
                if row is None:
                    raise ValueError('找不到对应的登记公司。')
                if row['enabled'] is enabled:
                    return {'ok': True}
                value, original = self._config()
                if original != scope['config_version']:
                    raise Conflict('停用设置已变化，请刷新后重新修改。')
                if enabled:
                    if 'disabled' in value:
                        value['disabled'] = [x for x in value['disabled'] if x != name]
                    ids = scope['disabled_ids'].get(name, [])
                    for legacy in value.get('companies', []):
                        if legacy['company_id'] in ids:
                            legacy['enabled'] = True
                else:
                    value.setdefault('disabled', []).append(name)
                encoded = (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode()
                self.watch_contract.parse_watchlist(encoded)
                fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
                with os.fdopen(fd, 'wb') as writer:
                    writer.write(encoded)
                    writer.flush()
                    os.fsync(writer.fileno())
                if self._version(self._scope()) != version:
                    raise Conflict('名单在保存前被外部修改，请重读并合并')
                if original is None:
                    try:
                        publish_new(parent, temp, path.name)
                    except FileExistsError as exc:
                        raise Conflict('名单已建立，请刷新后重新修改') from exc
                else:
                    os.replace(temp, path.name, src_dir_fd=parent, dst_dir_fd=parent)
                temp = None
                os.fsync(parent)
                if self._config()[1] != digest(encoded):
                    raise Conflict('停用设置读回不一致，请刷新核对。')
                return {'ok': True}
        finally:
            try:
                if temp is not None:
                    os.unlink(temp, dir_fd=parent)
            except FileNotFoundError:
                pass
            finally:
                os.close(parent)

    def plan(self):
        rel = self.settings.data['disclosure_plan']['path']
        try:
            content = self.files.read(rel)
        except FileNotFoundError:
            if rel != 'records/disclosure/财报披露计划.json':
                raise
            return {'items': [], 'updated_at': None}
        return self._display_plan(self.plan_contract.parse_plan(content))

    def _file_url(self, rel):
        if not isinstance(rel, str):
            return None
        try:
            self.files.check(rel)
            with self.files.open(rel):
                return self.files.url(rel)
        except (OSError, ValueError):
            return None

    @staticmethod
    def _external_url(value):
        if not isinstance(value, str):
            return None
        try:
            parts = urlsplit(value)
        except ValueError:
            return None
        if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username is not None or parts.password is not None:
            return None
        return value

    def _announcement_index(self):
        names, by_company, by_ticker = {}, {}, {}
        for company in self._scope_companies():
            short = company.get('display_name') or company.get('company_id')
            if not isinstance(short, str) or not short.strip():
                continue
            short = short.strip()
            by_company.setdefault(short, [])
            names.setdefault(short, short)
            company_id = company.get('company_id')
            if isinstance(company_id, str):
                names.setdefault(company_id, short)
            for security in company.get('securities') or []:
                if not isinstance(security, dict):
                    continue
                ticker, market = security.get('ticker'), security.get('market')
                if not isinstance(ticker, str) or not ticker.strip():
                    continue
                label = security_label(ticker, market)
                entry = (ticker.strip(), market_code(market), label)
                by_company.setdefault(short, []).append(entry)
                for key in ticker_keys(ticker):
                    by_ticker.setdefault(key, []).append(entry)
        return names, by_company, by_ticker

    @staticmethod
    def _file_tickers(local_path, document_id):
        candidates = []
        def prefix(text, pattern):
            match = re.match(pattern, text or '')
            return match[1] if match else None
        if local_path:
            candidates.append(prefix(PurePosixPath(local_path).name, r'^([A-Za-z]{1,6}|\d{5,6})[-_]'))
        if document_id:
            candidates.append(prefix(document_id, r'^([A-Za-z]{1,6}|\d{5,6})_'))
        return [value for value in candidates if value]

    def _announcement_ticker(self, item, local_path, company, index):
        names, by_company, by_ticker = index
        market = item.get('market') if isinstance(item.get('market'), str) else None
        mkt = market_code(market)
        for candidate in self._file_tickers(local_path, item.get('document_id') if isinstance(item.get('document_id'), str) else None):
            entries = by_ticker.get(candidate) or by_ticker.get(candidate.upper())
            if entries:
                for ticker, code, label in entries:
                    if not mkt or code == mkt:
                        return ticker, label
                return entries[0]
            return candidate, security_label(candidate, market)
        entries = by_company.get(company) or []
        if entries:
            same = [entry for entry in entries if not mkt or entry[1] == mkt]
            if same:
                return same[0][0], same[0][2]
        return None, ''

    def _announcement_item(self, item, category, run_at, index):
        title = item.get('title')
        if not isinstance(title, str) or not title.strip():
            return None
        local_path = item.get('local_path') if isinstance(item.get('local_path'), str) else None
        names, by_company, by_ticker = index
        directory = None
        if local_path:
            parts = PurePosixPath(local_path).parts
            directory = parts[1] if len(parts) > 2 and parts[0] == '1财报' else None
        company = item.get('company')
        company = names.get(company) if isinstance(company, str) and company else None
        if not company and directory:
            company = names.get(directory) or directory
        if not company and isinstance(item.get('company'), str) and item.get('company'):
            company = item.get('company')
        ticker, security = self._announcement_ticker(item, local_path, company, index)
        return {
            'company': company or '未标注',
            'ticker': ticker,
            'security': security or None,
            'title': title,
            'category': category,
            'market': item.get('market') if isinstance(item.get('market'), str) else None,
            'official_date': item.get('official_date') if isinstance(item.get('official_date'), str) else None,
            'document_id': item.get('document_id') if isinstance(item.get('document_id'), str) else None,
            'official_url': self._external_url(item.get('official_url')),
            'local_path': local_path,
            'local_url': self._file_url(local_path) if local_path else None,
            'round_at': run_at,
        }

    def announcements(self):
        info = self.settings.announcement_tracking
        base, prefix = info['directory'], info['prefix']
        result = {'updated_at': None, 'window_start': None, 'window_end': None,
                  'items': [], 'coverage': [], 'gaps': [], 'rounds': [], 'warnings': []}
        try:
            self.files.check_directory(base)
        except (FileNotFoundError, OSError, ValueError):
            return result
        directory = self.settings.root / base
        try:
            entries = sorted((path for path in directory.iterdir()
                              if path.is_dir() and not path.is_symlink()
                              and re.fullmatch(re.escape(prefix) + r'\d{8}', path.name)),
                             key=lambda path: path.name, reverse=True)
        except OSError:
            return result
        rounds = {}
        latest_task = None
        latest_state = None
        index = self._announcement_index()
        for path in entries:
            task_rel = f'{base}/{path.name}/task.json'
            state_rel = f'{base}/{path.name}/state.json'
            try:
                task = unique_json(self.files.read(task_rel))
            except (FileNotFoundError, OSError):
                task = None
            except (ValueError, TypeError) as exc:
                result['warnings'].append(f'{task_rel} 无法解析：{exc}')
                task = None
            if task is not None and not isinstance(task, dict):
                result['warnings'].append(f'{task_rel} 格式无效')
                task = None
            try:
                state = unique_json(self.files.read(state_rel))
            except (FileNotFoundError, OSError):
                state = None
            except (ValueError, TypeError) as exc:
                result['warnings'].append(f'{state_rel} 无法解析：{exc}')
                state = None
            if state is not None and not isinstance(state, dict):
                state = None
            if task is None and state is None:
                continue
            raw_rounds = [task] if task is not None else []
            if task is not None and isinstance(task.get('prior_rounds'), list):
                raw_rounds.extend(x for x in task['prior_rounds'] if isinstance(x, dict))
            for raw in raw_rounds:
                run_at = raw.get('run_at') or raw.get('checked_at') or raw.get('fixed_cutoff')
                window_start = raw.get('lookback_start') or raw.get('window_start')
                window_end = raw.get('lookback_end') or raw.get('window_end')
                gap_values = raw.get('failures_and_gaps')
                round_items = []
                for field, category in (('new_material_announcements', '公告'),
                                        ('new_etf_material_notices', '基金公告'),
                                        ('new_fund_quarterly_reports', '基金季报')):
                    values = raw.get(field)
                    if not isinstance(values, list):
                        continue
                    for item in values:
                        if isinstance(item, dict):
                            normalized = self._announcement_item(item, category, run_at, index)
                            if normalized:
                                round_items.append(normalized)
                round_entry = {
                    'task_id': task.get('task_id') if task else None,
                    'run_at': run_at,
                    'window_start': window_start,
                    'window_end': window_end,
                    'scheduler_run_id': raw.get('scheduler_run_id'),
                    'items': round_items,
                    'failures_and_gaps': [x for x in gap_values if isinstance(x, str)] if isinstance(gap_values, list) else [],
                }
                key = (run_at, window_start, window_end, round_entry['task_id'])
                previous = rounds.get(key)
                if previous is None or len(round_items) > len(previous['items']):
                    rounds[key] = round_entry
            if state is not None:
                checked = state.get('checked_at') or state.get('window_end')
                if latest_state is None or _timestamp(checked) >= _timestamp(latest_state[0]):
                    latest_state = (checked, state)
            if task is not None:
                run_at = task.get('checked_at') or task.get('run_at') or task.get('fixed_cutoff')
                if latest_task is None or _timestamp(run_at) >= _timestamp(latest_task[0]):
                    latest_task = (run_at, task)
        items, seen = [], set()
        ordered_rounds = sorted(rounds.values(), key=lambda row: (_timestamp(row['run_at']), row['task_id'] or ''), reverse=True)
        for round_entry in ordered_rounds:
            for item in round_entry['items']:
                key = item.get('document_id') or '|'.join([item.get('company') or '', item.get('official_date') or '',
                                                           item.get('title') or '', item.get('local_path') or ''])
                if key in seen:
                    continue
                seen.add(key)
                items.append(item)
        items.sort(key=lambda item: (item.get('official_date') or '', _timestamp(item.get('round_at')), item.get('company') or '', item.get('title') or ''), reverse=True)
        result['items'] = items
        result['rounds'] = [{key: row[key] for key in ('task_id', 'run_at', 'window_start', 'window_end', 'scheduler_run_id')} | {'new_items': len(row['items'])} for row in ordered_rounds]
        if latest_state is not None:
            checked, state = latest_state
            result['updated_at'] = checked
            result['window_start'] = state.get('window_start')
            result['window_end'] = state.get('window_end')
            watermarks = state.get('watermarks')
            if isinstance(watermarks, dict):
                coverage = []
                for company, mark in watermarks.items():
                    if not isinstance(mark, dict):
                        continue
                    latest_seen = mark.get('latest_seen') if isinstance(mark.get('latest_seen'), dict) else {}
                    coverage.append({
                        'name': company,
                        'checked_until': mark.get('checked_until'),
                        'new_material_count': mark.get('new_material_count'),
                        'latest_seen': {'id': latest_seen.get('id'), 'date': latest_seen.get('date'), 'title': latest_seen.get('title')},
                    })
                for row in coverage:
                    row['name'] = index[0].get(row['name'], row['name'])
                result['coverage'] = coverage
        elif latest_task is not None:
            checked, task = latest_task
            result['updated_at'] = checked
            result['window_start'] = task.get('lookback_start')
            result['window_end'] = task.get('lookback_end')
        if latest_task is not None:
            gaps = latest_task[1].get('failures_and_gaps')
            if isinstance(gaps, list):
                result['gaps'] = [x for x in gaps if isinstance(x, str)]
        return result

    def document_info(self, rel, content, company_names=None):
        kind = None
        for candidate in ('news', 'reports', 'transcript'):
            info = self.settings.data[candidate]
            try:
                short = PurePosixPath(rel).relative_to(info['directory'])
            except ValueError:
                continue
            if is_listed(short, candidate, info['include']):
                kind = candidate
                break
        batch = PurePosixPath(rel).parent.name if kind == 'news' else None
        if company_names is None:
            company_names = self._company_names()
        return describe(rel, content, kind, batch, company_names)

    def documents(self, kind, company=None):
        if kind not in ('news', 'reports', 'transcript'):
            raise ValueError('未知报告类别')
        info = self.settings.data[kind]
        directory = self.settings.root / info['directory']
        prefixes = None
        if company is not None:
            scope = self._scope()
            companies = scope['companies']
            selected = next((x for x in companies if x['company_id'] == company), None)
            if selected is None:
                raise ValueError('公司不存在')
            if scope['prefix_conflict']:
                raise ValueError('旧名单的报告前缀关联有歧义，请改用登记名配置。')
            aliases = {**scope['prefixes'], **self.settings.data['transcript'].get('company_prefixes', {})}
            def names(row):
                if row['company_id'] in aliases:
                    return set(aliases[row['company_id']])
                result = set()
                for security in row['securities']:
                    result.add(security['ticker'])
                    if security['market'] == 'HK':
                        result.add(security['ticker'].lstrip('0').zfill(4))
                        result.add(security['ticker'].lstrip('0').zfill(5))
                return result
            prefixes = names(selected)
            for other in companies:
                if other['company_id'] != company:
                    for mine in prefixes:
                        for theirs in names(other):
                            if mine == theirs or mine.startswith(theirs + '-') or theirs.startswith(mine + '-'):
                                raise ValueError('报告代码关联有歧义，请配置互不相等且不按连字符互相包含的公司文件前缀')
        result = []
        try:
            self.files.check_directory(info['directory'])
        except FileNotFoundError:
            if info['directory'] != DEFAULT_OUTPUTS[kind]:
                raise
            return []
        candidates = set(directory.glob(info['include']))
        revisions = transcript_revision_pattern(kind, info['include'])
        if revisions:
            candidates.update(p for p in directory.glob(revisions)
                              if is_listed(p.relative_to(directory), kind, info['include']))
        company_names = self._company_names()
        for path in sorted(candidates, reverse=True):
            if path.suffix.lower() != '.md' or (prefixes is not None and not any(path.name.startswith(x + '-') for x in prefixes)):
                continue
            rel = path.relative_to(self.settings.root).as_posix()
            # Opening each candidate also prevents symlinked final-output roots or files.
            with self.files.open(rel) as handle:
                display = self.document_info(rel, handle.read(HEADER_BYTES), company_names)
            result.append({'name': path.stem, 'path': rel, 'url': self.files.url(rel),
                           'batch': path.parent.name if kind == 'news' else None, 'display': display})
        result.sort(key=lambda item: (item['display']['sort_key'], item['display']['revision'], item['path']), reverse=True)
        return result
