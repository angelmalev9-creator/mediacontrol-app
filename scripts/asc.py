#!/usr/bin/env python3
"""Медия Контрол — App Store Connect API от GitHub Actions (ключът е в тайните на репото, тук не се пише никъде).

python3 scripts/asc.py prepare <bundle id> <име>
  - намира или регистрира Bundle ID-то (Identifiers) и отпечатва TEAM_ID=<seedId> за xcodebuild;
  - проверява има ли приложение с това Bundle ID в App Store Connect (без него качването не става).
Нужни променливи: ASC_KEY_ID, ASC_ISSUER_ID, ASC_KEY_PATH (пътят до .p8).
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

import jwt  # PyJWT (+ cryptography за ES256)

API = 'https://api.appstoreconnect.apple.com/v1'


def token():
    key = open(os.environ['ASC_KEY_PATH']).read()
    now = int(time.time())
    return jwt.encode({'iss': os.environ['ASC_ISSUER_ID'], 'iat': now, 'exp': now + 1100, 'aud': 'appstoreconnect-v1'},
                      key, algorithm='ES256', headers={'kid': os.environ['ASC_KEY_ID'], 'typ': 'JWT'})


def req(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(API + path, data=data, method=method,
                               headers={'Authorization': 'Bearer ' + token(), 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return json.loads(resp.read() or b'{}')
    except urllib.error.HTTPError as e:
        text = e.read().decode('utf-8', 'replace')
        print('::error::App Store Connect %s %s → %s %s' % (method, path, e.code, text[:800]))
        raise SystemExit(1)


def prepare(bundle, name):
    found = req('GET', '/bundleIds?filter[identifier]=%s&limit=20' % bundle).get('data') or []
    found = [b for b in found if b['attributes'].get('identifier') == bundle]
    if found:
        b = found[0]
        print('Bundle ID има:', bundle)
    else:
        b = req('POST', '/bundleIds', {'data': {'type': 'bundleIds', 'attributes': {
            'identifier': bundle, 'name': name, 'platform': 'IOS'}}})['data']
        print('Bundle ID е регистриран:', bundle)
    team = b['attributes'].get('seedId') or ''
    apps = req('GET', '/apps?filter[bundleId]=%s' % bundle).get('data') or []
    out = os.environ.get('GITHUB_OUTPUT')
    lines = ['team_id=' + team, 'app_exists=' + ('true' if apps else 'false'), 'app_id=' + (apps[0]['id'] if apps else '')]
    if out:
        with open(out, 'a') as f:
            f.write('\n'.join(lines) + '\n')
    print('\n'.join(lines))
    if not apps:
        print('::warning::В App Store Connect още няма приложение с Bundle ID %s. Създай го: My Apps → + → New App '
              '(iOS, име „Медия Контрол“, Bundle ID %s, SKU mediacontrol). Без него билдът се прави, но не се качва.' % (bundle, bundle))


if __name__ == '__main__':
    if len(sys.argv) >= 3 and sys.argv[1] == 'prepare':
        prepare(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else 'Media Control')
    else:
        print(__doc__)
        raise SystemExit(2)
