"""The time zone of a place in the United States or Canada, from its state or province, town and (when known)
position. Most states and provinces have one zone (vrcrides/geo.py REGIONS); the ones with two or more are settled
here by town name first, then by position, then the region's main zone.

Town lists name the towns and cities of the region's other zone(s); positions follow the zone lines closely enough
for a car's town (a few miles near a line can go either way, and then the town list decides).
"""

import re

from .geo import DEFAULT_TZ, REGIONS, normalize_region

CHICAGO, DENVER, LA, NY = 'America/Chicago', 'America/Denver', 'America/Los_Angeles', 'America/New_York'


def _towns(text: str) -> frozenset:
    return frozenset(t.strip() for t in text.split(',') if t.strip())


# (country, region) -> list of (zone, towns, position rule(lat, lng) -> bool or None)
_SPLIT = {
    ('US', 'ID'): [(LA, _towns("coeur d'alene, post falls, hayden, sandpoint, moscow, lewiston, kellogg, wallace, "
                               "bonners ferry, rathdrum, grangeville, orofino, priest river, st. maries, "
                               "spirit lake, cottonwood, kamiah, plummer, osburn"),
                    lambda lat, lng: lat >= 45.45)],
    ('US', 'OR'): [('America/Boise', _towns('ontario, nyssa, vale, jordan valley, adrian, harper, juntura, brogan'),
                    lambda lat, lng: lng >= -118.25 and 42.0 <= lat <= 44.5)],
    ('US', 'FL'): [(NY, _towns('port st. joe, cape san blas, apalachicola, eastpoint, carrabelle, bristol'),
                    lambda lat, lng: lat <= 29.95 and lng >= -85.39),
                   (CHICAGO, _towns('pensacola, panama city, panama city beach, fort walton beach, destin, navarre, '
                                    'crestview, niceville, milton, marianna, defuniak springs, gulf breeze, '
                                    'lynn haven, callaway, mexico beach, chipley, bonifay, pace, valparaiso, '
                                    'santa rosa beach, freeport, blountstown, wewahitchka'),
                    lambda lat, lng: lng <= -85.05)],
    ('US', 'TX'): [(DENVER, _towns('el paso, horizon city, socorro, canutillo, anthony, fabens, sierra blanca, '
                                   'clint, san elizario, vinton, dell city'),
                    lambda lat, lng: lng <= -104.95)],
    ('US', 'KS'): [(DENVER, _towns('goodland, sharon springs, tribune, syracuse, kanorado, wallace, coolidge'),
                    lambda lat, lng: lng <= -101.48)],
    ('US', 'NE'): [(DENVER, _towns('scottsbluff, gering, sidney, alliance, chadron, ogallala, kimball, '
                                   'mitchell, bridgeport, crawford, rushville, hay springs, gordon, oshkosh, '
                                   'chappell, harrison, hemingford, morrill, minatare, grant, big springs'),
                    lambda lat, lng: lng <= -101.25)],
    ('US', 'SD'): [(DENVER, _towns('rapid city, spearfish, sturgis, belle fourche, hot springs, custer, lead, '
                                   'deadwood, box elder, hill city, keystone, wall, philip, fort pierre, '
                                   'lemmon, martin, kadoka, eagle butte, edgemont, newell'),
                    lambda lat, lng: lng <= -100.9)],
    ('US', 'ND'): [(DENVER, _towns('dickinson, bowman, beach, medora, belfield, hettinger, mott, new england, '
                                   'richardton, killdeer, scranton, rhame, marmarth, south heart, taylor, '
                                   'fort yates, selfridge, carson, elgin'),
                    lambda lat, lng: (lng <= -101.5 and lat <= 47.3) or (lat <= 46.6 and lng <= -100.65))],
    ('US', 'KY'): [(CHICAGO, _towns('bowling green, owensboro, paducah, hopkinsville, henderson, madisonville, '
                                    'murray, glasgow, mayfield, princeton, russellville, franklin, '
                                    'central city, greenville, benton, fort campbell, morganfield, '
                                    'leitchfield, scottsville, tompkinsville, columbia, burkesville, '
                                    'albany, oak grove, cadiz, marion, hartford, beaver dam, calvert city'),
                    lambda lat, lng: lng <= -85.95 or (lat <= 37.2 and lng <= -85.1))],
    ('US', 'TN'): [(NY, _towns('knoxville, chattanooga, johnson city, kingsport, bristol, cleveland, '
                               'morristown, maryville, oak ridge, sevierville, gatlinburg, pigeon forge, '
                               'athens, greeneville, elizabethton, alcoa, farragut, lenoir city, '
                               'harriman, dayton, collegedale, signal mountain, jefferson city, '
                               'newport, rogersville, la follette, jellico, kingston, madisonville'),
                    lambda lat, lng: lng >= -84.75 or (lat <= 35.4 and lng >= -85.45) or (lat <= 35.65 and lng >= -85.1))],
    ('US', 'IN'): [(CHICAGO, _towns('gary, hammond, east chicago, merrillville, valparaiso, michigan city, '
                                    'la porte, laporte, portage, crown point, schererville, hobart, highland, '
                                    'munster, griffith, dyer, st. john, chesterton, lowell, cedar lake, '
                                    'evansville, mount vernon, newburgh, boonville, princeton, tell city, '
                                    'rockport, poseyville, rensselaer, knox, kentland'),
                    lambda lat, lng: (lat >= 40.7 and lng <= -86.75) or (lat <= 38.2 and lng <= -86.6)
                    or (lat <= 38.55 and lng <= -87.45))],
    ('US', 'MI'): [(CHICAGO, _towns('ironwood, iron mountain, menominee, iron river, kingsford, bessemer, '
                                    'wakefield, norway, crystal falls, stephenson, quinnesec'),
                    lambda lat, lng: lng <= -89.4 or (lat <= 46.3 and lng <= -87.55))],
    ('US', 'AK'): [('America/Adak', _towns('adak, atka'),
                    lambda lat, lng: lng <= -169.5)],
    ('US', 'AZ'): [(DENVER, _towns('window rock, tuba city, chinle, kayenta, ganado, fort defiance, '
                                   'many farms, shonto, dennehotso, teec nos pos, lukachukai, round rock, '
                                   'rough rock, st. michaels, sawmill, pinon, red valley'), None)],
    ('US', 'NV'): [(DENVER, _towns('west wendover, jackpot, owyhee, mountain city, jarbidge'), None)],
    ('CA', 'BC'): [('America/Creston', _towns('creston, yahk, wynndel, erickson'),
                    lambda lat, lng: lat <= 49.3 and -116.75 <= lng <= -116.35),
                   ('America/Edmonton', _towns('cranbrook, fernie, golden, invermere, kimberley, sparwood, '
                                               'elkford, radium hot springs, canal flats, jaffray'),
                    lambda lat, lng: lng >= -116.6 and lat <= 51.8),
                   ('America/Dawson_Creek', _towns('dawson creek, fort st. john, fort st john, chetwynd, '
                                                   'taylor, hudson\'s hope, pouce coupe, tumbler ridge'),
                    lambda lat, lng: lng >= -122.5 and 55.0 <= lat < 58.0),
                   ('America/Fort_Nelson', _towns('fort nelson'), lambda lat, lng: lat >= 58.0 and lng >= -124.5)],
    ('CA', 'SK'): [('America/Edmonton', _towns('lloydminster'), None)],
    ('CA', 'ON'): [('America/Atikokan', _towns('atikokan'),
                    lambda lat, lng: 48.6 <= lat <= 49.0 and -92.0 <= lng <= -91.0),
                   ('America/Winnipeg', _towns('kenora, dryden, fort frances, sioux lookout, rainy river, '
                                               'red lake, emo, ear falls, keewatin, vermilion bay'),
                    lambda lat, lng: lng <= -90.0)],
    ('CA', 'QC'): [('America/Halifax', _towns('iles-de-la-madeleine, cap-aux-meules, havre-aubert, '
                                              'grande-entree, fatima, magdalen islands'),
                    lambda lat, lng: lat <= 47.9 and lng >= -62.3),
                   ('America/Blanc-Sablon', _towns('blanc-sablon, lourdes-de-blanc-sablon, '
                                                   'saint-augustin, chevery, harrington harbour'),
                    lambda lat, lng: lng >= -61.7 and lat >= 50.0)],
    ('CA', 'NL'): [('America/Goose_Bay', _towns('happy valley-goose bay, goose bay, labrador city, wabush, nain, '
                                                'churchill falls, north west river, hopedale, makkovik, '
                                                'postville, rigolet, sheshatshiu, natuashish, cartwright'),
                    lambda lat, lng: lat >= 53.55 or (lat >= 51.8 and lng <= -57.5))],
    ('CA', 'NU'): [('America/Rankin_Inlet', _towns('rankin inlet, arviat, baker lake, chesterfield inlet, '
                                                   'whale cove, naujaat, coral harbour'),
                    lambda lat, lng: -102.0 < lng <= -85.0),
                   ('America/Cambridge_Bay', _towns('cambridge bay, kugluktuk, gjoa haven, taloyoak'),
                    lambda lat, lng: lng <= -102.0)],
}


def _town_key(city: str) -> str:
    text = (city or '').strip().lower().replace('\u2019', "'")
    text = re.sub(r'\b(saint|st)\.?\s+', 'st. ', text)
    return re.sub(r'\s+', ' ', text)


def timezone_for_place(country: str | None, region: str | None, city: str = '', lat=None, lng=None) -> str:
    """IANA zone for a place: town name first, then position, then the state's or province's main zone."""
    country = (country or 'US').upper()
    code = normalize_region(country, region)
    if not code:
        return DEFAULT_TZ.get(country, 'UTC')
    main = REGIONS[country][code][1]
    rules = _SPLIT.get((country, code), [])
    town = _town_key(city)
    if town:
        for zone, towns, _rule in rules:
            if town in towns:
                return zone
    if lat is not None and lng is not None:
        lat, lng = float(lat), float(lng)
        for zone, _towns_, rule in rules:
            if rule is not None and rule(lat, lng):
                return zone
    return main
