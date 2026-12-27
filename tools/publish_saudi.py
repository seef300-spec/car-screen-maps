"""Merge validated generated parts into the map repository without removing old files."""
import json
import shutil
import sys
from pathlib import Path

source, repo = map(Path, sys.argv[1:3])
catalog = json.loads((source / 'maps.json').read_text(encoding='utf-8'))['maps']
if {m.get('region') for m in catalog} != {'central', 'east', 'west', 'south', 'north'}:
    raise ValueError('All five regions must be present')
for item in catalog:
    path = source / item['file']
    if path.parent != source or not path.is_file() or path.stat().st_size != item['size']:
        raise ValueError('Invalid map file')
dest = repo / 'saudi'
dest.mkdir(exist_ok=True)
for item in catalog:
    shutil.copy2(source / item['file'], dest / item['file'])
    item['file'] = 'saudi/' + item['file']
listing = repo / 'maps.json'
old = json.loads(listing.read_text(encoding='utf-8'))['maps'] if listing.exists() else []
ids = {m['id'] for m in catalog}
# Keep the existing Eastern map available until the new catalog has been tested.
merged = [m for m in old if m['id'] not in ids] + catalog
listing.write_text(json.dumps({'v': 1, 'maps': merged}, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
