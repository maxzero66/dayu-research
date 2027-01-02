"""Consume announcement tracking records as the watchlist-news official source.

The daily announcement tracking task is the single collector for structured
official announcements and ETF reports. This module reads its persisted
records, snapshots the exact source files into the news run, and emits the
same structured evidence shape used by the review gate. No exchange endpoint
is queried here.

Coverage semantics: a target whose watermark exists, is valid and fresh, and
whose tracking record is complete with zero in-window items is normal coverage
(status 'empty', no gap). Missing/invalid/stale watermarks or unusable records
stay failed and keep the company gap.
"""
import hashlib
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from common import ROOT, context, dt, now, read, sha, write


TRACKING_ROOT = ROOT / 'records/reviews'
PREFIX = 'announcement-track-'
EVIDENCE = 'workpapers/announcement_tracking.json'
OUTPUT = 'workpapers/official_announcements.json'
LOCAL_ZONE = ZoneInfo('Asia/Shanghai')
CATEGORIES = (
    ('new_material_announcements', '公告'),
    ('new_etf_material_notices', '基金公告'),
    ('new_fund_quarterly_reports', '基金季报'),
)


def _load_json(path):
    return json.loads(path.read_bytes())


def _round_dirs(base):
    base = Path(base)
    if not base.is_dir():
        return []
    found = []
    for path in base.iterdir():
        if not path.is_dir() or path.is_symlink() or not path.name.startswith(PREFIX):
            continue
        suffix = path.name[len(PREFIX):]
        if len(suffix) == 8 and suffix.isdigit():
            found.append(path)
    return sorted(found, reverse=True)


def _subrounds(task):
    rounds = []
    prior = task.get('prior_rounds')
    if isinstance(prior, list):
        rounds.extend(row for row in prior if isinstance(row, dict))
    current = {key: task.get(key) for key in (
        'run_at', 'checked_at', 'scheduler_run_id', 'fixed_cutoff',
        'watermark_previous', 'lookback_start', 'lookback_end')}
    for field, _ in CATEGORIES:
        current[field] = task.get(field) if isinstance(task.get(field), list) else []
    rounds.append(current)
    return rounds


def _company_name(item):
    name = item.get('company')
    if isinstance(name, str) and name.strip():
        return name.strip()
    local = item.get('local_path')
    if isinstance(local, str):
        parts = local.split('/')
        if len(parts) > 2 and parts[0] == '1财报':
            return parts[1]
    return None


def _snapshot(run, suffix, data):
    from collect import snapshot
    return snapshot(run, 'announcement_tracking', suffix, data)


def _iso(value):
    if not isinstance(value, str):
        return None
    try:
        return dt(value)
    except ValueError:
        return None


def _normalize_item(item, category, round_name, round_at):
    title = item.get('title')
    official_date = item.get('official_date')
    official_url = item.get('official_url')
    company = _company_name(item)
    if not (isinstance(title, str) and title.strip()
            and isinstance(official_date, str) and official_date.strip()
            and isinstance(official_url, str) and official_url.strip()
            and company):
        return None
    try:
        date.fromisoformat(official_date[:10])
    except ValueError:
        return None
    document_id = (item.get('document_id') or item.get('official_announcement_no')
                   or item.get('announcement_id'))
    if not isinstance(document_id, str) or not document_id.strip():
        document_id = None
    return {
        'company': company,
        'company_id': None,
        'title': title.strip(),
        'category': category,
        'market': item.get('market') if isinstance(item.get('market'), str) else None,
        'official_date': official_date[:10],
        'document_id': document_id,
        'official_url': official_url.strip(),
        'local_path': item.get('local_path') if isinstance(item.get('local_path'), str) else None,
        'material_reason': item.get('material_reason') if isinstance(item.get('material_reason'), str) else None,
        'round': round_name,
        'round_at': round_at.isoformat() if round_at else None,
    }


def _scope_names(run):
    scope = read(Path(run) / 'originals/watchlist.json', {}) or {}
    mapping = {}
    for company in scope.get('companies', []) if isinstance(scope, dict) else []:
        if not isinstance(company, dict) or not isinstance(company.get('company_id'), str):
            continue
        names = {company.get('company_id')}
        for field in ('name', 'display_name'):
            if isinstance(company.get(field), str) and company[field].strip():
                names.add(company[field].strip())
        for alias in company.get('identifiers', []) or []:
            if isinstance(alias, str) and alias.strip():
                names.add(alias.strip())
        mapping[company['company_id']] = names
    return mapping


def import_records(run):
    """Read and snapshot tracking records no later than the run cutoff."""
    run, meta = context(run)
    cutoff = dt(meta['cutoff'])
    names_by_company = _scope_names(run)
    reverse_names = {}
    for cid, names in names_by_company.items():
        for name in names:
            reverse_names.setdefault(name, cid)
    sources, items, warnings, seen = [], [], [], set()
    for directory in _round_dirs(TRACKING_ROOT):
        task_path = directory / 'task.json'
        state_path = directory / 'state.json'
        try:
            task_bytes = task_path.read_bytes()
            state_bytes = state_path.read_bytes()
            task = json.loads(task_bytes)
            state = json.loads(state_bytes)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            warnings.append(f'{directory.name} 记录缺失或损坏：{type(exc).__name__}')
            continue
        if not isinstance(task, dict) or not isinstance(state, dict):
            warnings.append(f'{directory.name} task.json/state.json 须为对象')
            continue
        checked_at = _iso(state.get('checked_at') or task.get('checked_at')
                          or task.get('fixed_cutoff') or task.get('run_at'))
        if checked_at is None:
            warnings.append(f'{directory.name} 缺少有效核查时间')
            continue
        if checked_at > cutoff:
            continue
        task_snapshot = _snapshot(run, '.task.json', task_bytes)
        state_snapshot = _snapshot(run, '.state.json', state_bytes)
        source = {
            'round': directory.name,
            'checked_at': checked_at.isoformat(),
            'task': task_snapshot,
            'state': state_snapshot,
        }
        source_items = []
        for row in _subrounds(task):
            round_at = _iso(row.get('run_at') or row.get('checked_at')) or checked_at
            if round_at > cutoff:
                continue
            for field, category in CATEGORIES:
                rows = row.get(field)
                if not isinstance(rows, list):
                    continue
                for raw in rows:
                    if not isinstance(raw, dict):
                        continue
                    item = _normalize_item(raw, category, directory.name, round_at)
                    if item is None:
                        warnings.append(f'{directory.name} 存在缺字段公告条目，已跳过')
                        continue
                    key = ((item['company'], item['document_id']) if item['document_id']
                           else (item['company'], item['official_date'], item['title'],
                                 item['local_path'] or item['official_url']))
                    if key in seen:
                        continue
                    seen.add(key)
                    item['company_id'] = reverse_names.get(item['company'])
                    source_items.append(item)
                    items.append(item)
        source['item_rounds'] = sorted({item['round'] for item in source_items})
        sources.append({
            'round': source['round'],
            'checked_at': source['checked_at'],
            'task': task_snapshot,
            'state': state_snapshot,
            'task_doc': task,
            'state_doc': state,
        })
    sources.sort(key=lambda row: row['checked_at'], reverse=True)
    coverage = {}
    if sources:
        latest = sources[0]
        watermarks = latest['state_doc'].get('watermarks')
        if isinstance(watermarks, dict):
            for name, row in watermarks.items():
                if not isinstance(name, str) or not isinstance(row, dict):
                    continue
                coverage[name] = {
                    'round': latest['round'],
                    'checked_until': row.get('checked_until'),
                    'window_start': row.get('window_start'),
                    'new_material_count': row.get('new_material_count'),
                    'latest_seen': row.get('latest_seen'),
                    'source_entry': row.get('source_entry'),
                    'evidence': row.get('evidence'),
                }
    dataset = {
        'schema': 'watchlist-announcement-tracking.v1',
        'imported_at': now(),
        'cutoff': cutoff.isoformat(),
        'sources': [{k: row[k] for k in ('round', 'checked_at', 'task', 'state')}
                    for row in sources],
        'coverage': coverage,
        'items': items,
        'warnings': warnings,
    }
    write(run / EVIDENCE, dataset)
    dataset['_sources'] = sources
    return dataset


def _names_for(target, run):
    names = {target.get('company_name')} if target.get('company_name') else set()
    names.update(_scope_names(run).get(target.get('company_id'), set()))
    names.discard(None)
    return names


def _within(item, query_window):
    start = query_window.get('window_start_date')
    end = query_window.get('window_end_date')
    day = item.get('official_date')
    if not (start and end and day):
        return False
    return start <= day <= end


def _dedupe_pages(pages):
    out, seen = [], set()
    for page in pages:
        path = page.get('path')
        if path in seen:
            continue
        seen.add(path)
        out.append(page)
    return out


def _snapshot_json(run, cid, suffix, value):
    data = json.dumps(value, ensure_ascii=False, indent=2).encode('utf-8')
    return _snapshot(run, suffix, data)


def _attempt_for(run, dataset, target):
    names = _names_for(target, run)
    coverage = None
    coverage_name = None
    for name in sorted(names):
        if name in dataset['coverage']:
            coverage, coverage_name = dataset['coverage'][name], name
            break
    query_window = target['query_window']
    sources = dataset.get('_sources', [])
    relevant_rounds = set()
    records = []
    if coverage is not None:
        relevant_rounds.add(coverage.get('round'))
    source_by_round = {source['round']: source for source in sources}
    for item in dataset['items']:
        if item.get('company') not in names or not _within(item, query_window):
            continue
        round_name = item.get('round')
        relevant_rounds.add(round_name)
        official_date = item.get('official_date')
        title = item.get('title')
        url = item.get('official_url')
        if not (title and official_date and url):
            continue
        document_id = item.get('document_id')
        if not document_id:
            digest = hashlib.sha256(f'{title}|{official_date}|{url}'.encode()).hexdigest()[:16]
            document_id = 'LOCAL-TRACK-' + digest
        records.append({
            'company_id': target['company_id'],
            'market': target.get('market') or item.get('market') or 'UNKNOWN',
            'ticker': target.get('ticker') or 'UNKNOWN',
            'title': title,
            'official_date': official_date,
            'official_url': url,
            'source_interface': f'公告跟踪 records/reviews/{round_name}',
            'query_window': query_window,
            'provider': target['provider'],
            'announcement_id': document_id,
            'document_id': item.get('document_id'),
            'category': item.get('category'),
            'material_reason': item.get('material_reason'),
            'local_path': item.get('local_path'),
            'round': round_name,
            'round_at': item.get('round_at'),
        })
    # Preserve deterministic ordering and drop duplicate official records.
    unique, seen = [], set()
    for record in sorted(records, key=lambda row: (
            row['official_date'], row['announcement_id'], row['title']), reverse=True):
        key = (record['announcement_id'], record['official_date'], record['title'])
        if key in seen:
            continue
        seen.add(key)
        unique.append(record)
    records = unique
    pages = []
    for round_name in sorted(relevant_rounds):
        source = source_by_round.get(round_name)
        if not source:
            continue
        for kind in ('task', 'state'):
            snapshot = source[kind]
            pages.append({'path': snapshot['path'], 'sha256': snapshot['sha256'],
                          'bytes': snapshot.get('bytes'), 'round': round_name, 'source': kind})
    pages = _dedupe_pages(pages)
    if not sources:
        status, error_type, error = 'failed', 'TrackingMissing', '未找到公告跟踪记录'
    elif coverage is None:
        status = 'failed'
        error_type = 'TrackingWatermarkMissing'
        error = f'公告跟踪缺少主体水位：{target.get("company_name") or target["company_id"]}'
    else:
        try:
            checked_until = dt(coverage.get('checked_until') or '')
            window_start = dt(query_window['start'])
        except (TypeError, ValueError):
            checked_until = None
            window_start = None
        if checked_until is None:
            status, error_type, error = 'failed', 'TrackingWatermarkInvalid', '公告跟踪水位时间无效'
        elif (window_start is not None and checked_until < window_start
              or checked_until < dt(dataset['cutoff']) - timedelta(hours=12)):
            status, error_type, error = 'failed', 'TrackingWatermarkStale', '公告跟踪水位早于本轮窗口或超过 12 小时未更新'
        elif not records:
            # Watermark is valid, fresh and the tracking record is complete, so
            # zero in-window items is normal coverage rather than a gap.
            status, error_type, error = 'empty', None, None
        else:
            status, error_type, error = 'returned', None, None
    parsed_body = {'status': status, 'records': records if status == 'returned' else [],
                   'query_window': query_window,
                   'evidence': EVIDENCE, 'coverage_name': coverage_name,
                   'coverage': coverage}
    parsed = _snapshot_json(run, target['company_id'], '.parsed.json', parsed_body)
    attempt = {
        'started_at': now(),
        'completed_at': now(),
        'elapsed_seconds': 0,
        'success': status != 'failed',
        'complete': True,
        'status': status,
        'diagnostics': ([{'code': error_type, 'message': error}]
                        if status == 'failed' else
                        [{'code': 'tracking_' + status}]),
        'records': records if status == 'returned' else [],
        'record_count': len(records) if status == 'returned' else 0,
        'raw_row_count': len(records) if status == 'returned' else 0,
        'raw_pages': pages,
        'parsed': parsed,
        'request_attempts': [],
        'request': {'data_source': 'announcement_tracking',
                    'evidence_file': EVIDENCE},
        'query_window': query_window,
    }
    if error_type:
        attempt['error_type'] = error_type
        attempt['error'] = error
    return attempt


def official_announcements(run, retry_failed=False):
    """Populate official_announcements.json from announcement tracking records."""
    from official import plan as official_plan
    run, _ = context(run)
    registry_plan = official_plan(run)
    if not registry_plan['registry_loaded']:
        return read(run / OUTPUT, [])
    dataset = import_records(run)
    dest = run / OUTPUT
    output = read(dest, [])
    if not isinstance(output, list):
        raise ValueError('官方公告查询输出须为数组')
    index = {(row.get('company_id'), row.get('key')): row for row in output
             if isinstance(row, dict)}
    pending = []
    for target in registry_plan['targets']:
        existing = index.get((target['company_id'], target['key']))
        if existing and existing.get('complete', True):
            if not (retry_failed and existing.get('success') is not True):
                continue
        pending.append(target)
    for target in pending:
        attempt = _attempt_for(run, dataset, target)
        row = index.get((target['company_id'], target['key']))
        if row is None:
            row = {
                'company_id': target['company_id'],
                'company_name': target['company_name'],
                'key': target['key'],
                'provider': target['provider'],
                'market': target['market'],
                'ticker': target['ticker'],
                'security_key': target['security_key'],
                'identity': target['identity'],
                'interface': '公告跟踪 records/reviews/announcement-track-*',
                'query_window': target['query_window'],
                'attempts': [],
                'success': False,
                'complete': False,
                'data_source': 'announcement_tracking',
            }
            output.append(row)
            index[(target['company_id'], target['key'])] = row
        else:
            row.update(company_name=target['company_name'], provider=target['provider'],
                       market=target['market'], ticker=target['ticker'],
                       security_key=target['security_key'], identity=target['identity'],
                       interface='公告跟踪 records/reviews/announcement-track-*',
                       query_window=target['query_window'],
                       data_source='announcement_tracking')
        row['attempts'].append(attempt)
        row.update(success=attempt['success'], complete=True, status=attempt['status'],
                   record_count=attempt['record_count'],
                   raw_row_count=attempt['raw_row_count'],
                   diagnostic_codes=[d.get('code') for d in attempt['diagnostics']],
                   latest_attempt_at=attempt['completed_at'])
        if attempt['status'] == 'empty':
            # Valid watermark + complete tracking + zero in-window items is
            # normal coverage, not a gap.
            row.pop('gap', None)
            row.pop('error_type', None)
            row.pop('error', None)
        elif attempt['status'] == 'failed':
            row['gap'] = '公告跟踪消费失败：' + str(attempt.get('error_type') or 'unknown')
            row['error_type'] = attempt.get('error_type')
            row['error'] = attempt.get('error')
        else:
            row.pop('gap', None)
            row.pop('error_type', None)
            row.pop('error', None)
        write(dest, output)
    if not dest.exists():
        write(dest, output)
    return output
