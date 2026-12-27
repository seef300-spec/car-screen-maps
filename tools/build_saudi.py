"""Build grouped Saudi offline map parts from a GCC OSM PBF.

Requires osmium-tool, pyosmium and shapely. Boundaries are GeoJSON ADM1.
"""
import argparse
import json
import re
import subprocess
import tempfile
from pathlib import Path

import osmium
from shapely.geometry import shape, mapping, box
from shapely.ops import unary_union
from make_map import build, package, REGIONS

ALIASES = {
    'riyadh': 'central', 'riyad': 'central', 'riyadhregion': 'central',
    'qassim': 'central', 'qaseem': 'central', 'qasym': 'central', 'qasim': 'central',
    'hail': 'central', 'hayel': 'central', 'hailregion': 'central',
    'eastern': 'east', 'easternprovince': 'east', 'easternregion': 'east', 'ashsharqiyah': 'east',
    'makkah': 'west', 'makkahprovince': 'west', 'makkahregion': 'west', 'mecca': 'west',
    'madinah': 'west', 'medina': 'west', 'madinahregion': 'west',
    'asir': 'south', 'aseer': 'south', 'asirregion': 'south',
    'jazan': 'south', 'jizan': 'south', 'jizanregion': 'south',
    'najran': 'south', 'albahah': 'south', 'bahah': 'south', 'baha': 'south',
    'tabuk': 'north', 'tabouk': 'north', 'northernborders': 'north',
    'northernbordersregion': 'north', 'hududashshamaliyah': 'north',
    'northernareas': 'north', 'jawf': 'north', 'aljawf': 'north', 'jouf': 'north',
}

def classify(name):
    key = re.sub('[^a-z]', '', str(name).lower())
    base = key.removesuffix('region').removesuffix('province').removesuffix('area')
    for candidate in (key, key.removeprefix('al'), base, base.removeprefix('al')):
        if candidate in ALIASES:
            return ALIASES[candidate]
    return None

def groups(path):
    features = json.loads(path.read_text(encoding='utf-8'))['features']
    if len(features) != 13:
        raise ValueError('Expected 13 Saudi administrative regions')
    grouped = {k: [] for k in REGIONS}
    for feature in features:
        props = feature['properties']
        name = props.get('shapeName', '')
        region = classify(name)
        if not region:
            raise ValueError(f'Unknown region: {name}')
        geom = shape(feature['geometry']).buffer(0)
        if geom.is_empty:
            raise ValueError(f'Empty region: {name}')
        grouped[region].append(geom)
    if sorted(map(len, grouped.values())) != [1, 2, 3, 3, 4]:
        raise ValueError('Unexpected region grouping')
    return {k: unary_union(v) for k, v in grouped.items()}

class Reader(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.elements = []
    def node(self, n):
        if n.location.valid():
            self.elements.append({'type': 'node', 'id': n.id, 'lat': n.location.lat,
                                  'lon': n.location.lon, 'tags': {t.k: t.v for t in n.tags}})
    def way(self, w):
        tags = {t.k: t.v for t in w.tags}
        if 'highway' in tags and tags.get('access') not in ('private', 'no'):
            self.elements.append({'type': 'way', 'id': w.id, 'tags': tags,
                                  'nodes': [n.ref for n in w.nodes]})
    def relation(self, r):
        tags = {t.k: t.v for t in r.tags}
        if tags.get('type') == 'restriction':
            self.elements.append({'type': 'relation', 'id': r.id, 'tags': tags,
                'members': [{'type': {'n':'node','w':'way','r':'relation'}[m.type],
                             'ref': m.ref, 'role': m.role} for m in r.members]})

def extract(source, target, *args):
    subprocess.run(['osmium', 'extract', '-s', 'complete_ways', '-O', '-o', str(target),
                    *map(str, args), str(source)], check=True)

def main():
    p = argparse.ArgumentParser()
    p.add_argument('source', type=Path)
    p.add_argument('boundaries', type=Path)
    p.add_argument('out', type=Path)
    args = p.parse_args()
    regions = groups(args.boundaries)
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for region, polygon in regions.items():
            geo = tmp / 'region.geojson'
            geo.write_text(json.dumps({'type':'Feature','properties':{},'geometry':mapping(polygon)}), encoding='utf-8')
            regional = tmp / 'region.osm.pbf'
            extract(args.source, regional, '-p', geo)
            west, south, east, north = polygon.bounds
            count = 0
            for x in range(int(west // 1), int(east // 1) + 1):
                for y in range(int(south // 1), int(north // 1) + 1):
                    if polygon.intersection(box(x, y, x + 1, y + 1)).area < 0.0001:
                        continue
                    part = tmp / 'part.osm.pbf'
                    extract(regional, part, '-b', f'{x},{y},{x+1},{y+1}')
                    reader = Reader()
                    reader.apply_file(str(part))
                    nodes = {e['id'] for e in reader.elements if e['type'] == 'node'}
                    if not any(e['type'] == 'way' and e.get('tags', {}).get('highway') in
                               ('motorway','trunk','primary','secondary','tertiary','residential','unclassified','living_street','service')
                               and sum(n in nodes for n in e.get('nodes', [])) >= 2
                               for e in reader.elements):
                        continue
                    map_id = f'{region}-{x}-{y}'
                    data = build({'elements': reader.elements}, f'{REGIONS[region][0]} {x} / {y}')
                    package(data, args.out, map_id, region)
                    count += 1
                    print(region, map_id, flush=True)
            if not count:
                raise ValueError(f'No map parts produced for {region}')
    print('All five groups built.', flush=True)

if __name__ == '__main__':
    main()
