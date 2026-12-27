#!/usr/bin/env python3
"""Turns OpenStreetMap data (Overpass JSON) into what the app downloads: dist/<id>.zip and the list dist/maps.json.

  python -I tools/make_map.py --query   SOUTH,WEST,NORTH,EAST      print the Overpass query
  python -I tools/make_map.py --fetch   SOUTH,WEST,NORTH,EAST raw.json   download that area
  python -I tools/make_map.py raw.json --id riyadh --name "الرياض"  build the map

Map data is (c) OpenStreetMap contributors, ODbL: https://www.openstreetmap.org/copyright
"""
import argparse
import hashlib
import json
import math
import re
import sys
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

OVERPASS = 'https://overpass-api.de/api/interpreter'
REGIONS = {
    'central': ('الرياض', 'القصيم', 'حائل'),
    'east': ('الشرقية',),
    'west': ('مكة المكرمة', 'المدينة المنورة'),
    'south': ('عسير', 'جازان', 'نجران', 'الباحة'),
    'north': ('تبوك', 'الحدود الشمالية', 'الجوف'),
}
CLASSES = {
    'motorway': 0, 'trunk': 1, 'primary': 2, 'secondary': 3, 'tertiary': 4,
    'unclassified': 5, 'residential': 5, 'living_street': 6, 'service': 6,
    'motorway_link': 7, 'trunk_link': 7, 'primary_link': 7, 'secondary_link': 7, 'tertiary_link': 7,
}
ONEWAY, ROUNDABOUT = 1, 2


def query(box):
    area = f'({box})'
    roads = '^(' + '|'.join(CLASSES) + ')$'
    return (f'[out:json][timeout:300];'
            f'way["highway"~"{roads}"]{area}->.roads;'
            f'(.roads; >;);out body qt;'
            f'rel(bw.roads)["type"="restriction"];out body;'
            f'(node["name"]["amenity"]{area};node["name"]["shop"]{area};node["name"]["place"]{area};'
            f'node["name"]["tourism"]{area};node["name"]["leisure"]{area};);out body;'
            f'way["amenity"~"^(hospital|fuel)$"]{area};out center;')


def kind_of(tags, label):
    """'h' for a hospital, 'f' for a fuel station. Dental and animal clinics tagged as hospitals are left out:
    someone looking for the nearest hospital may have an emergency."""
    if tags.get('amenity') == 'fuel':
        return 'f'
    if tags.get('amenity') == 'hospital' and not re.search('أسنان|اسنان|بيطري|[Dd]ental|DENTAL|[Vv]eterinar', label):
        return 'h'
    return ''


def build(raw, name):
    nodes, ways, relations, places = {}, [], [], []
    for el in raw['elements']:
        tags = el.get('tags', {})
        if el['type'] == 'node':
            nodes[el['id']] = (el['lat'], el['lon'])
            label = tags.get('name:ar') or tags.get('name')
            if label and any(k in tags for k in ('amenity', 'shop', 'place', 'tourism', 'leisure')):
                places.append((el['id'], label, kind_of(tags, label)))
        elif el['type'] == 'way' and 'center' in el:          # a hospital or station drawn as a building
            label = tags.get('name:ar') or tags.get('name') or ('محطة وقود' if tags.get('amenity') == 'fuel' else '')
            if label and kind_of(tags, label):
                key = ('area', el['id'])
                nodes[key] = (el['center']['lat'], el['center']['lon'])
                places.append((key, label, kind_of(tags, label)))
        elif el['type'] == 'way' and tags.get('highway') in CLASSES:
            if tags.get('access') not in ('private', 'no'):
                ways.append(el)
        elif el['type'] == 'relation':
            relations.append(el)

    used = [n for w in ways for n in w['nodes'] if n in nodes]
    if not used:
        sys.exit('No streets in this file.')
    lats = [nodes[n][0] for n in used]
    lngs = [nodes[n][1] for n in used]
    lat0, lng0 = round((min(lats) + max(lats)) / 2, 5), round((min(lngs) + max(lngs)) / 2, 5)

    def units(n):
        lat, lng = nodes[n]
        return round((lat - lat0) * 1e5), round((lng - lng0) * 1e5)

    index, flat, last = {}, [], (0, 0)
    names, name_index, out_ways, way_index = [], {}, [], {}
    for w in ways:
        tags = w.get('tags', {})
        refs = [n for n in w['nodes'] if n in nodes]
        if len(refs) < 2:
            continue
        cls = CLASSES[tags['highway']]
        roundabout = tags.get('junction') in ('roundabout', 'circular')
        oneway = tags.get('oneway')
        flags = ROUNDABOUT if roundabout else 0
        if oneway == '-1':
            refs.reverse()
            flags |= ONEWAY
        elif oneway in ('yes', 'true', '1') or (oneway != 'no' and (roundabout or tags['highway'] == 'motorway')):
            flags |= ONEWAY

        ids = []
        for n in refs:
            if n not in index:
                index[n] = len(index)
                point = units(n)
                flat += [point[0] - last[0], point[1] - last[1]]
                last = point
            ids.append(index[n])

        label = tags.get('name:ar') or tags.get('name') or tags.get('ref')
        if label and label not in name_index:
            name_index[label] = len(names)
            names.append(label)
        way_index[w['id']] = len(out_ways)
        deltas = [ids[0]] + [b - a for a, b in zip(ids, ids[1:])]
        out_ways.append([cls, name_index.get(label, -1) if label else -1, flags] + deltas)

    restrictions = []
    for r in relations:
        kind = r.get('tags', {}).get('restriction', '')
        members = {m['role']: m for m in r.get('members', [])}
        source, via, target = members.get('from'), members.get('via'), members.get('to')
        if not (kind.startswith(('no_', 'only_')) and source and via and target):
            continue
        # Restrictions that go through a whole street (via way) are not supported yet.
        if via['type'] != 'node' or via['ref'] not in index:
            continue
        if source['ref'] in way_index and target['ref'] in way_index:
            restrictions.append([way_index[source['ref']], index[via['ref']], way_index[target['ref']],
                                 1 if kind.startswith('only_') else 0])

    return {
        'name': name, 'lat0': lat0, 'lng0': lng0, 'nodes': flat, 'names': names, 'ways': out_ways,
        'places': [[label, *units(n), *([kind] if kind else [])] for n, label, kind in places], 'restr': restrictions,
    }


TILE = 1000                       # side of a map square, metres
MAJOR = {0, 1, 2, 3, 7}           # still drawn when zoomed far out


def pieces(data):
    """Every street as a list of points in whole metres (same projection as mapcore.js)."""
    kx = 111320 * math.cos(math.radians(data['lat0'])) * 1e-5
    ky = 110540 * 1e-5
    xy, lat, lng = [], 0, 0
    flat = data['nodes']
    for i in range(0, len(flat), 2):
        lat += flat[i]
        lng += flat[i + 1]
        xy.append((round(lng * kx), round(lat * ky)))
    for way in data['ways']:
        cls, name, deltas = way[0], way[1], way[3:]
        ids, at = [], 0
        for d in deltas:
            at += d
            ids.append(at)
        yield cls, name, [xy[n] for n in ids]


def places(data):
    kx = 111320 * math.cos(math.radians(data['lat0'])) * 1e-5
    ky = 110540 * 1e-5
    return [(name, round(lng * kx), round(lat * ky), *rest) for name, lat, lng, *rest in data['places']]


class Square:
    """One map square: its own short list of names, its streets and its places."""

    def __init__(self):
        self.names, self.index, self.ways, self.spots = [], {}, [], []

    def add(self, cls, name, points):
        if name and name not in self.index:
            self.index[name] = len(self.names)
            self.names.append(name)
        line = [cls, self.index[name] if name else -1, points[0][0], points[0][1]]
        for (ax, ay), (bx, by) in zip(points, points[1:]):
            line += [bx - ax, by - ay]
        self.ways.append(line)

    def data(self):
        return {'n': self.names, 'w': self.ways, 'p': self.spots}


def squares(data):
    tiles, overview = {}, Square()
    for cls, name_index, points in pieces(data):
        name = data['names'][name_index] if name_index >= 0 else ''
        if cls in MAJOR:
            overview.add(cls, name, points)
        runs = {}                                  # square -> runs of consecutive segments inside it
        for k, ((ax, ay), (bx, by)) in enumerate(zip(points, points[1:])):
            for i in range(min(ax, bx) // TILE, max(ax, bx) // TILE + 1):
                for j in range(min(ay, by) // TILE, max(ay, by) // TILE + 1):
                    found = runs.setdefault((i, j), [])
                    if found and found[-1][0] == k:
                        found[-1][0] = k + 1
                        found[-1][1].append(points[k + 1])
                    else:
                        found.append([k + 1, [points[k], points[k + 1]]])
        for key, found in runs.items():
            square = tiles.setdefault(key, Square())
            for _, run in found:
                square.add(cls, name, run)
    for name, x, y, *rest in places(data):
        tiles.setdefault((x // TILE, y // TILE), Square()).spots.append([name, x, y, *rest])
    return {f'{i}_{j}': square.data() for (i, j), square in tiles.items()}, overview.data()


def package(data, out_dir, map_id, region=None):
    """Writes <id>.zip and adds (or refreshes) its line in maps.json, the list the app reads."""
    def encode(value):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')

    tiles, overview = squares(data)
    meta = {'v': 2, 'name': data['name'], 'lat0': data['lat0'], 'lng0': data['lng0'], 'tile': TILE,
            'tiles': sorted(tiles)}
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f'{map_id}.zip'
    temporary = target.with_suffix('.zip.tmp')
    with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr('meta.json', encode(meta))
        bundle.writestr('graph.json', encode(data))
        bundle.writestr('overview.json', encode(overview))
        for key, square in tiles.items():
            bundle.writestr(f't/{key}.json', encode(square))
    # Match the limits enforced by MapStore. Oversized regions need smaller parts.
    with zipfile.ZipFile(temporary) as bundle:
        unpacked = sum(item.file_size for item in bundle.infolist())
    if temporary.stat().st_size > 80 * 1024 * 1024 or unpacked > 400 * 1024 * 1024:
        temporary.unlink()
        raise ValueError('Map exceeds app limits; split the region into smaller parts.')
    temporary.replace(target)

    lat = lng = 0
    lats, lngs = [], []
    for i in range(0, len(data['nodes']), 2):
        lat += data['nodes'][i]
        lng += data['nodes'][i + 1]
        lats.append(data['lat0'] + lat * 1e-5)
        lngs.append(data['lng0'] + lng * 1e-5)
    content = target.read_bytes()
    entry = {'id': map_id, 'name': data['name'], 'file': target.name, 'size': len(content),
             'sha256': hashlib.sha256(content).hexdigest(),
             'box': [round(min(lngs), 4), round(min(lats), 4), round(max(lngs), 4), round(max(lats), 4)]}
    if region:
        if region not in REGIONS:
            raise ValueError('Unknown region')
        entry['region'] = region

    listing = out_dir / 'maps.json'
    old = json.loads(listing.read_text(encoding='utf-8'))['maps'] if listing.exists() else []
    maps = [m for m in old if m['id'] != map_id] + [entry]
    listing.write_text(json.dumps({'v': 1, 'maps': maps}, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    return entry, len(tiles)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('source', nargs='?', help='Overpass JSON file')
    parser.add_argument('--name', default='الخريطة')
    parser.add_argument('--id', default='map', help='file name of this map, latin letters')
    parser.add_argument('--region', choices=REGIONS, help='Saudi region group for the app catalog')
    parser.add_argument('--out', default=str(Path(__file__).resolve().parent.parent / 'dist'))
    parser.add_argument('--query', metavar='BOX')
    parser.add_argument('--fetch', nargs=2, metavar=('BOX', 'FILE'))
    args = parser.parse_args()

    if args.query:
        print(query(args.query))
    elif args.fetch:
        box, target = args.fetch
        request = urllib.request.Request(OVERPASS, data=urllib.parse.urlencode({'data': query(box)}).encode(),
                                         headers={'User-Agent': 'car-screen-map-builder'})
        with urllib.request.urlopen(request, timeout=600) as response:
            Path(target).write_bytes(response.read())
        print(f'Saved {target} ({Path(target).stat().st_size / 1e6:.1f} MB)')
    elif args.source:
        if not re.fullmatch(r'[a-z0-9-]+', args.id):
            sys.exit('--id may only use a-z, 0-9 and -')
        data = build(json.loads(Path(args.source).read_text(encoding='utf-8')), args.name)
        entry, count = package(data, Path(args.out), args.id, args.region)
        print(f'{len(data["ways"])} streets, {len(data["places"])} places, {count} squares '
              f'-> {Path(args.out) / entry["file"]} ({entry["size"] / 1e6:.1f} MB)')
    else:
        parser.print_help()


if __name__ == '__main__':
    main()
