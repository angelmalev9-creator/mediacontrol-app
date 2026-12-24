#!/usr/bin/env python3
"""Записва App Store Connect ключа от тайната ASC_KEY_P8 във файл и дава ASC_KEY_* на следващите стъпки (GitHub Actions).
Подрежда го наново, защото при поставяне в GitHub редовете понякога се сливат. Ключът не се отпечатва."""
import os
import re
import sys
import textwrap

kid, iss, raw = (os.environ.get(k, '').strip() for k in ('ASC_KEY_ID', 'ASC_ISSUER_ID', 'ASC_KEY_P8'))
if not (kid and iss and raw):
    print('::error::Липсва тайната ASC_KEY_P8 — съдържанието на AuthKey_%s.p8 (Settings → Secrets and variables → Actions).' % kid)
    sys.exit(1)
body = re.sub(r'\s+', '', re.sub(r'-----[A-Z ]+-----', '', raw))
if not re.fullmatch(r'[A-Za-z0-9+/]{100,}={0,2}', body):
    print('::error::ASC_KEY_P8 не прилича на .p8 ключ — постави цялото съдържание на файла.')
    sys.exit(1)
d = os.path.join(os.path.expanduser('~'), 'private_keys')
os.makedirs(d, mode=0o700, exist_ok=True)
path = os.path.join(d, 'AuthKey_%s.p8' % kid)
with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
    f.write('-----BEGIN PRIVATE KEY-----\n' + '\n'.join(textwrap.wrap(body, 64)) + '\n-----END PRIVATE KEY-----\n')
with open(os.environ['GITHUB_ENV'], 'a') as f:
    f.write('ASC_KEY_ID=%s\nASC_ISSUER_ID=%s\nASC_KEY_PATH=%s\n' % (kid, iss, path))
print('ключ %s: готов' % kid)
