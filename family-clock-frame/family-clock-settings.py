#!/usr/bin/env python3
"""Family clock frame settings page.

Open http://<frame address>:8080 on a phone or computer on the same Wi-Fi. Protected by the frame password
(the HOTSPOT_PASSWORD on the label on the back). Lets someone paste a new setup code (copied from
their own clock page), change the clock login's password, or restart the clock.
Runs as the unprivileged 'family-clock' user; may only restart the clock service (see sudoers file).
"""
import base64, hmac, html, json, os, re, secrets, subprocess, sys, tempfile, threading, time, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONF = os.environ.get('FAMILY_CLOCK_CONF', '/etc/family-clock/family-clock.conf')
PORT = 8080
MAX_TRIES, LOCK_SECONDS = 5, 600
fails = []          # times of recent wrong passwords
tokens = {}         # editing sessions handed to the clock page: token -> expiry time
TOKEN_SECONDS = 2 * 3600
REPO, ASSET = 'Jachzach/family_clock', 'family-clock-frame.zip'   # updates: releases on this repo that carry this file
VERSION_FILE = '/usr/local/share/family-clock/VERSION'
BOOT = '/boot/firmware' if os.path.isdir('/boot/firmware') else '/boot'
latest = {'checked': 0, 'tag': '', 'notes': '', 'error': ''}


def installed_version():
    try:
        return open(VERSION_FILE).read().strip()
    except OSError:
        return ''


def vkey(v):
    return tuple(int(n) for n in re.findall(r'\d+', v or '')) or (0,)


def check_updates(force=False):
    """Newest release on GitHub that carries the frame software (checked at most every 6 hours)."""
    if not force and time.time() - latest['checked'] < 6 * 3600:
        return
    latest['checked'] = time.time()
    try:
        req = urllib.request.Request(f'https://api.github.com/repos/{REPO}/releases?per_page=20',
                                     headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'family-clock-frame'})
        for r in json.load(urllib.request.urlopen(req, timeout=15)):
            if not r.get('draft') and not r.get('prerelease') and any(a.get('name') == ASSET for a in r.get('assets', [])):
                latest.update(tag=r.get('tag_name', ''), notes=(r.get('body') or '').strip()[:600], error='')
                return
        latest.update(tag='', notes='', error='')
    except Exception as e:
        latest['error'] = 'Could not check for updates (is the frame online?)'
        log(f'update check failed: {e}')


def update_status():
    try:
        return open(os.path.join(BOOT, 'family-clock-update.status')).read().strip()
    except OSError:
        return ''


def read_conf():
    vals = {}
    try:
        for line in open(CONF, encoding='utf-8'):
            if '=' in line and not line.lstrip().startswith('#'):
                k, v = line.rstrip('\n').split('=', 1)
                vals[k.strip()] = v
    except OSError:
        pass
    return vals


def write_conf(changes):
    lines = open(CONF, encoding='utf-8').read().splitlines()
    done = set()
    for i, line in enumerate(lines):
        k = line.split('=', 1)[0].strip()
        if k in changes and not line.lstrip().startswith('#'):
            lines[i] = f'{k}={changes[k]}'
            done.add(k)
    lines += [f'{k}={v}' for k, v in changes.items() if k not in done]
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(CONF))
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONF)
    keep_on_card()


def keep_on_card():
    """With SD card protection on, the card is read-only and saves only live in memory until the next
    restart. This copies the settings file onto the card itself (does nothing when protection is off)."""
    try:
        r = subprocess.run(['sudo', '-n', '/usr/local/bin/family-clock-protect', 'keep', 'settings'], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            log('could not keep the settings on the SD card: ' + (r.stderr or '').strip())
    except Exception as e:
        log(f'could not keep the settings on the SD card: {e}')


def wifi_name():
    try:
        out = subprocess.run(['nmcli', '-t', '-f', 'active,ssid', 'dev', 'wifi'], capture_output=True, text=True, timeout=10).stdout
        return next((l.split(':', 1)[1] for l in out.splitlines() if l.startswith('yes:')), '')
    except Exception:
        return ''


def wifi_signal():
    """Signal strength of the Wi-Fi the frame is on, 0-100 (None if unknown)."""
    try:
        out = subprocess.run(['nmcli', '-t', '-f', 'active,signal', 'dev', 'wifi'], capture_output=True, text=True, timeout=10).stdout
        line = next((l for l in out.splitlines() if l.startswith('yes:')), '')
        return int(line.split(':', 1)[1]) if line else None
    except Exception:
        return None


def feed_reachable():
    """Can the frame reach the family's message server? (A plain connection test; nothing is sent.)"""
    import socket
    d = decode(read_conf().get('SETUP_CODE', '')) or {}
    host, port = d.get('host', ''), int(d.get('port') or 8084)
    if not host:
        return None
    try:
        socket.create_connection((host, port), timeout=4).close()
        return True
    except OSError:
        return False


def protection_on():
    try:
        return any(l.split()[1] == '/' and l.split()[2] == 'overlay' for l in open('/proc/mounts'))
    except Exception:
        return None


def cpu_temp():
    try:
        return int(open('/sys/class/thermal/thermal_zone0/temp').read()) / 1000
    except Exception:
        return None


def power_ok():
    """False if the Pi has seen low power since it started (vcgencmd get_throttled), None if it can't tell."""
    try:
        out = subprocess.run(['vcgencmd', 'get_throttled'], capture_output=True, text=True, timeout=5).stdout
        bits = int(out.strip().split('=')[1], 16)
        return not (bits & 0x50005)   # under-voltage or throttling, now or since boot
    except Exception:
        return None


def uptime_text():
    try:
        sec = float(open('/proc/uptime').read().split()[0])
    except Exception:
        return ''
    return ago(sec, suffix='')


def ago(sec, suffix=' ago'):
    if sec < 90:
        return 'just now' if suffix else 'under a minute'
    for size, unit in ((86400, 'day'), (3600, 'hour'), (60, 'minute')):
        if sec >= size:
            n = int(sec // size)
            return f'{n} {unit}{"s" if n != 1 else ""}{suffix}'


seen = {'at': 0, 'updated': ''}   # the clock screen reports here each time a family update arrives (see /seen)


def health():
    """Rows for the Frame Health card: (dot colour, label, value, advice or '')."""
    rows = []
    name, sig = wifi_name(), wifi_signal()
    if not name:
        rows.append(('red', 'Wi-Fi', 'not connected', 'The frame shows a Set up Wi-Fi screen. Follow the steps on it.'))
    else:
        word = 'strong' if sig is None or sig >= 60 else 'OK' if sig >= 35 else 'weak'
        rows.append(('green' if word != 'weak' else 'amber', 'Wi-Fi', f'{html.escape(name)} ({word}{f", {sig}%" if sig is not None else ""})',
                     '' if word != 'weak' else 'A weak signal can delay updates. Try moving the router or the frame closer.'))
    feed = feed_reachable()
    if feed is not None:
        rows.append(('green' if feed else 'red', 'Family updates', 'can reach the server' if feed else 'cannot reach the server',
                     '' if feed else 'Check the internet is working on another device. If it is, try Restart the clock below.'))
    if seen['at']:
        age = time.time() - seen['at']
        rows.append(('green' if age < 6 * 3600 else 'amber', 'Last update shown', ago(age),
                     '' if age < 6 * 3600 else 'Updates arrive whenever someone moves, so a quiet day is normal. If people have moved, try Restart the clock.'))
    rows.append(('green' if clock_running() else 'amber', 'Clock screen', 'running' if clock_running() else 'starting or stopped',
                 '' if clock_running() else 'Give it a minute after a restart. If it stays this way, try Restart the clock.'))
    prot = protection_on()
    if prot is not None:
        rows.append(('green' if prot else 'amber', 'SD card protection', 'on' if prot else 'off',
                     '' if prot else 'Fine during an update. Otherwise, unplugging the frame without shutting down could damage the card.'))
    t = cpu_temp()
    if t is not None:
        rows.append(('green' if t < 70 else 'amber' if t < 80 else 'red', 'Temperature', f'{t:.0f}°C',
                     '' if t < 70 else 'Running hot. Make sure the vents on the back aren\'t covered.'))
    pw = power_ok()
    if pw is not None:
        rows.append(('green' if pw else 'amber', 'Power', 'good' if pw else 'low power seen',
                     '' if pw else 'The power adapter or cable may be too weak. Use the one that came with the frame.'))
    up = uptime_text()
    if up:
        rows.append(('green', 'On for', up, ''))
    return rows


def health_html():
    dots = {'green': '#1d9e75', 'amber': '#d48a1a', 'red': '#c0392b'}
    out = ['<table class="health">']
    for colour, label, value, advice in health():
        out.append(f'<tr><td><i style="background:{dots[colour]}"></i>{label}</td><td><b>{value}</b>'
                   + (f'<small>{advice}</small>' if advice else '') + '</td></tr>')
    out.append('</table><p style="margin:10px 0 0;font-size:15px"><a href="/">Check again</a></p>')
    return '\n'.join(out)


def clock_running():
    try:
        r = subprocess.run(['systemctl', 'is-active', 'family-clock-kiosk'], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() == 'active'
    except Exception:
        return False


def restart_clock():
    """Restart the clock screen in the background, so the page gets its answer right away."""
    def go():
        time.sleep(1)
        try:
            r = subprocess.run(['sudo', '-n', '/usr/bin/systemctl', 'restart', 'family-clock-kiosk'], capture_output=True, text=True, timeout=120)
            log('clock restart: ' + ('ok' if r.returncode == 0 else 'failed: ' + (r.stderr or '').strip()))
        except Exception as e:
            log(f'clock restart failed: {e}')
    threading.Thread(target=go, daemon=True).start()


def log(text):
    """One line in the journal (journalctl -u family-clock-settings). Never passwords or codes."""
    print(text, file=sys.stderr, flush=True)


def locked():
    now = time.time()
    fails[:] = [t for t in fails if now - t < LOCK_SECONDS]
    return len(fails) >= MAX_TRIES


def password_ok(given):
    real = read_conf().get('HOTSPOT_PASSWORD', '')
    if len(real) < 8 or real.startswith('<'):
        return False
    if hmac.compare_digest(given.encode(), real.encode()):
        return True
    fails.append(time.time())
    return False


CLOCK_URL = 'https://jachzach.github.io/family_clock/'
CLOCK_ORIGIN = 'https://jachzach.github.io'
CONNECTION = ('host', 'port', 'topic', 'user')          # which family's feed: always kept from the frame
FRAME_ONLY = ('layout', 'rotate', 'lite', 'dimOn', 'dimFrom', 'dimTo', 'dimLevel', 'fGuide', 'fScrW', 'fScrH', 'fDial', 'fDialX', 'fDialY', 'fNamesX', 'fNamesY', 'fNamesW', 'fNamesH')
DIRECTIONS = {'none': 'Normal (wide)', 'cw': 'Turned right (names on top)', 'ccw': 'Turned left (clock on top)'}


def decode(code):
    try:
        data = json.loads(base64.b64decode(code.strip(), validate=True).decode('utf-8'))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def encode(data):
    data.pop('pass', None)
    return base64.b64encode(json.dumps(data, separators=(',', ':')).encode('utf-8')).decode()


def merged_look(new):
    """The family feed (connection) always stays as it is. Settings sent from "Open the clock settings"
    (marked _frame) replace everything else. A code pasted from some other clock page only changes the
    look: the frame's own fit, direction and night dimming stay."""
    old = decode(read_conf().get('SETUP_CODE', '')) or {}
    out = dict(new)
    keep = CONNECTION if out.pop('_frame', None) else CONNECTION + FRAME_ONLY
    for k in keep:
        if k in old:
            out[k] = old[k]
        else:
            out.pop(k, None)
    return out


PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Family clock frame</title>
<style>
body{{margin:0;font:18px/1.5 system-ui,-apple-system,sans-serif;background:#f6f0e4;color:#2b2116}}
main{{max-width:560px;margin:0 auto;padding:22px 18px 40px}}
h1{{font-size:26px;margin:0 0 4px}} h2{{font-size:20px;margin:28px 0 6px}}
.card{{background:#fff;border:1px solid #e3d8c3;border-radius:14px;padding:16px 18px;margin-top:14px}}
label{{display:block;font-weight:600;margin:14px 0 4px}} small{{display:block;color:#6d5f53;font-weight:400}}
input,textarea{{width:100%;box-sizing:border-box;font:inherit;padding:12px;border:1px solid #cdbfa5;border-radius:10px}}
textarea{{min-height:110px;font-size:14px}}
button{{width:100%;margin-top:16px;padding:14px;font:inherit;font-weight:700;border:0;border-radius:12px;background:#5e4416;color:#fbf3df}}
button.light{{background:#efe6d2;color:#2b2116}}
.msg{{padding:12px 14px;border-radius:10px;margin-top:14px;font-weight:600}}
.ok{{background:#e1f5ee;color:#085041}} .bad{{background:#fcebeb;color:#791f1f}}
.health{{width:100%;border-collapse:collapse;font-size:16px}} .health td{{padding:7px 0;vertical-align:top;border-top:1px solid #f0e8d8}}
.health tr:first-child td{{border-top:0}} .health td:first-child{{width:45%;color:#6d5f53}}
.health i{{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:8px}}
.health small{{color:#6d5f53;font-size:14px;margin-top:2px}}
p.sub{{margin:0;color:#6d5f53;font-size:15px}}
</style></head><body><main>
<h1>Family Clock Frame</h1>
{message}
<h2>Frame Health</h2>
<p class="sub">A quick check of the frame. Anything amber or red has a tip under it.</p>
<div class="card">{health}</div>
<h2>Change the Clock's Settings</h2>
<div class="card">
<p style="margin:0">Opens the clock page in a new tab with everything the frame shows now: the family, colours, order, sounds, and the screen fit. Change what you like, then tap <b>Send to the frame</b>. Nothing is saved on the phone or computer you use.</p>
<label>Frame password <small>On the label on the back of the frame.</small><input id="editPass" type="password" autocomplete="off"></label>
<button type="button" id="openEdit">Open the clock settings</button>
<div id="editMsg"></div></div>
<h2>Or Paste a Setup Code</h2>
<div class="card"><form method="post" action="/save">
<p style="margin:0;color:#6d5f53;font-size:15px">A code copied from any clock page (gear ⚙ → Connection → Copy this device's code). Only the look changes: the frame keeps its family, its fit and its direction.</p>
<label>Setup code<textarea name="code" required autocapitalize="off" autocorrect="off" spellcheck="false"></textarea></label>
<label>Frame password<input name="password" type="password" required autocomplete="off"></label>
<button class="light">Save and restart the clock</button></form></div>
<h2>Which Way the Frame Hangs</h2>
<div class="card"><form method="post" action="/direction">
<label>Screen direction<select name="rotate" style="width:100%;font:inherit;padding:12px;border:1px solid #cdbfa5;border-radius:10px">{directions}</select></label>
<label>Frame password<input name="password" type="password" required autocomplete="off"></label>
<button class="light">Save and restart the clock</button></form></div>
<h2>Frame Software</h2>
<div class="card">{software}</div>
<h2>Restart the Clock</h2>
<div class="card"><form method="post" action="/restart">
<label>Frame password<input name="password" type="password" required autocomplete="off"></label>
<button class="light">Restart the clock</button></form></div>
</main><script src="/app.js"></script></body></html>"""


APP_JS = r"""
// "Open the clock settings": opens the clock page, gives it the frame's settings once it says it is
// ready (only to the real clock page's address), and saves what it sends back.
(function () {
  var btn = document.getElementById('openEdit'), out = document.getElementById('editMsg'), win = null, data = null;
  function say(t, ok) { out.className = 'msg ' + (ok ? 'ok' : 'bad'); out.textContent = t; }
  function post(url, fields) {
    var body = Object.keys(fields).map(function (k) { return encodeURIComponent(k) + '=' + encodeURIComponent(fields[k]); }).join('&');
    return fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body: body }).then(function (r) { return r.json(); });
  }
  btn.onclick = function () {
    var pw = document.getElementById('editPass').value;
    if (!pw) { say('Enter the frame password first.'); return; }
    win = window.open(CLOCK_URL + '#frameedit', 'family-clock-edit');
    data = null;
    post('/edit', { password: pw }).then(function (d) {
      if (!d.ok) { if (win) win.close(); say(d.text); return; }
      data = d; say('The clock settings are open in another tab. Tap Send to the frame there when you are done.', true);
    }).catch(function () { if (win) win.close(); say('The frame did not answer. Check you are on the same Wi-Fi.'); });
  };
  window.addEventListener('message', function (e) {
    if (e.origin !== CLOCK_ORIGIN || !win || e.source !== win || !data) return;
    var m = e.data || {};
    if (m.type === 'family-clock-ready') win.postMessage({ type: 'family-clock-setup', setup: data.setup, pass: data.pass }, CLOCK_ORIGIN);
    if (m.type === 'family-clock-code') {
      say('Saving the new settings on the frame…', true);
      win.postMessage({ type: 'family-clock-saving' }, CLOCK_ORIGIN);
    }
    if (m.type === 'family-clock-code') post('/save-token', { token: data.token, code: String(m.code || '') }).then(function (r) {
      win.postMessage({ type: 'family-clock-saved', ok: !!r.ok, text: r.text || '' }, CLOCK_ORIGIN);
      say(r.ok ? 'Saved. The clock restarts with the new settings in about 30 seconds.' : r.text, r.ok);
    }).catch(function () { win.postMessage({ type: 'family-clock-saved', ok: false, text: 'The frame did not answer.' }, CLOCK_ORIGIN); });
  });
})();
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def page(self, message='', status=200):
        cur = (decode(read_conf().get('SETUP_CODE', '')) or {}).get('rotate', 'none')
        directions = ''.join(f'<option value="{k}"{" selected" if k == cur else ""}>{v}</option>' for k, v in DIRECTIONS.items())
        threading.Thread(target=check_updates, daemon=True).start()
        body = PAGE.format(health=health_html(), software=self.software(), message=message, directions=directions).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)

    def software(self):
        have, out = installed_version(), []
        out.append(f'<p style="margin:0">Installed: <b>version {html.escape(have or "unknown")}</b></p>')
        st = update_status()
        if st:
            out.append(f'<p style="margin:6px 0 0;color:#6d5f53;font-size:15px">Last update: {html.escape(st)}</p>')
        pw = '<label>Frame password<input name="password" type="password" required autocomplete="off"></label>'
        if latest['tag'] and vkey(latest['tag']) > vkey(have):
            notes = html.escape(latest['notes']).replace('\n', '<br>')
            out.append(f'<div class="msg ok">Version {html.escape(latest["tag"])} is available.</div>'
                       + (f'<p style="font-size:15px;color:#6d5f53">{notes}</p>' if notes else '')
                       + '<form method="post" action="/update"><p style="font-size:15px;margin:10px 0 0">The clock restarts by itself. '
                       'If SD card protection is on, the frame restarts twice (about 3 minutes). Leave it plugged in.</p>'
                       + pw + '<button>Install the update</button></form>')
        elif latest['error']:
            out.append(f'<p style="margin:6px 0 0;color:#6d5f53;font-size:15px">{html.escape(latest["error"])}</p>')
        elif latest['checked']:
            out.append('<p style="margin:6px 0 0;color:#6d5f53;font-size:15px">Up to date.</p>')
        if os.path.exists(os.path.join(BOOT, 'family-clock-previous.zip')):
            out.append('<form method="post" action="/rollback"><p style="font-size:15px;margin:14px 0 0">If something is wrong since the last update:</p>'
                       + pw + '<button class="light">Go back to the previous version</button></form>')
        return '\n'.join(out)

    def send_json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == '/app.js':
            body = APP_JS.replace('CLOCK_URL', json.dumps(CLOCK_URL)).replace('CLOCK_ORIGIN', json.dumps(CLOCK_ORIGIN)).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/javascript; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            return self.wfile.write(body)
        self.page()

    def do_POST(self):
        if self.path == '/seen':                # the clock screen on this frame reports each family update it shows
            if self.client_address[0] not in ('127.0.0.1', '::1'):
                return self.send_json({'ok': False}, 403)
            self.rfile.read(min(int(self.headers.get('Content-Length') or 0), 200))
            seen['at'] = time.time()
            self.send_response(204)
            self.send_header('Access-Control-Allow-Origin', CLOCK_ORIGIN)
            self.end_headers()
            return
        n = min(int(self.headers.get('Content-Length') or 0), 200000)
        form = {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode('utf-8', 'replace')).items()}
        bad = lambda t: self.page(f'<div class="msg bad">{t}</div>', 400)
        now = time.time()
        for t in [t for t, exp in tokens.items() if exp < now]:
            del tokens[t]
        if self.path in ('/edit', '/save-token', '/save', '/direction', '/restart', '/update', '/rollback'):
            log(f'{self.path} from {self.client_address[0]}')
        if self.path == '/save-token':          # settings sent back from the clock page opened by /edit
            tok = form.get('token', '')
            if not any(hmac.compare_digest(tok, t) for t in tokens):
                return self.send_json({'ok': False, 'text': "This editing session has ended. Open the clock settings again from the frame's page."}, 403)
            new = decode(''.join(form.get('code', '').split()))
            if new is None:
                return self.send_json({'ok': False, 'text': 'Those settings did not come through. Try Send to the frame again.'}, 400)
            try:
                write_conf({'SETUP_CODE': encode(merged_look(new))})
            except OSError as e:
                log(f'could not save: {e}')
                return self.send_json({'ok': False, 'text': 'The frame could not save the settings. Try Restart the clock, then send again.'}, 500)
            log('saved new settings from the clock page')
            restart_clock()
            return self.send_json({'ok': True})
        if self.path == '/edit':
            bad = lambda t: self.send_json({'ok': False, 'text': t}, 403)
        if locked():
            return bad('Too many wrong passwords. Wait 10 minutes and try again.')
        if not password_ok(form.get('password', '')):
            return bad('That frame password is not right. It is on the label on the back of the frame.')
        if self.path == '/edit':                # hand the frame's settings to the clock page in the new tab
            tok = secrets.token_urlsafe(24)
            tokens[tok] = now + TOKEN_SECONDS
            conf = read_conf()
            return self.send_json({'ok': True, 'setup': conf.get('SETUP_CODE', ''), 'pass': conf.get('CLOCK_PASSWORD', ''), 'token': tok})
        if self.path in ('/update', '/rollback'):   # runs as its own service, so it survives the settings page restarting
            job = 'start' if self.path == '/update' else 'rollback'
            try:
                subprocess.Popen(['sudo', '-n', '/usr/bin/systemctl', 'start', '--no-block', f'family-clock-update@{job}.service'])
            except OSError as e:
                log(f'could not start the update: {e}')
                return bad('The update could not start. Try Restart the clock, then try again.')
            return self.page('<div class="msg ok">' + ('Updating' if job == 'start' else 'Going back') + '. The clock restarts by itself in a minute or two '
                             '(about 3 minutes if SD card protection is on). Leave the frame plugged in, then reload this page.</div>')
        if self.path == '/restart':
            restart_clock()
            return self.page('<div class="msg ok">Restarting. The clock comes back in about 30 seconds.</div>')
        if self.path == '/save':
            new = decode(''.join(form.get('code', '').split()))
            if new is None:
                return bad('That setup code does not look right. Copy it again from the clock page and paste the whole thing.')
            write_conf({'SETUP_CODE': encode(merged_look(new))})
            restart_clock()
            return self.page('<div class="msg ok">Saved. The clock restarts with the new look in about 30 seconds.</div>')
        if self.path == '/direction':
            if form.get('rotate') not in DIRECTIONS:
                return bad('Pick a screen direction.')
            data = decode(read_conf().get('SETUP_CODE', '')) or {}
            data['rotate'] = form['rotate']
            write_conf({'SETUP_CODE': encode(data)})
            restart_clock()
            return self.page('<div class="msg ok">Saved. The clock restarts the new way round in about 30 seconds.</div>')
        self.page('', 404)


if __name__ == '__main__':
    threading.Thread(target=check_updates, args=(True,), daemon=True).start()
    ThreadingHTTPServer(('', PORT), Handler).serve_forever()
