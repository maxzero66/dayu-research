"""Unified display format for security codes across website pages: MARKET:TICKER.

Examples: SH:600845, SZ:000596, HK:06855, US:SY. Underlying data and file names
keep their original form; only page display strings use this format.
"""
import re


MARKET_CODES = {'SSE': 'SH', 'SZSE': 'SZ', 'HKEX': 'HK', 'NASDAQ': 'US', 'NYSE': 'US'}


def market_code(value):
    """Normalize exchange or market names (SSE/HKEX/NASDAQ or descriptive names) to short codes."""
    if not isinstance(value, str):
        return ''
    raw = value.strip()
    if not raw:
        return ''
    code = raw.upper()
    if code in MARKET_CODES:
        return MARKET_CODES[code]
    if code in ('SH', 'SZ', 'HK', 'US', 'TW'):
        return code
    if '深圳证券交易所' in raw or '深' in raw or 'SZSE' in code:
        return 'SZ'
    if '上海证券交易所' in raw or '沪' in raw or 'SSE' in code:
        return 'SH'
    if '香港' in raw or 'HKEX' in code or 'SEHK' in code:
        return 'HK'
    if '纳斯达克' in raw or '纽交所' in raw or 'NASDAQ' in code or 'NYSE' in code:
        return 'US'
    if '台湾' in raw or 'TWSE' in code:
        return 'TW'
    return ''


def infer_market(ticker):
    """Best-effort market inference when the source only provides a bare code."""
    if not isinstance(ticker, str):
        return ''
    code = ticker.strip().upper()
    if re.fullmatch(r'\d{5}', code):
        return 'HK'
    if re.fullmatch(r'\d{6}', code):
        if code[0] in '569':
            return 'SH'
        if code[0] in '0123':
            return 'SZ'
    if re.fullmatch(r'[A-Z][A-Z0-9.\-]*', code):
        return 'US'
    return ''


def security_label(ticker, market=None):
    """Return MARKET:TICKER, falling back to the bare code when market is unknown."""
    if not isinstance(ticker, str) or not ticker.strip():
        return ''
    code = ticker.strip()
    prefix = market_code(market) or infer_market(code)
    return f'{prefix}:{code}' if prefix else code
