"""Build vrcrides/data/places.json.gz from the free GeoNames downloads (CC BY 4.0, no key).

Usage: python scripts/build_places.py RAW_DIR
RAW_DIR holds cities1000.txt, US.txt, CA.txt (from cities1000.zip, US.zip, CA.zip) and
admin1CodesASCII.txt, from https://download.geonames.org/export/dump/ and /export/zip/.
Keeps only US and Canada, and only what search needs: name, state or province, country,
coordinates rounded to 2 decimals (about 1 km) and population for ranking.
"""

import gzip
import json
import sys
from collections import defaultdict
from pathlib import Path

CA_ADMIN = {'01': 'AB', '02': 'BC', '03': 'MB', '04': 'NB', '05': 'NL', '07': 'NS', '08': 'ON', '09': 'PE',
            '10': 'QC', '11': 'SK', '12': 'YT', '13': 'NT', '14': 'NU'}


def build(raw: Path) -> dict:
    names = {}
    for line in (raw / 'admin1CodesASCII.txt').read_text(encoding='utf-8').splitlines():
        key, name, *_ = line.split('\t')
        country, code = key.split('.')
        if country == 'US':
            names[('US', code)] = name
        elif country == 'CA' and code in CA_ADMIN:
            names[('CA', CA_ADMIN[code])] = name

    towns, weight = [], defaultdict(lambda: [0.0, 0.0, 0.0])
    for line in (raw / 'cities1000.txt').read_text(encoding='utf-8').splitlines():
        f = line.split('\t')
        country, admin = f[8], f[10]
        if country not in ('US', 'CA') or f[6] != 'P':
            continue
        state = CA_ADMIN.get(admin) if country == 'CA' else admin
        if (country, state) not in names:
            continue
        lat, lng, pop = float(f[4]), float(f[5]), int(f[14] or 0)
        towns.append([f[2], state, country, round(lat, 2), round(lng, 2), pop])
        w = weight[(country, state)]
        w[0] += (pop + 1) * lat
        w[1] += (pop + 1) * lng
        w[2] += pop + 1
    towns.sort(key=lambda t: (-t[5], t[0]))

    states = []
    for (country, code), name in sorted(names.items()):
        w = weight.get((country, code))
        if w:
            states.append([code, name, country, round(w[0] / w[2], 2), round(w[1] / w[2], 2)])

    postal = []
    for country in ('US', 'CA'):
        for line in (raw / f'{country}.txt').read_text(encoding='utf-8').splitlines():
            f = line.split('\t')
            if len(f) < 11 or not f[9] or not f[4] or (country, f[4]) not in names:
                continue
            place = f[2].split(' (')[0] if country == 'CA' else f[2]
            postal.append([f[1], place, f[4], country, round(float(f[9]), 2), round(float(f[10]), 2)])
    return {'source': 'GeoNames, CC BY 4.0', 'states': states, 'towns': towns, 'postal': postal}


if __name__ == '__main__':
    raw = Path(sys.argv[1])
    out = Path(__file__).resolve().parent.parent / 'vrcrides' / 'data' / 'places.json.gz'
    data = build(raw)
    with gzip.open(out, 'wt', encoding='utf-8', compresslevel=9) as fh:
        json.dump(data, fh, separators=(',', ':'), ensure_ascii=True)
    print(out, out.stat().st_size, {k: len(v) for k, v in data.items() if isinstance(v, list)})
