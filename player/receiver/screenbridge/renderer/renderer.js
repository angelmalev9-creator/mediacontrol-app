/* ScreenBridge multi-zone renderer 2.5.7 (Receiver 2.5.8: updates and installers from mediagrup.bg/mediacontrol).
 * 2.6.15 (Receiver 2.6.15, 2026-12-09): the weather from Google (Weather API, backend 0.71). A weather layer shows „☀ 18°C“ as
 *      before or, with props.view 'full' (the venue templates 1.4), a block: min / max of the day, wind, humidity (props.parts)
 *      and the next days (props.days) — the texts come ready from the server. The source of the data is credited under it
 *      (Google's terms: „Google Maps“ next to its weather). The text gets smaller until it fits the layer.
 * 2.6.9 (Receiver 2.6.9): every clip comes exactly at the end of the set time of the one before. The next clip is
 *      chosen and loaded while the current one plays (from 3 s before its end; a short clip at once) — before, it
 *      was loaded only then, so a video that took a moment to open (a cold start, a busy computer: up to 12 s on
 *      2026-12-03) left the previous picture on longer and the times looked uneven. A video about as long as its
 *      set time ends at its set time or its own end, whichever is later, and never later than 0.3 s after that (a
 *      video that stalls or opens late no longer holds the screen longer; a slightly shorter one keeps its last frame
 *      to the set time). The order of the clips is the same as before.
 * 2.6.8 (Receiver 2.6.8): a picture / video of another shape than its zone has plain black (or the zone's own colour)
 *      around it — no blurred, enlarged copy of itself behind it any more.
 * 2.6.6 (Receiver 2.6.6): each zone says how many seconds its clip has been on (health e) and tells the agent at once
 *      when a new clip starts, so the panel's „Гледай“ shows the same clip from the same second. The panel's view runs
 *      THIS file again (it had an older copy that ordered schedule clips differently, so the view kept jumping).
 * 2.6.5 (Receiver 2.6.5): when nothing may play — every video zone empty (the schedule is over or its limit reached,
 *      no other content) and no picture or text in the template — the screen is plain black until a clip may play.
 * 2.5.7: nothing of a playlist is played out of its order. "Само избраното" with a limit (на всеки N минути, N пъти,
 *      процент; panel 0.28.1 marks its clips "only" and keeps the zone's usual content in the list): the schedule
 *      starts at the end of a whole pass of the usual playlist (it no longer cuts it), plays whole passes, and after
 *      each pass the last picture stays until the panel has answered its last play (st.answered_seq, ≤ 6 s): one more pass
 *      when it is still due, else the usual playlist from its 1st clip. Before, the screen began the schedule again —
 *      its 1st picture — while the panel was taking it out, and only then went back to the usual playlist.
 * 2.5.6: "Процент от времето" with "Заедно с обичайното съдържание" (panel 0.28 sends the share on the clips): the
 *      zone splits its time — whole blocks of the new playlist and whole passes of the usual one, each in its own
 *      order, so that the new one gets the set share of the time: 50 % = new, usual, new, usual …; 75 % = about three
 *      times as much time and plays for the new one; 25 % = about a third. (Before, the server let the schedule in
 *      and out by the clock, every few seconds, and the screen got it in bursts or not at all.)
 * 2.5.5: both playlists keep their own order. Between two blocks of a schedule "Заедно с обичайното съдържание" the
 *      usual playlist plays one whole pass FROM ITS FIRST CLIP (before, it went on where it had stopped, so after a
 *      block it could start with its 2nd clip: new …, usual 2, usual 1, new …). A schedule block starts only at
 *      the end of a whole usual pass (a schedule that has just started still cuts in at once, as in 2.5).
 * 2.5.3: the agent hears at once when the first picture is on the screen (health "shown"): it keeps its black window
 *      over the starting browser until then, so the start is black → picture (no white / half-drawn window).
 * 2.5.2: "Заедно с обичайното съдържание" plays a schedule's playlist as one whole block, in its own order:
 *      usual content … the whole schedule playlist … usual content again (before, 2.5.1, the schedule's clips were
 *      spread one by one between the usual clips: new 1, usual, new 2, usual …). Between two blocks the usual content
 *      plays one whole pass (all its clips once). A schedule that has just started, or is back after its limit
 *      ("N пъти на час" …), starts its block after the clip on the screen. A schedule's single file is a block of one.
 * 2.5.1: "Заедно с обичайното съдържание" takes turns: a schedule's clip never plays right after another schedule
 *      clip while the usual content can play — schedule, usual, schedule, usual … (before, the schedule's clips played
 *      one after another as a block, and a schedule that just started could play its clip twice in a row). The usual
 *      playlist goes on where it stopped (a schedule clip no longer sends it back to the same place). Clips that have
 *      played and stay in the rotation come back after their share of the usual clips (2 usual clips for 1 schedule
 *      clip → every 2nd; 1 usual for 2 schedule clips → after every usual clip). How often a schedule plays ("N пъти",
 *      "%") is still decided by the panel.
 * 2.5: a change from the panel shows at once: a clip that was not in the zone before (a new clip or playlist from
 *      the panel, a schedule that just started or was just saved) cuts in now instead of waiting for the clip on the
 *      screen to end (up to its whole length, e.g. 20 s). A schedule's clip that comes back after its limit
 *      ("N пъти на час" …) waits for the end of the current clip as before. A schedule clip with its own start
 *      second ("Активен от") cuts in at that second by the platform clock.
 * 2.4: clips of a schedule "Заедно с обичайното съдържание" stay in the rotation for the whole time the schedule
 *      runs (before, each played once and the zone went back to its usual playlist). A clip whose file is not on
 *      the computer yet comes through the agent from the panel and switches to the local file once it is here.
 * 2.3: the template keeps its own proportions on any screen: when the screen's shape differs from the template's
 *      (e.g. a portrait template on a landscape screen) it is shown whole and centred with black bars, never
 *      stretched — so the screen shows exactly what the template editor shows. Reports the real screen size.
 * Runs inside the kiosk browser and talks only to the local agent (127.0.0.1).
 * Media comes from the agent's verified cache, so playback continues offline.
 * Every media zone has its own double-buffered playlist engine: a playlist or
 * template change restarts only the zones that actually changed.
 */
'use strict';
const S = {lastSeq: 0, st: null, rev: 0, reloadSeq: null, layoutSig: '', structSig: '', zones: {}, widgets: [],
  root: null, clockTimer: null, weatherTimer: null, offset: 0, errors: 0, paused: false, fallbackMain: null};
const stage = document.getElementById('stage');
const overlay = document.getElementById('overlay');
const overlayText = document.getElementById('overlay-text');

const sleep = ms => new Promise(r => setTimeout(r, ms));
const post = (path, body) => fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'},
  body: JSON.stringify(body)}).catch(() => {});
/* 2.6.15: a weather layer -> draw(answer of /local/weather) */
function weatherView(el, props) {
  const full = props.view === 'full';
  const fs = Number(props.font_size) || 40, small = Number(props.small_size) || 26;
  const k = Math.max(0.3, Math.min(1, small / fs));
  const align = props.align === 'left' ? 'flex-start' : props.align === 'right' ? 'flex-end' : 'center';
  const box = document.createElement('div');
  box.className = 'sb-wx';
  box.style.cssText = 'display:flex;flex-direction:column;justify-content:center;align-items:' + align + ';width:100%;height:100%;' +
    'box-sizing:border-box;padding:' + (full ? '.2em .45em' : '0 .3em') + ';line-height:1.15;text-align:' + (props.align || 'center');
  el.appendChild(box);
  const base = parseFloat(el.style.fontSize) || 40;
  return w => {
    const t = (w && typeof w.text === 'object' && w.text) || {};
    const attr = typeof w.attribution === 'string' ? w.attribution.slice(0, 60) : '';
    const now = typeof t.now === 'string' ? t.now : (w.symbol || '') + ' ' + Math.round(w.temperature) + '°C';
    const parts = full && Array.isArray(props.parts) ? props.parts.map(p => t[p]).filter(x => typeof x === 'string' && x) : [];
    const days = full && Number(props.days) > 0 && Array.isArray(w.days) ? w.days.slice(0, Math.min(5, Number(props.days))) : [];
    box.textContent = '';
    const add = (cls, text, css) => {
      const d = document.createElement('div');
      d.className = cls;
      if (text) d.textContent = text;
      if (css) d.style.cssText = css;
      box.appendChild(d);
      return d;
    };
    add('sb-wx-now', now, attr && !full ? 'font-size:.84em;white-space:nowrap' : 'white-space:nowrap');
    if (parts.length) {                              // a line breaks only between the parts
      const line = add('sb-wx-more', '', 'font-size:' + k + 'em;font-weight:400;margin-top:.15em;white-space:normal');
      parts.forEach((x, i) => {
        if (i) line.appendChild(document.createTextNode(' · '));
        const sp = document.createElement('span');
        sp.textContent = x;
        sp.style.whiteSpace = 'nowrap';
        line.appendChild(sp);
      });
    }
    if (days.length) {
      const row = add('sb-wx-days', '', 'display:flex;gap:1.1em;font-size:' + k + 'em;font-weight:400;margin-top:.35em');
      days.forEach(d => {
        const col = document.createElement('div');
        col.style.cssText = 'display:flex;flex-direction:column;align-items:center;line-height:1.15;white-space:nowrap';
        [[d && d.label, 'opacity:.8'], [d && d.symbol, 'font-size:1.25em'], [d && d.text, '']].forEach(([x, css]) => {
          const sp = document.createElement('span');
          sp.textContent = typeof x === 'string' ? x : '';
          if (css) sp.style.cssText = css;
          col.appendChild(sp);
        });
        row.appendChild(col);
      });
    }
    if (attr) add('sb-wx-src', attr, 'font-size:' + Math.max(0.28, Math.min(0.5, 15 / fs)) + 'em;font-weight:400;opacity:.75;' +
      'margin-top:.2em;white-space:nowrap').setAttribute('translate', 'no');
    el.style.fontSize = base + 'px';                 // smaller in steps until it fits (a long name, a narrow layer)
    for (let i = 0; i < 8 && (box.scrollHeight > box.clientHeight + 1 || box.scrollWidth > box.clientWidth + 1); i++)
      el.style.fontSize = (parseFloat(el.style.fontSize) * 0.92) + 'px';
  };
}
function reportError(message) {
  S.errors++;
  post('/local/error', {message: String(message).slice(0, 300)});
}
window.addEventListener('error', e => reportError('js: ' + (e.message || e.type)));
window.addEventListener('unhandledrejection', e => reportError('promise: ' + (e.reason && e.reason.message || e.reason)));

// 2.5: what makes a clip new for its zone: a schedule's clip once per run of the schedule (since = when the run
// began, panel 0.23+), an ordinary clip by its file.
function clipKey(i) { return i.schedule_id ? 's|' + i.schedule_id + '|' + i.id + '|' + (i.since || '') : 'n|' + i.id; }
function sameItem(a, b) {
  return a && b && a.id === b.id && (a.sha256 || '') === (b.sha256 || '') && (a.schedule_id || '') === (b.schedule_id || '');
}
function textFor(v, locale) {
  if (typeof v === 'string') return v;
  if (v && typeof v === 'object') return String(v[locale] || v.bg || v.en || Object.values(v)[0] || '');
  return '';
}
function freeMedia(node) {
  if (!node) return;
  if (node.tagName === 'VIDEO' || node.tagName === 'AUDIO') {
    try { node.pause(); node.removeAttribute('src'); node.load(); } catch (e) {}
  }
  node.remove();
}
function withTimeout(promise, ms, label) {
  return Promise.race([promise, new Promise((_, rej) => setTimeout(() => rej(new Error(label + ' timeout')), ms))]);
}

/* ------------------------------------------------------------------ clip timing */
// Server time (the agent keeps the offset), so "Активен от / до" switches at the exact second, offline too.
const nowMs = () => Date.now() + S.offset;
function stamp(v) { if (!v) return null; const t = Date.parse(v); return isFinite(t) ? t : null; }
function activeAt(item, t) {
  const a = stamp(item.start_at), b = stamp(item.end_at);
  return (a === null || t >= a) && (b === null || t < b);
}

/* ------------------------------------------------------------------ zone engine */
const HOLD = -2;              // 2.5.7: pick(): keep the clip on the screen until the panel answers (or HOLD_MS)
const HOLD_MS = 6000;
const PRE_LEAD = 3;           // 2.6.9: seconds before the end of a clip when the next one is chosen and loaded
class Zone {
  constructor(id, el, opts) {
    this.id = id; this.el = el; this.opts = opts;
    this.items = []; this.sig = null; this.cursor = 0; this.cur = null; this.pos = -1;
    this.timer = null; this.wake = null; this.token = 0; this.fails = 0; this.stall = {pos: -1, since: 0, count: 0};
    this.doneScheduled = new Set(); this.destroyed = false;
    this.keys = null; this.seen = new Set(); this.edge = null;      // 2.5
    this.scur = 0; this.lastKind = ''; this.uRun = 0; this.lastUsual = null;   // 2.5.1: turns of schedule / usual clips
    this.block = null; this.lastSid = '';                                      // 2.5.2: the schedule playlist playing now
    this.tS = {}; this.tU = 0; this.shareKey = '';                             // 2.5.6: time of the shares
    this.hold = ''; this.holdSeq = 0;                                          // 2.5.7: waiting for the panel
    this.pre = null; this.preTimer = null; this.pickAt = 0;                    // 2.6.9: the next clip, chosen ahead
    this.watch = setInterval(() => this.checkStall(), 2000);
  }
  // 2.6.9: a next clip chosen (and loaded) ahead is not wanted any more: a new list, a cut-in, a stop
  // restore = the choice was not used: the order goes on as if it had never been made (no clip is skipped)
  dropPre(p, restore) {
    if (p === undefined) { clearTimeout(this.preTimer); this.preTimer = null; p = this.pre; this.pre = null; }
    if (!p || p.dropped) return;
    p.dropped = true;
    if (restore && p.before) this.pickState(p.before);
    if (p.ready) p.ready.then(r => { if (r && r.node && !(this.cur && this.cur.node === r.node)) freeMedia(r.node); });
  }
  // 2.6.9: where the order stands (read, or put back)
  pickState(s) {
    if (s) {
      Object.assign(this, s, {block: s.block && {sid: s.block.sid, played: s.block.played.slice()}, tS: Object.assign({}, s.tS)});
      return s;
    }
    return {cursor: this.cursor, scur: this.scur, lastKind: this.lastKind, uRun: this.uRun, lastUsual: this.lastUsual,
      block: this.block && {sid: this.block.sid, played: this.block.played.slice()}, lastSid: this.lastSid,
      tS: Object.assign({}, this.tS), tU: this.tU, shareKey: this.shareKey, sbIdx: this.sbIdx};
  }
  // 2.6.9: choose the clip that comes after this one and load it now, so that it is on the screen exactly at the end
  // of the set time. Not for "Само избраното" with a limit (its next pass waits for the panel's answer, 2.5.7).
  prefetch(token, endAt) {
    this.preTimer = null;
    if (token !== this.token || this.destroyed || S.paused || this.pre || !this.cur || this.hold || this.items.some(i => i.only)) return;
    let k;
    const before = this.pickState();
    const cur = this.cur.item;                  // by then the clip on the screen has played (as complete() marks it)
    if (cur.schedule_id) this.doneScheduled.add(cur.schedule_id + ':' + cur.id);
    this.pickAt = endAt;                        // what may play then ("Активен от / до"), not now
    try { k = this.pick(); } finally { this.pickAt = 0; }
    const pre = {token, sig: this.sig, k, ready: null, before};
    this.pre = pre;
    if (k < 0 || k >= this.items.length) return;         // nothing may play then: decided again at the end
    const item = this.items[k];
    // one looping video restarts in place (next()): nothing to load
    if (sameItem(this.cur.item, item) && this.cur.node.tagName === 'VIDEO' && this.items.every(i => sameItem(i, item))
        && this.cur.node.getAttribute('src') === item.src) return;
    pre.ready = this.prepare(item, true).then(node => {
      if (pre.dropped || this.destroyed) { freeMedia(node); return {gone: true}; }
      return {node};
    }, err => ({err}));
  }
  /* A new playlist or new clip settings arrive while the zone plays. The clip on screen keeps playing
   * when it is still in the list (no black frame), and its new time / end / full screen apply at once. */
  setItems(items, random) {
    const playable = (items || []).filter(i => i.available && i.src);
    const content = JSON.stringify([random, playable.map(i => [i.id, i.sha256, i.duration, i.type, i.transition,
      i.fullscreen, i.schedule_id, i.start_at, i.end_at, i.share, i.only])]);      // 2.5.6/2.5.7: share, only
    const sig = content + JSON.stringify(playable.map(i => i.src));
    if (sig === this.sig) return;
    this.dropPre(undefined, true);                     // 2.6.9: the next clip is chosen again in the new list
    // Only the address of a file changed (2.4: it came from the panel and is now on the computer): the clips and
    // what was already played stay; the next start of that clip uses the local file.
    const changed = content !== this.content, before = this.keys;
    if (changed) this.doneScheduled.clear();
    this.sig = sig; this.content = content; this.items = playable; this.random = !!random;
    this.keys = new Set(playable.map(clipKey));
    // 2.5: what was not in the zone before plays now (the panel's change shows within a second or two)
    let fresh = -1;
    if (changed && before && this.cur) {
      const t = nowMs();
      fresh = playable.findIndex(i => !before.has(clipKey(i)) && activeAt(i, t) && !(i.schedule_id && this.seen.has(clipKey(i))));
      // 2.5.1: a schedule clip does not cut into another schedule clip while usual content can play (turns)
      if (fresh >= 0 && playable[fresh].schedule_id && this.cur.item.schedule_id && playable.some(i => !i.schedule_id && activeAt(i, t))) fresh = -1;
    }
    playable.forEach(i => { if (i.schedule_id) this.seen.add(clipKey(i)); });
    if (this.seen.size > 2000) this.seen = new Set(playable.filter(i => i.schedule_id).map(clipKey));
    clearTimeout(this.wake);
    this.armEdge();
    if (!playable.length) { this.hold = ''; this.stop(); return; }
    if (fresh >= 0) { this.hold = ''; this.next(fresh); return; }
    if (this.hold && this.cur) {                       // 2.5.7: waiting after a pass of "Само избраното" with a limit
      // the panel took the schedule out: the usual playlist from its 1st clip now; still in the list: one more pass
      // only on the panel's answer to the last play (answer()) or after HOLD_MS — never early on another change
      if (!playable.some(i => i.schedule_id === this.hold)) { this.place(-1); this.next(); }
      return;
    }
    if (this.cur) {
      // Repeats of one clip are separate entries: keep the same entry when it is still there.
      const idx = this.pos >= 0 && sameItem(playable[this.pos], this.cur.item) ? this.pos
        : playable.findIndex(i => sameItem(i, this.cur.item));
      if (idx >= 0) {
        this.place(idx);
        if (activeAt(playable[idx], nowMs())) {
          this.cur.item = playable[idx];
          this.pos = idx;
          this.takeover(!!playable[idx].fullscreen);
          this.arm(playable[idx], this.cur.node, this.token);
          return;
        }
      } else this.place(-1);
    } else this.place(-1);
    this.next();
  }
  // 2.5.7: the agent has fetched the panel's state after the last play this zone sent (st.answered_seq): a zone that
  // waits after a pass goes on now (one more pass when it is still due, else the usual playlist). setItems() covers a
  // changed list; without an answer it goes on after HOLD_MS.
  answer(seq) {
    if (this.hold && this.holdSeq && seq >= this.holdSeq && !this.destroyed) this.next();
  }
  // 2.5.1: where the usual playlist and the schedule clips go on in a new list (the usual one after the last usual clip)
  place(idx) {
    const items = this.items, n = items.length;
    const lu = this.lastUsual ? items.findIndex(i => !i.schedule_id && sameItem(i, this.lastUsual)) : -1;
    if (idx >= 0 && !items[idx].schedule_id) this.cursor = idx + 1;
    else if (this.lastKind === 's') this.cursor = 0;     // 2.5.5: after a schedule block the usual playlist starts from its 1st clip
    else if (lu >= 0) this.cursor = lu + 1;
    else if (idx < 0) this.cursor = 0;
    if (idx >= 0 && items[idx].schedule_id) this.scur = idx + 1;
    if (n) { this.cursor %= n; this.scur %= n; }
  }
  // Index of the next clip to play, or -1 when nothing may play right now.
  pick() {
    const t = this.pickAt || nowMs();                   // 2.6.9: chosen ahead = for the second it comes on
    const items = this.items, n = items.length;
    const wanted = i => activeAt(i, t);
    const undone = i => !this.doneScheduled.has(i.schedule_id + ':' + i.id);
    const usual = [], sched = [];
    items.forEach((it, k) => { if (wanted(it)) (it.schedule_id ? sched : usual).push(k); });
    if (!usual.length && !sched.length) return -1;
    // 2.5.7: the zone waited after a pass and the panel has taken the schedule out: the usual playlist from its 1st
    // clip, and the wait is over (a later comeback of the schedule waits for the end of a usual pass again)
    if (this.hold && !sched.some(k => items[k].schedule_id === this.hold)) { this.hold = ''; this.cursor = 0; }
    // 2.5.2: a schedule plays as a whole block — all its clips, one after another, in the order of its playlist —
    // and the usual content plays one whole pass between two blocks. A schedule with a clip that has not played yet
    // (back after its limit) starts its block at the end of the usual pass (2.5.5; one that has just started cuts in
    // at once, in setItems).
    if (usual.length && sched.length) {
      // 2.5.6: "Процент от времето" (item.share, panel 0.28): such a schedule gets that share of the zone's time
      const shares = {};
      sched.forEach(k => { const p = Number(items[k].share); if (p > 0 && p < 100) shares[items[k].schedule_id] = p / 100; });
      const key = Object.keys(shares).sort().map(s => s + ':' + shares[s]).join('|');
      if (key !== this.shareKey) { this.shareKey = key; this.tS = {}; this.tU = 0; }   // counted anew for a new share
      // 2.5.7: the panel has answered after a whole pass of a "Само избраното" schedule with a limit (item.only)
      if (this.hold) {
        const sid = this.hold;
        this.hold = '';
        if (sched.some(k => items[k].schedule_id === sid)) {   // its next pass is due too: right away
          this.block = {sid: sid, played: []};
          const k = this.blockNext();
          if (k !== undefined) return this.took(k, 's');
          this.block = null;
        }
        this.cursor = 0;                                  // its time is over: the usual playlist from its 1st clip
      }
      let ended = false;
      if (this.block) {
        const k = this.blockNext();
        if (k !== undefined) return this.took(k, 's');
        const sid = this.block.sid;
        this.block = null;                                // its playlist is through: back to the usual content
        this.cursor = 0;                                  // 2.5.5: ... from its FIRST clip, in its own order
        ended = true;
        // 2.5.7: "Само избраното" with a limit: the last picture stays until the panel says whether one more pass is
        // due — never the schedule's 1st clip again "by mistake" before the usual playlist
        if (sched.some(k => items[k].schedule_id === sid && items[k].only)) { this.hold = sid; this.holdSeq = S.lastSeq; return HOLD; }
      }
      // 2.5.5: a schedule block starts only at the end of a whole pass of the usual playlist (or when nothing has
      // played yet), never in the middle of it: usual 1, 2, 3 … the whole new playlist … usual 1, 2, 3 …
      // (in list order: the next usual clip is its 1st one again; "Разбъркано": as many usual clips as it has)
      const passEnd = this.lastKind === '' || (this.random ? this.uRun >= usual.length
        : this.cursor <= usual[0] || !usual.some(x => x >= this.cursor));
      if (this.lastKind !== 's' && passEnd) {
        const sids = [];
        sched.forEach(k => { const sid = items[k].schedule_id; if (!(sid in shares) && !sids.includes(sid)) sids.push(sid); });
        let sid = sids.find(id => sched.some(k => items[k].schedule_id === id && undone(items[k])));
        if (sid === undefined && sids.length && this.uRun > 0 && (!this.random || this.uRun >= usual.length)) sid = sids[(sids.indexOf(this.lastSid) + 1) % sids.length];
        if (sid !== undefined) {
          this.block = {sid: sid, played: []};
          const k = this.blockNext();
          if (k !== undefined) return this.took(k, 's');
          this.block = null;
        }
      }
      // 2.5.6: at the end of a whole block or of a whole usual pass, a schedule with a share plays its next whole block
      // when that keeps its share of the time closer to what was set (ties: the schedule) — 50 % = new playlist, usual
      // playlist, new, usual …; 75 % = about three times as much time for the new one. Both keep their own order.
      if (Object.keys(shares).length && (ended || (this.lastKind !== 's' && passEnd))) {
        const sid = this.shareTurn(shares, usual, sched);
        if (sid !== undefined) {
          this.block = {sid: sid, played: []};
          const k = this.blockNext();
          if (k !== undefined) return this.took(k, 's');
          this.block = null;
        }
      }
      return this.took(this.nextUsual(usual), 'u');
    }
    if (sched.length && sched.some(k => items[k].only)) {  // 2.5.7: "Само избраното" with a limit, no usual content
      if (this.block) {
        const k = this.blockNext();
        if (k !== undefined) return this.took(k, 's');
        const sid = this.block.sid;
        this.block = null;
        if (this.hold !== sid) { this.hold = sid; this.holdSeq = S.lastSeq; return HOLD; }   // the panel decides
      }
      this.hold = '';
      const sid = items[sched[0]].schedule_id;            // whole passes, in the order of its playlist
      this.block = {sid: sid, played: []};
      const k = this.blockNext();
      if (k !== undefined) return this.took(k, 's');
      this.block = null;
    }
    if (sched.length) {                                   // only schedule clips (e.g. "Само то"): as before
      const due = sched.find(x => undone(items[x]));
      if (due !== undefined) { this.scur = due + 1; return this.took(due, 's'); }
      for (let step = 0; step < n; step++) {
        const k = (this.scur + step) % n;
        if (items[k].schedule_id && wanted(items[k])) { this.scur = k + 1; return this.took(k, 's'); }
      }
      return -1;
    }
    return this.took(this.nextUsual(usual), 'u');
  }
  nextUsual(usual) {
    const items = this.items, n = items.length;
    if (this.random) {
      const fresh = usual.filter(k => !(this.cur && sameItem(items[k], this.cur.item)));
      const from = fresh.length ? fresh : usual;
      return from[Math.floor(Math.random() * from.length)];
    }
    for (let step = 0; step < n; step++) {
      const k = (this.cursor + step) % n;
      if (usual.includes(k)) { this.cursor = k + 1; return k; }
    }
    return usual[0];
  }
  // 2.5.6: the schedule with a share whose next whole block brings the time it has had closest to its share (and
  // closer than a whole pass of the usual playlist would), or undefined = a pass of the usual playlist. The time is
  // what the clips are set to last (their seconds / the video's length), counted since the shares last changed.
  shareTurn(shares, usual, sched) {
    const items = this.items, len = k => Math.max(1, Number(items[k].duration) || 10);
    const dU = usual.reduce((n, k) => n + len(k), 0);
    const T = this.tU + Object.values(this.tS).reduce((a, b) => a + b, 0);
    let best, gain = -1;
    Object.keys(shares).forEach(sid => {
      const mine = sched.filter(k => items[k].schedule_id === sid);
      if (!mine.length) return;
      const p = shares[sid], dS = mine.reduce((n, k) => n + len(k), 0), tS = this.tS[sid] || 0;
      const withS = Math.abs((tS + dS) / (T + dS) - p), withU = Math.abs(tS / (T + dU) - p);
      if (withS <= withU + 1e-9 && withU - withS > gain) { best = sid; gain = withU - withS; }
    });
    return best;
  }
  took(k, kind) {
    const item = this.items[k];
    const len = Math.max(1, Number(item.duration) || 10);                                   // 2.5.6: time shares
    if (kind === 's') this.tS[item.schedule_id] = (this.tS[item.schedule_id] || 0) + len; else this.tU += len;
    if (kind === 's') {
      this.scur = k + 1; this.uRun = 0;
      if (!this.block || this.block.sid !== item.schedule_id) this.block = {sid: item.schedule_id, played: []};   // a cut-in starts it
      this.block.played.push(clipKey(item)); this.lastSid = item.schedule_id;
    } else { this.uRun++; this.lastUsual = item; this.block = null; }
    this.lastKind = kind;
    return k;
  }
  // 2.5.2: the next clip of the schedule block — its clips in the order of its playlist that have not played in this
  // block (repeats of one clip are separate entries; a clip the panel took out after its limit is simply not there)
  blockNext() {
    const b = this.block, items = this.items, t = this.pickAt || nowMs();
    if (!b) return undefined;
    const left = new Map();
    b.played.forEach(key => left.set(key, (left.get(key) || 0) + 1));
    for (let k = 0; k < items.length; k++) {
      const it = items[k];
      if (it.schedule_id !== b.sid || !activeAt(it, t)) continue;
      const key = clipKey(it), n = left.get(key) || 0;
      if (n > 0) { left.set(key, n - 1); continue; }
      return k;
    }
    return undefined;
  }
  // 2.5: a schedule clip with its own start second cuts in exactly then (by the platform clock).
  armEdge() {
    clearTimeout(this.edge);
    if (this.destroyed) return;
    const t = nowMs();
    let soon = Infinity;
    this.items.forEach(i => { const a = i.schedule_id ? stamp(i.start_at) : null; if (a !== null && a > t) soon = Math.min(soon, a); });
    if (isFinite(soon)) this.edge = setTimeout(() => this.onEdge(), Math.min(soon - t + 20, 3600000));
  }
  onEdge() {
    if (this.destroyed || S.paused) return;
    const t = nowMs();
    const k = this.items.findIndex(i => i.schedule_id && stamp(i.start_at) !== null && stamp(i.start_at) <= t && activeAt(i, t) &&
      !this.doneScheduled.has(i.schedule_id + ':' + i.id));
    if (k >= 0 && this.cur && !this.cur.item.schedule_id) this.next(k);
    else if (k >= 0 && !this.cur) this.next();
    this.armEdge();
  }
  // Nothing may play now (all clips outside "Активен от / до"): wake up when the next one starts.
  sleepUntilActive() {
    clearTimeout(this.wake);
    if (this.destroyed || !this.items.length) return;
    const t = nowMs();
    let soon = Infinity;
    this.items.forEach(i => { const a = stamp(i.start_at); if (a !== null && a > t) soon = Math.min(soon, a); });
    const delay = isFinite(soon) ? Math.min(soon - t + 30, 30000) : 30000;
    this.wake = setTimeout(() => { if (!this.cur && !this.destroyed) this.next(); }, Math.max(250, delay));
  }
  async next(forced) {
    clearTimeout(this.timer); clearTimeout(this.wake); clearTimeout(this.preTimer); this.preTimer = null;
    const pre = this.pre; this.pre = null;
    const token = ++this.token;
    const cut = forced >= 0 && forced < this.items.length;
    // 2.6.9: the clip chosen (and loaded) ahead for exactly this moment — same clip list, not a cut-in
    const usePre = !!pre && !pre.dropped && !cut && pre.token === token - 1 && pre.sig === this.sig &&
      pre.k >= 0 && pre.k < this.items.length;
    if (pre && !usePre) this.dropPre(pre, true);
    if (this.destroyed || S.paused) { if (usePre) this.dropPre(pre, true); return; }
    let k;
    if (cut) {                                                                                     // 2.5: cut in now
      k = forced;
      this.hold = '';
      if (this.items[k].schedule_id) this.took(k, 's'); else { this.cursor = forced + 1; this.took(k, 'u'); }
    }
    else if (usePre) k = pre.k;
    else k = this.pick();
    if (k === HOLD) {                                   // 2.5.7: the clip stays; the panel's answer (answer()) or the
      this.timer = setTimeout(() => this.next(), HOLD_MS);   // time-out goes on
      return;
    }
    if (k < 0) { this.stop(); this.sleepUntilActive(); return; }
    const item = this.items[k];
    // One looping video (also repeated entries of it) is restarted in place: no decoder re-init, no black frame.
    if (this.cur && sameItem(this.cur.item, item) && this.cur.node.tagName === 'VIDEO' && this.items.every(i => sameItem(i, item))
        && this.cur.node.getAttribute('src') === item.src) {
      const v = this.cur.node;
      try { v.currentTime = 0; } catch (e) {}
      v.play().catch(() => {});
      this.cur.item = item; this.pos = k;
      this.cur.started = performance.now();
      this.takeover(!!item.fullscreen);
      this.arm(item, v, token);
      return;
    }
    let node;
    try {
      const ready = usePre && pre.ready ? await pre.ready : null;           // 2.6.9: loaded ahead
      if (ready && ready.err) throw ready.err;
      if (ready && ready.node) {
        node = ready.node;
        if (token === this.token && (node.tagName === 'VIDEO' || node.tagName === 'AUDIO')) await this.startMedia(node);
      } else node = await this.prepare(item);
    } catch (err) {
      if (token !== this.token) return;
      this.fails++;
      // A slow first start (cold disk, several zones at once) is retried quietly; a repeated failure is reported.
      if (this.fails >= 2 || !/timeout/.test(err.message)) reportError('zone ' + this.id + ' item ' + item.id + ': ' + err.message);
      this.timer = setTimeout(() => this.next(), this.fails > this.items.length ? 5000 : 200);
      return;
    }
    if (token !== this.token || this.destroyed || S.paused) { freeMedia(node); return; }
    this.fails = 0;
    this.show(node, item, k);
    this.arm(item, node, token);
  }
  // 2.6.9: a video loaded ahead starts only when it comes on the screen
  async startMedia(node) {
    try { await node.play(); }
    catch (err) {
      if (!node.muted) { node.muted = true; await node.play().catch(() => {}); }   // autoplay policy fallback
    }
  }
  async prepare(item, ahead) {
    const fit = item.fullscreen ? (item.fit || 'cover') : (this.opts.fit || item.fit || 'cover');
    let node;
    if (item.type === 'video' || item.type === 'audio') {
      node = document.createElement(item.type);
      node.preload = 'auto';
      node.playsInline = true;
      node.muted = !this.opts.sound;
      node.src = item.src;
      node.className = 'sb-slot';
      node.style.objectFit = fit;
      this.el.appendChild(node);
      await withTimeout(new Promise((resolve, reject) => {
        if (node.readyState >= 3) return resolve();
        node.addEventListener('canplay', resolve, {once: true});
        node.addEventListener('error', () => reject(new Error('decode error ' + (node.error && node.error.code))), {once: true});
      }), this.fails ? 30000 : 20000, 'media load').catch(err => { freeMedia(node); throw err; });
      if (!ahead) await this.startMedia(node);
      return node;
    }
    if (item.type === 'image') {
      node = new Image();
      node.className = 'sb-slot';
      node.style.objectFit = fit;
      node.alt = '';
      node.src = item.src;
      await withTimeout(node.decode(), 20000, 'image decode');
      this.el.appendChild(node);
      return node;
    }
    node = document.createElement('div');
    node.className = 'sb-slot sb-doc';
    node.textContent = item.name || '';
    this.el.appendChild(node);
    return node;
  }
  // "На цял екран": while such a clip plays, its zone covers the whole screen, above every other zone.
  takeover(on) { this.el.classList.toggle('sb-takeover', !!on); }
  // 2.6.8: a picture / video of another shape than its zone is shown whole on the zone's own background — black unless
  // the zone has a colour. No blurred copy behind it any more (2.6.3–2.6.7 had one); this only clears an old one.
  backdrop() {
    clearInterval(this.bdTimer); this.bdTimer = null;
    if (this.bd) { this.bd.remove(); this.bd = null; }
  }
  show(node, item, k) {
    const transition = item.transition || 'fade';
    const old = this.cur && this.cur.node;
    // 2.6.4: the first picture of a zone after a (re)start comes straight — black, then the picture, no effect
    if (transition === 'none' || !old) node.classList.add('sb-cut');
    if (transition === 'slide' && old) node.classList.add('sb-slide');
    this.cur = {item, node, started: performance.now()};
    this.pos = k;
    clearTimeout(S.idleTimer); curtain(false);                   // 2.6.5: something plays again
    this.takeover(!!item.fullscreen);
    this.backdrop();                                             // 2.6.8: black around it (clears an old blurred copy)
    this.stall = {pos: -1, since: performance.now(), count: 0};
    requestAnimationFrame(() => requestAnimationFrame(() => {
      node.classList.add('sb-on');
      if (!S.shown) S.shown = true;                                  // 2.5.3: the first picture is on the screen
      clearTimeout(S.healthSoon); S.healthSoon = setTimeout(health, 60);   // 2.6.6: a new clip — the agent hears it at once
    }));
    if (old && old !== node) setTimeout(() => freeMedia(old), transition === 'none' ? 0 : 600);
  }
  /* "Време (сек)": images and documents stay exactly that long. A video plays to its end when the time
   * equals its length (the default), is cut when the time is shorter and repeats when it is longer.
   * 2.6.9: a video about as long as its time (±0.75 s) ends at its set time or at its own end, whichever is later,
   * and at most 0.3 s after its own length — a video that stalls or opens late no longer holds the screen.
   * "Активен до" ends the clip at that second. Called again when the settings change mid-clip. */
  arm(item, node, token) {
    clearTimeout(this.timer);
    if (!this.cur || this.cur.node !== node) return;
    const elapsed = (performance.now() - this.cur.started) / 1000;
    const want = Math.max(1, Number(item.duration) || 10);
    let limit = want, natural = 0;
    if (node.tagName === 'VIDEO' || node.tagName === 'AUDIO') {
      natural = isFinite(node.duration) && node.duration > 0 ? node.duration : 0;
      node.onended = () => this.complete(token, true);
      node.onerror = () => this.complete(token, false);
      if (natural && want > natural + 0.75) node.loop = true;
      else {
        node.loop = false;
        if (!natural) limit = null;                                // its length is not known: its end
        else if (want >= natural - 0.75) {
          limit = natural > want ? natural + 0.3 : want;           // 2.6.9
          const cur = this.cur;
          // its own end before the set time (a slightly shorter video): the last frame stays to the set time
          node.onended = () => { if (this.cur === cur && (performance.now() - cur.started) / 1000 >= want - 0.1) this.complete(token, true); };
        }
      }
    }
    const end = stamp(item.end_at);
    let left = limit === null ? Infinity : limit - elapsed;
    if (end !== null) left = Math.min(left, (end - nowMs()) / 1000);
    if (isFinite(left)) {
      this.timer = setTimeout(() => this.complete(token, true), Math.max(0, left) * 1000);
    } else {
      const guard = Math.max(natural, want) + 15 - elapsed;        // a file that never reports its end
      this.timer = setTimeout(() => this.complete(token, false), Math.max(1, guard) * 1000);
    }
    // 2.6.9: the next clip is chosen and loaded PRE_LEAD seconds before this one ends (a short clip: at once)
    clearTimeout(this.preTimer); this.preTimer = null;
    const endsIn = isFinite(left) ? left : (natural ? Math.max(0, natural - elapsed) : null);
    if (endsIn !== null && !this.pre) {
      const endAt = nowMs() + Math.max(0, endsIn) * 1000;
      this.preTimer = setTimeout(() => this.prefetch(token, endAt), Math.max(0, endsIn - PRE_LEAD) * 1000);
    }
  }
  complete(token, played) {
    if (token !== this.token || !this.cur) return;
    const item = this.cur.item;
    if (played) {
      const seq = item.schedule_id ? (S.lastSeq = Math.max(Date.now() * 1000, S.lastSeq + 1)) : 0;   // 2.5.7
      post('/local/event', {media_id: item.id, schedule_id: item.schedule_id || null, seq: seq,
        duration: Math.max(1, (performance.now() - this.cur.started) / 1000)});
    }
    if (item.schedule_id) this.doneScheduled.add(item.schedule_id + ':' + item.id);
    this.next();
  }
  checkStall() {
    const cur = this.cur;
    if (!cur || S.paused || cur.node.tagName !== 'VIDEO' || cur.node.ended || cur.node.paused && cur.node.readyState < 2) {
      if (cur && cur.node.tagName === 'VIDEO' && cur.node.paused && !cur.node.ended && !S.paused) cur.node.play().catch(() => {});
      return;
    }
    const v = cur.node, t = performance.now();
    if (Math.abs(v.currentTime - this.stall.pos) > 0.05) { this.stall.pos = v.currentTime; this.stall.since = t; return; }
    if (t - this.stall.since < 10000) return;
    this.stall.count++;
    this.stall.since = t;
    reportError('zone ' + this.id + ': video stalled at ' + v.currentTime.toFixed(1) + 's (' + this.stall.count + ')');
    if (this.stall.count >= 2) { this.complete(this.token, false); return; }
    try { v.currentTime = v.currentTime + 0.2; v.play().catch(() => {}); } catch (e) {}
  }
  snapshot() {
    const c = this.cur;
    // 2.6.6: e = seconds the clip has been on the screen (the panel's „Гледай“ shows it from the same second)
    return c ? {item: c.item.id, type: c.item.type, t: c.node.currentTime || 0, e: Math.round((performance.now() - c.started) / 100) / 10, items: this.items.length,
      fullscreen: !!c.item.fullscreen, remote: /\/remote\//.test(c.node.getAttribute('src') || '')}
      : {item: null, items: this.items.length};
  }
  stop() {
    this.dropPre(undefined, true);                               // 2.6.9
    clearTimeout(this.timer);
    clearInterval(this.bdTimer); this.bdTimer = null;            // 2.6.3
    if (this.bd) { this.bd.remove(); this.bd = null; }
    this.token++;
    if (this.cur) { freeMedia(this.cur.node); this.cur = null; }
    this.pos = -1;
    this.takeover(false);
    Array.from(this.el.querySelectorAll('.sb-slot')).forEach(freeMedia);
    if (!this.destroyed) idleCheck();                            // 2.6.5
  }
  destroy() {
    this.destroyed = true;
    clearInterval(this.watch);
    clearTimeout(this.wake); clearTimeout(this.edge);
    this.stop();
  }
}

/* ------------------------------------------------------------------ layout */
function stageSize() {
  return {w: stage.clientWidth || window.innerWidth, h: stage.clientHeight || window.innerHeight};
}
function applyRotation(rotation, background) {
  const r = [0, 90, 180, 270].includes(Number(rotation)) ? Number(rotation) : 0;
  const style = stage.style;
  style.background = S.letterbox ? '#000' : (background || '#000');
  if (r === 90 || r === 270) {
    style.width = window.innerHeight + 'px'; style.height = window.innerWidth + 'px';
    style.left = ((window.innerWidth - window.innerHeight) / 2) + 'px';
    style.top = ((window.innerHeight - window.innerWidth) / 2) + 'px';
  } else {
    style.width = '100vw'; style.height = '100vh'; style.left = '0'; style.top = '0';
  }
  style.transform = r ? 'rotate(' + r + 'deg)' : 'none';
}
function geometry(w) {
  return [w.id, w.type, Number(w.x) || 0, Number(w.y) || 0, Number(w.w) || 0, Number(w.h) || 0].join('|');
}
function zoneBg(v) {          // 2.6: the same backdrop around the picture in every zone: black, unless the zone has a real colour
  const s = String(v || '').replace(/\s+/g, '').toLowerCase();
  if (!s) return '#000';                       // 2.6.2: see-through stays see-through (overlapping zones)
  return v;
}
// 2.6.2: the media zones of a template tile the screen. Zones that overlap are split in the middle of the overlap (no
// zone hides another; a zone inside another — picture in picture — stays), gaps of up to 8 % between zones and to the
// edge of the screen close (no line between the parts of a split screen), seams within 3 % of each other become one line,
// and the edges land on whole pixels (buildLayout). A gap with a text / clock / bar of the template in it stays open.
// Returns layer -> {x1, y1, x2, y2} in % of the template.
function snapZones(widgets) {
  const GAP = 8, ALIGN = 3;
  const rect = w => { const x = Number(w.x) || 0, y = Number(w.y) || 0; return {x1: x, y1: y, x2: x + (Number(w.w) || 0), y2: y + (Number(w.h) || 0)}; };
  const z = [], others = [];
  widgets.forEach(w => { if (!w) return; if (w.type === 'media_zone') z.push(Object.assign({w}, rect(w))); else others.push(rect(w)); });
  const was = z.map(q => Object.assign({}, q));
  const span = (a1, a2, b1, b2) => Math.min(a2, b2) - Math.max(a1, b1);
  const meets = (p, q) => span(p.x1, p.x2, q.x1, q.x2) > 0 && span(p.y1, p.y2, q.y1, q.y2) > 0;
  const inside = (p, q) => p.x1 >= q.x1 && p.y1 >= q.y1 && p.x2 <= q.x2 && p.y2 <= q.y2;
  // something of the template in this strip that did not already lie over these zones (it would get covered)
  const blocked = (strip, idx) => others.some(o => meets(o, strip) && !idx.some(k => meets(o, was[k]))) ||
    z.some((q, k) => !idx.includes(k) && meets(q, strip));
  const pip = (i, j) => inside(was[i], was[j]) || inside(was[j], was[i]);
  const sx = [], sy = [];
  // 1. overlaps: split in the middle, across the thinner side of the overlap
  for (let i = 0; i < z.length; i++) for (let j = i + 1; j < z.length; j++) {
    if (pip(i, j)) continue;
    const A = was[i], B = was[j], ox = span(A.x1, A.x2, B.x1, B.x2), oy = span(A.y1, A.y2, B.y1, B.y2);
    if (ox <= 0 || oy <= 0) continue;
    if (ox <= oy) {
      const [l, r] = A.x1 + A.x2 <= B.x1 + B.x2 ? [z[i], z[j]] : [z[j], z[i]], m = (Math.max(A.x1, B.x1) + Math.min(A.x2, B.x2)) / 2;
      l.x2 = m; r.x1 = m; sx.push([l, 'x2'], [r, 'x1']);
    } else {
      const [t, b] = A.y1 + A.y2 <= B.y1 + B.y2 ? [z[i], z[j]] : [z[j], z[i]], m = (Math.max(A.y1, B.y1) + Math.min(A.y2, B.y2)) / 2;
      t.y2 = m; b.y1 = m; sy.push([t, 'y2'], [b, 'y1']);
    }
  }
  // 2. gaps between neighbours: they meet in the middle
  for (let i = 0; i < z.length; i++) for (let j = 0; j < z.length; j++) {
    if (i === j || pip(i, j)) continue;
    const a = z[i], b = z[j];
    const gx = b.x1 - a.x2, oy = span(a.y1, a.y2, b.y1, b.y2);
    if (gx > 0 && gx <= GAP && oy > 0 && !blocked({x1: a.x2, x2: b.x1, y1: Math.max(a.y1, b.y1), y2: Math.min(a.y2, b.y2)}, [i, j])) {
      a.x2 = b.x1 = (a.x2 + b.x1) / 2; sx.push([a, 'x2'], [b, 'x1']);
    }
    const gy = b.y1 - a.y2, ox = span(a.x1, a.x2, b.x1, b.x2);
    if (gy > 0 && gy <= GAP && ox > 0 && !blocked({y1: a.y2, y2: b.y1, x1: Math.max(a.x1, b.x1), x2: Math.min(a.x2, b.x2)}, [i, j])) {
      a.y2 = b.y1 = (a.y2 + b.y1) / 2; sy.push([a, 'y2'], [b, 'y1']);
    }
  }
  // 3. seams close to each other become one line (never both sides of one zone)
  [[sx, ALIGN], [sy, ALIGN]].forEach(([sides, near]) => {
    sides.sort((p, q) => p[0][p[1]] - q[0][q[1]]);
    let group = [];
    const flush = () => { if (group.length) { const m = group.reduce((s, [q, k]) => s + q[k], 0) / group.length; group.forEach(([q, k]) => { q[k] = m; }); } group = []; };
    sides.forEach(side => {
      if (group.length && (side[0][side[1]] - group[0][0][group[0][1]] > near || group.some(([q, k]) => q === side[0] && k !== side[1]))) flush();
      group.push(side);
    });
    flush();
  });
  // 4. the edges of the screen
  z.forEach((q, k) => {
    if (q.x1 > 0 && q.x1 <= GAP && !blocked({x1: 0, x2: q.x1, y1: q.y1, y2: q.y2}, [k])) q.x1 = 0;
    if (q.y1 > 0 && q.y1 <= GAP && !blocked({y1: 0, y2: q.y1, x1: q.x1, x2: q.x2}, [k])) q.y1 = 0;
    if (q.x2 < 100 && q.x2 >= 100 - GAP && !blocked({x1: q.x2, x2: 100, y1: q.y1, y2: q.y2}, [k])) q.x2 = 100;
    if (q.y2 < 100 && q.y2 >= 100 - GAP && !blocked({y1: q.y2, y2: 100, x1: q.x1, x2: q.x2}, [k])) q.y2 = 100;
  });
  return new Map(z.map(q => [q.w, q]));
}
function zoneItems(m, id) {
  if (id === 'zone-main') return m.items || [];
  return (m.zones || {})[id] || [];
}
function soundFor(isMain) {
  const audio = (S.st && S.st.audio) || 'main';
  return audio === 'all' || (audio === 'main' && isMain);
}

function buildLayout(m) {
  const layout = m.layout && Array.isArray(m.layout.widgets) ? m.layout : null;
  const widgets = layout ? layout.widgets : [];
  const root = document.createElement('div');
  root.className = 'sb-root';
  root.style.background = (layout && layout.background) || m.background || '#000';
  const keep = {};
  const {w: sw, h: sh} = stageSize();
  const LW = layout ? (Number(layout.width) || 1920) : 0, LH = layout ? (Number(layout.height) || 1080) : 0;
  const scale = layout ? Math.min(sw / LW, sh / LH) : 1;
  // The actual rotated display viewport is the canvas; the template resolution is only a design reference.
  S.letterbox = false;
  stage.style.background = m.background || '#000';
  Object.assign(root.style, {top:'0',right:'0',bottom:'0',left:'0',inset:'0',width:'100%',height:'100%'});
  const RW = sw, RH = sh;
  const snapped = (layout && layout.geometry_mode) === 'exact'   // 2.6.17: no ?. (old Android WebView)
    ? new Map(widgets.filter(w => w.type === 'media_zone').map(w => {const x=Number(w.x)||0,y=Number(w.y)||0;return [w,{x1:x,y1:y,x2:x+(Number(w.w)||0),y2:y+(Number(w.h)||0)}];}))
    : snapZones(widgets), px = (v, n) => Math.round(v / 100 * n);
  const locale = ['bg', 'en', 'fr', 'de'].includes(m.locale) ? m.locale : 'bg';
  clearInterval(S.clockTimer); clearInterval(S.weatherTimer);
  const clocks = [], weathers = [];
  let hasMain = false;
  widgets.forEach((layer, index) => {
    const props = layer.props || {};
    const kind = layer.type;
    if (kind === 'media_zone') {
      const id = String(layer.id || 'zone-' + index);
      if (id === 'zone-main') hasMain = true;
      const fit = ['cover','fill','contain'].includes(props.fit) ? props.fit : 'cover';
      const key = geometry(layer) + '|' + fit;
      let zone = S.zones[id];
      if (zone && zone.geom === key) {
        delete S.zones[id];
        zone.opts.sound = soundFor(id === 'zone-main');
        zone.opts.fit = fit;
      } else {
        if (zone) { zone.destroy(); zone.el.remove(); delete S.zones[id]; }
        const el = document.createElement('div');
        el.className = 'sb-layer sb-zone';
        zone = new Zone(id, el, {sound: soundFor(id === 'zone-main'), fit});
        zone.geom = key;
      }
      const el = zone.el;
      const g = snapped.get(layer), L = px(g.x1, RW), T = px(g.y1, RH);
      Object.assign(el.style, {left: L + 'px', top: T + 'px',
        width: Math.max(0, px(g.x2, RW) - L) + 'px', height: Math.max(0, px(g.y2, RH) - T) + 'px',
        background: zoneBg(props.background), zIndex: String(index + 1)});
      keep[id] = zone;
      root.appendChild(el);
      return;
    }
    const el = document.createElement('div');
    el.className = 'sb-layer sb-' + kind;
    Object.assign(el.style, {left: (Number(layer.x) || 0) + '%', top: (Number(layer.y) || 0) + '%',
      width: (Number(layer.w) || 0) + '%', height: (Number(layer.h) || 0) + '%', zIndex: String(index + 1),
      color: props.color || '#fff', background: props.background || 'transparent', textAlign: props.align || 'center',
      justifyContent: props.align === 'left' ? 'flex-start' : props.align === 'right' ? 'flex-end' : 'center',
      fontSize: Math.max(12, Math.min(200, Number(props.font_size || 40) * scale)) + 'px',
      fontWeight: props.bold ? '700' : '', borderRadius: props.radius ? props.radius + 'px' : ''});
    if (kind === 'text') {
      el.textContent = textFor(props.text, locale);
    } else if (kind === 'ticker') {
      const box = document.createElement('div'); box.className = 'sb-ticker';
      const track = document.createElement('span'); track.className = 'sb-ticker-track';
      track.textContent = textFor(props.text, locale);
      box.appendChild(track); el.appendChild(box);
      requestAnimationFrame(() => {
        const cw = box.clientWidth, tw = track.scrollWidth;
        const seconds = Math.max(5, Number(props.speed) || 30);
        if (track.animate) track.animate([{transform: 'translateX(' + cw + 'px)'}, {transform: 'translateX(' + (-tw) + 'px)'}],
          {duration: seconds * 1000, iterations: Infinity});
      });
    } else if (kind === 'clock' || kind === 'date') {
      const tz = props.timezone && props.timezone !== 'auto' ? props.timezone : (m.timezone || undefined);
      const opts = kind === 'clock'
        ? {timeZone: tz, hour: '2-digit', minute: '2-digit', second: props.show_seconds === false ? undefined : '2-digit',
          hour12: props.format === '12'}
        : {timeZone: tz, day: '2-digit', month: '2-digit', year: 'numeric'};
      let fmt;
      try { fmt = new Intl.DateTimeFormat(locale, opts); } catch (e) { fmt = new Intl.DateTimeFormat(locale, Object.assign({}, opts, {timeZone: undefined})); }
      const tick = () => { el.textContent = fmt.format(new Date(Date.now() + S.offset)); };
      tick(); clocks.push(tick);
    } else if (kind === 'shape') {
      el.style.background = props.background || props.color || '#348bda';
    } else if (kind === 'progress') {
      const track = document.createElement('div'); track.className = 'sb-progress-track';
      const fill = document.createElement('div'); fill.className = 'sb-progress-fill';
      fill.style.width = Math.max(0, Math.min(100, Number(props.value || 70))) + '%';
      fill.style.background = props.color || '#4bbcf1';
      track.appendChild(fill); el.appendChild(track);
    } else if (kind === 'image') {
      const img = document.createElement('img');
      img.style.cssText = 'width:100%;height:100%;object-fit:' + (props.fit || 'contain');
      img.dataset.media = props.image_media_id || '';
      const src = (S.st.media || {})[props.image_media_id];
      if (src) img.src = src;
      el.appendChild(img);
    } else if (kind === 'qr') {
      const img = document.createElement('img');
      img.style.cssText = 'height:94%;max-width:98%;object-fit:contain';
      const text = typeof props.text === 'string' ? props.text : textFor(props.text, locale);
      img.src = '/local/qr?text=' + encodeURIComponent(text || '');
      img.onerror = () => { el.textContent = ''; };
      el.appendChild(img);
    } else if (kind === 'weather') {
      const draw = weatherView(el, props);            // 2.6.15
      const lat = Number(props.lat), lon = Number(props.lon);
      if (isFinite(lat) && isFinite(lon) && Math.abs(lat) <= 90 && Math.abs(lon) <= 180) {
        const update = () => fetch('/local/weather?lat=' + lat + '&lon=' + lon + '&v=2').then(r => r.ok ? r.json() : null)
          .then(w => { if (w && isFinite(Number(w.temperature))) { try { draw(w); } catch (e) { /* the old look stays */ } } })
          .catch(() => {});
        update(); weathers.push(update);
      }
    }
    root.appendChild(el);
  });
  // No explicit main zone: main playlist fills the screen underneath the template (same as the web player).
  if (!hasMain && (m.items || []).length) {
    let zone = S.zones['zone-main'];
    const key = 'fullscreen-main-adaptive';
    if (zone && zone.geom === key) delete S.zones['zone-main'];
    else {
      if (zone) { zone.destroy(); zone.el.remove(); delete S.zones['zone-main']; }
      const el = document.createElement('div');
      el.className = 'sb-layer sb-zone';
      zone = new Zone('zone-main', el, {sound: soundFor(true)});
      zone.geom = key;
    }
    Object.assign(zone.el.style, {left: '0', top: '0', width: '100%', height: '100%', zIndex: '0'});
    keep['zone-main'] = zone;
    root.insertBefore(zone.el, root.firstChild);
  }
  Object.values(S.zones).forEach(z => { z.destroy(); z.el.remove(); });   // zones that no longer exist
  S.zones = keep;
  if (S.root) S.root.remove();
  stage.appendChild(root);
  S.root = root;
  if (clocks.length) S.clockTimer = setInterval(() => clocks.forEach(fn => { try { fn(); } catch (e) {} }), 1000);
  if (weathers.length) S.weatherTimer = setInterval(() => weathers.forEach(fn => fn()), 600000);
}

function updateZones(m) {
  Object.entries(S.zones).forEach(([id, zone]) => zone.setItems(zoneItems(m, id), m.random));
}
function refreshImageWidgets() {
  if (!S.root) return;
  S.root.querySelectorAll('img[data-media]').forEach(img => {
    const src = (S.st.media || {})[img.dataset.media];
    if (src && img.getAttribute('src') !== src) img.src = src;
  });
}
function teardown() {
  clearTimeout(S.idleTimer); curtain(false);                     // 2.6.5: the overlay is black itself
  Object.values(S.zones).forEach(z => { z.destroy(); z.el.remove(); });
  S.zones = {};
  clearInterval(S.clockTimer); clearInterval(S.weatherTimer);
  if (S.root) { S.root.remove(); S.root = null; }
  S.layoutSig = '';
}
// 2.6.5: nothing to show — every video zone is empty (a schedule is over, its limit is reached, a clip's
// „Активен от / до“ is not now) and the template has no picture and no text: the whole screen is plain black, not
// the template's colours, until a clip may play again (the panel 0.30.5 sends a black manifest when nothing is left)
function staticContent(m) {
  return ((m && m.layout && m.layout.widgets) || []).some(w => {
    const p = (w && w.props) || {};
    if (w.type === 'image') return !!p.image_media_id;
    if (w.type === 'text' || w.type === 'ticker' || w.type === 'qr') {
      const t = p.text;
      return t && typeof t === 'object' ? Object.values(t).some(v => String(v || '').trim()) : !!String(t || '').trim();
    }
    return false;
  });
}
function curtain(on) {
  let el = S.curtainEl;
  if (!el) {
    el = S.curtainEl = document.createElement('div');
    el.style.cssText = 'position:fixed;top:0;right:0;bottom:0;left:0;inset:0;background:#000;z-index:2000;display:none;cursor:none';
    document.body.appendChild(el);
  }
  el.style.display = on ? 'block' : 'none';
}
function idleCheck() {
  clearTimeout(S.idleTimer);
  S.idleTimer = setTimeout(() => {
    const zones = Object.values(S.zones);
    const preview = !!(S.st && S.st.manifest && S.st.manifest.template_preview);   // the panel's template editor: zones stay seen
    curtain(!preview && !S.paused && !!S.root && zones.length > 0 && !zones.some(z => z.cur) && !S.hasStatic);
  }, 400);                                   // a zone that goes on to its next clip at once is not "empty"
}
// 2.6.4: in the first 15 s of a start the screen is plain black — a text only when the state lasts
function showOverlay(text) {
  overlay.classList.remove('hidden');
  clearTimeout(S.overlayTimer);
  const wait = Math.max(0, 15000 - performance.now());
  if (!text || !wait) { overlayText.textContent = text || ''; return; }
  overlayText.textContent = '';
  S.overlayTimer = setTimeout(() => { overlayText.textContent = text; }, wait);
}
function hideOverlay() { clearTimeout(S.overlayTimer); overlay.classList.add('hidden'); }

function layoutSignature(m) {
  const {w, h} = stageSize();
  return JSON.stringify({layout: m.layout || null, bg: m.background, rot: m.rotation, locale: m.locale,
    tz: m.timezone, audio: S.st.audio, main: !!(m.items || []).length, w, h});
}

function apply(st) {
  S.st = st;
  S.offset = Number(st.time_offset_ms) || 0;
  if (S.reloadSeq === null) S.reloadSeq = st.reload_seq;
  else if (st.reload_seq !== S.reloadSeq) { location.reload(); return; }
  const m = st.manifest;
  if (st.paused) {
    S.paused = true;
    teardown(); showOverlay('');
    return;
  }
  S.paused = false;
  if (!m) { teardown(); showOverlay(st.paired ? 'Изчаква се синхронизация на съдържанието…' : 'Устройството не е сдвоено'); return; }
  if (st.offline_expired) { teardown(); showOverlay('Офлайн периодът е изтекъл — няма връзка със сървъра'); return; }
  if (m.out_of_hours) { teardown(); showOverlay(''); return; }
  applyRotation(m.rotation, m.background);
  S.hasStatic = staticContent(m);                                // 2.6.5
  const sig = layoutSignature(m);
  if (sig !== S.layoutSig) { buildLayout(m); S.layoutSig = sig; }
  else refreshImageWidgets();
  updateZones(m);
  idleCheck();
  const answered = Number(st.answered_seq) || 0;                    // 2.5.7: the panel's answer after a pass
  if (answered) Object.values(S.zones).forEach(z => z.answer(answered));
  const anything = Object.values(S.zones).some(z => z.items.length) || (m.layout && (m.layout.widgets || []).length);
  if (anything) hideOverlay(); else showOverlay('Няма назначено съдържание');
}

function playbackState() {
  const st = S.st;
  if (!st) return 'idle';
  if (S.paused) return 'paused';
  if (!st.manifest || st.offline_expired || st.manifest.out_of_hours) return 'idle';
  return Object.values(S.zones).some(z => z.cur) ? 'playing' : 'idle';
}
function health() {
  const zones = {};
  Object.entries(S.zones).forEach(([id, z]) => { zones[id] = z.snapshot(); });
  return post('/local/health', {rev: S.st ? S.st.rev : 0, playback: playbackState(), shown: !!S.shown, zones, errors: S.errors,
    size: [window.innerWidth, window.innerHeight], vis: document.visibilityState,
    screen: {w: screen.width, h: screen.height, dpr: window.devicePixelRatio || 1}});
}

async function loop() {
  for (;;) {
    try {
      const r = await fetch('/local/wait?rev=' + S.rev, {cache: 'no-store'});
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const st = await r.json();
      const changed = st.rev !== S.rev;
      S.rev = st.rev;
      if (changed) { try { apply(st); } catch (err) { reportError('apply: ' + err.message); teardown(); } health(); }
    } catch (err) {
      await sleep(2000);      // agent restarting: keep showing current content
    }
  }
}

let resizeTimer = null;
window.addEventListener('resize', () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => { if (S.st) { S.layoutSig = ''; apply(S.st); } }, 400);
});
setInterval(health, 5000);
document.addEventListener('visibilitychange', () => health());   // the agent learns at once when the window is covered
fetch('/local/state', {cache: 'no-store'}).then(r => r.json()).then(st => { S.rev = st.rev; apply(st); health(); })
  .catch(() => {}).finally(loop);
