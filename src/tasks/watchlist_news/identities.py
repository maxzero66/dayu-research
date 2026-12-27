"""Bind registry identities to coverage IDs without using history to select issuers."""
import hashlib
import json
import re

from src.tasks.company_scope import encoded, legacy_candidates, select


def _legacy_names(base, history, companies):
    """Resolve each unbound ID against its own last hash-bound input."""
    by_run = {}
    for cid, item in history.items():
        prior = item.get('last_run_id')
        if prior and not item.get('registry_name') and re.fullmatch(r'[0-9]+T[0-9]+[+-][0-9]+', prior):
            by_run.setdefault(prior, set()).add(cid)
    names = {}
    for prior, ids in by_run.items():
        run = base / 'runs' / prior
        meta = json.loads((run / 'run.json').read_bytes())
        if meta.get('company_scope_version') or not meta.get('watchlist_sha256'):
            continue
        snapshot = (run / 'originals/watchlist.json').read_bytes()
        if meta.get('run_id') != prior or hashlib.sha256(snapshot).hexdigest() != meta['watchlist_sha256']:
            raise ValueError('旧新闻身份快照校验失败')
        for row in json.loads(snapshot)['companies']:
            if row['company_id'] in ids:
                names[row['company_id']] = legacy_candidates({'securities': [], **row}, companies)
    return names


def news_input(directory, watchlist, history, sources, base):
    scope = select(directory, watchlist)
    registered = {c['name']: c for c in scope['companies']}
    pinned = {}
    for cid, row in history.items():
        if name := row.get('registry_name'):
            pinned.setdefault(name, set()).add(cid)
    legacy = _legacy_names(base, history, registered) if registered.keys() - pinned.keys() else {}
    # Resolve the entire group before assigning IDs. Never let file order pick a winner.
    owners = {}
    candidates = {}
    for name, company in registered.items():
        codes = {f"{s['market']}_{s['ticker']}".lower() for s in company['securities']}
        matches = pinned.get(name)
        if not matches:
            matches = {key for key, labels in legacy.items() if name in labels}
            matches.update(codes & history.keys())
            if not matches:
                matches = codes & sources.keys()
        if not matches:
            matches = {'registry_' + hashlib.sha256(name.encode()).hexdigest()[:24]}
        candidates[name] = matches
        for cid in matches:
            owners.setdefault(cid, set()).add(name)

    accepted, conflicts = [], []
    for name, company in registered.items():
        matches = candidates[name]
        if any(key in legacy and legacy[key] != {name} for key in matches):
            reason = '旧证券与登记主体冲突'
        elif len(matches) != 1:
            reason = '登记主体匹配多个新闻 ID'
        else:
            cid, = matches
            if (len(owners[cid]) != 1 or history.get(cid, {}).get('registry_name', name) != name
                    or not re.fullmatch('[a-z][a-z0-9_]*', cid)):
                reason = '新闻公司 ID 与登记身份冲突'
            else:
                accepted.append(dict(company, company_id=cid, display_name=name))
                continue
        conflicts.append(dict(company, candidate_ids=sorted(matches), reason=reason))
    if conflicts:
        if any(c['enabled'] for c in conflicts) and not any(c['enabled'] for c in accepted):
            raise ValueError('，'.join(f"{c['name']}：{c['reason']}" for c in conflicts))
        scope['identity_conflicts'] = conflicts
    scope['companies'] = accepted
    return encoded(scope)
