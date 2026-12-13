// Медия Контрол — какво показва WebView-ът на debug APK-то (Chrome DevTools протокол през adb forward).
// node scripts/devtools.mjs <port> [js]  → URL, заглавие, началото на текста, JS грешки
const port = process.argv[2] || '9222';
const expr = process.argv[3] || `JSON.stringify({url: location.href, title: document.title,
  text: (document.body && document.body.innerText || '').replace(/\\s+/g, ' ').slice(0, 300),
  native: !!(window.Capacitor && Capacitor.isNativePlatform && Capacitor.isNativePlatform()),
  cls: document.documentElement.className, errors: window.__mcErrors || []})`;
const list = await (await fetch(`http://127.0.0.1:${port}/json`)).json();
const page = list.find(p => p.type === 'page' && p.webSocketDebuggerUrl) || list[0];
if (!page) { console.log('няма страница'); process.exit(0); }
const ws = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((ok, bad) => { ws.onopen = ok; ws.onerror = bad; });
const send = (id, method, params) => ws.send(JSON.stringify({id, method, params}));
const res = new Promise(ok => { ws.onmessage = m => { const d = JSON.parse(m.data); if (d.id === 2) ok(d); }; });
send(1, 'Runtime.enable', {});
send(2, 'Runtime.evaluate', {expression: expr, returnByValue: true});
const r = await Promise.race([res, new Promise(ok => setTimeout(() => ok({timeout: true}), 8000))]);
console.log(r.result && r.result.result ? r.result.result.value : JSON.stringify(r));
ws.close();
process.exit(0);
