#!/usr/bin/env python3
"""Медия Контрол — страницата в App Store от store/appstore.json и store/listing.md (App Store Connect API).

python3 scripts/store.py check   — само проверява дължините и картинките, без мрежа
python3 scripts/store.py apply   — текстове, категории, снимки; закача последния обработен билд. НЕ подава за преглед.
Променливи за apply: ASC_KEY_ID, ASC_ISSUER_ID, ASC_KEY_PATH.
"""
import hashlib
import json
import os
import re
import struct
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(ROOT, 'store', 'appstore.json'), encoding='utf-8'))
LISTING = open(os.path.join(ROOT, 'store', 'listing.md'), encoding='utf-8').read()
SHOTS = os.path.join(ROOT, 'store', 'screenshots')
SIZES = {'APP_IPHONE_67': {(1320, 2868), (1290, 2796), (1260, 2736)}, 'APP_IPAD_PRO_3GEN_129': {(2064, 2752), (2048, 2732)}}
LIMITS = {'name': 30, 'subtitle': 30, 'keywords': 100, 'promotionalText': 170, 'description': 4000}


def section(title):
    m = re.search(r'^## ' + re.escape(title) + r'[^\n]*\n(.*?)(?=^## |\Z)', LISTING, re.S | re.M)
    if not m:
        sys.exit('store/listing.md: няма раздел „%s“' % title)
    text = m.group(1).strip()
    # първият ред с бележка за нас (Guideline …) не е за магазина
    return re.sub(r'\A[^\n]*Guideline[^\n]*\n+', '', text).strip()


def texts(loc):
    t = CFG['locales'][loc]
    return dict(name=t['name'], subtitle=t['subtitle'], keywords=t['keywords'], promotionalText=t['promotionalText'],
                description='\n\n'.join(section(s) for s in t['descriptionFrom']))


def png_size(path):
    with open(path, 'rb') as f:
        head = f.read(24)
    return struct.unpack('>II', head[16:24])


def check():
    bad = 0
    for loc in CFG['locales']:
        for k, v in texts(loc).items():
            n = len(v)
            ok = 0 < n <= LIMITS[k]
            bad += not ok
            print('%-6s %-16s %4d / %d %s' % (loc, k, n, LIMITS[k], '' if ok else '  <-- ТВЪРДЕ ДЪЛГО'))
        if re.search(r'android|google play', texts(loc)['description'] + texts(loc)['promotionalText'] + texts(loc)['keywords'], re.I):
            bad += 1
            print('%s: споменава друга платформа (Guideline 2.3.10)' % loc)
    for typ, names in CFG['screenshots'].items():
        for n in names:
            s = png_size(os.path.join(SHOTS, n))
            ok = s in SIZES[typ]
            bad += not ok
            print('%-22s %-26s %s %s' % (typ, n, s, '' if ok else '  <-- ГРЕШЕН РАЗМЕР'))
    if bad:
        sys.exit('%d проблема' % bad)
    print('всичко е в рамките')


def apply():
    sys.path.insert(0, os.path.join(ROOT, 'scripts'))
    from asc import req
    app = next(a for a in req('GET', '/apps?filter[bundleId]=%s' % CFG['bundleId'])['data'] if a['attributes']['bundleId'] == CFG['bundleId'])
    aid = app['id']
    editable = ('PREPARE_FOR_SUBMISSION', 'DEVELOPER_REJECTED', 'REJECTED', 'METADATA_REJECTED', 'INVALID_BINARY')

    # версията
    vs = req('GET', '/apps/%s/appStoreVersions?filter[platform]=IOS&limit=20' % aid)['data']
    v = next((x for x in vs if (x['attributes'].get('appVersionState') or x['attributes'].get('appStoreState')) in editable), None)
    if not v:
        sys.exit('::error::Няма версия, която може да се редактира: %s' % [x['attributes'].get('appVersionState') for x in vs])
    vid = v['id']
    req('PATCH', '/appStoreVersions/' + vid, {'data': {'type': 'appStoreVersions', 'id': vid,
        'attributes': {'versionString': CFG['version'], 'copyright': CFG['copyright']}}})
    print('версия %s: %s' % (CFG['version'], vid))
    have = {x['attributes']['locale']: x['id'] for x in req('GET', '/appStoreVersions/%s/appStoreVersionLocalizations?limit=50' % vid)['data']}
    for loc in CFG['locales']:
        t = texts(loc)
        at = {'description': t['description'], 'keywords': t['keywords'], 'promotionalText': t['promotionalText'],
              'supportUrl': CFG['supportUrl'], 'marketingUrl': CFG['marketingUrl']}
        if loc in have:
            req('PATCH', '/appStoreVersionLocalizations/' + have[loc], {'data': {'type': 'appStoreVersionLocalizations', 'id': have[loc], 'attributes': at}})
        else:
            have[loc] = req('POST', '/appStoreVersionLocalizations', {'data': {'type': 'appStoreVersionLocalizations', 'attributes': dict(at, locale=loc),
                'relationships': {'appStoreVersion': {'data': {'type': 'appStoreVersions', 'id': vid}}}}})['data']['id']
        print('текстове: ' + loc)

    # името, подзаглавието, поверителността, категориите
    infos = req('GET', '/apps/%s/appInfos' % aid)['data']
    info = next((i for i in infos if (i['attributes'].get('state') or i['attributes'].get('appStoreState')) in editable), infos[0])
    req('PATCH', '/appInfos/' + info['id'], {'data': {'type': 'appInfos', 'id': info['id'], 'relationships': {
        'primaryCategory': {'data': {'type': 'appCategories', 'id': CFG['primaryCategory']}},
        'secondaryCategory': {'data': {'type': 'appCategories', 'id': CFG['secondaryCategory']}}}}})
    il = {x['attributes']['locale']: x['id'] for x in req('GET', '/appInfos/%s/appInfoLocalizations?limit=50' % info['id'])['data']}
    for loc in CFG['locales']:
        t = texts(loc)
        at = {'name': t['name'], 'subtitle': t['subtitle'], 'privacyPolicyUrl': CFG['privacyPolicyUrl']}
        if loc in il:
            req('PATCH', '/appInfoLocalizations/' + il[loc], {'data': {'type': 'appInfoLocalizations', 'id': il[loc], 'attributes': at}})
        else:
            req('POST', '/appInfoLocalizations', {'data': {'type': 'appInfoLocalizations', 'attributes': dict(at, locale=loc),
                'relationships': {'appInfo': {'data': {'type': 'appInfos', 'id': info['id']}}}}})
        print('име и подзаглавие: %s — %s' % (loc, t['name']))

    # права върху съдържанието и възрастова оценка
    if CFG.get('contentRights'):
        req('PATCH', '/apps/' + aid, {'data': {'type': 'apps', 'id': aid, 'attributes': {'contentRightsDeclaration': CFG['contentRights']}}})
        print('права върху съдържанието: ' + CFG['contentRights'])
    ar = req('GET', '/appInfos/%s/ageRatingDeclaration' % info['id'])['data']
    if CFG.get('ageRating'):
        unknown = [k for k in CFG['ageRating'] if k not in ar['attributes']]
        if unknown:
            print('::warning::Непознати въпроси за възраст: %s' % unknown)
        ar = req('PATCH', '/ageRatingDeclarations/' + ar['id'], {'data': {'type': 'ageRatingDeclarations', 'id': ar['id'],
            'attributes': {k: v for k, v in CFG['ageRating'].items() if k not in unknown}}})['data']
    print('възраст: ' + json.dumps(ar['attributes'], sort_keys=True))

    # снимките
    lid = have[CFG['screenshotsLocale']]
    sets = {s['attributes']['screenshotDisplayType']: s['id'] for s in req('GET', '/appStoreVersionLocalizations/%s/appScreenshotSets?limit=50' % lid)['data']}
    for typ, names in CFG['screenshots'].items():
        sid = sets.get(typ) or req('POST', '/appScreenshotSets', {'data': {'type': 'appScreenshotSets', 'attributes': {'screenshotDisplayType': typ},
            'relationships': {'appStoreVersionLocalization': {'data': {'type': 'appStoreVersionLocalizations', 'id': lid}}}}})['data']['id']
        blobs = [(n, open(os.path.join(SHOTS, n), 'rb').read()) for n in names]
        want = [hashlib.md5(b).hexdigest() for _, b in blobs]
        cur = req('GET', '/appScreenshotSets/%s/appScreenshots?limit=50' % sid)['data']
        if [c['attributes'].get('sourceFileChecksum') for c in cur] == want:
            print('снимки %s: вече са качени' % typ)
            continue
        for c in cur:
            req('DELETE', '/appScreenshots/' + c['id'])
        ids = []
        for (n, b), md5 in zip(blobs, want):
            s = req('POST', '/appScreenshots', {'data': {'type': 'appScreenshots', 'attributes': {'fileName': n, 'fileSize': len(b)},
                'relationships': {'appScreenshotSet': {'data': {'type': 'appScreenshotSets', 'id': sid}}}}})['data']
            for op in s['attributes']['uploadOperations']:
                r = urllib.request.Request(op['url'], data=b[op['offset']:op['offset'] + op['length']], method=op['method'],
                                           headers={h['name']: h['value'] for h in op['requestHeaders']})
                urllib.request.urlopen(r, timeout=120).read()
            req('PATCH', '/appScreenshots/' + s['id'], {'data': {'type': 'appScreenshots', 'id': s['id'], 'attributes': {'uploaded': True, 'sourceFileChecksum': md5}}})
            ids.append(s['id'])
        for sh in ids:
            for _ in range(40):
                st = req('GET', '/appScreenshots/' + sh)['data']['attributes']['assetDeliveryState']
                if st['state'] in ('COMPLETE', 'FAILED'):
                    break
                time.sleep(3)
            if st['state'] != 'COMPLETE':
                print('::error::Снимка %s: %s' % (sh, st))
                raise SystemExit(1)
        req('PATCH', '/appScreenshotSets/%s/relationships/appScreenshots' % sid, {'data': [{'type': 'appScreenshots', 'id': i} for i in ids]})
        print('снимки %s: %d качени' % (typ, len(ids)))

    # последният обработен билд
    b = req('GET', '/builds?filter[app]=%s&filter[processingState]=VALID&sort=-uploadedDate&limit=1' % aid)['data']
    if b:
        req('PATCH', '/appStoreVersions/%s/relationships/build' % vid, {'data': {'type': 'builds', 'id': b[0]['id']}})
        print('билд: %s' % b[0]['attributes']['version'])
    else:
        print('::warning::Още няма обработен билд — пусни задачата пак, след като билдът се обработи.')


if __name__ == '__main__':
    what = sys.argv[1] if len(sys.argv) > 1 else ''
    if what == 'check':
        check()
    elif what == 'apply':
        check()
        apply()
    else:
        print(__doc__)
        raise SystemExit(2)
