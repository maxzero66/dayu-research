"""Structured official announcement checks for watchlist news.

The registry is a tracked, reviewable mapping from exchange security keys to
provider identifiers. Every HTTP response and parsed evidence file is written
to this run's originals with a content hash; existing attempts are never
rewritten and a rerun reuses completed rows unless --retry-failed is requested.
"""
import html
import json
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests

from common import context, dt, now, read, write

from collect import snapshot as save_original
from src.research_tools import cninfo as cninfo_diag
from src.research_tools import disclosures


LOCAL_ZONE = ZoneInfo('Asia/Shanghai')
REGISTRY_NAME = 'official_sources.json'
OUTPUT = 'workpapers/official_announcements.json'
PROVIDERS = ('cninfo', 'hkex', 'sse_fund', 'sse_stock', 'szse_fund')
HTTP_TIMEOUT_SECONDS = 25
HTTP_ATTEMPTS = 3
HTTP_BACKOFF_SECONDS = 1.0
POLITE_DELAY_SECONDS = 0.5
PAGE_DELAY_SECONDS = 0.3
MAX_PAGES = 5
CNINFO_PAGE_SIZE = 30
FUND_PAGE_SIZE = 50
DESKTOP_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              'Chrome/120.0 Safari/537.36')
CNINFO_HEADERS = {
    'User-Agent': DESKTOP_UA,
    'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
    'Referer': 'https://www.cninfo.com.cn/new/disclosure/stock',
    'Origin': 'https://www.cninfo.com.cn',
    'X-Requested-With': 'XMLHttpRequest',
}
HKEX_HEADERS = {
    'User-Agent': DESKTOP_UA,
    'Referer': 'https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=zh',
}
SSE_HEADERS = {
    'User-Agent': DESKTOP_UA,
    'Referer': 'https://www.sse.com.cn/disclosure/fund/announcement/',
}
SZSE_HEADERS = {
    'User-Agent': DESKTOP_UA,
    'Content-Type': 'application/json',
    'Referer': 'https://www.szse.cn/disclosure/fund/notice/index.html',
    'X-Requested-With': 'XMLHttpRequest',
}
HKEX_DEFAULT_CATEGORY = {'t1code': '-2', 't2Gcode': '-2', 't2code': '-2'}
CNINFO_FATAL = {
    'stock_code_mismatch_or_missing', 'org_id_mismatch_or_missing',
    'announcement_id_missing_or_invalid', 'attachment_url_missing',
}
CNINFO_INCOMPLETE = {
    'terminal_page_not_supplied', 'total_row_count_mismatch', 'nonterminal_short_page',
    'rows_exceed_page_size', 'duplicate_page_number', 'pages_not_contiguous_from_one',
    'total_changed_between_pages', 'response_after_terminal_page', 'zero_total_conflict',
}
INTERFACE = {
    'cninfo': 'CNINFO hisAnnouncement/query (https://www.cninfo.com.cn/new/hisAnnouncement/query)',
    'hkex': 'HKEX titleSearchServlet (https://www1.hkexnews.hk/search/titleSearchServlet.do)',
    'sse_fund': 'SSE commonQuery COMMON_SSE_PL_JJXX_ETFGG_L (https://query.sse.com.cn/commonQuery.do)',
    'sse_stock': 'SSE queryCompanyBulletin (https://query.sse.com.cn/security/stock/queryCompanyBulletin.do)',
    'szse_fund': 'SZSE annList fundinfoNotice_disc (https://www.szse.cn/api/disc/announcement/annList)',
}


def _error(message):
    raise ValueError(message)


def _is_nonempty_text(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _validate_spec(raw, label):
    if not isinstance(raw, dict):
        _error(f'{label} 必须为对象')
    provider = raw.get('provider')
    if provider not in PROVIDERS:
        _error(f'{label} provider 未知：{provider!r}')
    spec = dict(raw)
    if provider == 'cninfo':
        if not isinstance(spec.get('stock_code'), str) or not re.fullmatch(r'[0-9]{6}', spec['stock_code']):
            _error(f'{label} stock_code 必须为六位数字')
        for field in ('org_id', 'column', 'plate'):
            if not isinstance(spec.get(field), str) or not re.fullmatch(r'[A-Za-z0-9_-]+', spec[field]):
                _error(f'{label} {field} 非法')
    elif provider == 'hkex':
        if not isinstance(spec.get('stock_id'), str) or not re.fullmatch(r'[0-9]+', spec['stock_id']):
            _error(f'{label} stock_id 必须为数字字符串')
        language = spec.setdefault('language', 'ZH')
        if language not in ('ZH', 'EN'):
            _error(f'{label} language 仅支持 ZH 或 EN')
        for field, default in (('search_type', '0'), ('document_type', '-1')):
            value = spec.setdefault(field, default)
            if not isinstance(value, str):
                _error(f'{label} {field} 必须为字符串')
        if type(spec.setdefault('row_range', 500)) is not int or not 1 <= spec['row_range'] <= 500:
            _error(f'{label} row_range 须在 1—500')
        category = spec.setdefault('category', dict(HKEX_DEFAULT_CATEGORY))
        if not isinstance(category, dict) or set(category) != set(HKEX_DEFAULT_CATEGORY) or any(
                not isinstance(v, str) for v in category.values()):
            _error(f'{label} category 须显式提供 t1code/t2Gcode/t2code 字符串')
    elif provider == 'sse_fund':
        if not isinstance(spec.get('security_code'), str) or not re.fullmatch(r'[0-9]{6}', spec['security_code']):
            _error(f'{label} security_code 必须为六位数字')
        if not isinstance(spec.get('sql_id'), str) or not re.fullmatch(r'[A-Za-z0-9_]+', spec['sql_id']):
            _error(f'{label} sql_id 非法')
    elif provider == 'sse_stock':
        if not isinstance(spec.get('security_code'), str) or not re.fullmatch(r'[0-9]{6}', spec['security_code']):
            _error(f'{label} security_code 必须为六位数字')
        security_type = spec.setdefault('security_type', '0101')
        if not isinstance(security_type, str) or not re.fullmatch(r'[0-9,]+', security_type):
            _error(f'{label} security_type 非法')
        for field, default in (('report_type2', 'LSGG'), ('report_type', 'ALL')):
            value = spec.setdefault(field, default)
            if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_]+', value):
                _error(f'{label} {field} 非法')
    else:  # szse_fund
        if not isinstance(spec.get('stock'), str) or not re.fullmatch(r'[0-9]{6}', spec['stock']):
            _error(f'{label} stock 必须为六位数字')
        if not isinstance(spec.get('channel_code'), str) or not re.fullmatch(r'[A-Za-z0-9_]+', spec['channel_code']):
            _error(f'{label} channel_code 非法')
    return spec


def load_registry(path):
    doc = read(path)
    if not isinstance(doc, dict) or doc.get('version') != 1:
        _error('官方公告配置须为 version=1 对象')
    companies = doc.get('companies')
    if not isinstance(companies, dict):
        _error('官方公告配置缺少 companies 对象')
    normalized = {}
    for key, raw in companies.items():
        if not isinstance(key, str) or not re.fullmatch(r'[A-Z]{2}:[A-Za-z0-9._-]+', key):
            _error(f'官方公告证券键非法：{key!r}')
        normalized[key] = _validate_spec(raw, f'official_sources.companies[{key}]')
    gaps = doc.get('gaps', {})
    if not isinstance(gaps, dict) or any(
            not isinstance(k, str) or not re.fullmatch(r'[A-Z]{2}:[A-Za-z0-9._-]+', k)
            or not _is_nonempty_text(v) for k, v in gaps.items()):
        _error('官方公告配置 gaps 须将证券键映射到非空缺口说明')
    notes = doc.get('notes', [])
    if not isinstance(notes, list) or any(not isinstance(x, str) or not x.strip() for x in notes):
        _error('官方公告配置 notes 须为字符串列表')
    return {'version': 1, 'companies': normalized, 'gaps': dict(gaps), 'notes': list(notes)}


def _security_key(security):
    market = security.get('market')
    ticker = security.get('ticker')
    if not isinstance(market, str) or not isinstance(ticker, str):
        _error('自选证券缺少 market/ticker')
    return f'{market.upper()}:{ticker}'


def _target_key(provider, spec):
    if provider == 'cninfo':
        return 'cninfo-' + spec['stock_code']
    if provider == 'hkex':
        return 'hkex-' + spec['stock_id']
    if provider == 'sse_fund':
        return 'sse_fund-' + spec['security_code']
    if provider == 'sse_stock':
        return 'sse_stock-' + spec['security_code']
    return 'szse_fund-' + spec['stock']


def _identity(provider, spec):
    if provider == 'cninfo':
        return {k: spec[k] for k in ('stock_code', 'org_id', 'column', 'plate')}
    if provider == 'hkex':
        return {'stock_id': spec['stock_id'], 'language': spec.get('language', 'ZH')}
    if provider == 'sse_fund':
        return {'security_code': spec['security_code'], 'sql_id': spec['sql_id']}
    if provider == 'sse_stock':
        return {k: spec[k] for k in ('security_code', 'security_type', 'report_type2', 'report_type')}
    return {'stock': spec['stock'], 'channel_code': spec['channel_code']}


def _query_window(window, meta):
    start = dt(window['start']).astimezone(LOCAL_ZONE)
    cutoff = dt(meta.get('cutoff', window['end'])).astimezone(LOCAL_ZONE)
    if cutoff < start:
        _error('查询窗口截止早于开始')
    return {
        'start': start.isoformat(), 'cutoff': cutoff.isoformat(),
        'local_timezone': 'Asia/Shanghai',
        'query_start_date': (start.date() - timedelta(days=1)).isoformat(),
        'query_end_date': (cutoff.date() + timedelta(days=1)).isoformat(),
        'window_start_date': start.date().isoformat(),
        'window_end_date': cutoff.date().isoformat(),
    }


def plan(run):
    """Build the structural target plan from frozen run snapshots; no network."""
    run = Path(run)
    meta = read(run / 'run.json', {}) or {}
    registry_path = run / 'workpapers' / REGISTRY_NAME
    if not registry_path.is_file():
        return {'registry_loaded': False, 'active': False, 'targets': [],
                'by_company': {}, 'gap_notes': {}}
    registry = load_registry(registry_path)
    seeds = read(run / 'workpapers/sources.json', {}) or {}
    scope = read(run / 'originals/watchlist.json', {}) or {}
    companies = {c['company_id']: c for c in scope.get('companies', [])
                 if isinstance(c, dict) and isinstance(c.get('company_id'), str)}
    windows = meta.get('windows', {})
    by_company, gap_notes, targets = {}, {}, []
    for cid, window in windows.items():
        company = companies.get(cid, {})
        name = company.get('display_name') or company.get('name') or cid
        seed = seeds.get(cid) or {}
        override = seed.get('official_announcements') if isinstance(seed, dict) else None
        selected = []
        if override is not None:
            if not isinstance(override, list):
                _error(f'sources[{cid}].official_announcements 须为数组')
            preferred = {'cninfo': ('SH', 'SZ'), 'hkex': ('HK',),
                         'sse_fund': ('SH',), 'sse_stock': ('SH',), 'szse_fund': ('SZ',)}
            for index, raw in enumerate(override):
                spec = _validate_spec(raw, f'sources[{cid}].official_announcements[{index}]')
                security_key = None
                for security in company.get('securities', []) or []:
                    if isinstance(security, dict) and security.get('market', '').upper() in preferred[spec['provider']]:
                        security_key = _security_key(security)
                        break
                selected.append((security_key, spec))
        else:
            for security in company.get('securities', []) or []:
                if not isinstance(security, dict):
                    continue
                security_key = _security_key(security)
                if security_key in registry['companies']:
                    selected.append((security_key, registry['companies'][security_key]))
                elif security_key in registry['gaps']:
                    note = registry['gaps'][security_key]
                    if note not in gap_notes.setdefault(cid, []):
                        gap_notes[cid].append(note)
        qwindow = _query_window(window, meta)
        seen_keys = set()
        for security_key, spec in selected:
            provider = spec['provider']
            key = _target_key(provider, spec)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            parts = security_key.split(':', 1) if security_key else ['', '']
            target = {
                'company_id': cid, 'company_name': name, 'key': key,
                'provider': provider, 'market': parts[0] if security_key else None,
                'ticker': parts[1] if security_key else None,
                'security_key': security_key, 'identity': _identity(provider, spec),
                'spec': spec, 'query_window': qwindow,
                'interface': INTERFACE[provider],
            }
            targets.append(target)
            by_company.setdefault(cid, []).append(target)
    active = bool(targets) or bool(gap_notes)
    return {'registry_loaded': True, 'active': active, 'targets': targets,
            'by_company': by_company, 'gap_notes': gap_notes}


def _clean_title(value):
    if not isinstance(value, str):
        return ''
    text = re.sub(r'(?i)<br\s*/?>', ' ', value)
    text = re.sub(r'<[^>]+>', '', text)
    return html.unescape(text).strip()


def _parse_cninfo_time(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        raw = value.strip()
        if raw.isdigit():
            value = int(raw)
        else:
            try:
                parsed = datetime.fromisoformat(raw.replace('Z', '+00:00'))
                return parsed.replace(tzinfo=LOCAL_ZONE) if parsed.tzinfo is None else parsed.astimezone(LOCAL_ZONE)
            except ValueError:
                return None
    if isinstance(value, (int, float)):
        stamp = float(value)
        if abs(stamp) > 100000000000:
            stamp /= 1000.0
        try:
            return datetime.fromtimestamp(stamp, tz=timezone.utc).astimezone(LOCAL_ZONE)
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _parse_local_time(value, fmt):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.strptime(value.strip(), fmt)
    except ValueError:
        return None
    return parsed.replace(tzinfo=LOCAL_ZONE)


def _parse_date(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value.strip()):
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _snapshot_bytes(run, cid, suffix, data):
    return save_original(run, cid, suffix, data)


def _snapshot_json(run, cid, suffix, value):
    return save_original(run, cid, suffix,
                         json.dumps(value, ensure_ascii=False, indent=2).encode('utf-8'))


def _default_transport(method, url, *, headers, params=None, data=None,
                       json_body=None, timeout=HTTP_TIMEOUT_SECONDS):
    return requests.request(method, url, headers=headers, params=params, data=data,
                            json=json_body, timeout=timeout)


def _response_bytes(response):
    content = getattr(response, 'content', None)
    if isinstance(content, (bytes, bytearray)):
        return bytes(content)
    if isinstance(content, str):
        return content.encode('utf-8')
    text = getattr(response, 'text', None)
    if isinstance(text, str):
        return text.encode('utf-8')
    return b''


def _request_page(run, target, page_num, request_spec, transport, sleep,
                  attempts, backoff_seconds):
    """Request one page with bounded exponential backoff; keep every response."""
    method = request_spec['method']
    url = request_spec['url']
    headers = request_spec.get('headers', {})
    params = request_spec.get('params')
    data = request_spec.get('data')
    json_body = request_spec.get('json_body')
    request_attempts, raw_pages = [], []
    for index in range(attempts):
        record = {'attempt': index + 1, 'started_at': now(), 'method': method,
                  'url': url, 'page_num': page_num, 'success': False}
        tick = time.monotonic()
        try:
            response = transport(method, url, headers=headers, params=params,
                                 data=data, json_body=json_body,
                                 timeout=HTTP_TIMEOUT_SECONDS)
        except (requests.RequestException, TimeoutError, OSError) as exc:
            timed_out = isinstance(exc, (requests.Timeout, TimeoutError))
            record.update(completed_at=now(), error_type=type(exc).__name__,
                          timed_out=timed_out, elapsed_seconds=round(time.monotonic() - tick, 6))
            request_attempts.append(record)
            if index + 1 < attempts:
                sleep(backoff_seconds * (2 ** index))
                continue
            return {'ok': False, 'payload': None, 'status_code': None,
                    'request_attempts': request_attempts, 'raw_pages': raw_pages,
                    'error_type': record['error_type'], 'timed_out': timed_out,
                    'error': str(exc)[:300]}
        status = getattr(response, 'status_code', None)
        content = _response_bytes(response)
        record.update(completed_at=now(), http_status=status,
                      elapsed_seconds=round(time.monotonic() - tick, 6))
        if content:
            snap = _snapshot_bytes(run, target['company_id'], '.response', content)
            raw = {'page_num': page_num, **snap, 'http_status': status, 'url': url}
            raw_pages.append(raw)
            record['raw_path'] = snap['path']
            record['raw_sha256'] = snap['sha256']
        if not isinstance(status, int):
            record['error_type'] = 'InvalidResponse'
            request_attempts.append(record)
            if index + 1 < attempts:
                sleep(backoff_seconds * (2 ** index))
                continue
            return {'ok': False, 'payload': None, 'status_code': None,
                    'request_attempts': request_attempts, 'raw_pages': raw_pages,
                    'error_type': 'InvalidResponse', 'timed_out': False,
                    'error': 'HTTP response missing status_code'}
        if 200 <= status < 300:
            record['success'] = True
            request_attempts.append(record)
            try:
                payload = json.loads(content.decode('utf-8-sig')) if content else None
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                return {'ok': False, 'payload': None, 'status_code': status,
                        'request_attempts': request_attempts, 'raw_pages': raw_pages,
                        'error_type': 'JSONDecodeError', 'timed_out': False,
                        'error': str(exc)[:300]}
            return {'ok': True, 'payload': payload, 'status_code': status,
                    'request_attempts': request_attempts, 'raw_pages': raw_pages,
                    'error_type': None, 'timed_out': False, 'error': None}
        record['error_type'] = 'HTTPError'
        request_attempts.append(record)
        if (status == 429 or status >= 500) and index + 1 < attempts:
            sleep(backoff_seconds * (2 ** index))
            continue
        return {'ok': False, 'payload': None, 'status_code': status,
                'request_attempts': request_attempts, 'raw_pages': raw_pages,
                'error_type': 'HTTPError', 'timed_out': False,
                'error': f'HTTP {status}'}
    return {'ok': False, 'payload': None, 'status_code': None,
            'request_attempts': request_attempts, 'raw_pages': raw_pages,
            'error_type': 'RequestError', 'timed_out': False, 'error': 'request attempts exhausted'}


def _base_record(target, *, native_id, title_raw, title, official_date,
                 published_at, date_precision, official_url, attachment_url, raw):
    return {
        'company_id': target['company_id'], 'company_name': target['company_name'],
        'market': target['market'], 'ticker': target['ticker'],
        'provider': target['provider'], 'security_key': target['security_key'],
        'source_interface': target['interface'], 'query_window': target['query_window'],
        'announcement_id': native_id, 'title_raw': title_raw, 'title': title,
        'official_date': official_date, 'published_at': published_at,
        'date_precision': date_precision, 'official_url': official_url,
        'attachment_url': attachment_url, 'raw': raw,
    }


def _in_timestamp_window(value, qwindow):
    start = dt(qwindow['start'])
    cutoff = dt(qwindow['cutoff'])
    return start <= value <= cutoff


def _in_day_window(day, qwindow):
    return (date.fromisoformat(qwindow['window_start_date'])
            <= day <= date.fromisoformat(qwindow['window_end_date']))


def _parsed_envelope(target, *, status, diagnostics, records, raw_row_count,
                     request_metadata, raw_pages, extra=None):
    envelope = {
        'schema': 'watchlist_news_official_announcements.v1',
        'company_id': target['company_id'], 'company_name': target['company_name'],
        'market': target['market'], 'ticker': target['ticker'],
        'provider': target['provider'], 'security_key': target['security_key'],
        'interface': target['interface'], 'query_window': target['query_window'],
        'request': request_metadata, 'status': status,
        'diagnostics': diagnostics, 'raw_row_count': raw_row_count,
        'window_record_count': len(records), 'records': records,
        'raw_responses': [{'page_num': p.get('page_num'), 'path': p.get('path'),
                           'sha256': p.get('sha256'), 'http_status': p.get('http_status')}
                          for p in raw_pages],
        'limitations': [
            '查询范围与日期由本任务窗口派生；原始响应与解析记录均需人工回核。',
            '接口空结果不等于公司无公告；窗口外公告已按公布时间或官方日期过滤。',
        ],
    }
    if extra:
        envelope.update(extra)
    return envelope


def _finish(target, *, status, diagnostics, records, raw_row_count, request_metadata,
            raw_pages, request_attempts, parsed_evidence, error_type=None,
            error=None, timed_out=False):
    success = status in ('returned', 'empty')
    result = {
        'status': status, 'success': success, 'complete': True,
        'diagnostics': diagnostics, 'records': records,
        'raw_row_count': raw_row_count, 'raw_pages': raw_pages,
        'request_attempts': request_attempts, 'request': request_metadata,
        'parsed_evidence': parsed_evidence,
    }
    if error_type:
        result['error_type'] = error_type
    if error:
        result['error'] = error
    if timed_out:
        result['timed_out'] = True
    return result


def _query_cninfo(run, target, transport, sleep, attempts, backoff_seconds, max_pages):
    qwindow = target['query_window']
    spec = target['spec']
    page_size = CNINFO_PAGE_SIZE
    base = disclosures.cninfo_target(
        name=target['company_name'], stock_code=spec['stock_code'], org_id=spec['org_id'],
        column=spec['column'], plate=spec['plate'], start_date=qwindow['query_start_date'],
        end_date=qwindow['query_end_date'], page_num=1, page_size=page_size)
    query = {k: v for k, v in base['data'].items() if k not in ('pageNum', 'pageSize')}
    payloads, raw_pages, request_attempts, requests_meta = [], [], [], []
    page, truncated, failure = 1, False, None
    while True:
        req = disclosures.cninfo_target(
            name=target['company_name'], stock_code=spec['stock_code'], org_id=spec['org_id'],
            column=spec['column'], plate=spec['plate'], start_date=qwindow['query_start_date'],
            end_date=qwindow['query_end_date'], page_num=page, page_size=page_size)
        request_spec = {'method': req['method'], 'url': req['url'],
                        'headers': dict(CNINFO_HEADERS), 'data': req['data']}
        requests_meta.append({'page_num': page, 'method': req['method'], 'url': req['url'],
                              'data': req['data']})
        res = _request_page(run, target, page, request_spec, transport, sleep,
                            attempts, backoff_seconds)
        request_attempts.extend(res['request_attempts'])
        raw_pages.extend(res['raw_pages'])
        if not res['ok']:
            failure = res
            break
        payload = res['payload']
        if not isinstance(payload, dict):
            failure = {'error_type': 'ResponseValidationError',
                       'error': 'CNINFO response must be an object', 'timed_out': False}
            break
        payloads.append({'page_num': page, 'payload': payload})
        rows = payload.get('announcements') or []
        has_more = payload.get('hasMore') is True
        if not has_more or not rows:
            break
        if page >= max_pages:
            truncated = True
            break
        page += 1
        sleep(PAGE_DELAY_SECONDS)
    diagnostics = []
    raw_rows = []
    if payloads:
        diagnosed = cninfo_diag.diagnose_pages(query, page_size, payloads)
        diagnostics = list(diagnosed['diagnostics'])
        raw_rows = [row['raw'] for row in diagnosed['records']]
    if truncated:
        diagnostics.append({'code': 'pagination_truncated', 'pages_read': len(payloads),
                            'max_pages': max_pages})
    if failure:
        diagnostics.append({'code': 'pagination_request_failed',
                            'error_type': failure.get('error_type')})
    fatal = any(d['code'] in CNINFO_FATAL for d in diagnostics)
    incomplete = any(d['code'] in CNINFO_INCOMPLETE for d in diagnostics)
    records, time_errors, excluded, boundary = [], [], 0, []
    for row in raw_rows:
        if not isinstance(row, dict):
            diagnostics.append({'code': 'invalid_row_type'})
            continue
        title_raw = row.get('announcementTitle')
        title = _clean_title(title_raw)
        aid = row.get('announcementId')
        adjunct = row.get('adjunctUrl')
        if not _is_nonempty_text(title):
            diagnostics.append({'code': 'missing_title', 'announcement_id': aid})
            fatal = True
        official_url = (urljoin('https://static.cninfo.com.cn/', str(adjunct).lstrip('/'))
                        if isinstance(adjunct, str) and adjunct.strip() else None)
        if official_url:
            try:
                official_url = disclosures_url_check(official_url)
            except ValueError:
                fatal = True
                diagnostics.append({'code': 'invalid_attachment_url', 'announcement_id': aid,
                                    'raw': adjunct})
        published = _parse_cninfo_time(row.get('announcementTime'))
        if published is None:
            time_errors.append(aid)
            diagnostics.append({'code': 'unparsed_publication_time', 'announcement_id': aid,
                                'raw': row.get('announcementTime')})
            continue
        day_only = (published.hour, published.minute, published.second,
                    published.microsecond) == (0, 0, 0, 0)
        if day_only:
            official_day = published.date()
            if not _in_day_window(official_day, qwindow):
                excluded += 1
                continue
            if official_day in (date.fromisoformat(qwindow['window_start_date']),
                                date.fromisoformat(qwindow['window_end_date'])):
                boundary.append(aid)
            records.append(_base_record(
                target, native_id=aid, title_raw=title_raw, title=title,
                official_date=official_day.isoformat(), published_at=None,
                date_precision='day', official_url=official_url,
                attachment_url=official_url, raw=row))
        else:
            if not _in_timestamp_window(published, qwindow):
                excluded += 1
                continue
            records.append(_base_record(
                target, native_id=aid, title_raw=title_raw, title=title,
                official_date=published.date().isoformat(), published_at=published.isoformat(),
                date_precision='timestamp', official_url=official_url,
                attachment_url=official_url, raw=row))
    if boundary:
        diagnostics.append({'code': 'day_precision_at_window_boundary',
                            'announcement_ids': boundary})
    if time_errors:
        fatal = True
        diagnostics.append({'code': 'time_field_unparsed', 'count': len(time_errors)})
    if raw_rows and not records and not excluded:
        diagnostics.append({'code': 'no_parsed_window_rows'})
    if raw_rows and excluded and not records:
        diagnostics.append({'code': 'rows_outside_window', 'excluded': excluded})
    if failure or fatal:
        status = 'failed'
    elif truncated or incomplete:
        status = 'truncated'
    elif records:
        status = 'returned'
    else:
        status = 'empty'
    if excluded and records:
        diagnostics.append({'code': 'rows_outside_window_excluded', 'excluded': excluded})
    error_type = failure.get('error_type') if failure else ('ResponseValidationError' if fatal else None)
    error = failure.get('error') if failure else ('response validation or time parsing failed' if fatal else None)
    parsed = _parsed_envelope(
        target, status=status, diagnostics=diagnostics, records=records,
        raw_row_count=len(raw_rows), request_metadata={'requests': requests_meta},
        raw_pages=raw_pages,
        extra={'page_size': page_size, 'pages_read': len(payloads),
               'excluded_outside_window': excluded})
    return _finish(target, status=status, diagnostics=diagnostics, records=records,
                   raw_row_count=len(raw_rows),
                   request_metadata={'requests': requests_meta}, raw_pages=raw_pages,
                   request_attempts=request_attempts, parsed_evidence=parsed,
                   error_type=error_type, error=error,
                   timed_out=bool(failure and failure.get('timed_out')))


def disclosures_url_check(value):
    from collect import http_url
    return http_url(value)


def _query_hkex(run, target, transport, sleep, attempts, backoff_seconds, max_pages):
    qwindow = target['query_window']
    spec = target['spec']
    req = disclosures.hkex_target(
        name=target['company_name'], stock_id=spec['stock_id'],
        language=spec.get('language', 'ZH'), start_date=qwindow['query_start_date'],
        end_date=qwindow['query_end_date'], search_type=spec.get('search_type', '0'),
        document_type=spec.get('document_type', '-1'), row_range=spec.get('row_range', 500),
        category=spec.get('category', HKEX_DEFAULT_CATEGORY))
    request_meta = {'method': req['method'], 'url': req['url'], 'query': req['query']}
    request_spec = {'method': req['method'], 'url': req['url'],
                    'headers': dict(HKEX_HEADERS)}
    res = _request_page(run, target, 1, request_spec, transport, sleep,
                        attempts, backoff_seconds)
    raw_pages, request_attempts = res['raw_pages'], res['request_attempts']
    if not res['ok']:
        parsed = _parsed_envelope(
            target, status='failed', diagnostics=[{'code': 'request_failed',
                                                   'error_type': res.get('error_type')}],
            records=[], raw_row_count=0, request_metadata=request_meta,
            raw_pages=raw_pages)
        return _finish(target, status='failed',
                       diagnostics=[{'code': 'request_failed', 'error_type': res.get('error_type')}],
                       records=[], raw_row_count=0, request_metadata=request_meta,
                       raw_pages=raw_pages, request_attempts=request_attempts,
                       parsed_evidence=parsed, error_type=res.get('error_type'),
                       error=res.get('error'), timed_out=res.get('timed_out', False))
    payload = res['payload']
    if not isinstance(payload, dict):
        diagnostics = [{'code': 'response_not_object'}]
        parsed = _parsed_envelope(target, status='failed', diagnostics=diagnostics,
                                  records=[], raw_row_count=0, request_metadata=request_meta,
                                  raw_pages=raw_pages)
        return _finish(target, status='failed', diagnostics=diagnostics, records=[],
                       raw_row_count=0, request_metadata=request_meta, raw_pages=raw_pages,
                       request_attempts=request_attempts, parsed_evidence=parsed,
                       error_type='ResponseValidationError', error='HKEX payload must be object')
    expected_language = 'E' if spec.get('language', 'ZH') == 'EN' else 'C'
    try:
        decoded = disclosures.parse_hkex_title_search(payload, expected_language=expected_language)
    except (ValueError, TypeError) as exc:
        diagnostics = [{'code': 'parse_error', 'message': str(exc)[:300]}]
        parsed = _parsed_envelope(target, status='failed', diagnostics=diagnostics,
                                  records=[], raw_row_count=0, request_metadata=request_meta,
                                  raw_pages=raw_pages)
        return _finish(target, status='failed', diagnostics=diagnostics, records=[],
                       raw_row_count=0, request_metadata=request_meta, raw_pages=raw_pages,
                       request_attempts=request_attempts, parsed_evidence=parsed,
                       error_type='ParseError', error=str(exc)[:300])
    rows = decoded['rows']
    diagnostics = list(decoded['diagnostics'])
    for index, row in enumerate(rows):
        stock_code = row.get('STOCK_CODE')
        if isinstance(stock_code, str) and target['ticker'] and stock_code.strip() != target['ticker']:
            diagnostics.append({'code': 'stock_code_mismatch', 'row_index': index,
                                'expected': target['ticker'], 'actual': stock_code})
    truncated = (decoded['has_next_row'] or decoded['loaded_record'] < decoded['record_count']
                 or any(d['code'] == 'inconsistent_counts' for d in diagnostics))
    if decoded['loaded_record'] < len(rows) or decoded['record_count'] > len(rows):
        if not any(d['code'] == 'inconsistent_counts' for d in diagnostics):
            diagnostics.append({'code': 'inconsistent_counts'})
        truncated = True
    fatal_codes = {'language_mismatch', 'missing_file_link', 'stock_code_mismatch'}
    fatal = any(d['code'] in fatal_codes for d in diagnostics)
    records, time_errors, excluded = [], [], 0
    for index, row in enumerate(rows):
        title_raw = row.get('LONG_TEXT') or row.get('TITLE')
        title = _clean_title(title_raw)
        if not title:
            diagnostics.append({'code': 'missing_title', 'row_index': index})
            fatal = True
        published = _parse_local_time(row.get('DATE_TIME'), '%d/%m/%Y %H:%M')
        if published is None:
            time_errors.append(index)
            diagnostics.append({'code': 'unparsed_publication_time', 'row_index': index,
                                'raw': row.get('DATE_TIME')})
            continue
        file_link = row.get('FILE_LINK')
        if not isinstance(file_link, str) or not file_link.strip():
            fatal = True
            continue
        try:
            official_url = disclosures_url_check(
                'https://www1.hkexnews.hk' + ('/' if not file_link.startswith('/') else '') + file_link)
        except ValueError:
            fatal = True
            diagnostics.append({'code': 'invalid_file_link', 'row_index': index})
            continue
        if not _in_timestamp_window(published, qwindow):
            excluded += 1
            continue
        records.append(_base_record(
            target, native_id=row.get('NEWS_ID') or file_link, title_raw=title_raw,
            title=title, official_date=published.date().isoformat(),
            published_at=published.isoformat(), date_precision='timestamp',
            official_url=official_url, attachment_url=official_url, raw=row))
    if time_errors:
        diagnostics.append({'code': 'time_field_unparsed', 'count': len(time_errors)})
        fatal = True
    if rows and excluded and not records:
        diagnostics.append({'code': 'rows_outside_window', 'excluded': excluded})
    if fatal:
        status = 'failed'
    elif truncated:
        status = 'truncated'
    elif records:
        status = 'returned'
    else:
        status = 'empty'
    if excluded and records:
        diagnostics.append({'code': 'rows_outside_window_excluded', 'excluded': excluded})
    parsed = _parsed_envelope(
        target, status=status, diagnostics=diagnostics, records=records,
        raw_row_count=len(rows), request_metadata=request_meta, raw_pages=raw_pages,
        extra={'record_count': decoded['record_count'], 'loaded_record': decoded['loaded_record'],
               'has_next_row': decoded['has_next_row'], 'excluded_outside_window': excluded})
    return _finish(target, status=status, diagnostics=diagnostics, records=records,
                   raw_row_count=len(rows), request_metadata=request_meta,
                   raw_pages=raw_pages, request_attempts=request_attempts,
                   parsed_evidence=parsed, error_type='ParseError' if fatal else None,
                   error='HKEX response validation failed' if fatal else None)


def _sse_params(target, page):
    spec = target['spec']
    qwindow = target['query_window']
    return {
        'isPagination': 'true', 'sqlId': spec['sql_id'],
        'pageHelp.pageSize': FUND_PAGE_SIZE, 'pageHelp.pageNo': page,
        'pageHelp.beginPage': page, 'pageHelp.cacheSize': 1, 'pageHelp.endPage': 5,
        'SECURITY_CODE': spec['security_code'],
        'BEGIN_DATE': qwindow['query_start_date'], 'END_DATE': qwindow['query_end_date'],
        'DATE_DESC': 1,
    }


def _query_sse_fund(run, target, transport, sleep, attempts, backoff_seconds, max_pages):
    qwindow = target['query_window']
    spec = target['spec']
    raw_rows, raw_pages, request_attempts, requests_meta = [], [], [], []
    page, truncated, failure = 1, False, None
    payloads = []
    while True:
        params = _sse_params(target, page)
        requests_meta.append({'page_num': page, 'method': 'GET',
                              'url': 'https://query.sse.com.cn/commonQuery.do',
                              'params': params})
        request_spec = {'method': 'GET', 'url': 'https://query.sse.com.cn/commonQuery.do',
                        'headers': dict(SSE_HEADERS), 'params': params}
        res = _request_page(run, target, page, request_spec, transport, sleep,
                            attempts, backoff_seconds)
        request_attempts.extend(res['request_attempts'])
        raw_pages.extend(res['raw_pages'])
        if not res['ok']:
            failure = res
            break
        payload = res['payload']
        if not isinstance(payload, dict):
            failure = {'error_type': 'ResponseValidationError',
                       'error': 'SSE response must be an object', 'timed_out': False}
            break
        payloads.append(payload)
        page_help = payload.get('pageHelp') if isinstance(payload.get('pageHelp'), dict) else {}
        rows = page_help.get('data') if isinstance(page_help.get('data'), list) else (
            payload.get('result') if isinstance(payload.get('result'), list) else None)
        if rows is None:
            failure = {'error_type': 'ResponseValidationError',
                       'error': 'SSE response lacks pageHelp.data/result list', 'timed_out': False}
            break
        raw_rows.extend(rows)
        total = page_help.get('total')
        page_count = page_help.get('pageCount')
        if not rows:
            break
        if total is None and page_count is None:
            break
        if isinstance(total, int) and len(raw_rows) >= total:
            break
        if isinstance(page_count, int) and page >= page_count:
            break
        if page >= max_pages:
            truncated = True
            break
        page += 1
        sleep(PAGE_DELAY_SECONDS)
    last_page_help = payloads[-1].get('pageHelp') if payloads and isinstance(payloads[-1].get('pageHelp'), dict) else {}
    total = last_page_help.get('total')
    page_count = last_page_help.get('pageCount')
    diagnostics = []
    if failure:
        diagnostics.append({'code': 'pagination_request_failed',
                            'error_type': failure.get('error_type')})
    if truncated or (isinstance(total, int) and len(raw_rows) < total) or (
            isinstance(page_count, int) and page_count > len(payloads)):
        truncated = True
        diagnostics.append({'code': 'pagination_truncated', 'pages_read': len(payloads),
                            'max_pages': max_pages})
    if isinstance(total, int) and len(raw_rows) != total:
        diagnostics.append({'code': 'total_row_count_mismatch', 'declared': total,
                            'supplied': len(raw_rows)})
        truncated = True
    records, date_errors, excluded, boundary = [], [], 0, []
    for index, row in enumerate(raw_rows):
        if not isinstance(row, dict):
            diagnostics.append({'code': 'invalid_row_type', 'row_index': index})
            continue
        title_raw = row.get('TITLE')
        title = _clean_title(title_raw)
        if not title:
            diagnostics.append({'code': 'missing_title', 'row_index': index})
        code = row.get('SECURITY_CODE')
        if code is not None and str(code).strip() != spec['security_code']:
            diagnostics.append({'code': 'security_code_mismatch', 'row_index': index,
                                'expected': spec['security_code'], 'actual': code})
        bulletin_date = _parse_date(row.get('SSEDATE'))
        if bulletin_date is None:
            date_errors.append(index)
            diagnostics.append({'code': 'unparsed_official_date', 'row_index': index,
                                'raw': row.get('SSEDATE')})
            continue
        raw_url = row.get('URL')
        if not isinstance(raw_url, str) or not raw_url.strip():
            diagnostics.append({'code': 'missing_url', 'row_index': index})
            continue
        try:
            official_url = disclosures_url_check(
                raw_url if raw_url.startswith(('http://', 'https://'))
                else 'https://static.sse.com.cn' + ('/' if not raw_url.startswith('/') else '') + raw_url)
        except ValueError:
            diagnostics.append({'code': 'invalid_url', 'row_index': index})
            continue
        if not _in_day_window(bulletin_date, qwindow):
            excluded += 1
            continue
        if bulletin_date in (date.fromisoformat(qwindow['window_start_date']),
                             date.fromisoformat(qwindow['window_end_date'])):
            boundary.append(index)
        records.append(_base_record(
            target, native_id=row.get('NUM') or official_url, title_raw=title_raw,
            title=title, official_date=bulletin_date.isoformat(), published_at=None,
            date_precision='day', official_url=official_url,
            attachment_url=official_url, raw=row))
    if boundary:
        diagnostics.append({'code': 'day_precision_at_window_boundary',
                            'row_indexes': boundary})
    if date_errors:
        diagnostics.append({'code': 'date_field_unparsed', 'count': len(date_errors)})
    if raw_rows and excluded and not records:
        diagnostics.append({'code': 'rows_outside_window', 'excluded': excluded})
    if excluded and records:
        diagnostics.append({'code': 'rows_outside_window_excluded', 'excluded': excluded})
    fatal = any(d['code'] in ('security_code_mismatch', 'missing_title', 'missing_url',
                              'invalid_url', 'date_field_unparsed', 'pagination_request_failed')
                for d in diagnostics)
    if failure:
        status = 'failed'
    elif fatal:
        status = 'failed'
    elif truncated:
        status = 'truncated'
    elif records:
        status = 'returned'
    else:
        status = 'empty'
    if status == 'empty' and not raw_rows:
        diagnostics.append({'code': 'empty_response_not_disclosure_absence'})
    parsed = _parsed_envelope(
        target, status=status, diagnostics=diagnostics, records=records,
        raw_row_count=len(raw_rows), request_metadata={'requests': requests_meta},
        raw_pages=raw_pages,
        extra={'declared_total': total, 'page_count': page_count,
               'excluded_outside_window': excluded, 'boundary_day_row_indexes': boundary})
    return _finish(target, status=status, diagnostics=diagnostics, records=records,
                   raw_row_count=len(raw_rows), request_metadata={'requests': requests_meta},
                   raw_pages=raw_pages, request_attempts=request_attempts,
                   parsed_evidence=parsed,
                   error_type=failure.get('error_type') if failure else ('ResponseValidationError' if fatal else None),
                   error=failure.get('error') if failure else ('SSE response validation failed' if fatal else None),
                   timed_out=bool(failure and failure.get('timed_out')))


def _sse_stock_headers(target):
    return dict(SSE_HEADERS, Referer=(
        'https://www.sse.com.cn/assortment/stock/list/info/announcement/index.shtml'
        f"?productId={target['spec']['security_code']}"))


def _sse_stock_params(target, page):
    spec = target['spec']
    qwindow = target['query_window']
    return {
        'isPagination': 'true', 'productId': spec['security_code'],
        'securityType': spec['security_type'],
        'reportType2': spec['report_type2'], 'reportType': spec['report_type'],
        'beginDate': qwindow['query_start_date'], 'endDate': qwindow['query_end_date'],
        'pageHelp.pageSize': FUND_PAGE_SIZE, 'pageHelp.pageCount': 50,
        'pageHelp.pageNo': page, 'pageHelp.beginPage': page,
        'pageHelp.cacheSize': 1, 'pageHelp.endPage': 5,
    }


def _query_sse_stock(run, target, transport, sleep, attempts, backoff_seconds, max_pages):
    qwindow = target['query_window']
    spec = target['spec']
    url = 'https://query.sse.com.cn/security/stock/queryCompanyBulletin.do'
    raw_rows, raw_pages, request_attempts, requests_meta, payloads = [], [], [], [], []
    page, truncated, failure = 1, False, None
    while True:
        params = _sse_stock_params(target, page)
        requests_meta.append({'page_num': page, 'method': 'GET', 'url': url, 'params': params})
        request_spec = {'method': 'GET', 'url': url,
                        'headers': _sse_stock_headers(target), 'params': params}
        res = _request_page(run, target, page, request_spec, transport, sleep,
                            attempts, backoff_seconds)
        request_attempts.extend(res['request_attempts'])
        raw_pages.extend(res['raw_pages'])
        if not res['ok']:
            failure = res
            break
        payload = res['payload']
        if not isinstance(payload, dict):
            failure = {'error_type': 'ResponseValidationError',
                       'error': 'SSE stock response must be an object', 'timed_out': False}
            break
        payloads.append(payload)
        page_help = payload.get('pageHelp') if isinstance(payload.get('pageHelp'), dict) else {}
        rows = page_help.get('data') if isinstance(page_help.get('data'), list) else (
            payload.get('result') if isinstance(payload.get('result'), list) else None)
        if rows is None:
            failure = {'error_type': 'ResponseValidationError',
                       'error': 'SSE stock response lacks pageHelp.data/result list',
                       'timed_out': False}
            break
        raw_rows.extend(rows)
        total = page_help.get('total')
        page_count = page_help.get('pageCount')
        if not rows:
            break
        if total is None and page_count is None:
            break
        if isinstance(total, int) and len(raw_rows) >= total:
            break
        if isinstance(page_count, int) and page >= page_count:
            break
        if page >= max_pages:
            truncated = True
            break
        page += 1
        sleep(PAGE_DELAY_SECONDS)
    last_page_help = payloads[-1].get('pageHelp') if payloads and isinstance(payloads[-1].get('pageHelp'), dict) else {}
    total = last_page_help.get('total')
    page_count = last_page_help.get('pageCount')
    diagnostics = []
    if failure:
        diagnostics.append({'code': 'pagination_request_failed',
                            'error_type': failure.get('error_type')})
    if truncated or (isinstance(total, int) and len(raw_rows) < total) or (
            isinstance(page_count, int) and page_count > len(payloads)):
        truncated = True
        diagnostics.append({'code': 'pagination_truncated', 'pages_read': len(payloads),
                            'max_pages': max_pages})
    if isinstance(total, int) and len(raw_rows) != total:
        diagnostics.append({'code': 'total_row_count_mismatch', 'declared': total,
                            'supplied': len(raw_rows)})
        truncated = True
    records, date_errors, excluded, boundary = [], [], 0, []
    for index, row in enumerate(raw_rows):
        if not isinstance(row, dict):
            diagnostics.append({'code': 'invalid_row_type', 'row_index': index})
            continue
        title_raw = row.get('TITLE')
        title = _clean_title(title_raw)
        if not title:
            diagnostics.append({'code': 'missing_title', 'row_index': index})
        code = row.get('SECURITY_CODE')
        if code is not None and str(code).strip() != spec['security_code']:
            diagnostics.append({'code': 'security_code_mismatch', 'row_index': index,
                                'expected': spec['security_code'], 'actual': code})
        raw_url = row.get('URL')
        if not isinstance(raw_url, str) or not raw_url.strip():
            diagnostics.append({'code': 'missing_url', 'row_index': index})
            continue
        try:
            official_url = disclosures_url_check(
                raw_url if raw_url.startswith(('http://', 'https://'))
                else 'https://static.sse.com.cn' + ('/' if not raw_url.startswith('/') else '') + raw_url)
        except ValueError:
            diagnostics.append({'code': 'invalid_url', 'row_index': index})
            continue
        add_raw = row.get('ADDDATE')
        published = (_parse_local_time(add_raw, '%Y-%m-%d %H:%M:%S')
                     if isinstance(add_raw, str) and add_raw.strip() else None)
        sse_day = _parse_date(row.get('SSEDATE'))
        if isinstance(add_raw, str) and add_raw.strip() and published is None:
            date_errors.append(index)
            diagnostics.append({'code': 'unparsed_publication_time', 'row_index': index,
                                'raw': add_raw})
            continue
        native_id = row.get('URL') or official_url
        if published is not None:
            day_only = (published.hour, published.minute, published.second,
                        published.microsecond) == (0, 0, 0, 0)
            if day_only:
                official_day = published.date()
                if not _in_day_window(official_day, qwindow):
                    excluded += 1
                    continue
                if official_day in (date.fromisoformat(qwindow['window_start_date']),
                                    date.fromisoformat(qwindow['window_end_date'])):
                    boundary.append(index)
                records.append(_base_record(
                    target, native_id=native_id, title_raw=title_raw, title=title,
                    official_date=official_day.isoformat(), published_at=None,
                    date_precision='day', official_url=official_url,
                    attachment_url=official_url, raw=row))
            else:
                if not _in_timestamp_window(published, qwindow):
                    excluded += 1
                    continue
                official_day = sse_day or published.date()
                records.append(_base_record(
                    target, native_id=native_id, title_raw=title_raw, title=title,
                    official_date=official_day.isoformat(),
                    published_at=published.isoformat(), date_precision='timestamp',
                    official_url=official_url, attachment_url=official_url, raw=row))
        else:
            if sse_day is None:
                date_errors.append(index)
                diagnostics.append({'code': 'unparsed_official_date', 'row_index': index,
                                    'raw': row.get('SSEDATE')})
                continue
            if not _in_day_window(sse_day, qwindow):
                excluded += 1
                continue
            if sse_day in (date.fromisoformat(qwindow['window_start_date']),
                           date.fromisoformat(qwindow['window_end_date'])):
                boundary.append(index)
            records.append(_base_record(
                target, native_id=native_id, title_raw=title_raw, title=title,
                official_date=sse_day.isoformat(), published_at=None,
                date_precision='day', official_url=official_url,
                attachment_url=official_url, raw=row))
    if boundary:
        diagnostics.append({'code': 'day_precision_at_window_boundary',
                            'row_indexes': boundary})
    if date_errors:
        diagnostics.append({'code': 'date_field_unparsed', 'count': len(date_errors)})
    if raw_rows and excluded and not records:
        diagnostics.append({'code': 'rows_outside_window', 'excluded': excluded})
    if excluded and records:
        diagnostics.append({'code': 'rows_outside_window_excluded', 'excluded': excluded})
    fatal = any(d['code'] in ('security_code_mismatch', 'missing_title', 'missing_url',
                              'invalid_url', 'date_field_unparsed',
                              'pagination_request_failed')
                for d in diagnostics)
    if failure or fatal:
        status = 'failed'
    elif truncated:
        status = 'truncated'
    elif records:
        status = 'returned'
    else:
        status = 'empty'
    if status == 'empty' and not raw_rows:
        diagnostics.append({'code': 'empty_response_not_disclosure_absence'})
    parsed = _parsed_envelope(
        target, status=status, diagnostics=diagnostics, records=records,
        raw_row_count=len(raw_rows), request_metadata={'requests': requests_meta},
        raw_pages=raw_pages,
        extra={'declared_total': total, 'page_count': page_count,
               'excluded_outside_window': excluded, 'boundary_day_row_indexes': boundary})
    return _finish(
        target, status=status, diagnostics=diagnostics, records=records,
        raw_row_count=len(raw_rows), request_metadata={'requests': requests_meta},
        raw_pages=raw_pages, request_attempts=request_attempts, parsed_evidence=parsed,
        error_type=failure.get('error_type') if failure else ('ResponseValidationError' if fatal else None),
        error=failure.get('error') if failure else ('SSE stock response validation failed' if fatal else None),
        timed_out=bool(failure and failure.get('timed_out')))


def _szse_body(target, page):
    spec = target['spec']
    qwindow = target['query_window']
    return {'seDate': [qwindow['query_start_date'], qwindow['query_end_date']],
            'channelCode': [spec['channel_code']], 'stock': [spec['stock']],
            'pageSize': FUND_PAGE_SIZE, 'pageNum': page}


def _query_szse_fund(run, target, transport, sleep, attempts, backoff_seconds, max_pages):
    qwindow = target['query_window']
    spec = target['spec']
    raw_rows, raw_pages, request_attempts, requests_meta = [], [], [], []
    page, truncated, failure = 1, False, None
    declared_counts = []
    while True:
        body = _szse_body(target, page)
        requests_meta.append({'page_num': page, 'method': 'POST',
                              'url': 'https://www.szse.cn/api/disc/announcement/annList',
                              'json_body': body})
        request_spec = {'method': 'POST', 'url': 'https://www.szse.cn/api/disc/announcement/annList',
                        'headers': dict(SZSE_HEADERS), 'json_body': body}
        res = _request_page(run, target, page, request_spec, transport, sleep,
                            attempts, backoff_seconds)
        request_attempts.extend(res['request_attempts'])
        raw_pages.extend(res['raw_pages'])
        if not res['ok']:
            failure = res
            break
        payload = res['payload']
        if not isinstance(payload, dict):
            failure = {'error_type': 'ResponseValidationError',
                       'error': 'SZSE response must be an object', 'timed_out': False}
            break
        doc = payload.get('payload') if isinstance(payload.get('payload'), dict) else payload
        rows = doc.get('data') if isinstance(doc.get('data'), list) else None
        count = doc.get('announceCount')
        if rows is None or type(count) is not int or count < 0:
            failure = {'error_type': 'ResponseValidationError',
                       'error': 'SZSE response lacks data/announceCount', 'timed_out': False}
            break
        declared_counts.append(count)
        raw_rows.extend(rows)
        if not rows or len(raw_rows) >= count:
            break
        if page >= max_pages:
            truncated = True
            break
        page += 1
        sleep(PAGE_DELAY_SECONDS)
    declared = declared_counts[-1] if declared_counts else None
    diagnostics = []
    if failure:
        diagnostics.append({'code': 'pagination_request_failed',
                            'error_type': failure.get('error_type')})
    if len(set(declared_counts)) > 1:
        diagnostics.append({'code': 'announce_count_changed_between_pages',
                            'counts': declared_counts})
        truncated = True
    if declared is not None and len(raw_rows) != declared:
        diagnostics.append({'code': 'announce_count_mismatch', 'declared': declared,
                            'supplied': len(raw_rows)})
        truncated = True
    if truncated:
        diagnostics.append({'code': 'pagination_truncated', 'pages_read': len(raw_pages),
                            'max_pages': max_pages})
    records, time_errors, excluded, boundary = [], [], 0, []
    for index, row in enumerate(raw_rows):
        if not isinstance(row, dict):
            diagnostics.append({'code': 'invalid_row_type', 'row_index': index})
            continue
        title_raw = row.get('title')
        title = _clean_title(title_raw)
        if not title:
            diagnostics.append({'code': 'missing_title', 'row_index': index})
        codes = row.get('secCode')
        if isinstance(codes, list) and codes and spec['stock'] not in [str(x) for x in codes]:
            diagnostics.append({'code': 'stock_code_mismatch', 'row_index': index,
                                'expected': spec['stock'], 'actual': codes})
        raw_time = row.get('publishTime')
        parsed_dt = _parse_local_time(raw_time, '%Y-%m-%d %H:%M:%S')
        if parsed_dt is None:
            time_errors.append(index)
            diagnostics.append({'code': 'unparsed_publication_time', 'row_index': index,
                                'raw': raw_time})
            continue
        attach = row.get('attachPath')
        if not isinstance(attach, str) or not attach.strip():
            diagnostics.append({'code': 'missing_attachment_path', 'row_index': index})
            continue
        try:
            official_url = disclosures_url_check(
                attach if attach.startswith(('http://', 'https://'))
                else 'https://disc.static.szse.cn/download' + (
                    '' if attach.startswith('/') else '/') + attach)
        except ValueError:
            diagnostics.append({'code': 'invalid_attachment_url', 'row_index': index})
            continue
        day_only = raw_time.strip().endswith(' 00:00:00')
        if day_only:
            official_date = parsed_dt.date()
            published_at = None
            date_precision = 'day'
            if not _in_day_window(official_date, qwindow):
                excluded += 1
                continue
            if official_date in (date.fromisoformat(qwindow['window_start_date']),
                                 date.fromisoformat(qwindow['window_end_date'])):
                boundary.append(index)
        else:
            official_date = parsed_dt.date()
            published_at = parsed_dt.isoformat()
            date_precision = 'timestamp'
            if not _in_timestamp_window(parsed_dt, qwindow):
                excluded += 1
                continue
        native = row.get('annId') if row.get('annId') is not None else row.get('id')
        records.append(_base_record(
            target, native_id=native if native is not None else official_url,
            title_raw=title_raw, title=title, official_date=official_date.isoformat(),
            published_at=published_at, date_precision=date_precision,
            official_url=official_url, attachment_url=official_url, raw=row))
    if boundary:
        diagnostics.append({'code': 'day_precision_at_window_boundary',
                            'row_indexes': boundary})
    if time_errors:
        diagnostics.append({'code': 'time_field_unparsed', 'count': len(time_errors)})
    if raw_rows and excluded and not records:
        diagnostics.append({'code': 'rows_outside_window', 'excluded': excluded})
    if excluded and records:
        diagnostics.append({'code': 'rows_outside_window_excluded', 'excluded': excluded})
    fatal = any(d['code'] in ('stock_code_mismatch', 'missing_title',
                              'missing_attachment_path', 'invalid_attachment_url',
                              'time_field_unparsed', 'pagination_request_failed')
                for d in diagnostics)
    if failure or fatal:
        status = 'failed'
    elif truncated:
        status = 'truncated'
    elif records:
        status = 'returned'
    else:
        status = 'empty'
    if status == 'empty' and not raw_rows:
        diagnostics.append({'code': 'empty_response_not_disclosure_absence'})
    parsed = _parsed_envelope(
        target, status=status, diagnostics=diagnostics, records=records,
        raw_row_count=len(raw_rows), request_metadata={'requests': requests_meta},
        raw_pages=raw_pages,
        extra={'announce_count': declared, 'excluded_outside_window': excluded,
               'boundary_day_row_indexes': boundary})
    return _finish(
        target, status=status, diagnostics=diagnostics, records=records,
        raw_row_count=len(raw_rows), request_metadata={'requests': requests_meta},
        raw_pages=raw_pages, request_attempts=request_attempts, parsed_evidence=parsed,
        error_type=failure.get('error_type') if failure else ('ResponseValidationError' if fatal else None),
        error=failure.get('error') if failure else ('SZSE response validation failed' if fatal else None),
        timed_out=bool(failure and failure.get('timed_out')))


QUERY = {'cninfo': _query_cninfo, 'hkex': _query_hkex,
         'sse_fund': _query_sse_fund, 'sse_stock': _query_sse_stock,
         'szse_fund': _query_szse_fund}


def _run_target(run, target, transport, sleep, attempts, backoff_seconds, max_pages):
    started_at = now()
    tick = time.monotonic()
    try:
        result = QUERY[target['provider']](
            run, target, transport, sleep, attempts, backoff_seconds, max_pages)
    except Exception as exc:  # Keep one target failure from aborting other companies.
        diagnostics = [{'code': 'unexpected_error', 'error_type': type(exc).__name__}]
        result = _finish(
            target, status='failed', diagnostics=diagnostics, records=[],
            raw_row_count=0, request_metadata={'provider': target['provider']},
            raw_pages=[], request_attempts=[], parsed_evidence=None,
            error_type=type(exc).__name__, error=str(exc)[:300])
    parsed = None
    if result.get('parsed_evidence') is not None:
        parsed = _snapshot_json(run, target['company_id'], '.parsed.json',
                                result['parsed_evidence'])
    row = {
        'started_at': started_at, 'completed_at': now(),
        'elapsed_seconds': round(time.monotonic() - tick, 6),
        'success': result['success'], 'complete': True, 'status': result['status'],
        'diagnostics': result['diagnostics'], 'records': result['records'],
        'record_count': len(result['records']), 'raw_row_count': result['raw_row_count'],
        'raw_pages': result['raw_pages'], 'parsed': parsed,
        'request_attempts': result['request_attempts'],
        'request': result['request'], 'query_window': target['query_window'],
    }
    for field in ('error_type', 'error', 'timed_out'):
        if field in result:
            row[field] = result[field]
    return row


def _gap_text(attempt):
    status = attempt['status']
    if status == 'empty':
        return '结构化官方公告查询成功但窗口内无公告'
    if status == 'truncated':
        return '结构化官方公告查询结果截断，未能覆盖全部公告'
    if status == 'failed':
        return '结构化官方公告查询失败：' + str(attempt.get('error_type') or 'unknown')
    return None


def official_announcements(run, retry_failed=False, *, transport=None, sleep=None,
                           attempts=HTTP_ATTEMPTS, backoff_seconds=HTTP_BACKOFF_SECONDS,
                           max_pages=MAX_PAGES):
    """Read official announcements for this run.

    New runs consume the daily announcement tracking records; legacy runs and
    offline query tests use the structured exchange-query path below.
    """
    run, meta = context(run)
    if meta.get('official_source') == 'announcement_tracking':
        from tracking import official_announcements as consume_tracking
        return consume_tracking(run, retry_failed=retry_failed)
    registry_plan = plan(run)
    if not registry_plan['registry_loaded']:
        return read(run / OUTPUT, [])
    transport = _default_transport if transport is None else transport
    sleep = time.sleep if sleep is None else sleep
    dest = run / OUTPUT
    output = read(dest, [])
    if not isinstance(output, list):
        _error('官方公告查询输出须为数组')
    index = {(row.get('company_id'), row.get('key')): row for row in output
             if isinstance(row, dict)}
    pending = []
    for target in registry_plan['targets']:
        existing = index.get((target['company_id'], target['key']))
        if existing and existing.get('complete', True):
            if not (retry_failed and existing.get('success') is not True):
                continue
        pending.append(target)
    for position, target in enumerate(pending):
        attempt = _run_target(run, target, transport, sleep, attempts,
                              backoff_seconds, max_pages)
        row = index.get((target['company_id'], target['key']))
        if row is None:
            row = {'company_id': target['company_id'], 'company_name': target['company_name'],
                   'key': target['key'], 'provider': target['provider'],
                   'market': target['market'], 'ticker': target['ticker'],
                   'security_key': target['security_key'], 'identity': target['identity'],
                   'interface': target['interface'], 'query_window': target['query_window'],
                   'attempts': [], 'success': False, 'complete': False}
            output.append(row)
            index[(target['company_id'], target['key'])] = row
        else:
            row.update(company_name=target['company_name'], provider=target['provider'],
                       market=target['market'], ticker=target['ticker'],
                       security_key=target['security_key'], identity=target['identity'],
                       interface=target['interface'], query_window=target['query_window'])
        row['attempts'].append(attempt)
        row.update(success=attempt['success'], complete=True, status=attempt['status'],
                   record_count=attempt['record_count'],
                   raw_row_count=attempt['raw_row_count'],
                   diagnostic_codes=[d.get('code') for d in attempt['diagnostics']],
                   latest_attempt_at=attempt['completed_at'])
        gap = _gap_text(attempt)
        if gap:
            row['gap'] = gap
        else:
            row.pop('gap', None)
        for field in ('error_type', 'error'):
            if field in attempt:
                row[field] = attempt[field]
            else:
                row.pop(field, None)
        write(dest, output)
        if position + 1 < len(pending):
            sleep(POLITE_DELAY_SECONDS)
    if not dest.exists():
        write(dest, output)
    return output
