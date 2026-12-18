"""Incremental WEBサカWIKI formation data collection.
Prioritize requested formation IDs, preserve previous good data, and rotate attempts.
"""
import json, os, re, time
from pathlib import Path
from urllib.parse import urljoin, urlparse
import requests
from bs4 import BeautifulSoup

BASE = 'https://rohm.websoccer.info'
ROOT = Path(__file__).resolve().parent
DEST = ROOT / 'formations.json'
CATALOG = ROOT / 'formations_catalog.json'
STATE = ROOT / 'formations_progress.json'
LIMIT = max(1, min(int(os.getenv('FORMATION_BATCH', '5')), 12))
PAUSE = max(1.5, float(os.getenv('FORMATION_PAUSE', '2.5')))
PRIORITY_IDS = [int(x.strip()) for x in os.getenv('FORMATION_PRIORITY_IDS', '125').split(',') if x.strip().isdigit()]
s = requests.Session()
s.headers.update({'User-Agent': 'WEBsakaFanTool/1.2 (noncommercial, rate-limited)'})

def get(path):
    r = s.get(urljoin(BASE, path), timeout=35)
    r.raise_for_status()
    r.encoding = r.apparent_encoding
    time.sleep(PAUSE)
    return BeautifulSoup(r.text, 'html.parser')

def write_json(path, obj):
    temp = path.with_name(path.name + '.tmp')
    temp.write_text(json.dumps(obj, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    temp.replace(path)

def parse_system(text):
    import unicodedata
    text = re.sub(r'\s+', '', unicodedata.normalize('NFKC', text))
    match = re.search(r'(?<!\d)([1-6](?:[-ー−–][0-6]){1,4})(?!\d)', text)
    if match:
        parts = re.split('[-ー−–]', match[1])
        if sum(map(int, parts)) == 10 and '0' not in parts[:-1]:
            return '-'.join(parts)
    return ''

def discover():
    soup = get('/formation')
    found = {}
    systems = {}
    for a in soup.select('a[href]'):
        href = urlparse(urljoin(BASE, a['href']))
        if href.netloc != 'rohm.websoccer.info':
            continue
        match = re.fullmatch(r'/formation/(\d+)/?', href.path)
        if match and a.get_text(' ', strip=True):
            fid = int(match.group(1))
            title = a.get_text(' ', strip=True)
            heading = a.find_previous(['h2', 'h3', 'h4'])
            system = parse_system(title) or parse_system(heading.get_text(strip=True) if heading else '')
            if system:
                systems[fid] = system
            found[fid] = title
    return found, systems

def rows_for(soup):
    output = []
    for table in soup.select('table'):
        first = table.find('tr')
        if not first:
            continue
        headers = ' '.join(c.get_text(' ', strip=True) for c in first.find_all(['th', 'td']))
        if '試合数' not in headers or '偏差値' not in headers:
            continue
        for tr in table.find_all('tr')[1:]:
            cells = [c.get_text(' ', strip=True) for c in tr.find_all(['td', 'th'], recursive=False)]
            if len(cells) < 7:
                continue
            start = next((i for i, x in enumerate(cells) if re.fullmatch(r'\d{1,8}', x) and i >= 3), None)
            if start is None or start + 2 >= len(cells):
                continue
            try:
                matches = int(cells[start])
                rating = float(cells[start + 1])
                score = float(cells[start + 2])
            except ValueError:
                continue
            if not 0 <= score <= 120:
                continue
            name = cells[1].strip()
            kind = cells[start - 1].strip()
            if not name or name == '平均値' or kind not in ('金', '銀', '銅', '無', 'PS'):
                continue
            def num(i):
                try:
                    return float(cells[i])
                except (ValueError, IndexError):
                    return 0
            output.append(dict(name=name, rank=kind, matches=matches, rating=rating, score=score,
                               goals=num(start + 3), assists=num(start + 4)))
    return output

def complete(f):
    return isinstance(f, dict) and len(f.get('positions', [])) == 11 and all(
        isinstance(p, list) and p for p in f['positions'])

def main():
    old = json.loads(DEST.read_text(encoding='utf-8')) if DEST.exists() else []
    existing = {int(f['id']): f for f in old if complete(f)}
    prior_catalog = json.loads(CATALOG.read_text(encoding='utf-8')) if CATALOG.exists() else []
    try:
        found, systems = discover()
        if not found:
            raise ValueError('Empty formation directory')
        by_id = {int(f["id"]):f for f in prior_catalog}
        for fid, title in sorted(found.items()):
            previous = existing.get(fid, by_id.get(fid, {}))
            match = re.search(r'(.+?)\s*\((\d+(?:-\d+)+)\)', title)
            name = match.group(1).strip() if match else (previous.get('name') or title)
            system = systems.get(fid) or previous.get('system') or by_id.get(fid, {}).get('system','')
            by_id[fid] = dict(id=fid, name=name, system=system, url=f'{BASE}/formation/{fid}')
        catalog = [by_id[k] for k in sorted(by_id)]
        write_json(CATALOG, catalog)
    except (requests.RequestException, ValueError) as exc:
        print('Catalog refresh failed; retaining existing catalog:', exc, flush=True)
        catalog = prior_catalog
    if not catalog:
        print('No catalog available; no changes published', flush=True)
        return

    ids = [int(f['id']) for f in catalog]
    progress = json.loads(STATE.read_text(encoding='utf-8')) if STATE.exists() else {}
    cursor = int(progress.get('cursor', 0)) % len(ids)
    from datetime import datetime, timezone, timedelta
    now = datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="minutes")
    for entry in catalog:
        prior = existing.get(int(entry['id']))
        if prior and entry.get('system') and not prior.get('system'):
            prior['system'] = entry['system']
    # Oldest attempt first. A failed lookup also moves to the tail.
    attempts = progress.get('attempts', {})
    ordered = ids[cursor:] + ids[:cursor]
    new_ids = set(ids) - {int(x['id']) for x in prior_catalog}
    def order(fid):
        last = attempts.get(str(fid), '')
        first = 0 if not last and fid in PRIORITY_IDS and fid not in existing else 1 if not last and fid in new_ids else 2
        return first, last, fid in existing
    selected = sorted(ordered, key=order)[:LIMIT]
    for fid in selected:
        attempts[str(fid)] = now
    success = 0
    updated = []
    for fid in selected:
        entry = next(x for x in catalog if int(x['id']) == fid)
        try:
            page = get(f'/formation/{fid}')
            heading = page.find(['h1', 'h2'])
            heading_text = heading.get_text(' ', strip=True) if heading else ''
            match = re.search(r'(.+?)\s*\((\d+(?:-\d+)+)\)', heading_text)
            name = match.group(1).strip() if match else entry['name']
            system = match.group(2) if match else entry.get('system', '')
            positions = []
            for pos in range(1, 12):
                rows = rows_for(get(f'/formation/{fid}/position/{pos}'))
                if not rows:
                    raise ValueError(f'No usable results for position {pos}')
                positions.append(rows)
            fresh = dict(updated_at=now, id=fid, name=name, system=system, positions=positions, url=f'{BASE}/formation/{fid}')
            previous = existing.get(fid, {})
            if previous.get('layout_status') == 'verified' and len(previous.get('layout', [])) == 11:
                fresh['layout'] = previous['layout']
                fresh['layout_status'] = 'verified'
                for key in ('layout_checked','layout_version'):
                    if key in previous:
                        fresh[key] = previous[key]
            if previous.get('layout_source') == 'rohm-config-v1' and len(previous.get('layout_raw', [])) == 11:
                for key in ('layout_raw', 'layout_source', 'layout_status', 'layout_checked'):
                    if key in previous:
                        fresh[key] = previous[key]
            entry.update(name=name, system=system)
            existing[fid] = fresh
            success += 1
            updated.append({'id': fid, 'name': name, 'system': system})
            write_json(DEST, [existing[k] for k in sorted(existing)])
            print(f'OK {fid}: {name} (11 positions)', flush=True)
        except (requests.RequestException, ValueError, IndexError, KeyError) as exc:
            print(f'SKIP {fid}: {exc}; previous results retained', flush=True)

    last = selected[-1] if selected else ids[cursor]
    next_cursor = (ids.index(last) + 1) % len(ids)
    if existing:
        write_json(DEST, [existing[k] for k in sorted(existing)])
    write_json(CATALOG, catalog)
    progress.update(layout_recent=[], layout_pending=[], layout_failed=[])
    progress.update(cursor=next_cursor, last_attempted_id=last, attempts=attempts,
                    catalog_count=len(ids), recent_updates=updated, last_run=now,
                    new_ids=sorted(new_ids), failed_ids=[i for i in selected if i not in {x['id'] for x in updated}])
    write_json(STATE, progress)
    print(f'Catalog {len(catalog)}; complete data {len(existing)}; successes {success}/{len(selected)}; next cursor {next_cursor}', flush=True)

if __name__ == '__main__':
    main()
