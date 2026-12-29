"""Project explicitly requested results through the shared financial kernels."""
from .display_rows import PAGES, RATIOS, LABELS, ratio_values
from .series_math import expand
from .selection import point_binding, validate

PAGE = '指定指标'


def build(g, table, series, request):
    flow_items = [t for t in request['targets'] if t['views'] != ['point']]
    modes = {}
    periods = g.calendar.periods(g.calendar.first, g.calendar.last) if flow_items else []
    # Each distinct version/view scope runs once; no long-term display work.
    for version in ('reported', 'normalized'):
        items = [t for t in flow_items if t['version'] == version]
        if not items:
            continue
        needed = {}
        for item in items:
            for metric in RATIOS.get(item['metric'], (item['metric'],)):
                needed.setdefault(metric, set()).update(item['views'])
        groups = {}
        for metric, views in needed.items():
            groups.setdefault(frozenset(views), set()).add(metric)
        for views, metrics in groups.items():
            current, _, _ = expand(table, series, g.mapping, g.calendar.first, g.calendar.last,
                metrics, g.normal, g.cash_comparisons, calendar=g.calendar,
                views=views, long_term=False, versions=(version,))
            modes.update(current)
    rows = []
    for item in request['targets']:
        mid, version = item['metric'], item['version']
        fact = g.mapping['metrics'].get(mid, {})
        if item['views'] == ['point']:
            bid = point_binding(g, mid)
            ref = g.links[bid]['reference'] if bid else None
            if not ref:
                binding = g.mapping['bindings'].get(bid, {})
                ref = table.missing('point-missing|' + mid + '|' + g.cutoff, binding.get('period', {'instant': g.cutoff}),
                    binding.get('state', 'input_pending'), binding.get('basis', '截止日前没有已核定的时点绑定。'),
                    unit=fact['unit'], currency=fact['currency'])
            values = {'point': {g.cutoff: ref}}
        elif mid in RATIOS:
            native = {end: ref for (m, v, start, end, variant), ref in series.items()
                      if (m, v, variant) == (mid, version, 'original')
                      and any(p['start'] == start and p['end'] == end for p in periods)}
            values = ratio_values(table, modes, periods, mid, version, native, item['views'])
            values = {v: values[v] for v in item['views']}
        else:
            values = {v: modes[mid, version][v] for v in item['views']}
        rows.append(dict(id=mid + '|' + version, metric=mid, version=version,
            label=LABELS.get(mid, fact.get('label', mid)) + (' · Normalized' if version == 'normalized' else ''),
            values=values, scale='1', unit_label=''))
    point_periods = [{'end': g.cutoff, 'label': '截至' + g.cutoff}]
    by_mode = {v: periods for v in ('period', 'ltm', 'yoy', 'ltm_yoy')}
    if any(t['views'] == ['point'] for t in request['targets']):
        by_mode['point'] = point_periods
    return {PAGE: rows}, periods or point_periods, by_mode


def rebuild_extras(g, table, series, previous):
    """Read only prior target identities. Compute all values on the new full worksheet."""
    rows = previous['pages'].get(PAGE, [])
    if not rows:
        return {}, {}
    targets = [dict(metric=r['metric'], version=r['version'], views=list(r['values'])) for r in rows]
    request = validate(dict(schema_version='1.0.0', targets=targets), g.mapping)
    pages, _, columns = build(g, table, series, request)
    for old, new in zip(rows, pages[PAGE]):
        for view, refs in old['values'].items():
            if view == 'point':
                continue
            fresh = new['values'][view]
            if not refs.keys() <= fresh.keys():
                raise ValueError('完整重建的财期须覆盖已有指定指标流量日期')
            new['values'][view] = {end: fresh[end] for end in refs}
    return pages, {'point': columns['point']} if 'point' in columns else {}


def slots(pages, *, statement_variants=True):
    """One stable economic output slot, regardless of how many pages reference it."""
    result = {}
    for page, rows in pages.items():
        for row in rows:
            for view, refs in row['values'].items():
                # Native keys already carry the variant. Only the projection
                # of a restated statement onto a primary date loses it.
                variant = 'original'
                if statement_variants and page in PAGES[5:8] and view == 'period':
                    variant = row['id'].removeprefix(row['metric'] + '|reported|')
                    if not variant or any(token.split('|', 2)[-1] != variant for token in row['values'].get('native', {})):
                        raise ValueError('原表行与原披露列报变体不符')
                for end, ref in refs.items():
                    key = row['metric'], row['version'], view, end
                    if variant != 'original':
                        key += (variant,)
                    old = result.setdefault(key, ref)
                    if old != ref:
                        raise ValueError('同一经济输出槽存在竞争结果：' + str(key))
    return result


def coverage(pages, *, statement_variants=True):
    return [dict(metric=m, version=v, view=w, end=e, **({'variant': variant[0]} if variant else {}))
            for m, v, w, e, *variant in sorted(slots(pages, statement_variants=statement_variants))]
