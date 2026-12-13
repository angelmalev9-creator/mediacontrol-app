#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ScreenBridge Receiver - device agent for the ScreenBridge signage platform.

One process per physical screen. Standard library only (Python 3.7+), runs on
Linux (Raspberry Pi OS, Debian, Ubuntu) and Windows (embedded Python); since 2.6.17 also inside the Android app
„Медия Контрол Плейър“ (Chaquopy): the app shows the page in its own WebView, starts this agent at boot, keeps it
running and pairs the screen on /pair (cfg local_pairing). Updates come from the same latest.json.

What it does
  * persistent machine id, pairing with a registration code from the panel
  * heartbeat with command acknowledgement (pause / resume / reload / restart)
  * optional WebSocket channel for instant commands; heartbeat stays the fallback
  * manifest sync, sha256-verified local media cache
  * a change from the panel shows at once (2.4.4): files that are not on the computer yet play through the
    agent straight from the panel while they download, then from the local copy
  * 2.5: the platform clock is checked every minute (best of 3 samples); content planned for a moment (a schedule
    that starts or ends) is switched on at that exact second by the platform clock from the panel's timeline,
    without waiting for the panel to notice the moment; the page cuts in new content at once (renderer 2.5)
  * plays from cache when offline, offline queue for proof-of-play events
  * local HTML5 multi-zone renderer on 127.0.0.1 shown in a kiosk browser
    (Chromium / Chrome / Edge with GPU video decoding)
  * watchdog: restarts a crashed or frozen renderer / browser, daily refresh
  * 2.6.16: display control chosen in the panel (Устройства → Графици → Протокол, panel 0.75): power, brightness,
    sound and input of the display by Samsung MDC (TCP 1515, TLS + PIN when „Secured Protocol“ is on), LG (TCP 9761)
    and HDMI-CEC (cec-ctl / libCEC cec-client), power on by Wake-on-LAN; each command is checked by asking the display
    again, its state is reported every minute (POST /api/player/display). Only private IPv4 addresses are contacted.
  * restart of the whole computer by the schedule set in the panel (2.4.3), kept on
    disk and done also without internet
  * 2.6.7 (Windows): a browser start is black until the first picture, never "split in two, white and black":
    the kiosk window is created at the full size of the screen (window size and position, saved placement), it is
    made full size again behind the black window while the page loads, and it comes forward only when the page has
    drawn its first picture (no longer as soon as a clip is merely on its way) and one second after it got its size

Usage
  sbagent.py pair <REGISTRATION_CODE> [--server URL]
  sbagent.py run
  sbagent.py status
  sbagent.py doctor
"""
import argparse
import base64
import hashlib
import ipaddress
import json
import logging
import logging.handlers
import os
import platform
import re
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit
from urllib.request import Request, urlopen

VERSION = '2.6.17'
DEFAULT_SERVER = 'https://signage-api.169-58-211-177.sslip.io'
UA = 'ScreenBridge-Receiver/' + VERSION
IS_WIN = os.name == 'nt'
IS_ANDROID = hasattr(sys, 'getandroidapilevel') or ('ANDROID_ROOT' in os.environ and 'ANDROID_DATA' in os.environ)
PLATFORM_TAG = 'win' if IS_WIN else 'android' if IS_ANDROID else 'linux'      # 2.6.17
APP_DIR = os.path.dirname(os.path.abspath(__file__))
NO_WINDOW = 0x08000000          # CREATE_NO_WINDOW: helpers (taskkill, powershell) never flash a console
RENDERER_DIR = os.path.join(APP_DIR, 'renderer')
NO_TRANSLATE_LANGS = ('bg', 'en', 'ru', 'uk', 'sr', 'mk', 'ro', 'el', 'tr', 'de', 'fr', 'es', 'it', 'pl',
                      'cs', 'nl', 'pt', 'ar', 'zh-CN', 'ja')

DEFAULT_CONFIG = {
    'server': DEFAULT_SERVER,
    'token': '',
    'local_port': 8765,
    'heartbeat_interval': 5,      # seconds; panel marks a device offline after 120 s
    'sync_interval': 15,          # seconds between manifest checks
    'browser': 'auto',            # 'auto', 'none' (headless / external) or a path
    'browser_args': [],
    'uniform_colors': True,       # 2.6.0: same colours and contrast in every zone (videos drawn like pictures, in sRGB)
    'audio': 'main',              # 'main' = sound only from the main zone, 'none', 'all'
    'daily_restart': '04:10',     # local time of the daily browser refresh, '' disables
    'renderer_timeout': 30,       # seconds without renderer health before restart
    'max_offline_hours': 0,       # 0 = use the value from the manifest (default 72)
    'power_driver': 'auto',       # unused since 2.6.16: the display's protocol is chosen in the panel (0.75)
    'power': {},                  # unused since 2.6.16
    'display_control': True,      # 2.6.16: carry out the display commands of the panel (False: never touch the display)
    'allow_reboot': False,        # allow the 'reboot' command to restart the OS
    'websocket': True,
    'cache_keep_hours': 48,       # unused media are kept this long, then removed
    'allow_insecure_http': False, # only for local testing
    'hide_taskbar': True,         # Windows: hide the taskbar while the player runs (shown again on exit)
    'force_fullscreen': True,     # Windows: keep the kiosk window in front, covering the whole screen
    'memory_guard': True,         # restart the browser at the end of a clip before it runs out of memory
    'memory_restart_percent': 90, # 2.5.9: ... when the computer's memory is this full (50–98 %)
    'browser_memory_limit_mb': 0, # 0 = automatic: 35 % of the RAM, between 700 and 2500 MB
    'backdrop': True,             # Windows: black window behind the video (no desktop while the browser restarts)
    'clean_desktop': True,        # Windows: no desktop icons and a black desktop behind the player (this sign-in only)
    'keep_awake': True,           # Windows: the display and the computer never go to sleep while the player runs
    'media_port': None,           # local port for the video files (None = local_port + 1, 0 = same port as the page)
    'renderer_start_timeout': 90, # seconds a new browser may take until its page answers (slow disks)
    'stream_missing': True,       # 2.4.4: new files play from the panel until their local copy is ready
}

log = logging.getLogger('screenbridge')


# --------------------------------------------------------------------------- helpers

def now():
    return time.time()


def default_data_dir():
    env = os.environ.get('SCREENBRIDGE_DATA')
    if env:
        return env
    if IS_WIN:
        base = os.environ.get('ProgramData') or os.path.expanduser('~')
        return os.path.join(base, 'ScreenBridge', 'data')
    if os.path.isdir('/var/lib/screenbridge') and os.access('/var/lib/screenbridge', os.W_OK):
        return '/var/lib/screenbridge'
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        return '/var/lib/screenbridge'
    return os.path.join(os.path.expanduser('~'), '.local', 'share', 'screenbridge')


def read_json(path, default=None):
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_json(path, data, private=False):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())
    if private and not IS_WIN:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def safe_name(value, limit=64):
    return re.sub(r'[^A-Za-z0-9_.-]', '_', str(value))[:limit] or 'x'


def setup_logging(data_dir, verbose=False):
    os.makedirs(os.path.join(data_dir, 'logs'), exist_ok=True)
    fmt = logging.Formatter('%(asctime)s %(levelname)s %(message)s')
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    fh = logging.handlers.RotatingFileHandler(os.path.join(data_dir, 'logs', 'agent.log'),
                                              maxBytes=2 * 1024 * 1024, backupCount=5, encoding='utf-8')
    fh.setFormatter(fmt)
    log.addHandler(fh)
    if sys.stderr is not None:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        log.addHandler(sh)


class Store:
    def __init__(self, data_dir):
        self.dir = os.path.abspath(data_dir)
        self.media_dir = os.path.join(self.dir, 'cache', 'media')
        os.makedirs(self.media_dir, exist_ok=True)

    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    def load_config(self):
        cfg = dict(DEFAULT_CONFIG)
        cfg.update(read_json(self.path('config.json'), {}) or {})
        return cfg

    def save_config(self, cfg):
        write_json(self.path('config.json'), cfg, private=True)


def machine_id(store, legacy_dir=None):
    """Stable id per physical device. Kept across reinstalls (machine_id.txt)."""
    target = store.path('machine_id.txt')
    candidates = [target]
    if legacy_dir:
        candidates.append(os.path.join(legacy_dir, 'machine_id.txt'))
    for cand in candidates:
        try:
            with open(cand, encoding='utf-8') as fh:
                value = fh.read().strip()
            if re.fullmatch(r'[A-Za-z0-9_-]{8,80}', value):
                if cand != target:
                    with open(target, 'w', encoding='utf-8') as out:
                        out.write(value)
                return value
        except OSError:
            pass
    raw = ''
    if IS_WIN:
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Cryptography', 0,
                                 winreg.KEY_READ | getattr(winreg, 'KEY_WOW64_64KEY', 0))
            raw = winreg.QueryValueEx(key, 'MachineGuid')[0]
        except Exception:
            raw = ''
    else:
        for cand in ('/etc/machine-id', '/var/lib/dbus/machine-id'):
            try:
                with open(cand) as fh:
                    raw = fh.read().strip()
                if raw:
                    break
            except OSError:
                pass
    if raw:
        value = 'sb-' + hashlib.sha256(('screenbridge:' + raw).encode()).hexdigest()[:24]
    else:
        value = 'sb-' + uuid.uuid4().hex[:24]
    with open(target, 'w', encoding='utf-8') as fh:
        fh.write(value)
    return value


# --------------------------------------------------------------------------- server API

class ApiError(Exception):
    def __init__(self, status, detail=''):
        Exception.__init__(self, 'HTTP %s %s' % (status, detail[:160]))
        self.status = status
        self.detail = detail


# Let's Encrypt roots (ISRG Root X1, SHA-256 96:BC:EC:06:...:08:C6, and ISRG Root X2, 69:72:9B:8E:...:14:70).
# The server certificate chains YE1 -> Root YE -> ISRG Root X2 -> ISRG Root X1. Python checks only the roots
# already present in the system store, and a fresh Windows often does not have these two yet (a browser
# downloads them on demand, Python cannot), which gave "SSL certificate verify failed". They are added as
# extra trust anchors; host name and chain are still fully verified.
BUNDLED_ROOTS = """-----BEGIN CERTIFICATE-----
MIIFazCCA1OgAwIBAgIRAIIQz7DSQONZRGPgu2OCiwAwDQYJKoZIhvcNAQELBQAw
TzELMAkGA1UEBhMCVVMxKTAnBgNVBAoTIEludGVybmV0IFNlY3VyaXR5IFJlc2Vh
cmNoIEdyb3VwMRUwEwYDVQQDEwxJU1JHIFJvb3QgWDEwHhcNMTUwNjA0MTEwNDM4
WhcNMzUwNjA0MTEwNDM4WjBPMQswCQYDVQQGEwJVUzEpMCcGA1UEChMgSW50ZXJu
ZXQgU2VjdXJpdHkgUmVzZWFyY2ggR3JvdXAxFTATBgNVBAMTDElTUkcgUm9vdCBY
MTCCAiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBAK3oJHP0FDfzm54rVygc
h77ct984kIxuPOZXoHj3dcKi/vVqbvYATyjb3miGbESTtrFj/RQSa78f0uoxmyF+
0TM8ukj13Xnfs7j/EvEhmkvBioZxaUpmZmyPfjxwv60pIgbz5MDmgK7iS4+3mX6U
A5/TR5d8mUgjU+g4rk8Kb4Mu0UlXjIB0ttov0DiNewNwIRt18jA8+o+u3dpjq+sW
T8KOEUt+zwvo/7V3LvSye0rgTBIlDHCNAymg4VMk7BPZ7hm/ELNKjD+Jo2FR3qyH
B5T0Y3HsLuJvW5iB4YlcNHlsdu87kGJ55tukmi8mxdAQ4Q7e2RCOFvu396j3x+UC
B5iPNgiV5+I3lg02dZ77DnKxHZu8A/lJBdiB3QW0KtZB6awBdpUKD9jf1b0SHzUv
KBds0pjBqAlkd25HN7rOrFleaJ1/ctaJxQZBKT5ZPt0m9STJEadao0xAH0ahmbWn
OlFuhjuefXKnEgV4We0+UXgVCwOPjdAvBbI+e0ocS3MFEvzG6uBQE3xDk3SzynTn
jh8BCNAw1FtxNrQHusEwMFxIt4I7mKZ9YIqioymCzLq9gwQbooMDQaHWBfEbwrbw
qHyGO0aoSCqI3Haadr8faqU9GY/rOPNk3sgrDQoo//fb4hVC1CLQJ13hef4Y53CI
rU7m2Ys6xt0nUW7/vGT1M0NPAgMBAAGjQjBAMA4GA1UdDwEB/wQEAwIBBjAPBgNV
HRMBAf8EBTADAQH/MB0GA1UdDgQWBBR5tFnme7bl5AFzgAiIyBpY9umbbjANBgkq
hkiG9w0BAQsFAAOCAgEAVR9YqbyyqFDQDLHYGmkgJykIrGF1XIpu+ILlaS/V9lZL
ubhzEFnTIZd+50xx+7LSYK05qAvqFyFWhfFQDlnrzuBZ6brJFe+GnY+EgPbk6ZGQ
3BebYhtF8GaV0nxvwuo77x/Py9auJ/GpsMiu/X1+mvoiBOv/2X/qkSsisRcOj/KK
NFtY2PwByVS5uCbMiogziUwthDyC3+6WVwW6LLv3xLfHTjuCvjHIInNzktHCgKQ5
ORAzI4JMPJ+GslWYHb4phowim57iaztXOoJwTdwJx4nLCgdNbOhdjsnvzqvHu7Ur
TkXWStAmzOVyyghqpZXjFaH3pO3JLF+l+/+sKAIuvtd7u+Nxe5AW0wdeRlN8NwdC
jNPElpzVmbUq4JUagEiuTDkHzsxHpFKVK7q4+63SM1N95R1NbdWhscdCb+ZAJzVc
oyi3B43njTOQ5yOf+1CceWxG1bQVs5ZufpsMljq4Ui0/1lvh+wjChP4kqKOJ2qxq
4RgqsahDYVvTH9w7jXbyLeiNdd8XM2w9U/t7y0Ff/9yi0GE44Za4rF2LN9d11TPA
mRGunUHBcnWEvgJBQl9nJEiU0Zsnvgc/ubhPgXRR4Xq37Z0j4r7g1SgEEzwxA57d
emyPxgcYxn/eR44/KJ4EBs+lVDR3veyJm+kXQ99b21/+jh5Xos1AnX5iItreGCc=
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIICGzCCAaGgAwIBAgIQQdKd0XLq7qeAwSxs6S+HUjAKBggqhkjOPQQDAzBPMQsw
CQYDVQQGEwJVUzEpMCcGA1UEChMgSW50ZXJuZXQgU2VjdXJpdHkgUmVzZWFyY2gg
R3JvdXAxFTATBgNVBAMTDElTUkcgUm9vdCBYMjAeFw0yMDA5MDQwMDAwMDBaFw00
MDA5MTcxNjAwMDBaME8xCzAJBgNVBAYTAlVTMSkwJwYDVQQKEyBJbnRlcm5ldCBT
ZWN1cml0eSBSZXNlYXJjaCBHcm91cDEVMBMGA1UEAxMMSVNSRyBSb290IFgyMHYw
EAYHKoZIzj0CAQYFK4EEACIDYgAEzZvVn4CDCuwJSvMWSj5cz3es3mcFDR0HttwW
+1qLFNvicWDEukWVEYmO6gbf9yoWHKS5xcUy4APgHoIYOIvXRdgKam7mAHf7AlF9
ItgKbppbd9/w+kHsOdx1ymgHDB/qo0IwQDAOBgNVHQ8BAf8EBAMCAQYwDwYDVR0T
AQH/BAUwAwEB/zAdBgNVHQ4EFgQUfEKWrt5LSDv6kviejM9ti6lyN5UwCgYIKoZI
zj0EAwMDaAAwZQIwe3lORlCEwkSHRhtFcP9Ymd70/aTSVaYgLXTWNLxBo1BfASdW
tL4ndQavEi51mI38AjEAi/V3bNTIZargCyzuFJ0nN6T5U6VR5CmD1/iQMVtCnwr1
/q4AaOeMSQ+2b1tbFfLn
-----END CERTIFICATE-----
"""


def tls_context():
    ctx = ssl.create_default_context()
    try:
        ctx.load_verify_locations(cadata=BUNDLED_ROOTS)
    except (ssl.SSLError, ValueError) as err:
        logging.getLogger('screenbridge').warning('bundled root certificates not loaded: %s', err)
    return ctx


class Api:
    def __init__(self, server, token='', allow_http=False):
        server = (server or DEFAULT_SERVER).strip().rstrip('/')
        scheme = urlsplit(server).scheme
        if scheme != 'https' and not (allow_http and scheme == 'http'):
            raise ValueError('The server address must use https://')
        self.server = server
        self.token = token
        self.ctx = tls_context() if scheme == 'https' else None

    def request(self, method, path, body=None, timeout=20, stream=False, headers=None, auth=True):
        data = None
        hdrs = {'User-Agent': UA, 'Accept': 'application/json'}
        if auth and self.token:
            hdrs['Authorization'] = 'Bearer ' + self.token
        if body is not None:
            data = json.dumps(body).encode('utf-8')
            hdrs['Content-Type'] = 'application/json'
        if headers:
            hdrs.update(headers)
        req = Request(self.server + path, data=data, method=method, headers=hdrs)
        try:
            if self.ctx is not None:
                resp = urlopen(req, timeout=timeout, context=self.ctx)
            else:
                resp = urlopen(req, timeout=timeout)
        except HTTPError as err:
            detail = ''
            try:
                detail = err.read(2000).decode('utf-8', 'replace')
            except Exception:
                pass
            raise ApiError(err.code, detail)
        if stream:
            return resp
        with resp:
            raw = resp.read()
        if not raw:
            return {}
        try:
            return json.loads(raw.decode('utf-8'))
        except ValueError:
            return {}


# --------------------------------------------------------------------------- media cache

class MediaCache:
    def __init__(self, store, api_getter):
        self.store = store
        self.api = api_getter
        self.index_path = store.path('cache', 'index.json')
        self.index = read_json(self.index_path, {}) or {}
        self.lock = threading.Lock()
        self.mismatch = {}
        self.failures = {}
        self.busy = set()                 # files being downloaded right now (sync and prefetch threads)

    def _save(self):
        write_json(self.index_path, self.index)

    def entry(self, media_id, sha):
        with self.lock:
            ent = self.index.get(str(media_id))
        if not ent:
            return None
        if sha and ent.get('sha') and ent['sha'].lower() != str(sha).lower():
            return None
        path = os.path.join(self.store.media_dir, ent['file'])
        if not os.path.isfile(path):
            return None
        return ent

    def path_for(self, media_id):
        with self.lock:
            ent = self.index.get(str(media_id))
        if not ent:
            return None, None
        path = os.path.join(self.store.media_dir, ent['file'])
        return (path, ent.get('ctype') or 'application/octet-stream') if os.path.isfile(path) else (None, None)

    def has(self, media_id, sha):
        return self.entry(media_id, sha) is not None

    def can_retry(self, media_id):
        fail = self.failures.get(media_id)
        if not fail:
            return True
        count, last = fail
        return now() - last > min(600, 10 * (2 ** min(count, 6)))

    def download(self, media_id, sha, kind=''):
        media_id = str(media_id)
        with self.lock:
            if media_id in self.busy:
                return False
            self.busy.add(media_id)
        try:
            return self._download(media_id, sha, kind)
        finally:
            with self.lock:
                self.busy.discard(media_id)

    def total(self):
        with self.lock:
            return sum(int(e.get('size') or 0) for e in self.index.values())

    def trim(self, keep_ids, limit):
        """Oldest unused files go first until the files fit into the limit; files that are needed stay."""
        keep = set(str(x) for x in keep_ids)
        removed = 0
        with self.lock:
            total = sum(int(e.get('size') or 0) for e in self.index.values())
            for mid, ent in sorted(self.index.items(), key=lambda kv: kv[1].get('used', 0)):
                if total <= limit:
                    break
                if mid in keep:
                    continue
                self._remove_file(ent.get('file'))
                total -= int(ent.get('size') or 0)
                del self.index[mid]
                removed += 1
            if removed:
                self._save()
        return removed

    def verify(self, media_id):
        """Re-reads a local file; a damaged one is forgotten so it is downloaded again."""
        with self.lock:
            ent = dict(self.index.get(str(media_id)) or {})
        if not ent:
            return None
        path = os.path.join(self.store.media_dir, ent['file'])
        if not os.path.isfile(path) or (ent.get('size') and os.path.getsize(path) != int(ent['size'])):
            ok = False
        elif ent.get('sha') and ent.get('verified', True):
            digest = hashlib.sha256()
            with open(path, 'rb') as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b''):
                    digest.update(chunk)
            ok = digest.hexdigest() == ent['sha']
        else:
            ok = True
        if not ok:
            with self.lock:
                self.index.pop(str(media_id), None)
                self._save()
            self._remove_file(ent.get('file'))
        return ok

    def _download(self, media_id, sha, kind=''):
        sha = (sha or '').lower()
        fname = '%s_%s' % (safe_name(media_id, 48), (sha[:16] or 'nohash'))
        dest = os.path.join(self.store.media_dir, fname)
        part = dest + '.part'
        digest = hashlib.sha256()
        have = 0
        if os.path.exists(part):
            with open(part, 'rb') as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b''):
                    digest.update(chunk)
                    have += len(chunk)
        headers = {'Range': 'bytes=%d-' % have} if have else None
        try:
            resp = self.api().request('GET', '/api/player/media/' + quote(media_id, safe=''),
                                      timeout=60, stream=True, headers=headers)
        except ApiError as err:
            if err.status == 416 and have:
                os.remove(part)
            self.failures[media_id] = (self.failures.get(media_id, (0, 0))[0] + 1, now())
            raise
        ctype = 'application/octet-stream'
        try:
            with resp:
                ctype = resp.headers.get('Content-Type', '') or ctype
                mode = 'ab'
                if have and getattr(resp, 'status', 200) != 206:
                    digest = hashlib.sha256()
                    have = 0
                    mode = 'wb'
                with open(part, mode) as fh:
                    while True:
                        chunk = resp.read(1 << 18)
                        if not chunk:
                            break
                        fh.write(chunk)
                        digest.update(chunk)
                    fh.flush()
                    os.fsync(fh.fileno())
        except Exception:
            self.failures[media_id] = (self.failures.get(media_id, (0, 0))[0] + 1, now())
            raise
        got = digest.hexdigest()
        verified = True
        if sha and got != sha:
            # Re-download once. If the server consistently serves the same bytes
            # with a different hash (e.g. a transcoded rendition), accept them.
            if self.mismatch.get(media_id) == got:
                verified = False
                log.warning('media %s: sha256 differs from manifest but is stable; accepted', media_id)
            else:
                self.mismatch[media_id] = got
                os.remove(part)
                self.failures[media_id] = (self.failures.get(media_id, (0, 0))[0] + 1, now() - 9)
                raise ValueError('sha256 mismatch for media %s' % media_id)
        os.replace(part, dest)
        size = os.path.getsize(dest)
        ctype = ctype.split(';')[0].strip() or 'application/octet-stream'
        with self.lock:
            old = self.index.get(media_id)
            self.index[media_id] = {'sha': sha, 'file': fname, 'ctype': ctype, 'size': size,
                                    'at': now(), 'used': now(), 'verified': verified, 'kind': kind}
            self._save()
        self.failures.pop(media_id, None)
        self.mismatch.pop(media_id, None)
        if old and old.get('file') != fname:
            self._remove_file(old.get('file'))
        log.info('media %s cached (%d bytes)', media_id, size)
        return True

    def _remove_file(self, fname):
        if not fname:
            return
        try:
            os.remove(os.path.join(self.store.media_dir, fname))
        except OSError:
            pass

    def touch(self, ids):
        with self.lock:
            changed = False
            for mid in ids:
                ent = self.index.get(str(mid))
                if ent:
                    ent['used'] = now()
                    changed = True
            if changed:
                self._save()

    def collect_garbage(self, keep_ids, keep_hours):
        keep = set(str(x) for x in keep_ids)
        limit = now() - keep_hours * 3600
        removed = 0
        with self.lock:
            for mid in list(self.index):
                ent = self.index[mid]
                if mid in keep or ent.get('used', 0) > limit:
                    continue
                self._remove_file(ent.get('file'))
                del self.index[mid]
                removed += 1
            if removed:
                self._save()
            known = set(e['file'] for e in self.index.values())
        for fname in os.listdir(self.store.media_dir):
            full = os.path.join(self.store.media_dir, fname)
            if fname not in known and not fname.endswith('.part'):
                try:
                    if os.path.getmtime(full) < limit:
                        os.remove(full)
                except OSError:
                    pass
        return removed

    def stats(self):
        with self.lock:
            return {'files': len(self.index), 'bytes': sum(int(e.get('size') or 0) for e in self.index.values())}


def timeline_media(points):
    """Every file of the timeline, in the order it is needed (now first)."""
    out = {}
    for point in points or []:
        for mid, info in manifest_media((point or {}).get('manifest')).items():
            out.setdefault(mid, info)
    return out


def disk_free(path):
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 0


def primary_screen():
    """2.6.7 Windows: (width, height) of the primary monitor, in the same units as the black window; None elsewhere."""
    if not IS_WIN:
        return None
    try:
        import ctypes
        u32 = ctypes.windll.user32
        w, h = int(u32.GetSystemMetrics(0)), int(u32.GetSystemMetrics(1))
        return (w, h) if 200 <= w <= 16384 and 200 <= h <= 16384 else None
    except Exception:
        return None


def no_window_animation(hwnd):
    """2.6.4 Windows: this window is shown, hidden and brought to the front without the Windows fade / zoom animation
    (DWMWA_TRANSITIONS_FORCEDISABLED) — a restart of the screen is plain black, no effects."""
    if not IS_WIN or not hwnd:
        return
    try:
        import ctypes
        on = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(int(hwnd)), 3, ctypes.byref(on), ctypes.sizeof(on))
    except Exception as err:
        log.debug('window animation: %s', err)


class Backdrop(threading.Thread):
    """Windows: a black window over the whole primary monitor, kept right behind the video. While the
    browser restarts the screen stays black instead of showing the desktop (or a console left open)."""

    CLASS = 'ScreenBridgeBackdrop'

    def __init__(self):
        threading.Thread.__init__(self, name='backdrop', daemon=True)
        self.hwnd = None
        self.u32 = None
        self.hidden = False
        self.ready = threading.Event()

    def _pos(self, after, flags):
        if not self.hwnd or self.u32 is None:
            return
        try:
            self.u32.SetWindowPos(self.hwnd, after, 0, 0, 0, 0, flags)
        except Exception as err:
            log.debug('backdrop: %s', err)

    def top(self):
        """Over every window (the browser is closing, starting or gone): the screen is just black."""
        self.hidden = False
        self._pos(-1, 0x0001 | 0x0002 | 0x0010 | 0x0040)          # HWND_TOPMOST; NOSIZE NOMOVE NOACTIVATE SHOWWINDOW

    def below(self, hwnd):
        """Right behind the video window (which is topmost), over everything else."""
        self.hidden = False
        self._pos(hwnd, 0x0001 | 0x0002 | 0x0010 | 0x0040)

    def hide(self):
        """The video window could not be found: the black window must not cover it."""
        self.hidden = True
        self._pos(None, 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0080)   # NOZORDER HIDEWINDOW

    def run(self):
        try:
            import ctypes
            from ctypes import wintypes
            u32 = ctypes.WinDLL('user32', use_last_error=True)
            g32, k32 = ctypes.WinDLL('gdi32'), ctypes.WinDLL('kernel32')
            LRESULT = ctypes.c_ssize_t
            WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
            u32.DefWindowProcW.restype = LRESULT
            u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

            def proc(h, msg, wp, lp):
                if msg == 0x0010:                     # WM_CLOSE: only the agent closes it (by exiting)
                    return 0
                return u32.DefWindowProcW(h, msg, wp, lp)
            self._proc = WNDPROC(proc)

            class WNDCLASS(ctypes.Structure):
                _fields_ = [('style', wintypes.UINT), ('lpfnWndProc', WNDPROC), ('cbClsExtra', ctypes.c_int),
                            ('cbWndExtra', ctypes.c_int), ('hInstance', wintypes.HINSTANCE), ('hIcon', wintypes.HICON),
                            ('hCursor', wintypes.HANDLE), ('hbrBackground', wintypes.HBRUSH),
                            ('lpszMenuName', wintypes.LPCWSTR), ('lpszClassName', wintypes.LPCWSTR)]
            g32.GetStockObject.restype = wintypes.HGDIOBJ
            g32.GetStockObject.argtypes = [ctypes.c_int]
            k32.GetModuleHandleW.restype = wintypes.HMODULE
            k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            u32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASS)]
            u32.CreateWindowExW.restype = wintypes.HWND
            u32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                            wintypes.HINSTANCE, wintypes.LPVOID]
            u32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
            u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
            u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
            u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                         ctypes.c_int, ctypes.c_uint]
            u32.CreateCursor.restype = wintypes.HANDLE
            u32.CreateCursor.argtypes = [wintypes.HINSTANCE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                         ctypes.c_void_p, ctypes.c_void_p]
            wc = WNDCLASS()
            wc.lpfnWndProc = self._proc
            wc.hInstance = k32.GetModuleHandleW(None)
            wc.hbrBackground = g32.GetStockObject(4)          # BLACK_BRUSH
            try:                                              # an invisible mouse pointer over the black window
                and_mask, xor_mask = (ctypes.c_ubyte * 128)(*([0xFF] * 128)), (ctypes.c_ubyte * 128)()
                wc.hCursor = u32.CreateCursor(wc.hInstance, 0, 0, 32, 32, and_mask, xor_mask)
            except Exception:
                pass
            wc.lpszClassName = self.CLASS
            u32.RegisterClassW(ctypes.byref(wc))
            w, h = u32.GetSystemMetrics(0), u32.GetSystemMetrics(1)
            ex = 0x00000008 | 0x00000080 | 0x08000000           # TOPMOST | TOOLWINDOW (no taskbar) | NOACTIVATE
            self.hwnd = u32.CreateWindowExW(ex, self.CLASS, 'ScreenBridge', 0x80000000, 0, 0, w, h,     # WS_POPUP, not yet shown
                                            None, None, wc.hInstance, None)
            self.u32 = u32
            if self.hwnd:                                     # 2.6.4: shown at once, without the Windows fade
                no_window_animation(self.hwnd)
                u32.ShowWindow(self.hwnd, 4)                    # SW_SHOWNOACTIVATE
            if not self.hwnd:
                log.warning('backdrop window could not be created (error %s)', ctypes.get_last_error())
            self.ready.set()
            msg = wintypes.MSG()
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                u32.TranslateMessage(ctypes.byref(msg))
                u32.DispatchMessageW(ctypes.byref(msg))
        except Exception as err:
            log.warning('backdrop window: %s', err)
        finally:
            self.ready.set()


def kill_profile_browsers(profile):
    """Windows: browsers still running with the player's profile (left by a crash or an update) make a
    new start hand over to them and exit with code 0. They are closed first (hidden PowerShell)."""
    if not IS_WIN or not profile:
        return
    p = profile.replace("'", "''")
    script = ("$p = '%s'; Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' or Name='msedge.exe'\" | "
              "Where-Object { $_.CommandLine -and $_.CommandLine.Contains($p) } | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }") % p
    try:
        subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden', '-ExecutionPolicy', 'Bypass',
                        '-Command', script], creationflags=NO_WINDOW, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=30)
    except Exception as err:
        log.warning('could not close old browser windows: %s', err)


def stamp_ms(value):
    """'Активен от / до' of a clip as milliseconds (None when empty or unreadable), like Date.parse in the page."""
    if not value:
        return None
    if isinstance(value, (int, float)):
        return float(value) * (1000 if value < 1e11 else 1)
    text = str(value).strip()
    if text.endswith('Z') or text.endswith('z'):
        text = text[:-1] + '+00:00'
    try:
        import datetime
        return datetime.datetime.fromisoformat(text).timestamp() * 1000
    except (ValueError, OverflowError, OSError):
        return None


class CleanDesktop:
    """Windows (2.4.1): nothing behind the player. The desktop icons are hidden and the desktop is plain black
    instead of the wallpaper, so a browser restart (or a crash) never shows the desktop. Only for this sign-in:
    nothing is written into the Windows profile; `sbagent.py show-taskbar` brings everything back at once."""
    SPI_GETDESKWALLPAPER, SPI_SETDESKWALLPAPER, SPIF_SENDCHANGE = 0x0073, 0x0014, 0x0002
    COLOR_DESKTOP = 1

    def __init__(self, store):
        import ctypes
        from ctypes import wintypes
        self.ct, self.wt = ctypes, wintypes
        self.path = store.path('desktop.json')
        u = self.u = ctypes.WinDLL('user32', use_last_error=True)
        u.FindWindowW.restype = wintypes.HWND
        u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u.FindWindowExW.restype = wintypes.HWND
        u.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.SystemParametersInfoW.restype = wintypes.BOOL
        u.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
        u.GetSysColor.restype = wintypes.DWORD
        u.GetSysColor.argtypes = [ctypes.c_int]
        u.SetSysColors.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(wintypes.DWORD)]

    def _icons(self):
        """The list view with the desktop icons (under Progman, or a WorkerW after a wallpaper change)."""
        u, view, worker = self.u, None, None
        progman = u.FindWindowW('Progman', None)
        if progman:
            view = u.FindWindowExW(progman, None, 'SHELLDLL_DefView', None)
        while not view:
            worker = u.FindWindowExW(None, worker, 'WorkerW', None)
            if not worker:
                break
            view = u.FindWindowExW(worker, None, 'SHELLDLL_DefView', None)
        return u.FindWindowExW(view, None, 'SysListView32', None) if view else None

    def _wallpaper(self):
        buf = self.ct.create_unicode_buffer(520)
        self.u.SystemParametersInfoW(self.SPI_GETDESKWALLPAPER, 520, buf, 0)
        return buf.value

    def _color(self, value):
        idx, col = (self.ct.c_int * 1)(self.COLOR_DESKTOP), (self.wt.DWORD * 1)(value)
        self.u.SetSysColors(1, idx, col)

    def apply(self):
        icons = self._icons()
        if icons and self.u.IsWindowVisible(icons):
            self.u.ShowWindow(icons, 0)
        wall = self._wallpaper()
        if wall or self.u.GetSysColor(self.COLOR_DESKTOP) != 0:
            saved = read_json(self.path, {}) or {}
            if 'wallpaper' not in saved:
                write_json(self.path, {'wallpaper': wall, 'color': int(self.u.GetSysColor(self.COLOR_DESKTOP))})
            if wall:
                self.u.SystemParametersInfoW(self.SPI_SETDESKWALLPAPER, 0, '', self.SPIF_SENDCHANGE)
            self._color(0)

    def restore(self):
        icons = self._icons()
        if icons:
            self.u.ShowWindow(icons, 5)
        saved = read_json(self.path, {}) or {}
        if saved.get('wallpaper'):
            self.u.SystemParametersInfoW(self.SPI_SETDESKWALLPAPER, 0, saved['wallpaper'], self.SPIF_SENDCHANGE)
        if 'color' in saved:
            self._color(int(saved['color']))
        try:
            os.remove(self.path)
        except OSError:
            pass


def keep_awake(on=True):
    """Windows: the display and the computer stay on while the player runs (also when only a black screen or
    pictures are shown — the browser keeps the display on only while a video plays)."""
    if not IS_WIN:
        return
    try:
        import ctypes
        flags = 0x80000000 | (0x00000001 | 0x00000002 if on else 0)     # ES_CONTINUOUS | SYSTEM | DISPLAY
        ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))
    except Exception as err:
        log.debug('keep awake: %s', err)


# --------------------------------------------------------------------------- maintenance (2.4.2)
MAINT_DEFAULT_KEYS = 'ctrl+alt+f10'
MAINT_TEXT = 'Ctrl+Alt+F10'


def boot_time():
    """When the computer started (unix seconds, to the minute) — a reboot ends the maintenance mode."""
    try:
        if IS_WIN:
            import ctypes
            ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_ulonglong
            return int((now() - ctypes.windll.kernel32.GetTickCount64() / 1000.0) // 60 * 60)
        with open('/proc/stat') as f:
            for line in f:
                if line.startswith('btime'):
                    return int(line.split()[1]) // 60 * 60
    except Exception:
        pass
    return 0


def hotkey_parts(combo):
    """'ctrl+alt+f10' -> (modifiers, virtual key) for RegisterHotKey; None when it cannot be read."""
    mods, vk = 0, 0
    for part in str(combo or '').lower().replace(' ', '').split('+'):
        if part in ('ctrl', 'control'):
            mods |= 0x0002
        elif part == 'alt':
            mods |= 0x0001
        elif part == 'shift':
            mods |= 0x0004
        elif part in ('win', 'windows'):
            mods |= 0x0008
        elif re.fullmatch(r'f([1-9]|1[0-9]|2[0-4])', part):
            vk = 0x70 + int(part[1:]) - 1
        elif re.fullmatch(r'[a-z0-9]', part):
            vk = ord(part.upper())
        elif part in ('pause', 'break'):
            vk = 0x13
        elif part in ('scrolllock', 'scroll'):
            vk = 0x91
        elif part in ('end',):
            vk = 0x23
        else:
            return None
    return (mods, vk) if mods and vk else None


def hotkey_label(combo):
    return '+'.join(p.upper() if re.fullmatch(r'f\d+', p) else p.capitalize() for p in str(combo).lower().split('+'))


class Hotkey(threading.Thread):
    """Windows: one global key combination (default Ctrl+Alt+F10) that stops / starts the player for maintenance.
    It works whatever window is in front, also over the full-screen video."""
    WM_HOTKEY, WM_QUIT = 0x0312, 0x0012

    def __init__(self, combo, callback):
        threading.Thread.__init__(self, name='hotkey', daemon=True)
        self.combo, self.callback = combo, callback
        self.registered = False
        self.tid = 0

    def run(self):
        parts = hotkey_parts(self.combo)
        if not parts or not IS_WIN:
            return
        try:
            import ctypes
            from ctypes import wintypes
            u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
            self.tid = k32.GetCurrentThreadId()
            if not u32.RegisterHotKey(None, 0x5B01, parts[0] | 0x4000, parts[1]):      # MOD_NOREPEAT
                log.warning('maintenance key %s is taken by another program; use "sbagent.py maintenance" instead',
                            hotkey_label(self.combo))
                return
            self.registered = True
            log.info('maintenance key %s ready', hotkey_label(self.combo))
            msg = wintypes.MSG()
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == self.WM_HOTKEY:
                    try:
                        self.callback()
                    except Exception as err:
                        log.warning('maintenance key: %s', err)
            u32.UnregisterHotKey(None, 0x5B01)
        except Exception as err:
            log.warning('maintenance key: %s', err)

    def close(self):
        if self.tid and IS_WIN:
            try:
                import ctypes
                ctypes.windll.user32.PostThreadMessageW(self.tid, self.WM_QUIT, 0, 0)
            except Exception:
                pass


def screen_size(health):
    """The screen in real pixels, as the page measured it (screen size x device pixel ratio)."""
    scr = (health or {}).get('screen') if isinstance(health, dict) else None
    if not isinstance(scr, dict):
        return None
    try:
        dpr = max(0.5, min(4.0, float(scr.get('dpr') or 1)))
        w, h = int(round(float(scr['w']) * dpr)), int(round(float(scr['h']) * dpr))
    except (KeyError, TypeError, ValueError):
        return None
    if not (100 <= w <= 16384 and 100 <= h <= 16384):
        return None
    return {'w': w, 'h': h, 'dpr': round(dpr, 3)}


def zone_items(health):
    """2.6.6: the clip each zone of the page shows ({zone: media id}), from its health report."""
    zones = (health or {}).get('zones') if isinstance(health, dict) else None
    if not isinstance(zones, dict):
        return {}
    return {z: s.get('item') for z, s in zones.items() if isinstance(s, dict)}


def notify_box(text, seconds=10):
    """Windows: a small message in front of everything that closes by itself (the person at the screen sees
    that the key combination worked). Never blocks the agent."""
    if not IS_WIN:
        return

    def show():
        try:
            import ctypes
            u32 = ctypes.windll.user32
            flags = 0x00000040 | 0x00040000 | 0x00010000            # ICONINFORMATION | TOPMOST | SETFOREGROUND
            box = getattr(u32, 'MessageBoxTimeoutW', None)
            if box is not None:
                box(None, text, 'ScreenBridge', flags, 0, int(seconds * 1000))
            else:
                u32.MessageBoxW(None, text, 'ScreenBridge', flags)
        except Exception as err:
            log.debug('message box: %s', err)
    threading.Thread(target=show, name='notice', daemon=True).start()


def manifest_media(manifest):
    """Every media item the renderer may need: main items, zone items, image widgets."""
    out = {}
    if not isinstance(manifest, dict):
        return out
    groups = [manifest.get('items') or []]
    groups.extend((manifest.get('zones') or {}).values())
    for group in groups:
        if not isinstance(group, list):
            continue
        for item in group:
            if isinstance(item, dict) and item.get('id') and str(item['id']) not in out:
                out[str(item['id'])] = {'id': str(item['id']), 'sha256': item.get('sha256') or '',
                                        'type': item.get('type') or '', 'size': item.get('size') or 0}
    layout = manifest.get('layout') or {}
    for widget in (layout.get('widgets') or []) if isinstance(layout, dict) else []:
        props = (widget or {}).get('props') or {}
        mid = props.get('image_media_id')
        if mid and str(mid) not in out:
            out[str(mid)] = {'id': str(mid), 'sha256': '', 'type': 'image'}
    return out


VOLATILE_KEYS = ('generated_at', 'server_time', 'now', 'sync', 'unix_ms')


def manifest_signature(manifest):
    clean = {k: v for k, v in (manifest or {}).items() if k not in VOLATILE_KEYS}
    return hashlib.sha256(json.dumps(clean, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


# --------------------------------------------------------------------------- display power

def private_ipv4(text):
    addr = ipaddress.ip_address(str(text))
    if addr.version != 4 or not addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast:
        raise ValueError('target must be a private IPv4 LAN address')
    return str(addr)


def detect_power_driver():
    if IS_WIN:
        return ''
    if (shutil.which('cec-ctl') and os.path.exists('/dev/cec0')) or shutil.which('cec-client'):
        try:
            with open('/proc/device-tree/model', 'rb') as fh:
                if b'Raspberry Pi' in fh.read():
                    return 'hdmi_cec'
        except OSError:
            pass
    return ''


def power_action(driver, action, opts):
    if action not in ('on', 'off'):
        raise ValueError('unknown power action')
    if driver == 'hdmi_cec':
        if shutil.which('cec-ctl') and os.path.exists('/dev/cec0'):
            subprocess.run(['cec-ctl', '-d', '/dev/cec0', '--playback', '-S'], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=15)
            arg = '--image-view-on' if action == 'on' else '--standby'
            res = subprocess.run(['cec-ctl', '-d', '/dev/cec0', '--to', '0', arg],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=15)
            if res.returncode != 0:
                raise RuntimeError('cec-ctl returned %s' % res.returncode)
            return 'HDMI-CEC %s sent (cec-ctl); confirm the panel locally' % action
        binary = shutil.which('cec-client')
        if not binary:
            raise RuntimeError('cec-ctl / cec-client are not installed')
        command = 'on 0' if action == 'on' else 'standby 0'
        res = subprocess.run([binary, '-s', '-d', '1'], input=command + '\n', universal_newlines=True,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=18)
        if res.returncode != 0:
            raise RuntimeError('libCEC returned %s' % res.returncode)
        return 'HDMI-CEC %s transmitted; confirm the panel locally' % command
    if driver == 'wake_on_lan':
        if action != 'on':
            raise RuntimeError('Wake-on-LAN only supports power ON')
        mac = str(opts.get('wol_mac', '')).replace(':', '').replace('-', '')
        if not re.fullmatch(r'[0-9a-fA-F]{12}', mac):
            raise RuntimeError('invalid wol_mac')
        target = private_ipv4(opts.get('wol_broadcast', '192.168.1.255'))
        packet = b'\xff' * 6 + bytes.fromhex(mac) * 16
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.sendto(packet, (target, 9))
        return 'Wake-on-LAN packet sent'
    if driver == 'samsung_mdc':
        host = private_ipv4(opts.get('mdc_host', ''))
        monitor = int(opts.get('mdc_id', 1))
        if not 1 <= monitor <= 254:
            raise RuntimeError('invalid MDC id')
        body = bytes([0x11, monitor, 0x01, 1 if action == 'on' else 0])
        pkt = bytes([0xaa]) + body + bytes([sum(body) & 0xff])
        with socket.create_connection((host, 1515), timeout=5) as sock:
            sock.settimeout(5)
            sock.sendall(pkt)
            reply = sock.recv(32)
        if len(reply) < 8 or reply[0] != 0xaa or reply[1] != 0xff or reply[4] != ord('A') or reply[5] != 0x11:
            raise RuntimeError('MDC display did not ACK the command')
        return 'Samsung MDC ACK received for ' + action
    raise RuntimeError('no power driver configured')


# --------------------------------------------------------------------------- display control (2.6.16, panel 0.75)
# The panel (Устройства → Графици → Протокол) chooses how this screen's display is controlled; this agent, which sits in
# the same local network / on the HDMI cable, carries the commands out: Samsung MDC (TCP 1515, optional TLS + PIN),
# LG (TCP 9761, the RS-232C commands), HDMI-CEC (cec-ctl on Linux, libCEC cec-client on Linux / Windows with a
# USB-CEC adapter) and Wake-on-LAN. Only private IPv4 addresses are ever contacted. The server never talks to a display.

MDC_INPUTS = {'hdmi1': 0x21, 'hdmi2': 0x23, 'hdmi3': 0x31, 'hdmi4': 0x33, 'dp': 0x25, 'dvi': 0x18, 'pc': 0x14,
              'magicinfo': 0x60, 'url_launcher': 0x63}
MDC_INPUT_NAMES = dict((v, k) for k, v in MDC_INPUTS.items())
MDC_INPUT_NAMES.update({0x22: 'hdmi1', 0x24: 'hdmi2', 0x32: 'hdmi3', 0x34: 'hdmi4', 0x20: 'magicinfo', 0x26: 'dp',
                        0x1F: 'dvi', 0x62: 'usb', 0x65: 'web_browser'})
LG_INPUTS = {'hdmi1': '90', 'hdmi2': '91', 'hdmi3': '92', 'dp': 'c0', 'dvi': '70'}
LG_INPUT_NAMES = dict((v, k) for k, v in LG_INPUTS.items())
LG_INPUT_NAMES.update({'a0': 'hdmi1', 'a1': 'hdmi2', 'a2': 'hdmi3', 'd0': 'dp', '80': 'dvi'})
CEC_CLIENT_PATHS = (r'C:\Program Files (x86)\Pulse-Eight\USB-CEC Adapter\cec-client.exe',
                    r'C:\Program Files\Pulse-Eight\USB-CEC Adapter\cec-client.exe')


class DisplayError(Exception):
    pass


def _recv_exact(sock, n):
    buf = b''
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise DisplayError('дисплеят затвори връзката')
        buf += chunk
    return buf


class MdcLink:
    """One Samsung MDC session over TCP; „Secured Protocol“ (the display greets with MDCSTART<<TLS>>): TLS + PIN."""

    def __init__(self, host, port=1515, display_id=0, pin='', timeout=6):
        self.host, self.port = private_ipv4(host), int(port or 1515)
        self.id, self.pin, self.timeout = int(display_id or 0) & 0xFF, str(pin or ''), timeout
        self.sock = None

    def __enter__(self):
        try:
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except socket.timeout:
            raise DisplayError('MDC: няма отговор от %s:%d (изключен ли е дисплеят или „Network Standby“ е изключено?)' % (self.host, self.port))
        except OSError as err:
            raise DisplayError('MDC: няма връзка с %s:%d (%s)' % (self.host, self.port, err))
        greet = b''
        sock.settimeout(1.2)                    # an ordinary MDC display says nothing until asked
        try:
            greet = sock.recv(64)
        except socket.timeout:
            pass
        except OSError as err:
            sock.close()
            raise DisplayError('MDC: %s' % err)
        sock.settimeout(self.timeout)
        if greet.startswith(b'MDCSTART'):
            if not self.pin:
                sock.close()
                raise DisplayError('MDC: дисплеят иска PIN („Secured Protocol“ е включен) — напиши PIN-а в панела')
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE         # the display's certificate is self-signed; the PIN is the check
            try:
                ctx.set_ciphers('DEFAULT:@SECLEVEL=0')
                ctx.minimum_version = ssl.TLSVersion.TLSv1
            except (ssl.SSLError, ValueError, AttributeError):
                pass
            try:
                sock = ctx.wrap_socket(sock)
                sock.settimeout(self.timeout)
                sock.sendall(self.pin.encode('ascii'))
                reply = b''
                while b'>>' not in reply and len(reply) < 64:
                    chunk = sock.recv(64)
                    if not chunk:
                        break
                    reply += chunk
            except (ssl.SSLError, OSError) as err:
                sock.close()
                raise DisplayError('MDC: TLS връзката не стана (%s)' % err)
            if b'PASS' not in reply:
                sock.close()
                raise DisplayError('MDC: грешен PIN (дисплеят отговори %s)' % reply[:40].decode('ascii', 'replace'))
        self.sock = sock
        return self

    def __exit__(self, *exc):
        try:
            self.sock.close()
        except Exception:
            pass

    def cmd(self, code, data=b''):
        data = bytes(data)
        body = bytes([code & 0xFF, self.id, len(data)]) + data
        try:
            self.sock.sendall(b'\xaa' + body + bytes([sum(body) & 0xFF]))
            head = _recv_exact(self.sock, 4)
            while head[0] != 0xAA:              # skip noise up to the next header
                head = head[1:] + _recv_exact(self.sock, 1)
            rest = _recv_exact(self.sock, head[3] + 1)
        except socket.timeout:
            raise DisplayError('MDC: дисплеят не отговори на команда 0x%02X' % code)
        except OSError as err:
            raise DisplayError('MDC: %s' % err)
        except DisplayError as err:
            raise DisplayError('MDC: %s (изключен ли е дисплеят или „Network Standby“ е изключено?)' % err)
        payload = rest[:-1]
        if head[1] != 0xFF or len(payload) < 2:
            raise DisplayError('MDC: неочакван отговор %s' % (head + rest).hex())
        if payload[0] != ord('A'):
            raise DisplayError('MDC: дисплеят отказа команда 0x%02X (код %s)' % (code, payload[2:].hex() or '-'))
        return payload[2:]


class LgLink:
    """LG signage over the LAN (TCP 9761): the RS-232C text commands, e.g. "ka 01 01\\r" → "a 01 OK01x"."""

    def __init__(self, host, port=9761, set_id=1, timeout=6):
        self.host, self.port = private_ipv4(host), int(port or 9761)
        self.set_id, self.timeout = '%02x' % (int(set_id or 0) & 0xFF), timeout
        self.sock = None

    def __enter__(self):
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except socket.timeout:
            raise DisplayError('LG: няма отговор от %s:%d (изключен ли е дисплеят?)' % (self.host, self.port))
        except OSError as err:
            raise DisplayError('LG: няма връзка с %s:%d (%s)' % (self.host, self.port, err))
        self.sock.settimeout(self.timeout)
        return self

    def __exit__(self, *exc):
        try:
            self.sock.close()
        except Exception:
            pass

    def cmd(self, c1c2, data):
        line = ('%s %s %s\r' % (c1c2, self.set_id, data)).encode('ascii')
        try:
            self.sock.sendall(line)
            reply = b''
            while not reply.rstrip().endswith(b'x') and len(reply) < 64:
                chunk = self.sock.recv(64)
                if not chunk:
                    break
                reply += chunk
        except socket.timeout:
            raise DisplayError('LG: дисплеят не отговори на „%s“' % c1c2)
        except OSError as err:
            raise DisplayError('LG: %s' % err)
        m = re.search(r'%s\s+[0-9a-fA-F]{2}\s+(OK|NG)([0-9a-fA-F]{2})x' % re.escape(c1c2[1]), reply.decode('ascii', 'replace'))
        if not m:
            raise DisplayError('LG: неочакван отговор %r' % reply[:40])
        if m.group(1) != 'OK':
            raise DisplayError('LG: дисплеят отказа „%s %s“' % (c1c2, data))
        return m.group(2).lower()


def wake_on_lan(mac, broadcast=''):
    raw = re.sub(r'[^0-9a-fA-F]', '', str(mac or ''))
    if len(raw) != 12:
        raise DisplayError('Wake-on-LAN: няма MAC адрес на дисплея')
    packet = b'\xff' * 6 + bytes.fromhex(raw) * 16
    targets = [broadcast] if broadcast else ['255.255.255.255']
    ip = local_ip()
    if not broadcast and ip:
        try:
            targets.append(str(ipaddress.ip_network(ip + '/24', strict=False).broadcast_address))
        except ValueError:
            pass
    sent = 0
    for target in targets:
        if target != '255.255.255.255':
            target = private_ipv4(target)
        for port in (9, 7):
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    s.sendto(packet, (target, port))
                    sent += 1
            except OSError:
                pass
    if not sent:
        raise DisplayError('Wake-on-LAN: пакетът не можа да се изпрати')
    return 'Wake-on-LAN към %s' % ', '.join(targets)


def local_ip(target='192.168.1.1'):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((target, 9))              # no packet is sent: only the route is looked up
            return s.getsockname()[0]
    except OSError:
        return ''


def cec_tools():
    """What this computer has for HDMI-CEC: cec-ctl + /dev/cec* (Linux kernel CEC, e.g. Raspberry Pi) and/or libCEC's
    cec-client (Linux, or Windows with a Pulse-Eight USB-CEC adapter)."""
    out = {'ctl': '', 'devices': [], 'client': ''}
    if not IS_WIN:
        out['ctl'] = shutil.which('cec-ctl') or ''
        try:
            out['devices'] = sorted('/dev/' + n for n in os.listdir('/dev') if re.fullmatch(r'cec\d+', n))
        except OSError:
            pass
    client = shutil.which('cec-client') or ''
    if not client and IS_WIN:
        client = next((p for p in CEC_CLIENT_PATHS if os.path.isfile(p)), '')
    out['client'] = client
    return out


def _run(cmd, inp=None, timeout=20):
    kw = {'creationflags': NO_WINDOW} if IS_WIN else {}
    try:
        res = subprocess.run(cmd, input=inp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
                             universal_newlines=True, **kw)
    except subprocess.TimeoutExpired:
        raise DisplayError('%s не отговори за %d с' % (os.path.basename(cmd[0]), timeout))
    except OSError as err:
        raise DisplayError('%s: %s' % (os.path.basename(cmd[0]), err))
    return res.returncode, res.stdout or ''


class Cec:
    def __init__(self, opts):
        self.opts = opts or {}
        self.tools = cec_tools()
        ad = str(self.opts.get('adapter') or '')
        self.port = int(self.opts.get('hdmi_port') or 0)
        if ad.startswith('/dev/cec') or (not ad and self.tools['ctl'] and self.tools['devices']):
            if not self.tools['ctl']:
                raise DisplayError('HDMI-CEC: няма cec-ctl (sudo apt install v4l-utils)')
            self.mode, self.dev = 'ctl', ad or self.tools['devices'][0]
        elif self.tools['client']:
            self.mode, self.dev = 'client', ad
        else:
            raise DisplayError('HDMI-CEC: на този компютър няма cec-ctl / cec-client — Windows: USB-CEC адаптер на '
                               'Pulse-Eight + libCEC; Linux: sudo apt install v4l-utils cec-utils')
        self.via = 'cec-ctl %s' % self.dev if self.mode == 'ctl' else 'cec-client%s' % (' ' + self.dev if self.dev else '')

    def _ctl(self, *args):
        code, out = _run([self.tools['ctl'], '-d', self.dev] + list(args))
        if code != 0:
            raise DisplayError('cec-ctl %s: %s' % (' '.join(args), ' '.join(out.split())[-160:] or 'код %s' % code))
        return out

    def _client(self, line):
        cmd = [self.tools['client'], '-s', '-d', '1', '-t', 'p']
        if self.port:
            cmd += ['-p', str(self.port)]
        if self.dev:
            cmd.append(self.dev)
        code, out = _run(cmd, line + '\n', 25)
        if code != 0 and 'power status' not in out:
            raise DisplayError('cec-client „%s“: %s' % (line, ' '.join(out.split())[-160:] or 'код %s' % code))
        return out

    def _phys(self):
        out = self._ctl()
        m = re.search(r'Physical Address\s*:\s*([0-9a-f]\.[0-9a-f]\.[0-9a-f]\.[0-9a-f])', out)
        if not m or m.group(1) == 'f.f.f.f':
            raise DisplayError('HDMI-CEC: не се вижда адресът на плейъра (HDMI кабелът включен ли е?)')
        return m.group(1)

    def setup(self):
        if self.mode == 'ctl':
            self._ctl('--playback')

    def on(self):
        if self.mode == 'ctl':
            self._ctl('--to', '0', '--image-view-on')
        else:
            self._client('on 0')

    def off(self):
        if self.mode == 'ctl':
            self._ctl('--to', '0', '--standby')
        else:
            self._client('standby 0')

    def source(self):
        if self.mode == 'ctl':
            self._ctl('--active-source', 'phys-addr=' + self._phys())
        else:
            self._client('as')

    def power(self):
        if self.mode == 'ctl':
            out = self._ctl('--to', '0', '--give-device-power-status')
            m = re.search(r'pwr-state\s*:\s*([a-z\- ]+)', out)
        else:
            out = self._client('pow 0')
            m = re.search(r'power status\s*:\s*([a-z\- ]+)', out, re.I)
        text = (m.group(1).strip().lower() if m else '')
        if text.startswith('on'):
            return 'on'
        if text.startswith('standby'):
            return 'standby'
        if 'transition' in text or 'to on' in text or 'to standby' in text:
            return 'transition'
        return 'unknown'


class DisplayControl:
    """Runs one command for the driver chosen in the panel; returns (ok, message, status dict)."""

    def __init__(self, driver, opts):
        self.driver, self.opts = driver, opts or {}
        self.model = ''

    # ---- Samsung MDC
    def _mdc(self):
        o = self.opts
        return MdcLink(o.get('host'), o.get('port') or 1515, o.get('display_id') or 0, o.get('pin') or '')

    def _mdc_status(self, link):
        p = link.cmd(0x00)
        st = {'power': 'on' if p and p[0] == 1 else 'off', 'via': 'Samsung MDC'}
        if len(p) >= 4:
            st.update(volume=p[1], mute=bool(p[2]), input=MDC_INPUT_NAMES.get(p[3], '0x%02X' % p[3]))
        if st['power'] == 'on':
            try:
                b = link.cmd(0x25)
                if b:
                    st['brightness'] = b[0]
            except DisplayError:
                pass
            if not self.model:
                try:
                    self.model = link.cmd(0x8A).decode('ascii', 'replace').strip('\x00 ')
                except DisplayError:
                    pass
        if self.model:
            st['model'] = self.model
        return st

    def mdc_status(self):
        try:
            with self._mdc() as link:
                return self._mdc_status(link)
        except DisplayError as err:
            return {'power': 'unknown', 'error': str(err), 'via': 'Samsung MDC'}

    # ---- LG
    def _lg(self):
        o = self.opts
        return LgLink(o.get('host'), o.get('port') or 9761, o.get('set_id') if o.get('set_id') is not None else 1)

    def lg_status(self):
        try:
            with self._lg() as link:
                st = {'power': 'on' if link.cmd('ka', 'ff') == '01' else 'off', 'via': 'LG'}
                if st['power'] == 'on':
                    for key, cc in (('volume', 'kf'), ('brightness', 'mg')):
                        try:
                            st[key] = int(link.cmd(cc, 'ff'), 16)
                        except (DisplayError, ValueError):
                            pass
                    try:
                        st['mute'] = link.cmd('ke', 'ff') == '00'
                    except DisplayError:
                        pass
                    try:
                        v = link.cmd('xb', 'ff')
                        st['input'] = LG_INPUT_NAMES.get(v, v)
                    except DisplayError:
                        pass
                return st
        except DisplayError as err:
            return {'power': 'unknown', 'error': str(err), 'via': 'LG'}

    # ---- the status of any driver
    def status(self):
        if self.driver == 'samsung_mdc':
            return self.mdc_status()
        if self.driver == 'lg_lan':
            return self.lg_status()
        if self.driver == 'hdmi_cec':
            try:
                cec = Cec(self.opts)
                cec.setup()
                return {'power': cec.power(), 'via': cec.via}
            except DisplayError as err:
                return {'power': 'unknown', 'error': str(err), 'via': 'HDMI-CEC'}
        return None

    def _wait_power(self, want, seconds, stop=None):
        """Asks the display until it says `want` ('on' / 'off'); returns the last status."""
        end = now() + seconds
        st = None
        while True:
            st = self.status() or {}
            power = st.get('power')
            if (want == 'on' and power == 'on') or (want == 'off' and power in ('off', 'standby')):
                return st
            if now() >= end:
                return st
            if stop is not None and stop.wait(4):
                return st
            if stop is None:
                time.sleep(4)

    def run(self, action, value='', stop=None):
        d, o = self.driver, self.opts
        if d == 'wake_on_lan':
            if action != 'on':
                raise DisplayError('Wake-on-LAN може само да включва')
            return True, wake_on_lan(o.get('mac'), o.get('broadcast')), None
        if d == 'hdmi_cec':
            cec = Cec(o)
            cec.setup()
            if action == 'status':
                return True, 'HDMI-CEC: ' + cec.via, {'power': cec.power(), 'via': cec.via}
            if action == 'on':
                cec.on()
                if o.get('switch_input', True) is not False:
                    time.sleep(2)
                    try:
                        cec.source()
                    except DisplayError as err:
                        log.info('cec active source: %s', err)
                st = self._wait_power('on', 25, stop)
                ok = st.get('power') in ('on', 'transition', 'unknown')
                return ok, 'HDMI-CEC: включване изпратено (%s)%s' % (cec.via, '' if ok else ' — телевизорът казва „%s“' % st.get('power')), st
            if action == 'off':
                cec.off()
                st = self._wait_power('off', 15, stop)
                ok = st.get('power') in ('off', 'standby', 'transition', 'unknown')
                return ok, 'HDMI-CEC: изключване изпратено (%s)%s' % (cec.via, '' if ok else ' — телевизорът още е включен'), st
            if action == 'source':
                cec.source()
                return True, 'HDMI-CEC: телевизорът е превключен на плейъра', None
            raise DisplayError('HDMI-CEC не поддържа „%s“' % action)
        if d == 'samsung_mdc':
            if action == 'status':
                st = self.mdc_status()
                return 'error' not in st, st.get('error') or 'Samsung MDC отговаря', st
            if action == 'on':
                woke = ''
                try:
                    with self._mdc() as link:
                        link.cmd(0x11, [1])
                except DisplayError as err:
                    if not o.get('mac'):
                        raise
                    woke = ' (по MDC: %s; изпратен е Wake-on-LAN)' % err
                    wake_on_lan(o.get('mac'), o.get('broadcast'))
                st = self._wait_power('on', 45, stop)
                if st.get('power') == 'on' and o.get('input_on') in MDC_INPUTS and st.get('input') != o['input_on']:
                    try:
                        with self._mdc() as link:
                            link.cmd(0x14, [MDC_INPUTS[o['input_on']]])
                        st['input'] = o['input_on']
                    except DisplayError as err:
                        woke += ' — входът не се смени: %s' % err
                ok = st.get('power') == 'on'
                return ok, ('Samsung MDC: включен' if ok else 'Samsung MDC: дисплеят не потвърди включването') + woke, st
            if action == 'off':
                with self._mdc() as link:
                    link.cmd(0x11, [0])
                st = self._wait_power('off', 20, stop)
                if st.get('power') == 'unknown':          # without „Network Standby“ it stops answering when off
                    st = {'power': 'off', 'via': 'Samsung MDC', 'note': 'не отговаря след изключването'}
                ok = st.get('power') in ('off', 'standby')
                return ok, 'Samsung MDC: изключен' if ok else 'Samsung MDC: дисплеят още е включен', st
            with self._mdc() as link:
                if action == 'volume':
                    link.cmd(0x12, [max(0, min(int(value), 100))])
                elif action == 'mute':
                    link.cmd(0x13, [1 if value == 'on' else 0])
                elif action == 'input':
                    if value not in MDC_INPUTS:
                        raise DisplayError('непознат вход %s' % value)
                    link.cmd(0x14, [MDC_INPUTS[value]])
                elif action == 'brightness':
                    link.cmd(0x25, [max(0, min(int(value), 100))])
                else:
                    raise DisplayError('Samsung MDC не поддържа „%s“' % action)
                st = self._mdc_status(link)
            return True, 'Samsung MDC: готово', st
        if d == 'lg_lan':
            if action == 'status':
                st = self.lg_status()
                return 'error' not in st, st.get('error') or 'LG отговаря', st
            if action == 'on':
                woke = ''
                try:
                    with self._lg() as link:
                        link.cmd('ka', '01')
                except DisplayError as err:
                    if not o.get('mac'):
                        raise
                    woke = ' (по LAN: %s; изпратен е Wake-on-LAN)' % err
                    wake_on_lan(o.get('mac'), o.get('broadcast'))
                st = self._wait_power('on', 45, stop)
                if st.get('power') == 'on' and o.get('input_on') in LG_INPUTS and st.get('input') != o['input_on']:
                    try:
                        with self._lg() as link:
                            link.cmd('xb', LG_INPUTS[o['input_on']])
                        st['input'] = o['input_on']
                    except DisplayError as err:
                        woke += ' — входът не се смени: %s' % err
                ok = st.get('power') == 'on'
                return ok, ('LG: включен' if ok else 'LG: дисплеят не потвърди включването') + woke, st
            if action == 'off':
                with self._lg() as link:
                    link.cmd('ka', '00')
                st = self._wait_power('off', 20, stop)
                if st.get('power') == 'unknown':
                    st = {'power': 'off', 'via': 'LG', 'note': 'не отговаря след изключването'}
                ok = st.get('power') in ('off', 'standby')
                return ok, 'LG: изключен' if ok else 'LG: дисплеят още е включен', st
            with self._lg() as link:
                if action == 'volume':
                    link.cmd('kf', '%02x' % max(0, min(int(value), 100)))
                elif action == 'mute':
                    link.cmd('ke', '00' if value == 'on' else '01')
                elif action == 'input':
                    if value not in LG_INPUTS:
                        raise DisplayError('непознат вход %s' % value)
                    link.cmd('xb', LG_INPUTS[value])
                elif action == 'brightness':
                    link.cmd('mg', '%02x' % max(0, min(int(value), 100)))
                else:
                    raise DisplayError('LG не поддържа „%s“' % action)
            return True, 'LG: готово', self.lg_status()
        raise DisplayError('няма избран протокол')


def display_caps(version_tag):
    tools = cec_tools()
    tool = 'cec-ctl' if tools['ctl'] and tools['devices'] else ('cec-client' if tools['client'] else '')
    note = '' if tool else ('USB-CEC адаптер на Pulse-Eight + libCEC (cec-client.exe)' if IS_WIN else
                            'Android не дава HDMI-CEC на приложенията (само на системни) — ползвай LAN протокол' if IS_ANDROID else
                            'sudo apt install v4l-utils (cec-ctl) или cec-utils (cec-client)')
    return {'os': 'windows' if IS_WIN else 'android' if IS_ANDROID else 'linux', 'version': version_tag, 'lan_ip': local_ip(),
            'cec': {'tool': tool, 'path': tools['client'] if tool == 'cec-client' else tools['ctl'],
                    'devices': tools['devices'], 'note': note},
            'drivers': ['samsung_mdc', 'lg_lan', 'wake_on_lan'] + (['hdmi_cec'] if tool else [])}


# --------------------------------------------------------------------------- websocket (client)

class WsUnsupported(Exception):
    pass


class WsConnection:
    GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'

    def __init__(self, server, path, token, ctx):
        parts = urlsplit(server)
        self.secure = parts.scheme == 'https'
        self.host = parts.hostname
        self.port = parts.port or (443 if self.secure else 80)
        raw = socket.create_connection((self.host, self.port), timeout=15)
        self.sock = ctx.wrap_socket(raw, server_hostname=self.host) if self.secure else raw
        key = base64.b64encode(os.urandom(16)).decode()
        req = ('GET %s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
               'Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\nAuthorization: Bearer %s\r\n'
               'User-Agent: %s\r\n\r\n') % (path, parts.netloc, key, token, UA)
        self.sock.sendall(req.encode())
        head = b''
        while b'\r\n\r\n' not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise WsUnsupported('closed during handshake')
            head += chunk
            if len(head) > 65536:
                raise WsUnsupported('handshake too large')
        header, self.buf = head.split(b'\r\n\r\n', 1)
        lines = header.decode('latin-1').split('\r\n')
        status = lines[0].split(' ')
        if len(status) < 2 or status[1] != '101':
            raise WsUnsupported('server answered ' + lines[0][:60])
        fields = {}
        for line in lines[1:]:
            if ':' in line:
                k, v = line.split(':', 1)
                fields[k.strip().lower()] = v.strip()
        expect = base64.b64encode(hashlib.sha1((key + self.GUID).encode()).digest()).decode()
        if fields.get('sec-websocket-accept') != expect:
            raise WsUnsupported('bad Sec-WebSocket-Accept')
        self.sock.settimeout(30)

    def _recv_exact(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError('websocket closed')
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send(self, opcode, payload=b''):
        if isinstance(payload, str):
            payload = payload.encode('utf-8')
        mask = os.urandom(4)
        head = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head += struct.pack('!H', n)
        else:
            head.append(0x80 | 127)
            head += struct.pack('!Q', n)
        head += mask
        body = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(head) + body)

    def recv(self):
        """Returns (opcode, payload). Fragmented messages are reassembled."""
        message, first_op = b'', None
        while True:
            b1, b2 = self._recv_exact(2)
            fin, opcode = b1 & 0x80, b1 & 0x0f
            n = b2 & 0x7f
            if n == 126:
                n = struct.unpack('!H', self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack('!Q', self._recv_exact(8))[0]
            if n > 4 * 1024 * 1024:
                raise ConnectionError('websocket frame too large')
            mask = self._recv_exact(4) if b2 & 0x80 else None
            payload = self._recv_exact(n)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode >= 0x8:
                return opcode, payload
            if first_op is None:
                first_op = opcode
            message += payload
            if fin:
                return first_op, message

    def close(self):
        try:
            self.send(0x8, b'')
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


# --------------------------------------------------------------------------- browser supervisor

def detect_hw_profile():
    if IS_WIN:
        return 'windows'
    try:
        with open('/proc/device-tree/model', 'rb') as fh:
            if b'Raspberry Pi' in fh.read():
                return 'raspberrypi'
    except OSError:
        pass
    machine = platform.machine().lower()
    if machine in ('x86_64', 'amd64', 'i686'):
        return 'linux-x86'
    return 'linux-arm'


def find_browser(pref):
    if pref and pref not in ('auto', 'none'):
        return pref if os.path.exists(pref) or shutil.which(pref) else None
    if IS_WIN:
        roots = [os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)'),
                 os.environ.get('ProgramFiles', r'C:\Program Files'),
                 os.environ.get('LOCALAPPDATA', '')]
        rels = [r'Google\Chrome\Application\chrome.exe', r'Microsoft\Edge\Application\msedge.exe']
        for rel in rels:
            for root in roots:
                if root and os.path.exists(os.path.join(root, rel)):
                    return os.path.join(root, rel)
        return None
    for name in ('chromium-browser', 'chromium', 'google-chrome-stable', 'google-chrome', 'microsoft-edge'):
        path = shutil.which(name)
        if path:
            return path
    return '/snap/bin/chromium' if os.path.exists('/snap/bin/chromium') else None


def browser_command(binary, url, profile_dir, hw_profile, extra, uniform=True, size=None):
    """Command line of the kiosk browser. `size` (2.6.7, Windows): the screen's (width, height) — the window is created
    at that size in the top left corner, never at a half-screen size from an earlier placement.

    Chromium keeps only the LAST value of a repeated switch, so every --disable-features /
    --enable-features (ours and any from config "browser_args") is merged into one switch.
    Before 2.1.2 Edge got a second --disable-features for its sidebar, which silently dropped
    "Translate" and brought back the "Translate this page?" prompt.
    """
    is_edge = 'edge' in os.path.basename(binary).lower()
    disable = ['Translate', 'TranslateUI', 'MediaRouter', 'BackForwardCache', 'OptimizationHints',
               'OptimizationHintsFetching', 'OptimizationGuideModelDownloading', 'AutofillServerCommunication',
               'CalculateNativeWinOcclusion', 'IntensiveWakeUpThrottling']
    enable = []
    if hw_profile == 'linux-x86':
        enable += ['VaapiVideoDecoder', 'VaapiVideoDecodeLinuxGL', 'VaapiIgnoreDriverChecks']
    if is_edge:
        disable += ['msEdgeSidebarV2']
        if uniform:
            disable += ['msVideoSuperResolution']        # 2.6.0: Edge's own video enhancement, where the build has it
    rest = []
    for arg in list(extra or []):
        arg = str(arg)
        for prefix, bucket in (('--disable-features=', disable), ('--enable-features=', enable)):
            if arg.startswith(prefix):
                bucket += [x for x in arg[len(prefix):].split(',') if x]
                break
        else:
            rest.append(arg)
    unique = lambda items: list(dict.fromkeys(items))
    args = [binary, '--kiosk', '--start-fullscreen', '--no-first-run', '--no-default-browser-check',
            '--noerrdialogs', '--disable-infobars', '--disable-session-crashed-bubble',
            '--disable-translate', '--disable-features=' + ','.join(unique(disable)),
            '--autoplay-policy=no-user-gesture-required', '--disable-pinch',
            '--overscroll-history-navigation=0', '--check-for-update-interval=31536000',
            '--ignore-gpu-blocklist', '--enable-gpu-rasterization', '--enable-zero-copy',
            '--disable-extensions', '--disable-component-extensions-with-background-pages',
            '--disable-background-networking', '--disable-sync', '--disable-default-apps', '--no-pings',
            '--disk-cache-size=104857600', '--disable-background-timer-throttling', '--disable-renderer-backgrounding',
            '--disable-backgrounding-occluded-windows', '--user-data-dir=' + profile_dir,
            # 2.5.3: black (not white) from the very first frame of the window, before the page has loaded
            '--default-background-color=ff000000', '--hide-scrollbars']
    if enable:
        args.append('--enable-features=' + ','.join(unique(enable)))
    if uniform:
        # 2.6.0: one colour pipeline for every zone of a split screen. Without it Windows hands a video to the graphics
        # card as an overlay, and the driver / Windows "video enhancement" change its contrast and colours on their own,
        # so a video zone looked different from the picture zone next to it. Everything is drawn in sRGB too.
        args.append('--force-color-profile=srgb')
        if IS_WIN:
            args.append('--disable-direct-composition-video-overlays')
    if not IS_WIN:
        args += ['--password-store=basic', '--ozone-platform-hint=auto']
    if is_edge:
        args += ['--edge-kiosk-type=fullscreen']
    if size:
        args += ['--window-position=0,0', '--window-size=%d,%d' % (int(size[0]), int(size[1]))]
    args += rest
    args.append(url)
    return args


class WinScreen:
    """Windows: no taskbar and a kiosk window that always covers the whole monitor.

    Explorer shows the taskbar again after some events (Start key, explorer restart, a new
    monitor), and a kiosk browser can lose the front position to a notification or an update
    window. The supervisor calls keep() every few seconds; it hides the taskbars (main and those
    of other monitors) and puts the browser window back on top, borderless over its monitor.
    restore() shows the taskbars again; it runs when the agent stops."""

    SW_HIDE, SW_SHOW = 0, 5
    HWND_TOPMOST = -1
    SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER = 0x0001, 0x0002, 0x0004
    SWP_NOACTIVATE, SWP_SHOWWINDOW, SWP_FRAMECHANGED = 0x0010, 0x0040, 0x0020
    GWL_STYLE, GWL_EXSTYLE = -16, -20
    WS_CAPTION, WS_THICKFRAME = 0x00C00000, 0x00040000
    WS_EX_TRANSPARENT = 0x00000020
    # Windows that may sit over the video without being a pop-up (the shell, IME, cursor helpers).
    IGNORE_CLASSES = {'Shell_TrayWnd', 'Shell_SecondaryTrayWnd', 'Progman', 'WorkerW', 'IME', 'MSCTFIME UI',
                      'tooltips_class32', 'SysShadow', 'ForegroundStaging', 'MultitaskingViewFrame',
                      'Windows.UI.Core.CoreWindow', 'ApplicationFrameWindow', 'XamlExplorerHostIslandWindow',
                      'ScreenBridgeBackdrop'}

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.ct, self.wt = ctypes, wintypes
        self.user32 = ctypes.WinDLL('user32', use_last_error=True)
        self.hidden = False
        u = self.user32
        u.FindWindowW.restype = wintypes.HWND
        u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetForegroundWindow.restype = wintypes.HWND
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_uint]
        u.MonitorFromWindow.restype = wintypes.HMONITOR
        u.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        u.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        u.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, wintypes.DWORD, ctypes.c_void_p]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [('cbSize', wintypes.DWORD), ('rcMonitor', wintypes.RECT),
                        ('rcWork', wintypes.RECT), ('dwFlags', wintypes.DWORD)]
        self.MONITORINFO = MONITORINFO
        u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
        self.ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.EnumChildWindows.argtypes = [wintypes.HWND, self.ENUMPROC, wintypes.LPARAM]
        u.IsIconic.argtypes = [wintypes.HWND]
        try:
            self.dwm = ctypes.WinDLL('dwmapi')
            self.dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        except (OSError, AttributeError):
            self.dwm = None
        self.k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        self.k32.CloseHandle.argtypes = [wintypes.HANDLE]
        self.k32.OpenProcess.restype = wintypes.HANDLE
        self.k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                        ctypes.POINTER(wintypes.DWORD)]
        self.seen_popups = {}             # hwnd -> when it was reported
        self.report = None                # set by the supervisor: report(kind, text, level)
        self.backdrop = None              # the black window behind the video (Backdrop, 2.4.0)

    def _windows(self):
        found = []

        def cb(hwnd, _):
            found.append(hwnd)
            return True
        self.user32.EnumWindows(self.ENUMPROC(cb), 0)
        return found

    def _cls(self, hwnd):
        buf = self.ct.create_unicode_buffer(256)
        self.user32.GetClassNameW(hwnd, buf, 256)
        return buf.value

    def _taskbars(self):
        return [w for w in self._windows() if self._cls(w) in ('Shell_TrayWnd', 'Shell_SecondaryTrayWnd')]

    def hide_taskbar(self):
        bars = self._taskbars()
        for w in bars:
            if self.user32.IsWindowVisible(w):
                self.user32.ShowWindow(w, self.SW_HIDE)
        self.hidden = self.hidden or bool(bars)

    def restore(self):
        if not self.hidden:
            return
        for w in self._taskbars():
            self.user32.ShowWindow(w, self.SW_SHOW)
        self.hidden = False

    def _browser_window(self, pids):
        pid = self.wt.DWORD()
        best = None
        for w in self._windows():
            if not self.user32.IsWindowVisible(w):
                continue
            self.user32.GetWindowThreadProcessId(w, self.ct.byref(pid))
            if pid.value in pids and self._cls(w).startswith('Chrome_WidgetWin'):
                rect = self.wt.RECT()
                self.user32.GetWindowRect(w, self.ct.byref(rect))
                area = (rect.right - rect.left) * (rect.bottom - rect.top)
                if best is None or area > best[0]:
                    best = (area, w)
        return best[1] if best else None

    def _text(self, hwnd):
        buf = self.ct.create_unicode_buffer(512)
        self.user32.GetWindowTextW(hwnd, buf, 512)
        return buf.value

    def _cloaked(self, hwnd):
        if not self.dwm:
            return False
        val = self.wt.DWORD()
        try:
            return self.dwm.DwmGetWindowAttribute(hwnd, 14, self.ct.byref(val), 4) == 0 and val.value != 0
        except Exception:
            return False

    def _exe(self, pid):
        h = self.k32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ''
        try:
            buf = self.ct.create_unicode_buffer(520)
            size = self.wt.DWORD(520)
            if self.k32.QueryFullProcessImageNameW(h, 0, buf, self.ct.byref(size)):
                return os.path.basename(buf.value)
        finally:
            self.k32.CloseHandle(h)
        return ''

    def _dialog_text(self, hwnd):
        """The message of a standard dialog (its Static controls), for the error list."""
        parts = []

        def cb(child, _):
            if self._cls(child) == 'Static':
                t = self._text(child).strip()
                if t:
                    parts.append(t)
            return len(parts) < 6
        try:
            self.user32.EnumChildWindows(hwnd, self.ENUMPROC(cb), 0)
        except Exception:
            pass
        return ' '.join(parts)

    def _above(self, w, pids, m):
        """Visible windows of other programs that are over the video on its monitor (top first)."""
        u, pid = self.user32, self.wt.DWORD()
        found = []
        for h in self._windows():                         # EnumWindows: top of the Z order first
            if h == w:
                break
            if not u.IsWindowVisible(h) or u.IsIconic(h):
                continue
            u.GetWindowThreadProcessId(h, self.ct.byref(pid))
            if pid.value in pids:
                continue
            cls = self._cls(h)
            if cls in self.IGNORE_CLASSES or u.GetWindowLongW(h, self.GWL_EXSTYLE) & self.WS_EX_TRANSPARENT:
                continue
            r = self.wt.RECT()
            u.GetWindowRect(h, self.ct.byref(r))
            if r.right - r.left < 8 or r.bottom - r.top < 8:
                continue
            if r.right <= m.left or r.left >= m.right or r.bottom <= m.top or r.top >= m.bottom:
                continue
            if self._cloaked(h):
                continue
            found.append((h, cls, pid.value))
        return found

    def _note_popups(self, popups):
        if not self.report:
            return
        t = time.time()
        self.seen_popups = {h: at for h, at in self.seen_popups.items() if t - at < 3600}
        for h, cls, pid in popups:
            if h in self.seen_popups:
                continue
            self.seen_popups[h] = t
            title = self._text(h).strip()
            if not title and cls != '#32770':
                continue                                   # untitled helper windows are not reported
            body = self._dialog_text(h) if cls == '#32770' else ''
            exe = self._exe(pid)
            text = 'Изскачащ прозорец над видеото (скрит зад него): ' + (title or cls)
            if body:
                text += ' — ' + body
            if exe:
                text += ' [' + exe + ']'
            self.report('popup', text[:480], 'error' if 'error' in (title + body).lower() or 'грешка' in (title + body).lower() else 'warning')

    def fit(self, pids):
        """2.6.7: the browser window borderless and exactly the size of its monitor, WITHOUT bringing it forward: the
        black window stays over it, so nothing of a starting (white or half-sized) window is seen. When it comes
        forward later it is already whole. True when the window was found."""
        w = self._browser_window(pids)
        if not w:
            return False
        if w != getattr(self, 'calm', None):
            no_window_animation(w)
            self.calm = w
        u = self.user32
        info = self.MONITORINFO()
        info.cbSize = self.ct.sizeof(self.MONITORINFO)
        if not u.GetMonitorInfoW(u.MonitorFromWindow(w, 2), self.ct.byref(info)):
            return True
        m = info.rcMonitor
        style = u.GetWindowLongW(w, self.GWL_STYLE)
        if style & (self.WS_CAPTION | self.WS_THICKFRAME):
            u.SetWindowLongW(w, self.GWL_STYLE, style & ~(self.WS_CAPTION | self.WS_THICKFRAME))
        rect = self.wt.RECT()
        u.GetWindowRect(w, self.ct.byref(rect))
        if (rect.left, rect.top, rect.right, rect.bottom) != (m.left, m.top, m.right, m.bottom):
            u.SetWindowPos(w, None, m.left, m.top, m.right - m.left, m.bottom - m.top,
                           self.SWP_NOZORDER | self.SWP_NOACTIVATE | self.SWP_FRAMECHANGED)
            return 'resized'
        return True

    def cover(self, pids):
        """Borderless, topmost, in front of every other window and exactly the size of its monitor.
        Windows of other programs that come over the video are pushed behind it and reported.
        True when the window was found."""
        w = self._browser_window(pids)
        if not w:
            return False
        if w != getattr(self, 'calm', None):                 # 2.6.4: no Windows animation for the video window
            no_window_animation(w)
            self.calm = w
        u = self.user32
        info = self.MONITORINFO()
        info.cbSize = self.ct.sizeof(self.MONITORINFO)
        if not u.GetMonitorInfoW(u.MonitorFromWindow(w, 2), self.ct.byref(info)):   # 2 = nearest
            return True
        m = info.rcMonitor
        popups = self._above(w, pids, m)
        if popups:
            self._note_popups(popups)
            u.SetWindowPos(w, self.HWND_TOPMOST, 0, 0, 0, 0, self.SWP_NOMOVE | self.SWP_NOSIZE | self.SWP_SHOWWINDOW)
        style = u.GetWindowLongW(w, self.GWL_STYLE)
        if style & (self.WS_CAPTION | self.WS_THICKFRAME):
            u.SetWindowLongW(w, self.GWL_STYLE, style & ~(self.WS_CAPTION | self.WS_THICKFRAME))
        rect = self.wt.RECT()
        u.GetWindowRect(w, self.ct.byref(rect))
        if (rect.left, rect.top, rect.right, rect.bottom) != (m.left, m.top, m.right, m.bottom) or u.GetForegroundWindow() != w:
            u.SetWindowPos(w, self.HWND_TOPMOST, m.left, m.top, m.right - m.left, m.bottom - m.top,
                           self.SWP_SHOWWINDOW | self.SWP_FRAMECHANGED)
            if u.GetForegroundWindow() != w:
                u.keybd_event(0x12, 0, 0, None)        # ALT down/up: Windows lets the caller take the front
                u.keybd_event(0x12, 0, 2, None)
                u.SetForegroundWindow(w)
        if not u.GetWindowLongW(w, self.GWL_EXSTYLE) & 0x00000008:     # WS_EX_TOPMOST: over the black window too
            u.SetWindowPos(w, self.HWND_TOPMOST, 0, 0, 0, 0, self.SWP_NOMOVE | self.SWP_NOSIZE | self.SWP_NOACTIVATE)
        if self.backdrop:
            self.backdrop.below(w)
        return True


RESTART_TEXT = {'renderer unresponsive': 'страницата с видеото не отговаряше', 'stalled': 'видеото беше блокирало',
                'renderer silent at content start': 'страницата не отговори при началото на излъчването',
                'renderer did not start': 'страницата с видеото не се зареди',
                'nothing plays': 'страницата работеше, но нищо не се показваше (медията не се зареждаше)'}
IDLE_RESTART_AFTER = 180         # media to show, the page answers, yet nothing plays this long: a fresh browser (2.4.2)
IDLE_RESTART_LIMIT = 2           # ... at most this many times an hour (a broken file does not loop)
HANG_WINDOW = 900               # restarts for a silent page counted over 15 minutes
HANG_LIMIT = 3                  # ... after this many the next try waits (5, later 15 minutes)
EXIT_CODES = {0xE0000008: 'недостиг на памет (out of memory)', 0xC0000005: 'грешка при достъп до паметта',
              0xC0000409: 'повредени данни в паметта', 0xC000001D: 'невалидна инструкция', 0xC00000FD: 'препълнен стек',
              0x80000003: 'вътрешна грешка на браузъра', 0xC0000142: 'неуспешно стартиране (DLL)'}


MB = 1048576
MEMORY_MIN_UPTIME = 60          # the browser needs this long after a start before its memory says anything
MEMORY_COOLDOWN = 1200          # at most one preventive restart in 20 minutes
MEMORY_MAX_WAIT = 600           # a clip that never ends: restart anyway after 10 minutes


def memory_status():
    """Physical memory and commit (RAM + page file; on Windows a program gets 0xE0000008 when commit runs out)."""
    m = {'total': 0, 'avail': 0, 'commit_limit': 0, 'commit_avail': 0}
    if IS_WIN:
        import ctypes

        class MS(ctypes.Structure):
            _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong), ('ullTotalPhys', ctypes.c_ulonglong),
                        ('ullAvailPhys', ctypes.c_ulonglong), ('ullTotalPageFile', ctypes.c_ulonglong),
                        ('ullAvailPageFile', ctypes.c_ulonglong), ('ullTotalVirtual', ctypes.c_ulonglong),
                        ('ullAvailVirtual', ctypes.c_ulonglong), ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]
        st = MS()
        st.dwLength = ctypes.sizeof(MS)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            m.update(total=st.ullTotalPhys, avail=st.ullAvailPhys, commit_limit=st.ullTotalPageFile,
                     commit_avail=st.ullAvailPageFile)
        return m
    info = {}
    with open('/proc/meminfo') as fh:
        for line in fh:
            k, _, v = line.partition(':')
            info[k] = int(v.split()[0]) * 1024 if v.split() else 0
    m.update(total=info.get('MemTotal', 0), avail=info.get('MemAvailable', 0),
             commit_limit=info.get('MemTotal', 0) + info.get('SwapTotal', 0),
             commit_avail=info.get('MemAvailable', 0) + info.get('SwapFree', 0))
    return m


def _linux_tree(root):
    kids = {}
    for name in os.listdir('/proc'):
        if name.isdigit():
            try:
                with open('/proc/%s/stat' % name) as fh:
                    ppid = int(fh.read().rsplit(')', 1)[1].split()[1])
                kids.setdefault(ppid, []).append(int(name))
            except (OSError, ValueError, IndexError):
                pass
    pids, todo = {root}, [root]
    while todo:
        for kid in kids.get(todo.pop(), []):
            if kid not in pids:
                pids.add(kid)
                todo.append(kid)
    return pids


def browser_memory(root):
    """Memory the kiosk browser holds: private bytes of all its processes (Windows), PSS (Linux)."""
    total = 0
    if IS_WIN:
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD)] + \
                       [(n, ctypes.c_size_t) for n in ('PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage',
                                                       'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage',
                                                       'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage',
                                                       'PrivateUsage')]
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
        for pid in _child_pids(root):
            h = k32.OpenProcess(0x1000 | 0x0010, False, pid) or k32.OpenProcess(0x1000, False, pid)
            if not h:                                        # QUERY_LIMITED_INFORMATION (+ VM_READ)
                continue
            try:
                pmc = PMC()
                pmc.cb = ctypes.sizeof(PMC)
                if k32.K32GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
                    total += pmc.PrivateUsage
            finally:
                k32.CloseHandle(h)
        return total
    for pid in _linux_tree(root):
        try:
            with open('/proc/%d/smaps_rollup' % pid) as fh:
                for line in fh:
                    if line.startswith('Pss:'):
                        total += int(line.split()[1]) * 1024
                        break
        except OSError:
            try:
                with open('/proc/%d/statm' % pid) as fh:
                    total += int(fh.read().split()[1]) * os.sysconf('SC_PAGE_SIZE')
            except (OSError, ValueError, IndexError):
                pass
    return total


def browser_limit(total, cfg):
    """How much memory the browser may hold before it is restarted at the end of a clip."""
    try:
        mb = int(cfg.get('browser_memory_limit_mb') or 0)
    except (TypeError, ValueError):
        mb = 0
    if mb > 0:
        return mb * MB
    return int(min(2500 * MB, max(700 * MB, total * 0.35)))


def exit_text(code):
    if code == 0:
        return 'Браузърът на плейъра се затвори без грешка (код 0) — пуснат е отново.'
    return _exit_text(code)


def _exit_text(code):
    """Readable reason for a browser that stopped by itself."""
    if code is None:
        return 'Браузърът на плейъра спря.'
    unsigned = code & 0xFFFFFFFF if isinstance(code, int) else code
    if isinstance(code, int) and code < 0 and not IS_WIN:
        return 'Браузърът на плейъра спря (сигнал %d) — плейърът го пусна отново.' % -code
    why = EXIT_CODES.get(unsigned)
    hexcode = '0x%08X' % unsigned if isinstance(unsigned, int) else str(code)
    return ('Браузърът на плейъра се срина: %s (%s) — плейърът го пусна отново.' % (why, hexcode) if why else
            'Браузърът на плейъра спря с код %s — плейърът го пусна отново.' % hexcode)


def _child_pids(root):
    """The browser process and all its children (Windows, Toolhelp snapshot)."""
    pids = {root}
    try:
        import ctypes
        from ctypes import wintypes

        class PE(ctypes.Structure):
            _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD),
                        ('th32DefaultHeapID', ctypes.c_void_p), ('th32ModuleID', wintypes.DWORD),
                        ('cntThreads', wintypes.DWORD), ('th32ParentProcessID', wintypes.DWORD),
                        ('pcPriClassBase', ctypes.c_long), ('dwFlags', wintypes.DWORD), ('szExeFile', ctypes.c_wchar * 260)]
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PE)]
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)
        if not snap or snap == wintypes.HANDLE(-1).value:
            return pids
        pairs = []
        try:
            entry = PE()
            entry.dwSize = ctypes.sizeof(PE)
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                pairs.append((entry.th32ParentProcessID, entry.th32ProcessID))
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
        grew = True
        while grew:
            grew = False
            for parent, child in pairs:
                if parent in pids and child not in pids:
                    pids.add(child)
                    grew = True
    except Exception:
        pass
    return pids


class Supervisor(threading.Thread):
    """Keeps exactly one kiosk browser alive and responsive."""

    def __init__(self, agent):
        threading.Thread.__init__(self, name='supervisor', daemon=True)
        self.agent = agent
        self.proc = None
        self.started_at = 0
        self.restart_reason = None
        self.restarts = []
        self.last_daily = ''
        self.lock = threading.Lock()
        self.status = 'starting'
        self.screen = None
        self.screen_at = 0
        self.screen_pids = (0, set(), 0)
        self.covered = False
        self.memory_at = 0
        self.low_memory_at = 0
        self.memory = {}                 # last measurement, shown in /local/status
        self.mem_due = 0                 # a preventive restart is waiting for the end of a clip until this time
        self.mem_text = ''
        self.mem_restart_at = 0
        self.pagefile_at = 0
        self.pagefile_report = None
        self.last_exit = None             # exit code of the previous browser (None: first start / killed)
        self.backdrop = None
        self.restart_detail = ''
        self.standby = False              # nothing to show now (off hours, nothing planned, paused): no restarts
        self.idle_since = 0               # the page answers but nothing plays since (2.4.2)
        self.idle_restarts = []
        self.hang_restarts = []           # restarts for a silent page (2.4.1)
        self.hang_hold_until = 0
        self.backdrop_note_at = 0
        self.desktop = None
        self.fitted_at = 0
        self.raised = False

    def request_restart(self, reason, detail=''):
        with self.lock:
            self.restart_reason = reason
            self.restart_detail = detail

    def display_ready(self):
        if IS_WIN:
            return True
        runtime = os.environ.get('XDG_RUNTIME_DIR') or '/run/user/%d' % os.getuid()
        wl = os.environ.get('WAYLAND_DISPLAY')
        if wl and os.path.exists(os.path.join(runtime, wl)):
            return True
        disp = os.environ.get('DISPLAY')
        if disp:
            num = disp.split(':')[-1].split('.')[0]
            if os.path.exists('/tmp/.X11-unix/X' + num):
                return True
        # Auto-detect a session started by the desktop autologin user.
        try:
            for name in sorted(os.listdir(runtime)):
                if re.fullmatch(r'wayland-\d+', name):
                    os.environ['XDG_RUNTIME_DIR'] = runtime
                    os.environ['WAYLAND_DISPLAY'] = name
                    return True
        except OSError:
            pass
        if os.path.exists('/tmp/.X11-unix/X0'):
            os.environ['DISPLAY'] = ':0'
            return True
        return False

    def _prepare_profile(self, profile, size=None):
        os.makedirs(profile, exist_ok=True)
        for name in ('SingletonLock', 'SingletonSocket', 'SingletonCookie'):
            try:
                os.remove(os.path.join(profile, name))
            except OSError:
                pass
        prefs_path = os.path.join(profile, 'Default', 'Preferences')
        prefs = read_json(prefs_path)
        if prefs is None and not os.path.exists(prefs_path):
            prefs = {}                     # first start: create the profile settings ourselves
        if isinstance(prefs, dict):
            prefs.setdefault('profile', {})['exit_type'] = 'Normal'
            prefs['profile']['exited_cleanly'] = True
            # Never offer to translate the screen (Chrome and Edge, this kiosk profile only).
            translate = prefs.get('translate') if isinstance(prefs.get('translate'), dict) else {}
            translate['enabled'] = False
            prefs['translate'] = translate
            blocked = prefs.get('translate_blocked_languages')
            blocked = [x for x in blocked if isinstance(x, str)] if isinstance(blocked, list) else []
            prefs['translate_blocked_languages'] = list(dict.fromkeys(blocked + list(NO_TRANSLATE_LANGS)))
            if size:
                # 2.6.7: the browser opens its window where it was last placed; a half-screen placement (a snapped or
                # resized window, an old resolution) showed for a moment as "white on the left, black on the right"
                w, h = int(size[0]), int(size[1])
                browser = prefs.get('browser') if isinstance(prefs.get('browser'), dict) else {}
                browser['window_placement'] = {'left': 0, 'top': 0, 'right': w, 'bottom': h, 'maximized': True,
                                               'work_area_left': 0, 'work_area_top': 0, 'work_area_right': w,
                                               'work_area_bottom': h}
                prefs['browser'] = browser
            try:
                os.makedirs(os.path.dirname(prefs_path), exist_ok=True)
                write_json(prefs_path, prefs)
            except OSError:
                pass

    def _kill(self):
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if IS_WIN:
                subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], creationflags=NO_WINDOW, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=20)
            else:
                os.killpg(proc.pid, signal.SIGTERM)
                os.killpg(proc.pid, signal.SIGCONT)   # a frozen (stopped) browser must see SIGTERM
                try:
                    proc.wait(8)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _launch(self):
        cfg = self.agent.cfg
        binary = find_browser(cfg.get('browser'))
        if not binary:
            self.status = 'no-browser'
            log.error('no Chromium / Chrome / Edge browser found; install one or set "browser" in config.json')
            return False
        profile = self.agent.store.path('browser-profile')
        if '/snap/' in os.path.realpath(binary) or binary.startswith('/snap/'):
            # Snap-confined Chromium (Ubuntu) can only write below ~/snap/chromium.
            profile = os.path.join(os.path.expanduser('~'), 'snap', 'chromium', 'common', 'screenbridge-profile')
        size = primary_screen() if cfg.get('force_fullscreen', True) is not False else None     # 2.6.7
        self._prepare_profile(profile, size)
        if self.last_exit in (None, 0):
            kill_profile_browsers(profile)
        url = 'http://127.0.0.1:%d/' % self.agent.port
        cmd = browser_command(binary, url, profile, self.agent.hw_profile, cfg.get('browser_args'),
                              uniform=cfg.get('uniform_colors', True) is not False, size=size)
        log.info('starting renderer: %s', ' '.join(cmd[:3]) + ' ...')
        logf = open(self.agent.store.path('logs', 'browser.log'), 'ab')
        kwargs = {'stdout': logf, 'stderr': subprocess.STDOUT, 'stdin': subprocess.DEVNULL}
        if IS_WIN:
            kwargs['creationflags'] = 0x00000200  # CREATE_NEW_PROCESS_GROUP
        else:
            kwargs['start_new_session'] = True
        self.proc = subprocess.Popen(cmd, **kwargs)
        if self.backdrop:
            self.backdrop.top()                # black until the new window is in front
        self.started_at = now()
        self.fitted_at = 0                     # 2.6.7: when the new window got the full size behind the black window
        self.raised = False                    # 2.6.7: the new window has come forward
        self.idle_since = 0
        self.mem_due = 0
        self.status = 'running'
        self.agent.renderer_health = None
        self.restarts = [t for t in self.restarts if now() - t < 600] + [now()]
        return True

    def _daily_due(self):
        target = self.agent.cfg.get('daily_restart') or ''
        if not re.fullmatch(r'\d{1,2}:\d{2}', target):
            return False
        stamp = time.strftime('%Y-%m-%d')
        if time.strftime('%H:%M') == target.zfill(5) and self.last_daily != stamp:
            self.last_daily = stamp
            return True
        return False

    def run(self):
        if self.agent.cfg.get('browser') == 'none':
            self.status = 'external'
            return
        self._disable_blanking()
        if IS_WIN and self.agent.cfg.get('backdrop', True) is not False and self.agent.cfg.get('force_fullscreen', True) is not False:
            self.backdrop = Backdrop()
            self.backdrop.start()
            self.backdrop.ready.wait(5)
        if IS_WIN and self.agent.cfg.get('hide_taskbar', True) is not False and not self.agent.maintenance:
            try:                                   # 2.5.3: no taskbar from the first second, before the browser starts
                if self.screen is None:
                    self.screen = WinScreen()
                    self.screen.report = self.agent.report
                    self.screen.backdrop = self.backdrop if (self.backdrop and self.backdrop.hwnd) else None
                self.screen.hide_taskbar()
            except Exception as err:
                log.warning('taskbar: %s', err)
        if IS_WIN and self.agent.cfg.get('clean_desktop', True) is not False and self.agent.cfg.get('hide_taskbar', True) is not False:
            threading.Thread(target=self._desktop_loop, name='desktop', daemon=True).start()
        try:
            while not self.agent.stop.is_set():
                if self.agent.maintenance:
                    try:
                        self._maintenance()
                    except Exception as err:
                        log.warning('maintenance: %s', err)
                    self.agent.stop.wait(1)
                    continue
                if self.status == 'maintenance':
                    self._end_maintenance()
                try:
                    self._tick()
                except Exception as err:
                    log.exception('supervisor error: %s', err)
                try:
                    self._keep_screen()
                except Exception as err:
                    log.warning('screen guard: %s', err)
                    self.screen_at = now() + 60
                try:
                    self._check_memory()
                except Exception:
                    self.memory_at = now() + 600
                self.agent.stop.wait(1)
        finally:
            if IS_WIN and getattr(self.agent, 'updating', False):
                pass                             # the video stays on until the new version takes over
            else:
                if self.backdrop:
                    self.backdrop.top()
                self._kill()
            self.restore_screen()

    def _maintenance(self):
        """Stopped with the maintenance key (2.4.2): no browser, no black window, the normal desktop and taskbar,
        nothing restarted — until the same key, a reboot, or the time limit."""
        if self.status == 'maintenance':
            return
        self.status = 'maintenance'
        self.standby = True
        self._kill()
        self.last_exit = None
        if self.backdrop:
            self.backdrop.hide()
        if IS_WIN:
            try:
                if self.screen is None:
                    self.screen = WinScreen()
                self.screen.hidden = True
                self.screen.restore()
            except Exception as err:
                log.warning('taskbar: %s', err)
            try:
                (self.desktop or CleanDesktop(self.agent.store)).restore()
            except Exception as err:
                log.warning('desktop: %s', err)
        keep_awake(False)

    def _end_maintenance(self):
        self.status = 'starting'
        self.restarts, self.hang_restarts, self.hang_hold_until = [], [], 0
        with self.lock:
            self.restart_reason = None
        if IS_WIN and self.agent.cfg.get('clean_desktop', True) is not False and self.agent.cfg.get('hide_taskbar', True) is not False:
            try:
                if self.desktop is None:
                    self.desktop = CleanDesktop(self.agent.store)
                self.desktop.apply()
            except Exception as err:
                log.warning('clean desktop: %s', err)
        if self.backdrop:
            self.backdrop.top()

    def _desktop_loop(self):
        """Windows: desktop icons hidden and a black desktop, checked every minute (Explorer restarts bring them back)."""
        failed = False
        while not self.agent.stop.is_set():
            if self.agent.maintenance:
                self.agent.stop.wait(5)
                continue
            try:
                if self.desktop is None:
                    self.desktop = CleanDesktop(self.agent.store)
                self.desktop.apply()
                failed = False
            except Exception as err:
                if not failed:
                    log.warning('clean desktop: %s', err)
                failed = True
            self.agent.stop.wait(60)

    def _keep_screen(self):
        """Hidden taskbar and a kiosk window over the whole monitor, in front of everything (every second)."""
        cfg = self.agent.cfg
        if not IS_WIN:
            if self.proc is not None and now() >= self.screen_at and now() - self.started_at > 5:
                self.screen_at = now() + 3
                self._keep_linux()
            return
        if self.proc is None or now() < self.screen_at:
            return
        hide, cover = cfg.get('hide_taskbar', True) is not False, cfg.get('force_fullscreen', True) is not False
        if not hide and not cover:
            self.restore_screen()
            return
        self.screen_at = now() + 1
        if self.screen is None:
            self.screen = WinScreen()
            self.screen.report = self.agent.report
            self.screen.backdrop = self.backdrop if (self.backdrop and self.backdrop.hwnd) else None
        if hide:
            self.screen.hide_taskbar()
        else:
            self.screen.restore()
        # 2.5.3: the browser comes to the front only when its page shows the first picture (or has nothing to show).
        # Until then the black window stays over it, so the white or half-drawn window of a starting browser (the
        # screen "split in two, black and white") is never seen: black, then straight the picture.
        # 2.6.7: while it waits, the window is made full size BEHIND the black window; it comes forward only when the
        # page has drawn its first picture (not when a clip is merely on its way) and at least a second after it got
        # its full size, so the browser has drawn it whole. Without any picture it comes forward after 40 s (it was
        # 12 s), the page being black anyway.
        ready = cover and (self._page_ready() or now() - self.started_at > 40)
        shown = bool((self.agent.renderer_health or {}).get('shown'))
        bd = self.backdrop
        if cover and not self.raised and bd and bd.hwnd and not bd.hidden:
            root, pids, at = self.screen_pids
            if root != self.proc.pid or now() - at > 3:
                pids = _child_pids(self.proc.pid)
                self.screen_pids = (self.proc.pid, pids, now())
            fitted = self.screen.fit(pids)
            if fitted and (fitted == 'resized' or not self.fitted_at):
                self.fitted_at = now()
            bd.top()
            if not ready:
                return                               # black until the first picture
            if fitted and now() - self.fitted_at < 1 and now() - self.started_at < 60:
                return                               # full size for a second before it comes forward
            if not fitted and not (shown or now() - self.started_at > 60):
                return                               # no window to size yet: still black
        if ready:
            root, pids, at = self.screen_pids
            if root != self.proc.pid or (not self.covered and now() - at > 20):
                pids = _child_pids(self.proc.pid)
                self.screen_pids = (self.proc.pid, pids, now())
            self.covered = self.screen.cover(pids)
            self.raised = self.raised or self.covered
            # the black window is removed only when it would hide a picture: the page has drawn one, or a minute passed
            if bd and bd.hwnd and not self.covered and not bd.hidden and now() - self.started_at > 15 \
                    and (shown or now() - self.started_at > 60):
                bd.hide()                          # never hide a video window that could not be found
                log.warning('kiosk window of pid %s not found 15 s after the start; black backdrop hidden', self.proc.pid)
                if now() - self.backdrop_note_at > 3600:
                    self.backdrop_note_at = now()
                    self.agent.report('other', 'Прозорецът на плейъра не беше намерен — черният фон е махнат, '
                                      'за да не закрива видеото.', 'warning')

    def _page_ready(self):
        """2.5.3: the page of this browser start has shown its first picture, or it has nothing to show (paused,
        no content, outside working hours) for a few seconds. /local/health of the page says so; a new start
        clears it (renderer_health = None in _launch)."""
        h = self.agent.renderer_health
        if not h:
            return False
        if h.get('shown'):
            return True
        # 2.6.7: "playing" only says a clip is on its way — its first frame may not be drawn yet: wait for "shown".
        # No clip or picture to play now (paused, outside working hours, nothing planned, only a clock / text in the
        # template): the page after a few seconds, as before.
        if h.get('playback') == 'playing':
            return False
        try:
            clips = self.agent.media_now() and h.get('playback') != 'paused'
        except Exception:
            clips = True
        return not clips and now() - self.started_at > 4

    def _keep_linux(self):
        """Linux desktop (X11): the kiosk window always above the others and full screen (needs wmctrl).
        A kiosk session (cage) shows only the player anyway."""
        if not os.environ.get('DISPLAY') or not shutil.which('wmctrl') or self.agent.cfg.get('force_fullscreen', True) is False:
            return
        try:
            out = subprocess.run(['wmctrl', '-lp'], capture_output=True, text=True, timeout=5).stdout
        except Exception:
            return
        pids = set()
        try:
            pids = {int(x) for x in subprocess.run(['pgrep', '-g', str(os.getpgid(self.proc.pid))],
                                                 capture_output=True, text=True, timeout=5).stdout.split()}
        except Exception:
            pids = {self.proc.pid}
        for line in out.splitlines():
            cols = line.split(None, 4)
            if len(cols) >= 3 and cols[2].isdigit() and int(cols[2]) in pids:
                wid = cols[0]
                subprocess.run(['wmctrl', '-i', '-r', wid, '-b', 'add,above,fullscreen'], timeout=5,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                subprocess.run(['wmctrl', '-i', '-a', wid], timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                break

    def clip_ended(self):
        """A clip has just ended: the moment for a preventive restart that is waiting."""
        if self.mem_due:
            self._memory_restart()

    def _memory_restart(self):
        self.mem_due = 0
        self.mem_restart_at = now()
        self.agent.report('low_memory', self.mem_text, 'warning')
        self.request_restart('memory guard')

    def _check_memory(self):
        """Chrome stops with 0xE0000008 when Windows cannot give it more memory. The browser's memory grows
        during hours of video, so it is restarted at the end of a clip before that happens (2.3.1);
        low free memory is reported at most every 30 minutes."""
        if self.mem_due and now() >= self.mem_due:
            self._memory_restart()                          # no clip ended in 10 minutes
        if now() < self.memory_at:
            return
        self.memory_at = now() + 30
        m = memory_status()
        total, avail = m['total'], m['avail']
        if not total:
            return
        cfg = self.agent.cfg
        used = 0
        if self.proc is not None and self.proc.poll() is None:
            try:
                used = browser_memory(self.proc.pid)
            except Exception:
                used = 0
        limit = browser_limit(total, cfg)
        self.memory = {'browser_mb': used // MB, 'limit_mb': limit // MB, 'avail_mb': avail // MB, 'total_mb': total // MB,
                       'commit_avail_mb': m['commit_avail'] // MB, 'commit_limit_mb': m['commit_limit'] // MB,
                       'restart_waiting': bool(self.mem_due)}
        if IS_WIN and m['commit_limit'] and now() >= self.pagefile_at:
            self.pagefile_at = now() + 86400
            pagefile = max(0, m['commit_limit'] - total)
            if pagefile < 1024 * MB and total <= 16384 * MB:
                self.agent.report('low_memory', 'Виртуалната памет (page file) на Windows е изключена или малка: %d MB при %d MB RAM. '
                                  'Проверете автоматичното управление и свободното място на диска. Малкият файл увеличава риска '
                                  'от срив при недостиг на памет. Updater проверява настройката без принудителен рестарт.' % (pagefile // MB, total // MB), 'warning')
        if IS_WIN:
            try:
                with open(os.path.join(APP_DIR,'pagefile-status.json'),encoding='utf-8') as f:
                    pf=json.load(f)
                state=pf.get('state')
                if now()-float(pf.get('at',0))<7200 and state!=self.pagefile_report:
                    self.pagefile_report=state
                    labels={'healthy':'Проверен page file','applied':'Новият размер на page file е активен','restart-required':'Нов размер на page file е записан; необходим е нормален рестарт на Windows','low-disk':'Недостатъчно свободен диск за увеличение на page file','custom-layout':'Нестандартна конфигурация на page file; необходима е проверка','low-commit':'Ниска свободна commit памет въпреки наличен page file','failed':'Проверката на page file не успя'}
                    if state in labels:
                        self.agent.report('update',labels[state]+' — активен: '+str(pf.get('allocated_mb','?'))+' MB; свободен диск: '+str(pf.get('disk_free_mb','?'))+' MB; целеви минимум: '+str(pf.get('minimum_mb','?'))+' MB.', 'info' if state in ('healthy','applied') else 'warning')
            except (OSError,ValueError,TypeError):
                pass
        commit = m['commit_avail'] if m['commit_limit'] else avail
        try:
            at_pct = min(98, max(50, int(cfg.get('memory_restart_percent') or 90)))
        except (TypeError, ValueError):
            at_pct = 90
        used_pct = int((total - avail) * 100 // total)
        self.memory.update(used_percent=used_pct, restart_percent=at_pct)
        critical = commit < 200 * MB                    # Windows is about to refuse memory (0xE0000008): now
        high = used_pct >= at_pct                       # 2.5.9: the computer's memory is 90 % full: at the end of the clip
        guard = cfg.get('memory_guard', True) is not False and self.proc is not None
        if guard and (critical or high) and not self.mem_due and used >= 250 * MB \
                and now() - self.started_at >= MEMORY_MIN_UPTIME and now() - self.mem_restart_at >= MEMORY_COOLDOWN:
            self.mem_text = (('Спешен рестарт на браузъра: Windows почти няма свободна виртуална памет (%d MB). '
                              'Браузърът ползваше %d MB, паметта на компютъра е %d%% заета.' % (commit // MB, used // MB, used_pct))
                             if critical else
                             ('Предпазен рестарт на браузъра: паметта на компютъра стигна %d%% (граница %d%%) — свободни %d MB от %d MB. '
                              'Браузърът ползваше %d MB.' % (used_pct, at_pct, avail // MB, total // MB, used // MB)))
            if critical:
                self._memory_restart()
            else:
                self.mem_due = now() + MEMORY_MAX_WAIT    # at the end of the current clip
            return
        low = avail < 250 * 1024 * 1024 or avail * 100 < total * 6
        if low and now() - self.low_memory_at > 1800:
            self.low_memory_at = now()
            self.agent.report('low_memory', 'Малко свободна памет: %d MB от %d MB (%d%%). Затворете излишните програми '
                              'и раздели — при недостиг браузърът се срива.' % (avail // 1048576, total // 1048576,
                                                                              avail * 100 // total), 'warning')

    def restore_screen(self):
        if getattr(self.agent, 'updating', False):
            return                       # the new version starts in a moment: keep the taskbar hidden
        if self.screen is not None:
            try:
                self.screen.restore()
            except Exception:
                pass

    def _tick(self):
        with self.lock:
            reason, self.restart_reason = self.restart_reason, None
        if reason is None and self._daily_due():
            reason = 'daily refresh'
        if reason:
            detail, self.restart_detail = self.restart_detail, ''
            log.warning('restarting renderer: %s%s', reason, (' (%s)' % detail) if detail else '')
            if reason not in ('daily refresh', 'remote restart command', 'memory guard'):
                self.agent.report('restart', 'Плейърът е рестартиран: ' + RESTART_TEXT.get(reason.split(' for ')[0], reason)
                                  + ((' — ' + detail) if detail else ''), 'warning')
            if self.backdrop:
                self.backdrop.top()
            self._kill()
            self.last_exit = None
        if self.proc is not None and self.proc.poll() is not None:
            code = self.proc.returncode
            if self.backdrop:
                self.backdrop.top()
            log.warning('browser exited with code %s', code)
            if code != 0 or self.agent.content_now():      # a quiet close while the screen is black is not news
                self.agent.report('browser_exit', exit_text(code), 'warning' if code == 0 else 'error')
            self.last_exit = code
            self.proc = None
            self.agent.hb_event.set()          # the panel learns it at once
            self.agent.sync_event.set()
        if self.proc is None:
            if not self.display_ready():
                self.status = 'waiting-for-display'
                return
            if len([t for t in self.restarts if now() - t < 600]) >= 6 and now() - self.restarts[-1] < 60:
                self.status = 'backoff'
                return
            self._launch()
            return
        self._watch()

    def _watch(self):
        """Is the page alive? (2.4.1) When nothing is to be shown (off hours, nothing planned, paused) the player
        waits in standby: it is never restarted for silence then. When content starts, the page must answer at
        once. A page that stays silent is restarted, but after 3 restarts in 15 minutes the next try waits."""
        agent, cfg, t = self.agent, self.agent.cfg, now()
        health = agent.renderer_health
        seen = max(health['at'] if health else 0, agent.renderer_seen)
        if not agent.content_now():
            self.standby = True
            return
        if self.standby:
            self.standby = False
            if seen < t - 20 and t - self.started_at > 20:
                self._hang('renderer silent at content start', t - max(seen, self.started_at))
            return
        if seen < self.started_at:                               # the new browser has not answered yet
            if t - self.started_at > float(cfg.get('renderer_start_timeout') or 90):
                self._hang('renderer did not start', t - self.started_at)
            return
        timeout = float(cfg.get('renderer_timeout') or 45)
        hidden = bool(health and health.get('vis') == 'hidden')
        if hidden:
            timeout = max(timeout, 150)           # a covered page is slowed down by the browser; give it time
        if t - seen > timeout:
            self._hang('renderer unresponsive', t - seen, 'страницата беше скрита зад друг прозорец' if hidden else '')
            return
        self._idle_guard(health, t)

    def _idle_guard(self, health, t):
        """The page answers, there are media to show, but nothing has played for IDLE_RESTART_AFTER seconds — every
        item fails to load (seen after a browser start with a stuck GPU / decoder). One fresh browser fixes that;
        at most IDLE_RESTART_LIMIT times an hour, so a broken file does not restart the player in a loop (2.4.2)."""
        health = health or {}
        zones = health.get('zones') if isinstance(health.get('zones'), dict) else {}
        waiting = health.get('playback') == 'idle' and any(isinstance(z, dict) and z.get('items') and not z.get('item')
                                                           for z in zones.values())
        if waiting:
            try:
                waiting = self.agent.media_now()      # only clips that may play now count (not a clock or a later clip)
            except Exception:
                waiting = False
        if not waiting:
            self.idle_since = 0
            return
        if not self.idle_since:
            self.idle_since = t
            return
        try:
            limit = max(20.0, float(self.agent.cfg.get('idle_restart_after') or IDLE_RESTART_AFTER))
        except (TypeError, ValueError):
            limit = IDLE_RESTART_AFTER
        self.idle_restarts = [x for x in self.idle_restarts if t - x < 3600]
        if t - self.idle_since < limit or len(self.idle_restarts) >= IDLE_RESTART_LIMIT:
            return
        silent = t - self.idle_since
        self.idle_restarts.append(t)
        self.idle_since = 0
        log.warning('nothing has played for %ds although there are media (%s errors); restarting the browser',
                    int(silent), health.get('errors'))
        self.request_restart('nothing plays for %ds' % int(silent))

    def _hang(self, reason, silent, detail=''):
        t = now()
        self.hang_restarts = [x for x in self.hang_restarts if t - x < HANG_WINDOW]
        if len(self.hang_restarts) >= HANG_LIMIT:
            if not self.hang_hold_until:
                wait = 300 if len(self.hang_restarts) < 2 * HANG_LIMIT else 900
                self.hang_hold_until = t + wait
                log.warning('page silent again after %d restarts; next try in %d s', len(self.hang_restarts), wait)
                self.agent.report('restart', 'Плейърът не отговаря и след %d рестарта за 15 минути — следващият опит е след '
                                  '%d минути. Ако се повтаря, компютърът вероятно не смогва (много видео зони едновременно, '
                                  'малко памет или бавен диск).' % (len(self.hang_restarts), wait // 60), 'warning')
            if t < self.hang_hold_until:
                return
            self.hang_hold_until = 0
        self.hang_restarts.append(t)
        alive = self.proc is not None and self.proc.poll() is None
        log.warning('page silent for %ds (browser %s, window %s, last health %s)', int(silent), 'running' if alive else 'gone',
                    'in front' if self.covered else 'not found', (self.agent.renderer_health or {}).get('vis', '?'))
        self.request_restart('%s for %ds' % (reason, int(silent)), detail)

    def _disable_blanking(self):
        if IS_WIN or not shutil.which('xset') or not os.environ.get('DISPLAY'):
            return
        for args in (['s', 'off'], ['s', 'noblank'], ['-dpms']):
            subprocess.run(['xset'] + args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# --------------------------------------------------------------------------- agent

class Agent:
    def __init__(self, store, cfg):
        self.store = store
        self.cfg = cfg
        self.stop = threading.Event()
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.rev = 1
        self.port = int(cfg.get('local_port') or 8765)
        mp = cfg.get('media_port')
        self.media_port = self.port + 1 if mp is None else int(mp or 0)
        self.media_base = ''              # 'http://127.0.0.1:<media_port>' once that server runs (2.4.1)
        self.machine_id = machine_id(store)
        self.hw_profile = detect_hw_profile()
        self.version_tag = 'sbr-%s-%s' % (VERSION, PLATFORM_TAG)
        self.allow_http = bool(cfg.get('allow_insecure_http'))
        self.api = Api(cfg.get('server'), cfg.get('token', ''), self.allow_http)
        self.cache = MediaCache(store, lambda: self.api)
        ack = read_json(store.path('ack.json'), {}) or {}
        self.ack_nonce = str(ack.get('nonce') or '')
        desired = read_json(store.path('desired.json'), {}) or {}
        self.paused = bool(desired.get('paused'))
        self.reload_seq = 0
        active = read_json(store.path('manifest.active.json'))
        self.active = active.get('manifest') if isinstance(active, dict) else None
        self.synced_at = float(active.get('synced_at') or 0) if isinstance(active, dict) else 0
        self.active_sig = manifest_signature(self.active) if self.active else ''
        self.pending_sig = ''
        self.pending_since = 0
        self.queue = read_json(store.path('queue.json'), []) or []
        self.queue_lock = threading.Lock()
        self.renderer_health = None
        self.renderer_seen = 0            # last request of the page (it keeps asking even when timers are slow)
        self.timeline = read_json(store.path('timeline.json'))
        self.timeline_event = threading.Event()
        self.timeline_off_until = 0
        self.plan_event = threading.Event()       # 2.5: a new timeline arrived (plan_loop re-reads it)
        self.plan_done = 0                        # 2.5: the last planned moment switched on
        self.plan_checked = 0                     # 2.5: the planned moment whose timeline was fetched again just before
        self.timeline_at = 0                      # 2.5: when this agent last got the timeline
        self.cache_status = {}
        self.limit_warned = 0
        self.offline_switched = ''
        self.events = []                  # errors waiting for the next heartbeat (newest last)
        self.events_lock = threading.Lock()
        self.hb_ok = 0
        self.hb_failures = 0
        self.sync_ok = 0
        self.last_error = ''
        self.time_offset_ms = 0
        self.hb_event = threading.Event()
        self.watched_until = 0            # 2.6.6: the panel's „Гледай“ is open for this screen (heartbeat "watch")
        self.sync_event = threading.Event()
        self.download_event = threading.Event()   # 2.4.4: files of the content on the screen are missing
        self.flush_event = threading.Event()
        self.event_sent = 0.0          # 2.5.7: when the last play of a schedule reached the panel
        self.sent_seq = 0              # 2.5.7: the page's number of that play
        self.answered_seq = 0          # 2.5.7: the play a manifest fetched after it answers (the page goes on then)
        self.last_hb_extra = None
        self.ws_state = 'off'
        self.started = now()
        self.power_driver = ''                   # 2.6.16: the panel chooses the display's protocol (display_loop)
        self.display_event = threading.Event()
        self.display_state = {'driver': 'none', 'status': None, 'at': 0}
        self.maintenance = False          # stopped with the maintenance key (2.4.2)
        self.maintenance_at = 0
        self.hotkey = None
        self._load_maintenance()
        saved = read_json(self.store.path('reboot.json'), {}) or {}     # 2.4.3: restart of the computer by schedule
        self.reboot_plan = saved.get('plan') if isinstance(saved.get('plan'), dict) else None
        self.reboot_done = float(saved.get('done') or 0)
        self.reboot_reported = float(saved.get('reported') or 0)
        self.supervisor = Supervisor(self)

    # ---- maintenance (2.4.2): the player stops only with the key combination (or "sbagent.py maintenance")
    def maintenance_keys(self):
        return str(self.cfg.get('maintenance_hotkey') or MAINT_DEFAULT_KEYS)

    def maintenance_hours(self):
        try:
            return max(0.01, float(self.cfg.get('maintenance_hours') or 3))
        except (TypeError, ValueError):
            return 3.0

    def _load_maintenance(self):
        saved = read_json(self.store.path('maintenance.json'), {}) or {}
        if not saved.get('on'):
            return
        boot = boot_time()
        if (boot and saved.get('boot') and abs(int(saved['boot']) - boot) > 120) or \
                now() - float(saved.get('at') or 0) > self.maintenance_hours() * 3600:
            write_json(self.store.path('maintenance.json'), {'on': False, 'at': now(), 'ended': 'reboot or time'})
            return
        self.maintenance, self.maintenance_at = True, float(saved.get('at') or now())

    def set_maintenance(self, on, via):
        on = bool(on)
        with self.lock:
            if on == self.maintenance:
                return False
            self.maintenance = on
            self.maintenance_at = now()
            write_json(self.store.path('maintenance.json'), {'on': on, 'at': now(), 'boot': boot_time(), 'via': via})
        keys = hotkey_label(self.maintenance_keys())
        if on:
            log.warning('maintenance mode ON (%s): the player is stopped', via)
            self.report('maintenance', 'Плейърът е спрян за поддръжка (%s). Пуска се отново със същата комбинация, '
                        'с рестарт на компютъра или сам след %g ч.' % (keys if via == 'hotkey' else via,
                                                                       self.maintenance_hours()), 'warning')
            notify_box('Плейърът е спрян за поддръжка.\n\nСега може да работите по компютъра.\n'
                       'За да тръгне отново: %s (или рестарт). Сам тръгва след %g ч.' % (keys, self.maintenance_hours()))
        else:
            log.warning('maintenance mode OFF (%s): the player starts again', via)
            self.report('maintenance', 'Плейърът е пуснат отново след поддръжка (%s).' % (keys if via == 'hotkey' else via),
                        'info')
            notify_box('Плейърът тръгва отново.', 4)
        self.hb_event.set()
        self.bump()
        return True

    def toggle_maintenance(self, via='hotkey'):
        return self.set_maintenance(not self.maintenance, via)

    def apply_pairing(self, cfg):
        """2.6.17: the /pair page paired the screen — the running agent takes the new token at once."""
        self.cfg.update({k: cfg[k] for k in ('server', 'token', 'paired_at', 'device_name', 'allow_insecure_http') if k in cfg})
        self.api = Api(self.cfg.get('server'), self.cfg.get('token', ''), self.allow_http or bool(cfg.get('allow_insecure_http')))
        log.info('paired from the screen as %r', cfg.get('device_name') or '')
        self.hb_event.set()
        self.sync_event.set()
        self.timeline_event.set()
        self.display_event.set()
        self.bump()

    def _maintenance_loop(self):
        while not self.stop.wait(30):
            if self.maintenance and now() - self.maintenance_at > self.maintenance_hours() * 3600:
                self.set_maintenance(False, 'след %g ч.' % self.maintenance_hours())

    # ---- state shared with the renderer
    def bump(self):
        with self.cond:
            self.rev += 1
            self.cond.notify_all()

    def is_online(self):
        return now() - self.hb_ok < max(20, 4 * float(self.cfg.get('heartbeat_interval') or 5))

    def offline_expired(self):
        if not self.active:
            return False
        hours = float(self.cfg.get('max_offline_hours') or 0) or float(self.active.get('max_offline_hours') or 72)
        last = max(self.synced_at, self.sync_ok)
        return bool(last) and now() - last > hours * 3600

    def media_src(self, media_id, sha, remote=False):
        """Address of a file for the page: the local copy, or (remote=True, 2.4.4) while there is none yet and the
        panel is reachable, the agent's pass-through from the panel (/remote/...). The page cannot send the device
        token itself. When the local copy is ready the address changes and the clip's next start uses it."""
        src = self.local_src(media_id, sha)
        if src or not remote:
            return src
        if self.cfg.get('stream_missing', True) is False or not self.api.token or not self.is_online():
            return None
        return self.media_base + '/remote/%s?v=r%s' % (quote(str(media_id), safe=''), (str(sha or '') or 'x')[:16])

    def remote_allowed(self, media_id):
        """Only the files of the content on the screen go through the agent (2.4.4)."""
        if self.cfg.get('stream_missing', True) is False or not self.api.token:
            return False
        with self.lock:
            m = self.active
        return bool(m) and str(media_id) in manifest_media(m)

    def local_src(self, media_id, sha):
        ent = self.cache.entry(media_id, sha) or (self.cache.entry(media_id, '') if not sha else None)
        if not ent:
            return None
        # Video files come from their own local port (2.4.1): a browser opens at most 6 connections to one
        # address and every playing video keeps one open, so with several video zones the page could no longer
        # reach the agent (and looked frozen). Now the page's own requests never wait for the videos.
        return self.media_base + '/media/%s?v=%s' % (quote(str(media_id), safe=''), (ent.get('sha') or str(int(ent['at'])))[:16])

    def build_state(self):
        with self.lock:
            m = self.active
            state = {
                'rev': self.rev, 'version': VERSION, 'paused': self.paused, 'reload_seq': self.reload_seq,
                'time_offset_ms': self.time_offset_ms, 'online': self.is_online(),
                'offline_expired': self.offline_expired(), 'audio': self.cfg.get('audio', 'main'),
                'machine_id': self.machine_id, 'paired': bool(self.api.token), 'manifest': None, 'media': {},
                'answered_seq': self.answered_seq,                     # 2.5.7: see sync_once
            }
        if not m:
            return state

        def enrich(item):
            out = dict(item)
            out['id'] = str(item.get('id'))
            out['src'] = self.media_src(item.get('id'), item.get('sha256') or '', remote=True)
            out['available'] = bool(out['src'])
            if out['src'] and '/remote/' in out['src']:
                out['remote'] = True
            return out

        mm = dict(m)
        mm['items'] = [enrich(x) for x in (m.get('items') or []) if isinstance(x, dict) and x.get('id')]
        mm['zones'] = {str(z): [enrich(x) for x in (items or []) if isinstance(x, dict) and x.get('id')]
                       for z, items in (m.get('zones') or {}).items() if isinstance(items, list)}
        state['manifest'] = mm
        for mid, info in manifest_media(m).items():
            src = self.media_src(mid, info.get('sha256'), remote=True)
            if src:
                state['media'][mid] = src
        return state

    def wait_state(self, rev, timeout):
        deadline = now() + timeout
        with self.cond:
            while self.rev == rev and not self.stop.is_set():
                left = deadline - now()
                if left <= 0:
                    break
                self.cond.wait(min(left, 5))
        return self.build_state()

    def content_now(self):
        """Something has to be on the screen now (2.4.1). A black screen by plan — off hours, nothing planned at
        this moment, no content, paused — is standby: the player only waits for the next change from the panel."""
        if self.media_now():
            return True
        m = self.active
        if self.paused or self.maintenance or not isinstance(m, dict) or m.get('out_of_hours') or self.offline_expired():
            return False
        layout = m.get('layout') if isinstance(m.get('layout'), dict) else {}
        return any(isinstance(w, dict) and w.get('type') != 'media_zone' for w in (layout.get('widgets') or []))

    def media_now(self):
        """A clip or picture that is on the disk may play at this second (2.4.2; the media part of content_now)."""
        if self.paused or self.maintenance:
            return False
        m = self.active
        if not isinstance(m, dict) or m.get('out_of_hours') or self.offline_expired():
            return False
        t = now() * 1000 + self.time_offset_ms

        def live(item):
            if not isinstance(item, dict) or not item.get('id'):
                return False
            a, b = stamp_ms(item.get('start_at')), stamp_ms(item.get('end_at'))
            if (a is not None and t < a) or (b is not None and t >= b):
                return False
            return bool(self.local_src(item.get('id'), item.get('sha256') or ''))
        groups = [m.get('items') or []] + [z for z in (m.get('zones') or {}).values() if isinstance(z, list)]
        return any(live(i) for g in groups if isinstance(g, list) for i in g)

    def playback_state(self):
        if self.paused or self.maintenance:
            return 'paused'
        health = self.renderer_health
        alive = max(health['at'] if health else 0, self.renderer_seen)
        if self.cfg.get('browser') != 'none' and now() - alive > 40 and self.content_now():
            return 'stalled'
        state = (health or {}).get('playback') or 'idle'
        return state if state in ('playing', 'idle', 'paused') else 'idle'

    # ---- commands
    def set_paused(self, value):
        with self.lock:
            self.paused = bool(value)
            write_json(self.store.path('desired.json'), {'paused': self.paused, 'at': now()})
        self.bump()

    def wait_renderer(self, predicate, timeout):
        if self.cfg.get('browser') == 'none' and not self.renderer_health:
            return True
        end = now() + timeout
        while now() < end and not self.stop.is_set():
            health = self.renderer_health
            if health and predicate(health):
                return True
            time.sleep(0.2)
        return False

    def handle_command(self, cmd, via):
        nonce = str(cmd.get('nonce') or cmd.get('id') or '')
        action = str(cmd.get('action') or cmd.get('command') or '').lower()
        if not nonce or nonce == self.ack_nonce:
            return False
        log.info('command %s (%s) via %s', action, nonce[:12], via)
        started = now()
        if action in ('pause', 'stop'):
            self.set_paused(True)
            self.wait_renderer(lambda h: h.get('playback') == 'paused' and h['at'] > started, 4)
        elif action in ('resume', 'play', 'start'):
            self.set_paused(False)
            health = self.renderer_health
            # 2.6.9: a browser that was started less than 30 s ago is still opening its page — not stalled (on
            # 2026-12-03 a "Пусни" right after an update killed the new browser, and the next one did not start)
            began = getattr(self.supervisor, 'started_at', 0) or 0
            if self.cfg.get('browser') != 'none' and now() - max(health['at'] if health else 0, self.renderer_seen, began + 15) > 15:
                self.supervisor.request_restart('stalled')          # the page stopped answering during the pause
            else:
                self.wait_renderer(lambda h: h.get('playback') != 'paused' and h['at'] > started, 4)
        elif action in ('resync', 'verify_cache'):
            threading.Thread(target=self.resync, name='resync', daemon=True).start()
        elif action in ('reload', 'refresh'):
            with self.lock:
                self.reload_seq += 1
            self.sync_event.set()
            self.bump()
        elif action in ('restart', 'restart_player'):
            self.supervisor.request_restart('remote restart command')
            self.sync_event.set()
        elif action == 'sync':
            self.sync_event.set()
        elif action == 'reboot':
            if self.cfg.get('allow_reboot'):
                threading.Timer(8, self._reboot).start()
            else:
                log.warning('reboot command ignored (allow_reboot is false)')
        else:
            log.warning('unknown command %r acknowledged without action', action)
        with self.lock:
            self.ack_nonce = nonce
            write_json(self.store.path('ack.json'), {'nonce': nonce, 'action': action, 'at': now(), 'via': via})
        self.hb_event.set()
        return True

    def _reboot(self, scheduled=False):
        log.warning('rebooting the device %s', 'by schedule' if scheduled else 'on remote command')
        if self.cfg.get('reboot_dry_run'):                 # tests: everything but the restart itself
            write_json(self.store.path('reboot-dry-run.json'), {'at': now(), 'scheduled': scheduled})
            return True
        if IS_ANDROID:                                     # 2.6.17: the app restarts the player (not the device)
            log.warning('Android: the player restarts (an app cannot restart the device)')
            self.restart_requested = True
            threading.Timer(8, self.stop.set).start()
            return True
        try:
            if IS_WIN:
                r = subprocess.run(['shutdown', '/r', '/t', '5', '/f', '/d', 'p:4:1'], creationflags=NO_WINDOW,
                                   capture_output=True, text=True, timeout=30)
            else:
                r = subprocess.run(['systemctl', 'reboot'], capture_output=True, text=True, timeout=30)
                if r.returncode != 0 and shutil.which('sudo'):
                    r = subprocess.run(['sudo', '-n', 'systemctl', 'reboot'], capture_output=True, text=True, timeout=30)
        except Exception as err:
            log.warning('reboot failed: %s', err)
            if scheduled:
                self.report('reboot', 'Рестартът на компютъра по график не успя: %s' % err, 'warning')
            return False
        if r.returncode != 0:
            why = ' '.join((r.stderr or r.stdout or '').split())[:200] or 'код %s' % r.returncode
            log.warning('reboot refused: %s', why)
            if scheduled:
                self.report('reboot', 'Рестартът на компютъра по график не успя (няма права за рестарт?): ' + why, 'warning')
            return False
        return True

    # ---- restart of the computer by schedule (2.4.3)
    REBOOT_WINDOW = 600                 # a restart missed by more than 10 minutes (computer off, asleep) is skipped

    def set_reboot_plan(self, plan):
        """The restart plan from the panel (heartbeat answer): {'days', 'time', 'at': [unix seconds]} or None."""
        if isinstance(plan, dict):
            at = sorted({int(x) for x in (plan.get('at') or []) if isinstance(x, (int, float)) and not isinstance(x, bool)})[:40]
            plan = {'days': list(plan.get('days') or []), 'time': str(plan.get('time') or '')[:5], 'at': at} if at else None
        else:
            plan = None
        if plan == self.reboot_plan:
            return
        if (plan is None) != (self.reboot_plan is None):
            log.info('restart by schedule: %s', ('%s on days %s' % (plan['time'], plan['days'])) if plan else 'off')
        self.reboot_plan = plan
        self._save_reboot()

    def _save_reboot(self):
        write_json(self.store.path('reboot.json'), {'plan': self.reboot_plan, 'done': self.reboot_done,
                                                    'reported': self.reboot_reported, 'saved': now()})

    def next_reboot(self):
        t = now() + self.time_offset_ms / 1000.0
        plan = self.reboot_plan or {}
        return next((x for x in plan.get('at') or [] if x + self.REBOOT_WINDOW > t and x > self.reboot_done), None)

    def reboot_tick(self):
        """Restart the computer when its time comes (once per moment; not right after a start, not during maintenance)."""
        plan = self.reboot_plan
        if not plan:
            return None
        t = now() + self.time_offset_ms / 1000.0
        due = [x for x in plan.get('at') or [] if x <= t < x + self.REBOOT_WINDOW and x > self.reboot_done]
        if not due:
            return None
        moment = max(due)
        self.reboot_done = moment
        self._save_reboot()
        hhmm = plan.get('time') or ''
        boot = boot_time()
        if boot and now() - boot < float(self.cfg.get('reboot_min_uptime', 600)):
            log.info('restart by schedule (%s) skipped: the computer started %d s ago', hhmm, now() - boot)
            return 'fresh'
        if self.maintenance:
            self.report('reboot', 'Рестартът по график (%s) е пропуснат: плейърът е спрян за поддръжка.' % hhmm, 'info')
            return 'maintenance'
        if self.cfg.get('scheduled_reboot') is False:
            log.warning('restart by schedule (%s) skipped: switched off in config.json', hhmm)
            return 'off'
        self.report('reboot', 'Компютърът се рестартира по график (%s).' % hhmm, 'info')
        try:
            self.heartbeat_once()                 # the panel learns it before the computer goes down
        except Exception as err:
            log.info('heartbeat before the restart: %s', err)
        return 'rebooted' if self._reboot(scheduled=True) else 'failed'

    def _reboot_loop(self):
        boot = boot_time()
        if boot and self.reboot_done and boot - 900 <= self.reboot_done <= boot + 120 and self.reboot_reported != self.reboot_done:
            self.reboot_reported = self.reboot_done
            self._save_reboot()
            self.report('reboot', 'Компютърът беше рестартиран по график (%s).' % ((self.reboot_plan or {}).get('time') or ''), 'info')
        while not self.stop.is_set():
            try:
                self.reboot_tick()
            except Exception as err:
                log.warning('restart by schedule: %s', err)
            self.stop.wait(15)

    # ---- heartbeat
    def report(self, kind, text, level='error'):
        """An error for the list in the control panel (sent with the next heartbeat)."""
        text = ' '.join(str(text or '').split())[:480]
        if not text:
            return
        log.warning('reported %s: %s', kind, text)
        with self.events_lock:
            for e in self.events:
                if e['kind'] == kind and e['text'] == text:
                    e['count'] += 1
                    e['at'] = int(now())
                    break
            else:
                self.events.append({'at': int(now()), 'kind': kind, 'level': level, 'text': text, 'count': 1})
                self.events = self.events[-40:]
        self.hb_event.set()

    def heartbeat_once(self):
        body = {'version': self.version_tag, 'ack': self.ack_nonce, 'playback_state': self.playback_state()}
        if self.maintenance:
            body['maintenance'] = {'on': True, 'since': int(self.maintenance_at), 'key': hotkey_label(self.maintenance_keys())}
        scr = screen_size(self.renderer_health)
        if scr:
            body['screen'] = scr            # 2.4.2: the real size of the screen, for the template editor
        if self.cache_status:
            body['cache'] = self.cache_status
        health = self.renderer_health or {}
        zones = (health.get('zones') or {}) if not self.paused else {}
        body['now_playing'] = {z: s.get('item') for z, s in zones.items() if isinstance(s, dict) and s.get('item')}
        # 2.6.6: for how many seconds each clip has been on now (renderer 2.6.6 sends e with its health)
        pos = {}
        age = max(0.0, now() - float(health.get('at') or now()))
        for z, s in zones.items():
            if isinstance(s, dict) and s.get('item') and isinstance(s.get('e'), (int, float)):
                pos[z] = round(float(s['e']) + age, 2)
        if pos:
            body['now_pos'] = pos
            body['now_pos_ms'] = int(now() * 1000 + self.time_offset_ms)    # when, by the platform's clock
        # 2.5: for the panel: is the instant channel up, how far this computer's own clock is off the platform's
        body['link'] = {'instant': self.ws_state, 'clock_ms': int(self.time_offset_ms), 'content': self.active_sig[:12]}
        with self.events_lock:
            sending = [dict(e) for e in self.events[:30]]
        if sending:
            body['events'] = sending
        result = self.api.request('POST', '/api/player/heartbeat', body, timeout=10)
        if sending:
            with self.events_lock:
                for sent in sending:
                    for e in list(self.events):
                        if e['kind'] == sent['kind'] and e['text'] == sent['text']:
                            e['count'] -= sent['count']
                            if e['count'] <= 0:
                                self.events.remove(e)
                            break
        self.hb_ok = now()
        self.hb_failures = 0
        if not isinstance(result, dict):
            return
        cmd = result.get('command')
        if isinstance(cmd, dict):
            self.handle_command(cmd, 'heartbeat')
        if 'reboot' in result:                    # backend 0.22: restart of the computer by schedule
            self.set_reboot_plan(result.get('reboot'))
        # 2.6.6 (backend 0.30.7): someone watches this screen in the panel — clip changes are reported at once
        self.watched_until = now() + 40 if result.get('watch') else 0
        # The server reports a content version ("content"); a new one means something changed in the panel.
        extra = json.dumps({k: v for k, v in result.items() if k not in ('command', 'server_time', 'ok', 'reboot', 'watch')},
                           sort_keys=True, default=str)
        if self.last_hb_extra is not None and extra != self.last_hb_extra:
            self.sync_event.set()
        self.last_hb_extra = extra

    def heartbeat_loop(self):
        while not self.stop.is_set():
            began = time.monotonic()
            if self.api.token:
                try:
                    self.heartbeat_once()
                except ApiError as err:
                    self.hb_failures += 1
                    self.last_error = 'heartbeat: %s' % err
                    log.warning('heartbeat rejected: %s', err)
                    if err.status in (401, 403):
                        self.stop.wait(30)
                except (URLError, OSError, ValueError) as err:
                    self.hb_failures += 1
                    self.last_error = 'heartbeat: %s' % err
                    if self.hb_failures in (1, 5) or self.hb_failures % 60 == 0:
                        log.warning('heartbeat failed (%d): %s', self.hb_failures, err)
                except Exception as err:          # never let the connection to the panel die
                    self.hb_failures += 1
                    self.last_error = 'heartbeat: %s' % err
                    log.exception('heartbeat error: %s', err)
            interval = float(self.cfg.get('heartbeat_interval') or 5)
            if self.hb_failures:
                interval = min(30, interval * (1.5 ** min(self.hb_failures, 5)))
            self.hb_event.wait(interval)
            # 2.6.6: a clip change asks for one at once, but at most about one heartbeat a second
            gap = 0.8 - (time.monotonic() - began)
            if gap > 0:
                self.stop.wait(gap)
            self.hb_event.clear()

    # ---- manifest sync
    def sync_once(self):
        # caps=windows: the renderer applies "Активен от / до" itself, so clips that start soon are
        # sent (and cached) ahead and switch on at the exact second, also offline.
        began = now()
        manifest = self.api.request('GET', '/api/player/manifest?' + urlencode({'caps': 'windows',
                                                                                'sync': int(now() * 1000)}),
                                    timeout=20)
        if not isinstance(manifest, dict):
            raise ValueError('invalid manifest')
        self.sync_ok = now()
        # 2.5.7: this manifest was asked for after the last play of a schedule reached the panel: the page may go on
        # (after a pass of "Само избраното" with a limit it waits for exactly this answer)
        answered = bool(self.event_sent) and began >= self.event_sent and self.sent_seq > self.answered_seq
        if answered:
            self.answered_seq = self.sent_seq
        sig = manifest_signature(manifest)
        needed = manifest_media(manifest)
        missing = [m for m in needed.values() if not self.cache.has(m['id'], m['sha256'])]
        if sig == self.active_sig:
            with self.lock:
                self.synced_at = self.sync_ok
            if answered:
                self.bump()
        else:
            # 2.4.4: a change from the panel goes on the screen at once. Before, the new content waited until every
            # new file was downloaded (up to 5 minutes); now the missing files play from the panel through the agent
            # (/remote/...) and switch to the local copy as soon as it is downloaded (download_loop).
            log.info('new manifest: %d media item(s), %d to download', len(needed), len(missing))
            self.activate(manifest, sig, len(missing))
        if missing:
            self.download_event.set()

    def activate(self, manifest, sig, missing, refresh_timeline=True):
        with self.lock:
            self.active = manifest
            self.active_sig = sig
            self.synced_at = self.sync_ok or now()
            write_json(self.store.path('manifest.active.json'),
                       {'manifest': manifest, 'synced_at': self.synced_at, 'activated_at': now()})
        self.cache.touch(manifest_media(manifest).keys())
        log.info('content activated (%s)%s', sig[:10],
                 ' — %d file(s) play from the panel until they are downloaded' % missing if missing else '')
        if refresh_timeline:
            self.timeline_event.set()
        self.bump()

    def download_loop(self):
        """2.4.4: downloads the files of the content on the screen, apart from the manifest check, so the next change
        from the panel is taken at once even while a big file downloads. Every file that becomes local wakes the page
        (bump), and the clip uses the local copy from its next start."""
        waiting = set()
        while not self.stop.is_set():
            self.download_event.wait(20)
            self.download_event.clear()
            while self.api.token and not self.stop.is_set():
                with self.lock:
                    m = self.active
                files = list(manifest_media(m).values()) if m else []
                lacking = [x for x in files if not self.cache.has(x['id'], x['sha256'])]
                ready = {x['id'] for x in files if x['id'] in waiting} - {x['id'] for x in lacking}
                waiting = {x['id'] for x in lacking}
                if ready:
                    self.bump()                       # e.g. downloaded by the prefetch of the coming days
                todo = [x for x in lacking if self.cache.can_retry(x['id'])]
                if not todo:
                    break
                item = todo[0]
                try:
                    if self.cache.download(item['id'], item['sha256'], item.get('type')):
                        waiting.discard(item['id'])
                        self.bump()
                    else:
                        self.stop.wait(2)             # the prefetch is downloading this file right now
                except (ApiError, URLError, OSError, ValueError) as err:
                    self.last_error = 'download %s: %s' % (item['id'], err)
                    log.warning('download of media %s failed: %s', item['id'], err)
                except Exception as err:              # never let the downloads stop for good
                    log.exception('download of media %s: %s', item['id'], err)
                    self.stop.wait(5)
            try:
                self.update_cache_status()
            except Exception as err:
                log.warning('local files status: %s', err)

    def sync_loop(self):
        last_gc = 0
        while not self.stop.is_set():
            if self.api.token:
                offline = False
                try:
                    self.sync_once()
                    self.offline_switched = ''
                except ApiError as err:
                    self.last_error = 'manifest: %s' % err
                    log.warning('manifest rejected: %s', err)
                    offline = (err.status or 0) >= 500
                except (URLError, OSError, ValueError) as err:
                    self.last_error = 'manifest: %s' % err
                    offline = True
                except Exception as err:
                    self.last_error = 'manifest: %s' % err
                    log.exception('manifest error: %s', err)
                if offline:
                    try:
                        self.offline_switch()
                    except Exception as err:
                        log.warning('offline timeline: %s', err)
                if now() - last_gc > 3600 and self.active:
                    last_gc = now()
                    keep = list(self.keep_ids())
                    removed = self.cache.collect_garbage(keep, float(self.cfg.get('cache_keep_hours') or 48))
                    removed += self.cache.trim(keep, self.cache_limit())
                    if removed:
                        log.info('cache cleanup removed %d unused file(s)', removed)
                try:
                    self.update_cache_status()
                except Exception as err:
                    log.warning('local files status: %s', err)
            self.sync_event.wait(float(self.cfg.get('sync_interval') or 15))
            self.sync_event.clear()

    # ---- 2.4.0 offline timeline and local files
    def cache_cfg(self):
        return (self.active or {}).get('cache') or (self.timeline or {}).get('cache') or {}

    def cache_limit(self):
        """Bytes the local files may take: the panel's limit, else what fits leaving 2 GB of the disk free."""
        limit = int(self.cache_cfg().get('max_bytes') or 0)
        auto = self.cache.total() + disk_free(self.store.media_dir) - 2 * 1024 ** 3
        return limit if limit > 0 else max(0, auto)

    def points(self):
        tl = self.timeline if isinstance(self.timeline, dict) else {}
        return [p for p in (tl.get('points') or []) if isinstance(p, dict) and isinstance(p.get('manifest'), dict)]

    def keep_ids(self):
        ids = set(manifest_media(self.active).keys()) if self.active else set()
        ids |= set(timeline_media(self.points()).keys())
        return ids

    def timeline_loop(self):
        last = 0
        while not self.stop.is_set():
            due = now() - last > 1800 or self.timeline_event.is_set()
            if self.api.token and due and now() >= self.timeline_off_until:
                self.timeline_event.clear()
                try:
                    tl = self.api.request('GET', '/api/player/timeline', timeout=60)
                    if isinstance(tl, dict) and isinstance(tl.get('points'), list):
                        self.timeline = tl
                        write_json(self.store.path('timeline.json'), tl)
                        last = now()
                        self.timeline_at = now()
                        self.plan_event.set()
                        self.prefetch()
                except ApiError as err:
                    if err.status == 404:                     # panel older than 0.21
                        self.timeline_off_until = now() + 6 * 3600
                    last = now() - 1500
                except Exception as err:
                    log.debug('timeline: %s', err)
                    last = now() - 1500                       # again in 5 minutes
            if self.timeline_event.is_set() and (not self.api.token or now() < self.timeline_off_until):
                self.timeline_event.clear()
            self.timeline_event.wait(20)                  # 2.5: a change is fetched at once (was up to 20 s later)
            self.stop.wait(0.5)                           # several changes in a row: one fetch

    def prefetch(self):
        """Downloads the files of the coming days (in the order they are needed) while they fit."""
        limit = self.cache_limit()
        wanted = list(timeline_media(self.points()).values())
        for item in wanted:
            if self.stop.is_set():
                return
            if self.cache.has(item['id'], item['sha256']) or not self.cache.can_retry(item['id']):
                continue
            if self.cache.total() + int(item.get('size') or 0) > limit:
                continue
            try:
                self.cache.download(item['id'], item['sha256'], item.get('type'))
            except (ApiError, URLError, OSError, ValueError) as err:
                log.warning('prefetch of media %s failed: %s', item['id'], err)
        self.update_cache_status()

    def offline_switch(self):
        """Without the panel: show what the timeline says for this moment, when its files are here."""
        clock = now() + self.time_offset_ms / 1000.0
        current = None
        for p in self.points():
            if p.get('at', 0) <= clock:
                current = p
        if not current:
            return
        sig = manifest_signature(current['manifest'])
        if sig == self.active_sig or sig == self.offline_switched:
            return
        needed = manifest_media(current['manifest'])
        if any(not self.cache.has(m['id'], m['sha256']) for m in needed.values()):
            return
        with self.lock:
            self.active = current['manifest']
            self.active_sig = sig
            write_json(self.store.path('manifest.active.json'),
                       {'manifest': self.active, 'synced_at': self.synced_at, 'activated_at': now(), 'offline': True})
        self.offline_switched = sig
        log.info('offline: switched to the content planned for %s', time.strftime('%H:%M', time.localtime(current['at'])))
        self.bump()

    def update_cache_status(self):
        pts = self.points()
        needed = dict(manifest_media(self.active)) if self.active else {}
        for mid, info in timeline_media(pts).items():
            needed.setdefault(mid, info)
        files, missing, need_bytes = [], 0, 0
        for mid, info in needed.items():
            ent = self.cache.entry(mid, info.get('sha256') or '')
            files.append([mid, 1 if ent else 0])
            if ent:
                need_bytes += int(ent.get('size') or 0)
            else:
                missing += 1
                need_bytes += int(info.get('size') or 0)
        limit = self.cache_limit()
        ready_until = 0
        tl = self.timeline if isinstance(self.timeline, dict) else {}
        if pts:
            ready_until = int(tl.get('generated_at') or now()) + int(tl.get('hours') or 0) * 3600
            for p in pts:
                if any(not self.cache.has(m['id'], m['sha256']) for m in manifest_media(p['manifest']).values()):
                    ready_until = int(p['at'])
                    break
        over = need_bytes > limit > 0
        if over and now() - self.limit_warned > 86400:
            self.limit_warned = now()
            self.report('other', 'Файловете за следващите дни са %.1f GB — повече от лимита %.1f GB на този екран. '
                        'Част от тях няма да са на диска; увеличете лимита или намалете дните.' % (need_bytes / 1024 ** 3, limit / 1024 ** 3),
                        'warning')
        with self.cache.lock:
            busy = len(self.cache.busy)
        self.cache_status = {'needed': len(needed), 'cached': len(needed) - missing, 'missing': missing,
                             'bytes': self.cache.total(), 'limit': limit, 'free': disk_free(self.store.media_dir),
                             'ready_until': ready_until, 'points': len(pts), 'days': int(self.cache_cfg().get('days') or 0),
                             'offline': bool(self.offline_switched), 'over_limit': over, 'downloading': busy,
                             'files': files[:400]}

    def resync(self):
        """Command from the panel: every local file is read again; damaged or missing ones come again."""
        ids = list(self.keep_ids())
        bad = 0
        for mid in ids:
            if self.stop.is_set():
                return
            try:
                if self.cache.verify(mid) is False:
                    bad += 1
            except OSError:
                bad += 1
        self.report('other', 'Проверка на локалните файлове: %d проверени, %d изтеглени наново.' % (len(ids), bad), 'info')
        self.sync_event.set()
        self.timeline_event.set()

    # ---- time sync
    def time_loop(self):
        """2.5: the platform clock every minute (was 5), best of 3 samples (the shortest round trip is the most
        exact), corrected from 150 ms (was 500 ms). Schedules and "Активен от / до" switch by this clock."""
        while not self.stop.is_set():
            best = None
            for _ in range(3):
                try:
                    sent = now()
                    data = self.api.request('GET', '/api/time', timeout=8, auth=False)
                    got = now()
                    if isinstance(data, dict) and data.get('unix_ms') and got - sent < 5:
                        sample = (got - sent, int(float(data['unix_ms']) + (got - sent) * 500 - got * 1000))
                        if best is None or sample[0] < best[0]:
                            best = sample
                except Exception:
                    pass
                if self.stop.wait(0.3):
                    return
            if best and abs(best[1] - self.time_offset_ms) > 150:
                if abs(best[1] - self.time_offset_ms) > 2000:
                    log.info('platform clock: this computer is %.1f s %s', abs(best[1]) / 1000.0,
                             'behind' if best[1] > 0 else 'ahead')
                self.time_offset_ms = best[1]
                self.plan_event.set()
                self.bump()
            self.stop.wait(60)

    # ---- 2.5: content planned for a moment goes on at that exact second
    def plan_loop(self):
        """The panel's timeline says what the screen shows from which second (a schedule starts or ends …).
        At that second by the platform clock the planned content goes on the screen, online too: the panel's own
        message comes a second or two later and only confirms it. Files that are not here yet play from the
        panel through the agent while it is online; offline only what is here (offline_switch)."""
        while not self.stop.is_set():
            self.plan_event.clear()
            clock = now() + self.time_offset_ms / 1000.0
            tl = self.timeline if isinstance(self.timeline, dict) else {}
            built = float(tl.get('generated_at') or 0)
            coming = sorted((p for p in self.points() if p.get('at', 0) > max(built, self.plan_done)),
                            key=lambda p: p['at'])
            if not coming:
                self.plan_event.wait(60)
                continue
            point = coming[0]
            wait = point['at'] - clock
            if 0 < wait <= 25 and self.plan_checked != point['at'] and now() - self.timeline_at > 30:
                self.plan_checked = point['at']       # the plan may have changed since: ask again just before
                self.timeline_event.set()
            if wait > 0:
                self.plan_event.wait(min(wait, 60))
                continue
            self.plan_done = point['at']
            if clock - point['at'] > 5 or not self.api.token:
                continue                              # long past (the computer slept): the panel's sync covers it
            if now() - self.timeline_at > 120:
                continue                              # not confirmed lately: the panel's own message decides
            try:
                self.planned_switch(point)
            except Exception as err:
                log.warning('planned switch: %s', err)

    def planned_switch(self, point):
        manifest = point['manifest']
        sig = manifest_signature(manifest)
        if sig == self.active_sig:
            return
        online = self.is_online()
        missing = [m for m in manifest_media(manifest).values() if not self.cache.has(m['id'], m['sha256'])]
        if missing and not online:
            return                                    # offline_switch takes it when the files are here
        log.info('planned content for %s switched on by the platform clock', time.strftime('%H:%M:%S', time.localtime(point['at'])))
        self.activate(manifest, sig, len(missing), refresh_timeline=False)
        if missing:
            self.download_event.set()
        if online:                                    # the panel's own answer follows and confirms it
            threading.Timer(1.5, self.sync_event.set).start()

    # ---- proof-of-play queue
    def enqueue_event(self, event):
        with self.queue_lock:
            self.queue.append(event)
            if len(self.queue) > 5000:
                self.queue = self.queue[-5000:]
            write_json(self.store.path('queue.json'), self.queue)
        self.flush_event.set()

    def flush_loop(self):
        while not self.stop.is_set():
            self.flush_event.wait(15)
            self.flush_event.clear()
            while self.api.token and not self.stop.is_set():
                with self.queue_lock:
                    if not self.queue:
                        break
                    event = self.queue[0]
                try:
                    self.api.request('POST', '/api/player/event', {k: v for k, v in event.items() if not k.startswith('_')},
                                     timeout=10)
                except ApiError as err:
                    if err.status in (400, 403, 404, 409, 422):
                        # 403 = the media is no longer assigned to this screen: the event can never
                        # be accepted, so drop it instead of blocking the proof-of-play queue.
                        log.warning('event dropped by server: %s', err)
                    else:
                        break
                except (URLError, OSError, ValueError):
                    break
                with self.queue_lock:
                    if self.queue and self.queue[0] is event:
                        self.queue.pop(0)
                        write_json(self.store.path('queue.json'), self.queue)
                if event.get('schedule_id'):
                    # 2.5.4: a clip of a schedule counted on the panel ("N пъти" counts whole passes of its playlist):
                    # fetch the new state now, not at the next heartbeat, so the screen plays exactly N passes even
                    # when the usual content between two passes is only a few seconds long.
                    self.event_sent = now()                # 2.5.7: the page waits for the answer to this play
                    self.sent_seq = max(self.sent_seq, int(event.get('_seq') or 0))
                    self.sync_event.set()

    # ---- display control (2.6.16): the protocol and the commands come from the panel (0.75)
    def display_loop(self):
        if self.cfg.get('display_control', True) is False:
            log.info('display control switched off in config.json (display_control: false)')
            return
        poll, caps_at, every, last_status = 60, 0, 0, 0
        results, status, key, ctl = [], None, None, None
        saved = read_json(self.store.path('display.json'), {}) or {}
        rev = saved.get('rev') if isinstance(saved.get('rev'), int) else -1
        self.stop.wait(8)                       # the player starts first
        while not self.stop.is_set():
            if not self.api.token:
                self.stop.wait(10)
                continue
            body = {'version': self.version_tag, 'rev': rev}
            if now() - caps_at > 900:
                body['caps'] = display_caps(self.version_tag)
            if results:
                body['results'] = results
            if status is not None:
                body['status'] = status
            try:
                reply = self.api.request('POST', '/api/player/display', body, timeout=20)
            except ApiError as err:
                self.stop.wait(900 if err.status == 404 else 300 if err.status in (401, 403) else 30)
                continue
            except (URLError, OSError, ValueError):
                self.stop.wait(min(poll, 30))
                continue
            if 'caps' in body:
                caps_at = now()
            results, status = [], None
            reply = reply if isinstance(reply, dict) else {}
            driver = str(reply.get('driver') or 'none')
            opts = reply.get('options') if isinstance(reply.get('options'), dict) else {}
            try:
                rev = int(reply.get('rev') or 0)
                poll = max(5, min(int(reply.get('poll') or 60), 300))
                every = max(0, int(reply.get('status_every') or 0))
            except (TypeError, ValueError):
                pass
            new_key = json.dumps([driver, opts, rev], sort_keys=True)
            if new_key != key:
                key = new_key
                ctl = DisplayControl(driver, opts) if driver not in ('none', '') else None
                last_status = 0
                self.display_state = {'driver': driver, 'status': None, 'at': 0}
                log.info('display control: %s', driver)
                try:
                    write_json(self.store.path('display.json'), {'driver': driver, 'options': opts, 'rev': rev}, private=True)
                except OSError:
                    pass
            for cmd in (reply.get('commands') or [])[:5]:
                if self.stop.is_set() or not isinstance(cmd, dict):
                    break
                ok, msg, st = False, '', None
                try:
                    if ctl is None:
                        raise DisplayError('няма избран протокол')
                    ok, msg, st = ctl.run(str(cmd.get('action') or ''), str(cmd.get('value') or ''), self.stop)
                except (DisplayError, ValueError, OSError) as err:
                    msg = str(err)
                except Exception as err:
                    msg = 'грешка: %s' % err
                    log.exception('display command')
                log.info('display %s %s -> %s %s', cmd.get('action'), cmd.get('value') or '', ok, msg)
                results.append({'id': cmd.get('id'), 'ok': bool(ok), 'message': str(msg)[:300], 'status': st})
                if st:
                    status, last_status = st, now()
            if ctl is not None and every and not results and now() - last_status >= every:
                try:
                    status = ctl.status()
                except Exception as err:
                    status = {'power': 'unknown', 'error': str(err)[:200]}
                last_status = now()
            if status is not None:
                self.display_state = {'driver': driver, 'status': status, 'at': now()}
            if results or status is not None:
                continue                        # report at once
            self.display_event.wait(poll)
            self.display_event.clear()

    # ---- websocket instant commands
    def ws_loop(self):
        if not self.cfg.get('websocket', True):
            return
        backoff = 5
        while not self.stop.is_set():
            if not self.api.token:
                self.stop.wait(10)
                continue
            try:
                self.ws_session()
                backoff = 5
            except WsUnsupported as err:
                if self.ws_state != 'unsupported':
                    log.info('instant command channel not available (%s); heartbeat polling is used', err)
                self.ws_state = 'unsupported'
                self.stop.wait(120)
            except Exception as err:
                self.ws_state = 'reconnecting'
                log.debug('websocket: %s', err)
                self.stop.wait(backoff)
                backoff = min(30, backoff * 2)

    def ws_session(self):
        ctx = self.api.ctx or tls_context()
        conn = WsConnection(self.api.server, '/api/player/ws', self.api.token, ctx)
        self.ws_state = 'connected'
        log.info('instant command channel connected')
        try:
            conn.send(0x1, json.dumps({'type': 'hello', 'ack': self.ack_nonce, 'version': self.version_tag,
                                       'playback_state': self.playback_state(), 'machine_id': self.machine_id}))
            last_ping = now()
            while not self.stop.is_set():
                try:
                    opcode, payload = conn.recv()
                except socket.timeout:
                    conn.send(0x9, b'sb')
                    last_ping = now()
                    continue
                if opcode == 0x8:
                    return
                if opcode == 0x9:
                    conn.send(0xA, payload)
                    continue
                if opcode != 0x1:
                    continue
                try:
                    msg = json.loads(payload.decode('utf-8'))
                except ValueError:
                    continue
                if msg.get('type') == 'command' or msg.get('action'):
                    self.handle_command(msg.get('command') if isinstance(msg.get('command'), dict) else msg, 'websocket')
                    conn.send(0x1, json.dumps({'type': 'ack', 'nonce': self.ack_nonce,
                                               'playback_state': self.playback_state()}))
                elif msg.get('type') in ('sync', 'manifest'):
                    self.sync_event.set()
                elif msg.get('type') == 'plan':           # 2.5 (panel 0.23): the plan changed, e.g. a schedule for later
                    self.timeline_event.set()
                    self.display_event.set()              # 2.6.16: a display command may be waiting
                if now() - last_ping > 25:
                    conn.send(0x9, b'sb')
                    last_ping = now()
        finally:
            self.ws_state = 'off'
            conn.close()

    # ---- run
    def status(self):
        h = self.renderer_health or {}
        return {
            'version': VERSION, 'machine_id': self.machine_id, 'server': self.api.server,
            'paired': bool(self.api.token), 'online': self.is_online(),
            'last_heartbeat_ok': self.hb_ok, 'last_sync_ok': self.sync_ok, 'last_error': self.last_error,
            'paused': self.paused, 'playback_state': self.playback_state(), 'ack': self.ack_nonce,
            'maintenance': self.maintenance, 'maintenance_key': hotkey_label(self.maintenance_keys()),
            'reboot': {'time': (self.reboot_plan or {}).get('time'), 'days': (self.reboot_plan or {}).get('days'),
                       'next': self.next_reboot()} if self.reboot_plan else None,
            'maintenance_key_ready': bool(self.hotkey and self.hotkey.registered),
            'renderer': {'status': self.supervisor.status, 'last_health': h.get('at'), 'zones': h.get('zones'),
                         'standby': self.supervisor.standby, 'visibility': h.get('vis'), 'media_base': self.media_base},
            'instant_channel': self.ws_state, 'display': self.display_state, 'hw_profile': self.hw_profile,
            'cache': self.cache.stats(), 'queued_events': len(self.queue), 'content_signature': self.active_sig[:12],
            'uptime': int(now() - self.started), 'memory': self.supervisor.memory,
            'local_files': {k: v for k, v in self.cache_status.items() if k != 'files'},
        }

    def update_watch(self):
        """The updater (sbupdate.py, administrator task) writes a new version into the program folder;
        the agent then stops by itself and its keeper (scheduled task / systemd) starts the new one."""
        path = os.path.join(APP_DIR, 'sbagent.py')
        while not self.stop.wait(60):
            try:
                with open(path, encoding='utf-8') as f:
                    m = re.search(r"^VERSION\s*=\s*'([0-9.]+)'", f.read(8192), re.M)
            except OSError:
                continue
            if m and m.group(1) != VERSION:
                log.warning('version %s installed by the updater; restarting the player', m.group(1))
                self.updating = True
                self.stop.set()
                return

    def run(self):
        server = LocalServer(self)
        threads = [threading.Thread(target=server.serve_forever, name='local-http', daemon=True)]
        media_server = None
        if self.media_port and self.media_port != self.port:
            try:
                media_server = LocalServer(self, self.media_port, media_only=True)
                threads.append(threading.Thread(target=media_server.serve_forever, name='local-media', daemon=True))
                self.media_base = 'http://127.0.0.1:%d' % self.media_port
            except OSError as err:
                log.warning('media port %d not available (%s); videos come from the page port', self.media_port, err)
        if IS_WIN and self.cfg.get('keep_awake', True) is not False:
            threading.Thread(target=self._awake_loop, name='awake', daemon=True).start()
        if IS_WIN and self.cfg.get('maintenance_hotkey', MAINT_DEFAULT_KEYS):
            self.hotkey = Hotkey(self.maintenance_keys(), lambda: self.toggle_maintenance('hotkey'))
            self.hotkey.start()
        threads.append(threading.Thread(target=self._maintenance_loop, name='maintenance', daemon=True))
        threads.append(threading.Thread(target=self._reboot_loop, name='reboot', daemon=True))
        for fn in (self.heartbeat_loop, self.sync_loop, self.download_loop, self.flush_loop, self.time_loop,
                   self.display_loop, self.ws_loop, self.update_watch, self.timeline_loop, self.plan_loop):
            threads.append(threading.Thread(target=fn, name=fn.__name__, daemon=True))
        for t in threads:
            t.start()
        self.supervisor.start()
        log.info('ScreenBridge Receiver %s started (machine %s, %s, renderer http://127.0.0.1:%d/)',
                 VERSION, self.machine_id, self.hw_profile, self.port)
        if not self.api.token:
            log.warning('device is not paired yet; run: sbagent.py pair <REGISTRATION_CODE>')
        try:
            while not self.stop.is_set():
                self.stop.wait(1)
        finally:
            self.stop.set()
            self.bump()
            if self.hotkey:
                self.hotkey.close()
            server.shutdown()
            if media_server is not None:
                media_server.shutdown()
            self.supervisor.join(15)

    def _awake_loop(self):
        while not self.stop.is_set():
            keep_awake(not self.maintenance)       # during maintenance the computer may sleep as usual
            self.stop.wait(50)
        keep_awake(False)


# --------------------------------------------------------------------------- the pairing page (2.6.17, Android app)
PAIR_PAGE = '''<!doctype html><html lang="bg"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Медия Контрол — свързване</title><style>
html,body{margin:0;height:100%;background:#141519;color:#f3f3f5;font-family:system-ui,"Segoe UI",Roboto,sans-serif}
main{min-height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center;padding:24px;box-sizing:border-box;text-align:center}
.logo{width:64px;height:64px;border-radius:16px;background:linear-gradient(135deg,#e2233a,#9e0f1f);display:flex;align-items:center;justify-content:center;font-size:34px;margin-bottom:18px}
h1{font-size:clamp(22px,3.2vw,38px);margin:0 0 10px}p{color:#b9bac2;font-size:clamp(14px,1.7vw,20px);line-height:1.5;max-width:760px;margin:0 0 22px}
form{display:flex;gap:12px;flex-wrap:wrap;justify-content:center}
input{font:700 clamp(22px,3vw,34px)/1.2 ui-monospace,monospace;letter-spacing:.12em;text-transform:uppercase;text-align:center;width:min(78vw,460px);
padding:14px 16px;border-radius:14px;border:2px solid #3a3b44;background:#1e1f25;color:#fff;outline:none}
input:focus{border-color:#e2233a}
button{font:700 clamp(18px,2.2vw,26px) system-ui,sans-serif;padding:14px 28px;border-radius:14px;border:0;background:#c8172a;color:#fff;cursor:pointer}
button:focus{outline:3px solid #fff;outline-offset:3px}button[disabled]{opacity:.6}
#msg{min-height:1.6em;margin-top:18px;font-size:clamp(15px,1.8vw,21px)}#msg.bad{color:#ff8f9b}#msg.ok{color:#7be3a2}
small{position:fixed;bottom:12px;left:0;right:0;color:#6d6e78;font-size:12px}
</style></head><body><main>
<div class="logo">▶</div><h1>Свържи този екран</h1>
<p>В панела на Медия Контрол: <b>Устройства</b> → <b>＋ Добави устройство</b> (или <b>🔑 Достъп</b> на екрана) — там е кодът. Въведи го тук.</p>
<form id="f"><input id="code" autocomplete="off" autocapitalize="characters" spellcheck="false" maxlength="100" placeholder="КОД" autofocus>
<button id="go" type="submit">Свържи</button></form><div id="msg" role="status"></div>
<small id="info"></small></main><script>
const f=document.getElementById('f'),code=document.getElementById('code'),go=document.getElementById('go'),msg=document.getElementById('msg');
const say=(t,c)=>{msg.textContent=t;msg.className=c||''};
fetch('/local/status').then(r=>r.json()).then(s=>{document.getElementById('info').textContent='Плейър '+s.version+' · '+s.machine_id;
 if(s.paired)say('Екранът вече е свързан — отварям плейъра…','ok'),setTimeout(()=>location.replace('/'),1200)}).catch(()=>{});
f.addEventListener('submit',async e=>{e.preventDefault();const v=code.value.trim().toUpperCase().replace(/\\s+/g,'');
 if(v.length<8){say('Кодът е поне 8 знака — виж го в панела.','bad');code.focus();return}
 go.disabled=true;say('Свързване…');
 try{const r=await fetch('/local/pair',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code:v})});
  const j=await r.json();if(j.ok){say('✓ Свързан'+(j.name?' като „'+j.name+'“':'')+'. Пускам плейъра…','ok');setTimeout(()=>location.replace('/'),1500)}
  else{say(j.detail||'Кодът не е приет','bad');go.disabled=false;code.focus()}}
 catch(err){say('Няма връзка с плейъра: '+err,'bad');go.disabled=false}});
</script></body></html>'''


# --------------------------------------------------------------------------- local http

MIME = {'.html': 'text/html; charset=utf-8', '.js': 'application/javascript; charset=utf-8',
        '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2'}


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = not IS_WIN

    def __init__(self, agent, port=None, media_only=False):
        self.agent = agent
        self.media_only = media_only
        self.qr_cache = {}
        self.weather_cache = {}
        ThreadingHTTPServer.__init__(self, ('127.0.0.1', port or agent.port), LocalHandler)


class LocalHandler(BaseHTTPRequestHandler):
    server_version = 'ScreenBridge/' + VERSION
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        pass

    def handle(self):
        try:
            BaseHTTPRequestHandler.handle(self)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout):
            pass   # the renderer reloaded or closed a long-poll; nothing to do

    @property
    def agent(self):
        return self.server.agent

    def _host_ok(self):
        host = (self.headers.get('Host') or '').split(':')[0].lower()
        return host in ('127.0.0.1', 'localhost')

    def _send(self, code, body, ctype='application/json; charset=utf-8', extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode('utf-8')
        elif isinstance(body, str):
            body = body.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get('Content-Length') or 0)
        if n <= 0 or n > 256 * 1024:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode('utf-8'))
        except ValueError:
            return {}

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {'detail': 'forbidden'})
        parts = urlsplit(self.path)
        path, qs = parts.path, parse_qs(parts.query)
        if self.server.media_only:
            if path.startswith('/media/'):
                return self._media(unquote(path[len('/media/'):]))
            if path.startswith('/remote/'):
                return self._remote(unquote(path[len('/remote/'):]))
            return self._send(404, {'detail': 'not found'})
        if path in ('/', '/index.html', '/renderer.js', '/renderer.css', '/local/state', '/local/wait'):
            self.agent.renderer_seen = now()      # the page (re)loads or asks for its state: it is alive
        if path == '/pair' and self.agent.cfg.get('local_pairing'):          # 2.6.17: the Android app pairs here
            return self._send(200, PAIR_PAGE, 'text/html; charset=utf-8')
        if path in ('/', '/index.html'):
            return self._static('index.html')
        if path in ('/renderer.js', '/renderer.css'):
            return self._static(path[1:])
        if path == '/local/state':
            return self._send(200, self.agent.build_state())
        if path == '/local/wait':
            try:
                rev = int(qs.get('rev', ['0'])[0])
            except ValueError:
                rev = 0
            return self._send(200, self.agent.wait_state(rev, 25))
        if path == '/local/status':
            return self._send(200, self.agent.status())
        if path.startswith('/media/'):
            return self._media(unquote(path[len('/media/'):]))
        if path.startswith('/remote/'):
            return self._remote(unquote(path[len('/remote/'):]))
        if path == '/local/qr':
            return self._proxy_qr(qs.get('text', [''])[0])
        if path == '/local/weather':
            return self._proxy_weather(qs.get('lat', [''])[0], qs.get('lon', [''])[0])
        return self._send(404, {'detail': 'not found'})

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {'detail': 'forbidden'})
        path = urlsplit(self.path).path
        body = self._body()
        if self.server.media_only:
            return self._send(404, {'detail': 'not found'})
        if path == '/local/pair':                                    # 2.6.17: the /pair page (Android app)
            if not self.agent.cfg.get('local_pairing'):
                return self._send(404, {'detail': 'not found'})
            if self.headers.get('Origin') not in (None, 'http://127.0.0.1:%d' % self.agent.port, 'http://localhost:%d' % self.agent.port):
                return self._send(403, {'detail': 'forbidden'})
            if self.agent.api.token and not body.get('again'):
                return self._send(409, {'ok': False, 'detail': 'Екранът вече е свързан'})
            code, message, cfg = pair_device(self.agent.store, str(body.get('code') or '')[:100])
            if code != 0:
                return self._send(200, {'ok': False, 'detail': message.replace('ГРЕШКА: ', '')})
            self.agent.apply_pairing(cfg)
            return self._send(200, {'ok': True, 'name': cfg.get('device_name') or '', 'detail': message})
        if path == '/local/maintenance':
            if self.headers.get('X-SB-Local') != '1':                # only the command line, never a web page
                return self._send(403, {'detail': 'forbidden'})
            want = body.get('on')
            changed = self.agent.toggle_maintenance('команден ред') if want is None else \
                self.agent.set_maintenance(bool(want), 'команден ред')
            return self._send(200, {'ok': True, 'maintenance': self.agent.maintenance, 'changed': changed})
        if path in ('/local/event', '/local/error'):
            self.agent.renderer_seen = now()
        if path == '/local/health':
            body['at'] = now()
            self.agent.renderer_seen = now()
            before = self.agent.renderer_health
            self.agent.renderer_health = body
            # 2.6.6: a zone shows another clip while someone watches this screen in the panel: the panel hears it now,
            # not with the next heartbeat (its „Гледай“ changes the clip at the same moment as the screen)
            if not self.agent.paused and now() < self.agent.watched_until and zone_items(before) != zone_items(body):
                self.agent.hb_event.set()
            return self._send(200, {'ok': True, 'rev': self.agent.rev})
        if path == '/local/event':
            mid = str(body.get('media_id') or '')
            if mid:
                try:
                    duration = max(1, min(86400, float(body.get('duration') or 10)))
                except (TypeError, ValueError):
                    duration = 10
                try:
                    seq = int(body.get('seq') or 0)
                except (TypeError, ValueError):
                    seq = 0
                self.agent.enqueue_event({'media_id': mid, 'schedule_id': body.get('schedule_id') or None,
                                          'duration': round(duration, 1), '_seq': seq})
            self.agent.supervisor.clip_ended()
            return self._send(200, {'ok': True})
        if path == '/local/error':
            message = str(body.get('message', ''))[:300]
            log.warning('renderer: %s', message)
            if message:
                self.agent.report('player', 'Грешка в плейъра: ' + message, 'warning')
            return self._send(200, {'ok': True})
        return self._send(404, {'detail': 'not found'})

    def _static(self, name):
        full = os.path.join(RENDERER_DIR, name)
        try:
            with open(full, 'rb') as fh:
                data = fh.read()
        except OSError:
            return self._send(404, {'detail': 'renderer file missing'})
        return self._send(200, data, MIME.get(os.path.splitext(name)[1], 'application/octet-stream'))

    def _media(self, media_id):
        path, ctype = self.agent.cache.path_for(media_id)
        if not path:
            return self._send(404, {'detail': 'not cached'})
        size = os.path.getsize(path)
        start, end = 0, size - 1
        status = 200
        rng = self.headers.get('Range')
        if rng:
            m = re.match(r'bytes=(\d*)-(\d*)$', rng.strip())
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                end = min(end, size - 1)
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header('Content-Range', 'bytes */%d' % size)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header('Content-Type', ctype)
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Content-Length', str(length))
        self.send_header('Cache-Control', 'no-cache')
        if status == 206:
            self.send_header('Content-Range', 'bytes %d-%d/%d' % (start, end, size))
        self.end_headers()
        if self.command == 'HEAD':
            return
        try:
            with open(path, 'rb') as fh:
                fh.seek(start)
                left = length
                while left > 0:
                    chunk = fh.read(min(1 << 18, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout):
            pass

    def _remote(self, media_id):
        """2.4.4: a file of the content on the screen that is not on the computer yet, passed through from the panel
        with the device token (the page cannot send it). Byte ranges go through unchanged, so a video starts at once
        and the browser can read the end of the file (MP4 index) first. The download to the local copy runs apart."""
        agent = self.agent
        if not agent.remote_allowed(media_id):
            return self._send(404, {'detail': 'not in the content on the screen'})
        headers = {'Accept': '*/*'}
        rng = self.headers.get('Range')
        if rng:
            headers['Range'] = rng
        try:
            resp = agent.api.request('GET', '/api/player/media/' + quote(str(media_id), safe=''), timeout=30,
                                     stream=True, headers=headers)
        except ApiError as err:
            code = err.status if err.status in (404, 416) else 502
            return self._send(code, {'detail': 'panel answered %s' % err.status})
        except (URLError, OSError, ValueError) as err:
            return self._send(502, {'detail': 'panel not reachable: %s' % err})
        with resp:
            self.send_response(getattr(resp, 'status', 200) or 200)
            for key in ('Content-Type', 'Content-Length', 'Content-Range', 'Accept-Ranges', 'Last-Modified', 'ETag'):
                value = resp.headers.get(key)
                if value:
                    self.send_header(key, value)
            self.send_header('Cache-Control', 'no-store')
            if not resp.headers.get('Content-Length'):
                self.send_header('Connection', 'close')
                self.close_connection = True
            self.end_headers()
            if self.command == 'HEAD':
                return
            try:
                while True:
                    chunk = resp.read(1 << 16)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout):
                self.close_connection = True          # the page moved on (or seeks): nothing to do
            except (OSError, ValueError):
                self.close_connection = True          # the panel connection broke mid-file: the browser asks again

    def _proxy_qr(self, text):
        text = text[:1000] or 'https://mediagrup.bg/mediacontrol'
        cache = self.server.qr_cache
        if text not in cache:
            try:
                resp = self.agent.api.request('GET', '/api/player/qr?' + urlencode({'text': text}), timeout=10,
                                              stream=True)
                with resp:
                    cache[text] = (resp.read(), resp.headers.get('Content-Type', 'image/png'))
                if len(cache) > 50:
                    cache.pop(next(iter(cache)))
            except Exception:
                return self._send(502, {'detail': 'qr unavailable'})
        data, ctype = cache[text]
        return self._send(200, data, ctype)

    def _proxy_weather(self, lat, lon):
        try:
            lat_f, lon_f = float(lat), float(lon)
        except ValueError:
            return self._send(400, {'detail': 'bad coordinates'})
        key = '%.2f,%.2f' % (lat_f, lon_f)
        hit = self.server.weather_cache.get(key)
        if not hit or now() - hit[0] > 600:
            try:
                data = self.agent.api.request('GET', '/api/player/weather?' + urlencode({'lat': lat, 'lon': lon, 'v': 2}),  # 2.6.15
                                              timeout=10)
                hit = (now(), data)
                self.server.weather_cache[key] = hit
            except Exception:
                if not hit:
                    return self._send(502, {'detail': 'weather unavailable'})
        return self._send(200, hit[1])


# --------------------------------------------------------------------------- CLI

def pair_device(store, code, server=None, insecure_http=False, import_legacy=None):
    """2.6.17: pairs with a registration code (or a token); (exit code, message, cfg). Used by `sbagent.py pair`
    and by the screen's own /pair page (Android)."""
    cfg = store.load_config()
    server = (server or cfg.get('server') or DEFAULT_SERVER).rstrip('/')
    code = str(code or '').strip()
    allow_http = bool(cfg.get('allow_insecure_http') or insecure_http)
    machine = machine_id(store, import_legacy)
    if len(code) >= 32:
        token = code
    else:
        try:
            reply = Api(server, '', allow_http).request('POST', '/api/player/pair', {'registration_code': code},
                                                        timeout=20)
        except ApiError as err:
            detail = err.detail
            try:
                detail = json.loads(detail).get('detail', detail)
            except Exception:
                pass
            return 2, 'ГРЕШКА: сървърът отказа кода (%s): %s' % (err.status, detail), None
        except (URLError, OSError) as err:
            return 3, 'ГРЕШКА: няма връзка със сървъра %s: %s' % (server, err), None
        token = str(reply.get('token') or '')
    if len(token) < 16:
        return 2, 'ГРЕШКА: сървърът не върна токен за плейъра', None
    api = Api(server, token, allow_http)
    name = ''
    try:
        api.request('POST', '/api/player/heartbeat',
                    {'version': 'sbr-%s-%s' % (VERSION, PLATFORM_TAG), 'ack': '',
                     'playback_state': 'idle'}, timeout=15)
        manifest = api.request('GET', '/api/player/manifest', timeout=20)
        name = manifest.get('device_name') or ''
    except Exception as err:
        return 4, 'ГРЕШКА: токенът е получен, но проверката не мина: %s' % err, None
    cfg.update({'server': server, 'token': token, 'paired_at': now(), 'device_name': name})
    if allow_http:
        cfg['allow_insecure_http'] = True
    store.save_config(cfg)
    for stale in ('ack.json', 'desired.json'):
        try:
            os.remove(store.path(stale))
        except OSError:
            pass
    return 0, 'OK: устройството е сдвоено%s (machine id %s)' % ((' като „%s“' % name) if name else '', machine), cfg


def cmd_pair(args, store):
    code, message, _ = pair_device(store, args.code, args.server, args.insecure_http, args.import_legacy)
    print(message)
    return code


def cmd_status(args, store):
    cfg = store.load_config()
    try:
        with urlopen('http://127.0.0.1:%d/local/status' % int(cfg.get('local_port') or 8765), timeout=5) as resp:
            print(json.dumps(json.loads(resp.read().decode()), indent=2, ensure_ascii=False))
            return 0
    except Exception as err:
        print('agent is not running: %s' % err)
        return 1


def cmd_doctor(args, store):
    cfg = store.load_config()
    ok = True

    def line(good, text):
        print(('[ OK ] ' if good else '[FAIL] ') + text)
        return good
    print('ScreenBridge Receiver %s  data: %s' % (VERSION, store.dir))
    print('machine id: %s   profile: %s' % (machine_id(store), detect_hw_profile()))
    server = cfg.get('server') or DEFAULT_SERVER
    host = urlsplit(server).hostname or ''
    try:
        socket.getaddrinfo(host, 443)
        line(True, 'DNS ' + host)
    except OSError as err:
        ok = line(False, 'DNS %s: %s' % (host, err)) and ok
    api = Api(server, cfg.get('token', ''), bool(cfg.get('allow_insecure_http')))
    try:
        t = api.request('GET', '/api/time', timeout=10, auth=False)
        skew = abs(float(t.get('unix_ms', 0)) / 1000 - now())
        ok = line(skew < 60, 'HTTPS %s, clock skew %.1fs' % (server, skew)) and ok
    except Exception as err:
        ok = line(False, 'HTTPS %s: %s' % (server, err)) and ok
    if cfg.get('token'):
        try:
            m = api.request('GET', '/api/player/manifest', timeout=15)
            line(True, 'token valid, device "%s", %d main item(s)' % (m.get('device_name', ''), len(m.get('items') or [])))
        except Exception as err:
            ok = line(False, 'token check: %s' % err) and ok
    else:
        ok = line(False, 'not paired (run: sbagent.py pair <CODE>)') and ok
    browser = find_browser(cfg.get('browser'))
    if cfg.get('browser') != 'none':
        ok = line(bool(browser), 'browser: %s' % (browser or 'not found')) and ok
    free = shutil.disk_usage(store.dir).free
    ok = line(free > 2 * 1024 ** 3, 'free disk space: %.1f GB' % (free / 1024 ** 3)) and ok
    caps = display_caps('')
    cec = caps['cec']
    print('[INFO] HDMI-CEC: %s' % ((cec['tool'] + ' ' + (cec['path'] or '') + ' ' + ' '.join(cec['devices'])).strip()
                                   if cec['tool'] else 'няма (' + cec['note'] + ')'))
    saved = read_json(store.path('display.json'), {}) or {}
    print('[INFO] display protocol from the panel: %s' % (saved.get('driver') or 'none'))
    return 0 if ok else 1


def cmd_display(args, store):
    """2.6.16: tries the display protocol chosen in the panel from this computer (the installer's check)."""
    saved = read_json(store.path('display.json'), {}) or {}
    driver = saved.get('driver') or 'none'
    if driver == 'none':
        print('No display protocol is chosen in the panel for this screen yet (Устройства → Графици → Протокол).')
        caps = display_caps('')
        print('HDMI-CEC on this computer: %s' % (caps['cec']['tool'] or 'none — ' + caps['cec']['note']))
        return 1
    ctl = DisplayControl(driver, saved.get('options') or {})
    try:
        ok, msg, st = ctl.run(args.action, args.value or '')
    except (DisplayError, ValueError, OSError) as err:
        print('FAIL %s: %s' % (driver, err))
        return 1
    print(('OK ' if ok else 'FAIL ') + msg)
    if st:
        print(json.dumps(st, ensure_ascii=False))
    return 0 if ok else 1


def cmd_maintenance(args, store):
    cfg = store.load_config()
    port = int(cfg.get('local_port') or 8765)
    body = json.dumps({} if args.state == 'toggle' else {'on': args.state == 'on'}).encode()
    req = Request('http://127.0.0.1:%d/local/maintenance' % port, data=body, method='POST',
                  headers={'Content-Type': 'application/json', 'X-SB-Local': '1'})
    try:
        with urlopen(req, timeout=10) as r:
            out = json.loads(r.read().decode())
    except Exception as err:
        print('the agent does not answer: %s' % err)
        return 1
    print('maintenance: %s' % ('ON — the player is stopped' if out.get('maintenance') else 'OFF — the player runs'))
    return 0


def cmd_supervise(args, store):
    """Keeps the agent running (Windows has no systemd). Restarts it if it exits."""
    setup_logging(store.dir)
    cmd = [sys.executable, os.path.abspath(__file__), '--data-dir', store.dir, 'run']
    flags = 0x08000000 if IS_WIN else 0   # CREATE_NO_WINDOW
    backoff = 3
    while True:
        started = now()
        code = subprocess.call(cmd, creationflags=flags) if IS_WIN else subprocess.call(cmd)
        log.warning('agent exited with code %s; restarting', code)
        backoff = 3 if now() - started > 120 else min(60, backoff * 2)
        time.sleep(backoff)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='sbagent', description='ScreenBridge Receiver ' + VERSION)
    parser.add_argument('--data-dir', default=default_data_dir())
    parser.add_argument('-v', '--verbose', action='store_true')
    sub = parser.add_subparsers(dest='cmd')
    p_pair = sub.add_parser('pair', help='pair this device with a registration code')
    p_pair.add_argument('code')
    p_pair.add_argument('--server')
    p_pair.add_argument('--import-legacy', help='folder with an old machine_id.txt to keep the same id')
    p_pair.add_argument('--insecure-http', action='store_true', help=argparse.SUPPRESS)
    sub.add_parser('run', help='run the agent')
    sub.add_parser('supervise', help='run the agent and restart it if it stops')
    sub.add_parser('status', help='show the running agent status')
    sub.add_parser('doctor', help='check connectivity and setup')
    sub.add_parser('version')
    sub.add_parser('show-taskbar', help='Windows: show the taskbar, desktop icons and wallpaper again (hidden while the player runs)')
    p_d = sub.add_parser('display', help='try the display protocol chosen in the panel (status / on / off / source ...)')
    p_d.add_argument('action', nargs='?', default='status',
                     choices=('status', 'on', 'off', 'source', 'volume', 'mute', 'input', 'brightness'))
    p_d.add_argument('value', nargs='?')
    p_m = sub.add_parser('maintenance', help='stop / start the player for maintenance (same as Ctrl+Alt+F10)')
    p_m.add_argument('state', nargs='?', choices=('on', 'off', 'toggle'), default='toggle')
    args = parser.parse_args(argv)
    store = Store(args.data_dir)
    if args.cmd == 'pair':
        return cmd_pair(args, store)
    if args.cmd == 'status':
        return cmd_status(args, store)
    if args.cmd == 'doctor':
        return cmd_doctor(args, store)
    if args.cmd == 'supervise':
        return cmd_supervise(args, store)
    if args.cmd == 'version':
        print(VERSION)
        return 0
    if args.cmd == 'maintenance':
        return cmd_maintenance(args, store)
    if args.cmd == 'display':
        return cmd_display(args, store)
    if args.cmd == 'show-taskbar':
        if IS_WIN:
            screen = WinScreen()
            screen.hidden = True
            screen.restore()
            try:
                CleanDesktop(store).restore()          # icons and wallpaper back (2.4.1)
            except Exception as err:
                print('desktop: %s' % err)
        return 0
    if args.cmd != 'run':
        parser.print_help()
        return 1
    setup_logging(store.dir, args.verbose)
    cfg = store.load_config()
    agent = Agent(store, cfg)

    def on_signal(*_):
        agent.stop.set()
    for sig in (getattr(signal, 'SIGTERM', None), getattr(signal, 'SIGINT', None)):
        if sig is not None:
            signal.signal(sig, on_signal)
    try:
        agent.run()
    except OSError as err:
        log.error('cannot start: %s (is another agent running on port %d?)', err, agent.port)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
