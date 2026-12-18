"""Read the 11 numbered pitch coordinates from the public Rohm formation config."""
import json
import math
import os
import re
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.request import urlopen
from urllib.error import HTTPError, URLError

DEST = Path(__file__).with_name('formations.json')
STATE = DEST.with_name('formations_progress.json')
BATCH = max(1, min(int(os.getenv('LAYOUT_BATCH', '3')), 10))
BASE = 'https://rohm.websoccer.info/formation/'
SOURCE = 'rohm-config-v1'

def parse_points(html):
    found = re.search(r'\bformation_config\s*=\s*', html)
    if not found:
        raise ValueError('No formation config')
    config, _ = json.JSONDecoder().raw_decode(html[found.end():])
    points = {}
    for row in config.get('position_list', []):
        n = row.get('position_no')
        if n is None or isinstance(n, int) and n not in range(1, 12):
            continue
        if type(n) is not int or n in points:
            raise ValueError('Invalid position number')
        x,y = row.get('point_x'),row.get('point_y')
        if not all(type(v) in (int,float) and math.isfinite(v) for v in (x,y)) or not (0 <= x <= 330 and 0 <= y <= 345):
            raise ValueError('Invalid point')
        points[n] = (x,y)
    if len(points) != 11 or len(set(points.values())) != 11 or points[1][1] <= max(points[i][1] for i in range(2,12)):
        raise ValueError('Incomplete pitch')
    return [points[i] for i in range(1,12)]

def save(path,data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data,ensure_ascii=False,separators=(',',':')),encoding='utf-8')
    tmp.replace(path)

def main():
    if not DEST.exists():
        return
    data = json.loads(DEST.read_text(encoding='utf-8'))
    state = json.loads(STATE.read_text(encoding='utf-8')) if STATE.exists() else {}
    attempts = state.setdefault('layout_attempts',{})
    now = datetime.now(timezone(timedelta(hours=9))).isoformat(timespec='minutes')
    order = [61,118,125]
    batch = sorted(data,key=lambda f:(f.get('layout_source') == SOURCE, str(f['id']) in attempts,
                  order.index(f['id']) if f['id'] in order and str(f['id']) not in attempts else len(order),
                  attempts.get(str(f['id']),'')))[:BATCH]
    state.update(layout_recent=[],layout_failed=[],layout_pending=[f['id'] for f in batch])
    for f in batch:
        fid = f['id']
        attempts[str(fid)] = now
        try:
            with urlopen(BASE+str(int(fid)),timeout=20) as resp:
                html=resp.read().decode('utf-8')
            points = parse_points(html)
            f.update(layout_raw=points,layout_status='verified',layout_source=SOURCE,layout_checked=now)
            state['layout_recent'].append(f['name'])
            save(DEST,data)
            print('Layout',fid,'OK: all 11 numbered positions',flush=True)
        except (URLError, OSError, ValueError, TypeError) as e:
            if isinstance(e,HTTPError) and e.code in (403,429):
                print('Layout collection paused: HTTP',e.code,flush=True)
                break
            state['layout_failed'].append(fid)
            print('Layout',fid,'retained:',e,flush=True)
        state['layout_pending'].remove(fid)
        time.sleep(2.5)
    save(STATE,state)
if __name__ == '__main__':
    main()
