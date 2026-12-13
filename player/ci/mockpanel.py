"""A fake control panel for the player's tests (CI emulator): pairing, heartbeat, manifest with a picture and a
video, media downloads (with Range), display polls, events. GET /_hits tells the test what the player did.
python3 mockpanel.py <port> <media dir: image.png [video.mp4]>"""
import json, os, sys, threading, time, hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 18080
MEDIA = sys.argv[2] if len(sys.argv) > 2 else '.'
CODE = 'EMUTEST12345'
TOKEN = 'emu-' + 'k' * 40
lock = threading.Lock()
hits = {'pair': [], 'heartbeat_versions': [], 'heartbeats': 0, 'manifest': 0, 'media': {}, 'display': [], 'events': [],
        'last_heartbeat': None, 'started': time.time()}

def media():
    out = []
    for mid, name, kind, dur in (('img1', 'image.png', 'image', 8), ('vid1', 'video.mp4', 'video', 0)):
        p = os.path.join(MEDIA, name)
        if os.path.exists(p):
            data = open(p, 'rb').read()
            out.append({'id': mid, 'name': name, 'type': kind, 'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data),
                        'duration': dur or None, 'fit': 'contain', '_path': p})
    return out

class H(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, fmt, *a):
        sys.stderr.write('mock %s\n' % (fmt % a))
    def out(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(b)))
        self.end_headers(); self.wfile.write(b)
    def authed(self):
        return self.headers.get('Authorization') == 'Bearer ' + TOKEN
    def do_GET(self):
        path = self.path.split('?')[0]
        if path == '/_hits':
            with lock:
                return self.out(200, hits)
        if path == '/api/time':
            return self.out(200, {'unix_ms': int(time.time() * 1000)})
        if not self.authed():
            return self.out(401, {'detail': 'Невалиден токен'})
        if path == '/api/player/manifest':
            with lock:
                hits['manifest'] += 1
            items = [{k: v for k, v in m.items() if not k.startswith('_')} for m in media()]
            return self.out(200, {'device_name': 'Емулатор Android', 'items': items, 'zones': {}, 'generated_at': int(time.time()),
                                  'layout': {}, 'settings': {}})
        if path.startswith('/api/player/media/'):
            mid = path.rsplit('/', 1)[1]
            m = next((x for x in media() if x['id'] == mid), None)
            if not m:
                return self.out(404, {'detail': 'няма'})
            data = open(m['_path'], 'rb').read()
            start = 0
            rng = self.headers.get('Range') or ''
            if rng.startswith('bytes='):
                try:
                    start = int(rng[6:].split('-')[0] or 0)
                except ValueError:
                    start = 0
            with lock:
                hits['media'][mid] = hits['media'].get(mid, 0) + 1
            body = data[start:]
            self.send_response(206 if start else 200)
            self.send_header('Content-Type', 'image/png' if m['type'] == 'image' else 'video/mp4')
            self.send_header('Accept-Ranges', 'bytes')
            if start:
                self.send_header('Content-Range', 'bytes %d-%d/%d' % (start, len(data) - 1, len(data)))
            self.send_header('Content-Length', str(len(body)))
            self.end_headers(); self.wfile.write(body); return
        if path == '/api/player/timeline':
            return self.out(200, {'items': [], 'generated_at': int(time.time())})
        return self.out(404, {'detail': 'няма'})
    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0)
        try:
            body = json.loads(self.rfile.read(n) or b'{}')
        except ValueError:
            body = {}
        path = self.path.split('?')[0]
        if path == '/api/player/pair':
            with lock:
                hits['pair'].append(body.get('registration_code'))
            if body.get('registration_code') == CODE:
                return self.out(200, {'ok': True, 'token': TOKEN, 'device_name': 'Емулатор Android'})
            return self.out(404, {'detail': 'Кодът е невалиден, изтекъл, вече използван или заменен с по-нов.'})
        if not self.authed():
            return self.out(401, {'detail': 'Невалиден токен'})
        if path == '/api/player/heartbeat':
            with lock:
                hits['heartbeats'] += 1
                v = body.get('version')
                if v and v not in hits['heartbeat_versions']:
                    hits['heartbeat_versions'].append(v)
                hits['last_heartbeat'] = {k: body.get(k) for k in ('version', 'playback_state', 'renderer', 'zones', 'now_playing', 'hw')
                                          if k in body}
                hits['last_heartbeat_keys'] = sorted(body.keys())
            return self.out(200, {'ok': True, 'server_time': time.time()})
        if path == '/api/player/display':
            with lock:
                hits['display'].append({'caps': body.get('caps'), 'at': time.time()})
                if body.get('caps'):
                    hits['caps'] = body.get('caps')
                hits['display'] = hits['display'][-5:]
            return self.out(200, {'driver': 'none', 'options': {}, 'rev': 0, 'commands': [], 'poll': 30})
        if path == '/api/player/event':
            with lock:
                hits['events'].append(body.get('media_id'))
            return self.out(200, {'ok': True})
        return self.out(200, {'ok': True})

srv = ThreadingHTTPServer(('0.0.0.0', PORT), H)
print('mock panel on :%d, media %s' % (PORT, [m['id'] for m in media()]), flush=True)
srv.serve_forever()
