"""Медия Контрол Плейър (Android): starts the same player as on Windows / Linux (sbagent.py from the Receiver).

The program (sbagent.py, renderer/, sbupdate.py) lives in files/app and is updated there from the same
latest.json as every other screen; the APK carries a copy (assets/receiver.zip) for the first start.
The screen's data (pairing, cache, logs) is in files/data. AgentService calls run(); when it returns
(a new version, a restart) the service's process ends and starts again with the new code.
"""
import io
import json
import os
import re
import shutil
import signal
import sys
import threading
import time
import zipfile

# Android has no display of its own for these and the app keeps the screen on, in front and full screen itself
ANDROID_CONFIG = {
    'browser': 'none',            # the app's WebView shows http://127.0.0.1:8765/ (Supervisor = external)
    'local_pairing': True,        # the /pair page (code from the panel)
    'local_port': 8765,
    'keep_awake': False,
    'hide_taskbar': False,
    'force_fullscreen': False,
    'backdrop': False,
    'clean_desktop': False,
    'maintenance_hotkey': '',
    'memory_guard': False,
    'daily_restart': '',
}

UPDATE_FIRST = 90                 # seconds after the start
UPDATE_EVERY = 30 * 60


def _version_of(text):
    m = re.search(r"^VERSION\s*=\s*'([0-9.]+)'", text or '', re.M)
    return m.group(1) if m else ''


def _as_tuple(v):
    try:
        return tuple(int(x) for x in str(v).split('.'))
    except ValueError:
        return ()


def _installed(app):
    try:
        with open(os.path.join(app, 'sbagent.py'), encoding='utf-8') as f:
            return _version_of(f.read(8192))
    except OSError:
        return ''


def _say(msg):
    print('mcplayer: ' + msg, flush=True)


def install_bundled(app, bundle):
    """The copy in the APK → files/app, when there is none yet or the APK brought a newer version."""
    try:
        with open(bundle, 'rb') as f:
            blob = f.read()
    except OSError:
        return _installed(app)
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        names = [n for n in z.namelist() if n.startswith('screenbridge/') and not n.endswith('/')]
        bundled = _version_of(z.read('screenbridge/sbagent.py').decode('utf-8', 'replace'))
        current = _installed(app)
        if current and _as_tuple(current) >= _as_tuple(bundled):
            return current
        _say('installing the bundled player %s (had %s)' % (bundled, current or 'none'))
        root = os.path.realpath(app)
        os.makedirs(root, exist_ok=True)
        for name in names:
            rel = name[len('screenbridge/'):]
            if not rel or '..' in rel.split('/') or '__pycache__' in rel:
                continue
            target = os.path.realpath(os.path.join(root, rel))
            if not target.startswith(root + os.sep):
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target + '.sbnew', 'wb') as out:
                out.write(z.read(name))
            os.replace(target + '.sbnew', target)
        shutil.rmtree(os.path.join(root, '__pycache__'), ignore_errors=True)
        return bundled


def configure(data, debug_server=''):
    os.makedirs(data, exist_ok=True)
    path = os.path.join(data, 'config.json')
    try:
        with open(path, encoding='utf-8') as f:
            cfg = json.load(f)
        if not isinstance(cfg, dict):
            cfg = {}
    except (OSError, ValueError):
        cfg = {}
    want = dict(ANDROID_CONFIG)
    if debug_server:                                    # test builds only (the CI emulator → a mock server)
        server, _, insecure = debug_server.partition('|')
        if server:
            want['server'] = server.rstrip('/')
        if insecure == '1':
            want['allow_insecure_http'] = True
    if any(cfg.get(k) != v for k, v in want.items()):
        cfg.update(want)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _quiet_signals():
    """sbagent installs SIGTERM / SIGINT handlers; on Android it runs in a service thread, not the main one."""
    original = signal.signal

    def safe(sig, handler):
        try:
            return original(sig, handler)
        except ValueError:
            return None
    signal.signal = safe


_SYSTEM_ROOTS = None


def _system_roots():
    """Android's own trusted roots (PEM files; their names use another hash than OpenSSL looks for, so they are
    loaded as data). Python on Android has no CA file of its own."""
    global _SYSTEM_ROOTS
    if _SYSTEM_ROOTS is None:
        pems = []
        for folder in ('/apex/com.android.conscrypt/cacerts', '/system/etc/security/cacerts'):
            try:
                names = sorted(os.listdir(folder))
            except OSError:
                continue
            for name in names:
                try:
                    with open(os.path.join(folder, name), encoding='ascii', errors='ignore') as f:
                        text = f.read()
                except OSError:
                    continue
                pems.extend(re.findall(r'-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----', text, re.S))
            if pems:
                break
        _SYSTEM_ROOTS = '\n'.join(pems)
    return _SYSTEM_ROOTS


def _android_tls(sbagent):
    """sbagent.tls_context (the bundled Let's Encrypt roots) + Android's trusted roots."""
    original = sbagent.tls_context

    def tls_context():
        ctx = original()
        roots = _system_roots()
        if roots:
            try:
                ctx.load_verify_locations(cadata=roots)
            except Exception as err:
                _say('system roots not loaded: %s' % err)
        return ctx
    sbagent.tls_context = tls_context


class _UpdaterSSL:
    """sbupdate's `ssl` (only create_default_context is used): the player's TLS context. Never patch the real ssl
    module — sbagent.tls_context builds on it."""
    def __init__(self, sbagent):
        self.sbagent = sbagent

    def create_default_context(self, *a, **k):
        return self.sbagent.tls_context()


def _updater(app, data, stop):
    import sbagent
    import sbupdate
    sbupdate.ssl = _UpdaterSSL(sbagent)
    if stop.wait(UPDATE_FIRST):
        return
    while True:
        try:
            code = sbupdate.main(['--app', app, '--data', data])
            if code in (0, None):
                sbupdate.log(data, 'update check ok (installed %s)' % sbupdate.installed_version(app))
            else:
                _say('update check: %s' % code)
        except SystemExit:
            pass
        except Exception as err:                         # never stop the player because of an update
            _say('update check failed: %s' % err)
        if stop.wait(UPDATE_EVERY):
            return


def run(files_dir, app_version='', debug_server='', sdk=0, android_service=None):
    app = os.path.join(files_dir, 'app')
    data = os.path.join(files_dir, 'data')
    version = install_bundled(app, os.path.join(files_dir, 'receiver-bundled.zip'))
    configure(data, debug_server or '')
    os.environ.setdefault('SCREENBRIDGE_DATA', data)
    os.environ['MEDIACONTROL_APP'] = 'android-%s (API %s)' % (app_version or '?', sdk or '?')
    if app not in sys.path:
        sys.path.insert(0, app)
    _quiet_signals()
    import sbagent
    _android_tls(sbagent)
    import android_reboot
    android_reboot.install(sbagent, android_service)
    _say('player %s (app %s) on Android API %s' % (sbagent.VERSION, app_version, sdk or '?'))
    stop = threading.Event()
    threading.Thread(target=_updater, args=(app, data, stop), name='updater', daemon=True).start()
    try:
        return int(sbagent.main(['--data-dir', data, 'run']) or 0)
    finally:
        stop.set()
        _say('player stopped (%s)' % version)
