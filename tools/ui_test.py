"""Browser UI test: layout on every screen size and zoom, and the main interactions.

Starts SenseHive in-process on a temporary database seeded like a real
install (topics with long names, nested and array payloads, LWT status,
heartbeat nodes in every state), then drives Chromium through every page on
phone, tablet, laptop and desktop sizes and at browser zoom levels, checking
that:

  - no page scrolls sideways and no JavaScript error or CSP violation occurs,
  - nothing sticks out of its card, dialog or top bar (text that spills out of
    a button or badge counts too) and no short word is broken over two lines,
  - sign-in, the tag filter, sorting, grouping, dark mode, the settings and
    add-node dialogs and the heartbeats page work.

    pip install playwright && python -m playwright install chromium
    python tools/ui_test.py --out ui-report

Exit code 1 on any failure; screenshots of failures go to --out.
"""
import argparse
import base64
import json
import os
import random
import re
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'version-1.0'))

# name, CSS width, CSS height, device scale. Browser zoom Z on a W px screen
# gives a W/Z px wide layout at Z device pixels per CSS pixel.
SCREENS = [('phone', 390, 844, 3), ('tablet', 820, 1180, 2), ('laptop', 1366, 768, 1),
           ('desktop', 1920, 1080, 1)]
ZOOMS = [('laptop', 1366, 768, z) for z in (0.67, 1.25, 1.5, 2.0)] + \
        [('desktop', 1920, 1080, z) for z in (1.5, 2.0)]
PAGES = ['/login', '/', '/?view=heartbeats', '/?topics=secure']
PASSWORD = 'ui-test-' + os.urandom(6).hex()

LAYOUT_JS = r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none' && +cs.opacity !== 0; };
  const name = el => el.tagName.toLowerCase() + (el.id ? '#' + el.id : '')
    + (el.className && typeof el.className === 'string' ? '.' + el.className.trim().split(/\s+/).slice(0, 3).join('.') : '')
    + (el.textContent ? ' "' + el.textContent.replace(/\s+/g, ' ').trim().slice(0, 30) + '"' : '');
  const out = [];
  const vw = document.documentElement.clientWidth;
  if (document.documentElement.scrollWidth > vw + 1) {
    const wide = [...document.body.querySelectorAll('*')].filter(el => vis(el)
      && el.getBoundingClientRect().right > vw + 1 && !(el.parentElement && el.parentElement.getBoundingClientRect().right > vw + 1));
    out.push('page scrolls sideways: content ' + document.documentElement.scrollWidth + 'px wide in a ' + vw
      + 'px window, widened by ' + wide.slice(0, 3).map(el => name(el) + ' (' + Math.round(el.getBoundingClientRect().width) + 'px)').join(', '));
  }
  const vh = document.documentElement.clientHeight;
  for (const m of document.querySelectorAll('.sh-modal')) {
    if (!vis(m)) continue;
    const r = m.getBoundingClientRect();
    if (r.top < -1 || r.bottom > vh + 1 || r.left < -1 || r.right > vw + 1)
      out.push(name(m) + ' does not fit the screen: ' + Math.round(r.top) + ' to ' + Math.round(r.bottom) + ' px in a ' + vh + ' px window');
  }
  const boxes = [...document.querySelectorAll('.sh-card, .sh-nav, .sh-modal, .sh-bar, .sh-view-card, header, .wrap, .pill')].filter(vis);
  for (const el of document.querySelectorAll('.sh-card, .sh-modal'))
    if (vis(el) && el.getBoundingClientRect().width < 120)
      out.push(name(el) + ' is squeezed to ' + Math.round(el.getBoundingClientRect().width) + 'px wide');
  // a short word or number split over two lines ("ONLI / NE", "7 / 91") means its box is too narrow
  const range = document.createRange();
  for (const el of document.querySelectorAll('body *')) {
    if (el.childElementCount || !vis(el)) continue;
    const t = el.textContent.trim();
    if (t.length < 2 || t.length > 20 || /\s/.test(t) || el.closest('pre, code, textarea, .payload-box, .break-all')) continue;
    range.selectNodeContents(el);
    const tops = new Set([...range.getClientRects()].filter(r => r.width > 0).map(r => Math.round(r.top)));
    if (tops.size > 1) out.push('"' + t + '" is broken over ' + tops.size + ' lines in ' + name(el));
  }
  for (const box of boxes) {
    if (/(auto|scroll)/.test(getComputedStyle(box).overflowX)) continue;   // scrolls on purpose (wide tables)
    const b = box.getBoundingClientRect();
    for (const el of box.querySelectorAll('*')) {
      if (!vis(el)) continue;
      let p = el.parentElement, clipped = false;
      while (p && p !== box) {                 // inside a scroll or clip area of the box: intended
        if (/(auto|scroll|hidden|clip)/.test(getComputedStyle(p).overflowX)) { clipped = true; break; }
        p = p.parentElement;
      }
      if (clipped) continue;
      const r = el.getBoundingClientRect();
      if (r.right > b.right + 1.5 || r.left < b.left - 1.5)
        out.push(name(el) + ' sticks out of ' + name(box) + ' by ' + Math.round(Math.max(r.right - b.right, b.left - r.left)) + 'px');
      const cs = getComputedStyle(el);
      if (!el.childElementCount && el.textContent.trim() && cs.display !== 'inline'
          && !/(auto|scroll|hidden|clip)/.test(cs.overflowX) && el.scrollWidth > el.clientWidth + 1)
        out.push('text spills out of ' + name(el) + ' (' + el.scrollWidth + 'px in ' + el.clientWidth + 'px)');
    }
  }
  return [...new Set(out)].slice(0, 15);
}
"""

TOPICS = [
    # topic, tag, node, LWT topic, payloads
    ('plant/line-1/boiler/temperature', 'boiler', 'gateway-01', 'plant/line-1/status',
     lambda i: {'temperature': round(60 + random.random() * 20, 2), 'unit': 'C'}),
    ('plant/line-1/boiler/pressure', 'boiler', 'gateway-01', 'plant/line-1/status',
     lambda i: {'pressure': round(2 + random.random(), 3), 'unit': 'bar', 'ok': True}),
    ('site-b/water/flow-meter/readings-with-a-very-long-topic-name-that-does-not-wrap-easily', 'water', 'pi-node-2',
     'site-b/pi-node-2/lwt',
     lambda i: {'flow': [round(random.random() * 9, 2) for _ in range(6)],
                'meta': {'sensor': 'FM-' + 'X' * 40, 'calibrated': '2026-01-12', 'nested': {'a': 1, 'b': [1, 2, 3]}}}),
    ('site-b/water/level', 'water', 'pi-node-2', 'site-b/pi-node-2/lwt',
     lambda i: round(random.random() * 100, 1)),
    ('lab/raw-string', 'lab', 'mini-pc', '',
     lambda i: 'a-single-unbroken-value-' + 'Z' * 80),
    ('lab/energy/meter-7', 'energy', 'mini-pc', '',
     lambda i: {'kwh': 1200 + i, 'phase': ['L1', 'L2', 'L3'], 'v': [229.8, 230.1, 231.0]}),
]
HB_NODES = [('gateway-01', 'online', 0, 1.2), ('pi-node-2', 'online', 0, 1.2),
            ('mini-pc', 'offline', 900, 1.1),
            ('plant-east-gate-sensor-hub-panel-with-a-long-name', 'silent', 400, 1.1),
            ('old-pump-node', 'offline', 3 * 3600, 1.0)]
# Two heartbeat brokers (HEARTBEAT_BROKERS): one hears the fleet, one is down. The login
# must never reach the page.
BROKER_LOGIN = ('hb-user-' + os.urandom(3).hex(), 'hb-pass-' + os.urandom(6).hex())
BROKERS = [{'name': 'primary', 'host': 'mqtt-a.example.com', 'port': 8883, 'tls': True,
            'username': BROKER_LOGIN[0], 'password': BROKER_LOGIN[1]},
           {'name': 'standby-broker-in-the-second-data-centre', 'host': 'mqtt-b.example.com', 'port': 443,
            'tls': True, 'transport': 'websockets', 'path': '/mqtt'}]
NO_BEATS = {'old-pump-node'}            # went offline before heartbeat history was kept
SECURE = {}                              # the seeded secure key (ADR 0009)


def seed(app):
    """Topics, payloads, LWT states and heartbeat nodes, written straight to the database."""
    random.seed(7)
    now = time.time()
    with app.get_db() as conn:
        c = conn.cursor()
        for topic, tag, node, lwt, _make in TOPICS:
            c.execute('INSERT INTO nodes (topic, tag, node_name, lwt_topic) VALUES (?, ?, ?, ?)', (topic, tag, node, lwt))
        conn.commit()
    for topic, _tag, _node, _lwt, make in TOPICS:
        table = app.create_topic_table(topic)
        with app.get_db() as conn:
            conn.executemany(f'INSERT INTO "{table}" (timestamp, payload) VALUES (?, ?)',  # nosec B608 - fixed test topics
                             [(time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(now - 60 * (50 - i))), json.dumps(make(i)))
                              for i in range(50)])
            conn.commit()
    with app.get_db() as conn:
        conn.execute("INSERT INTO lwt_status (topic, payload, status, updated_at) VALUES "
                     "('plant/line-1/status', 'online', 'active', ?), ('site-b/pi-node-2/lwt', 'offline', 'inactive', ?)",
                     (time.strftime('%Y-%m-%dT%H:%M:%S'),) * 2)
        for name, status, age, version in HB_NODES:
            conn.execute('INSERT INTO hb_nodes (name, status, session, last_t, last_seen, since, version, lwt_at) '
                         'VALUES (?, ?, 1, ?, ?, ?, ?, ?)',
                         (name, status, now - age, now - age, now - 7200, str(version),
                          now - age if status == 'offline' else None))
        conn.commit()
        for name, status, age, _version in HB_NODES:
            node = conn.execute('SELECT rowid FROM hb_nodes WHERE name = ?', (name,)).fetchone()[0]
            end = now - age
            beats, t = [], end - 7200
            while t <= end:
                if not (end - 3000 < t < end - 2820):                     # a 3-minute break
                    beats.append((node, t, 1, round(random.uniform(0.05, 0.4), 3)))
                t += 10
            if status == 'offline':
                beats.append((node, end + 30, 2, None))
            if name in NO_BEATS:
                beats = []
            conn.executemany('INSERT OR IGNORE INTO hb_beats (node, t, kind, lag) VALUES (?, ?, ?, ?)', beats)
            minutes = {int(b[1] // 60) for b in beats} or set(range(int((end - 7200) // 60), int(end // 60)))
            minutes |= {m for m in range(int((now - 7 * 86400) // 60), int((end - 7200) // 60))
                        if (m // 60) % 23 != 5}                            # an hour off now and then
            conn.executemany('INSERT OR IGNORE INTO hb_minutes (name, minute) VALUES (?, ?)', [(name, m) for m in minutes])
            conn.executemany('INSERT INTO hb_events (name, status, at) VALUES (?, ?, ?)',
                             [(name, 'online', now - 7200), (name, 'silent', end - 2990), (name, 'online', end - 2820)]
                             + ([(name, status, end + 30)] if status != 'online' else []))
        conn.commit()
    app.heartbeat_receiver.init_db()
    app.heartbeat_receiver.tracker.nodes.clear()        # statuses from the table, not a live tracker
    # broker health as the Brokers panel shows it (no MQTT here: the links are set by hand)
    up, down = app.heartbeat_receiver.links
    up.client, up.connected = type('Client', (), {})(), True
    up.last_message_at, up.messages, up.duplicates = now - 4, 1234, 0
    down.connected, down.down_since, down.reason = False, now - 600, 'disconnected from the broker (7)'
    down.last_message_at, down.messages, down.duplicates = now - 900, 567, 89
    app.heartbeat_receiver.duplicates = 89

    # Secure topics: two keys, one used by a device (its topic found by itself), one still pending
    made = app.secure_topics.generate(2, 'pump-house')
    SECURE.update(made[0])
    topic = app.secure_topics.root + '/site-a/pump-1'
    msg = type('Msg', (), {'topic': topic, 'payload': app.secure_module.seal(
        bytes.fromhex(made[0]['key']), made[0]['kid'], topic, json.dumps({'flow': 12.5, 'pressure': 2.1}))})()
    app.on_message(None, None, msg)
    SECURE['topic'] = topic
    # A dead node in the recycle bin that sent a heartbeat again ("came back")
    with app.get_db() as conn:
        conn.execute('INSERT INTO hb_nodes (name, status, last_seen, binned_at, came_back_at) VALUES (?, ?, ?, ?, ?)',
                     ('retired-sensor', 'silent', now - 60, now - 3 * 86400, now - 60))
        conn.commit()


class Report:
    def __init__(self, out):
        self.out, self.fails, self.passes = out, [], 0
        os.makedirs(out, exist_ok=True)

    def check(self, label, ok, detail='', page=None):
        if ok:
            self.passes += 1
            return True
        self.fails.append(f'{label}: {detail}')
        print(f'  FAIL  {label}: {detail}')
        if page is not None:
            safe = ''.join(c if c.isalnum() else '_' for c in label)[:90]
            try:
                page.screenshot(path=os.path.join(self.out, safe + '.png'))
            except Exception:
                pass
        return False


def settle(page):
    """Wait for fetched content; the dashboard keeps an event stream open, so never fully idle."""
    try:
        page.wait_for_load_state('networkidle', timeout=2500)
    except Exception:
        pass
    page.wait_for_timeout(500)


def login(page, base):
    page.goto(base + '/login')
    page.fill('#username', 'admin')
    page.fill('#password', PASSWORD)
    page.click('#submitBtn')
    page.wait_for_url(lambda u: '/login' not in u, timeout=15000)
    page.wait_for_selector('.sh-card', timeout=15000)
    settle(page)


def watch_errors(page, errors):
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.on('console', lambda m: errors.append(m.text) if m.type == 'error' and 'favicon' not in m.text
            and 'net::ERR' not in m.text else None)


def layout(page):
    return page.evaluate(LAYOUT_JS)


def read_text(path):
    with open(path, encoding='utf-8') as fh:
        return fh.read()


def check_dialog(page, rep, tag, name, clicks, ranges=()):
    """Open a dialog (click each selector in turn, first match), check it fits the
    screen, for each period too, and that Escape closes it."""
    for selector in clicks:
        page.locator(selector).first.click()
        page.wait_for_selector('.sh-modal')
    settle(page)
    issues = layout(page)
    rep.check(f'{tag} {name} fits the screen', not issues, '; '.join(issues[:6]), page)
    for r in ranges:                              # the chart and figures of each period fit too
        page.click(f'.sh-modal [data-range="{r}"]')
        page.wait_for_selector('.sh-modal svg', timeout=10000)
        settle(page)
        issues = layout(page)
        rep.check(f'{tag} {name} {r} fits the screen', not issues, '; '.join(issues[:6]), page)
    page.keyboard.press('Escape')
    try:                                          # closes at once; a busy machine may take a moment
        page.wait_for_selector('.sh-modal', state='detached', timeout=5000)
    except Exception:                             # noqa: BLE001 - reported by the check below
        pass
    rep.check(f'{tag} {name} closes', page.locator('.sh-modal').count() == 0, '', page)


def run_layout(pw, base, rep, configs, dark=False):
    for label, w, h, scale in configs:
        zoomed = label in ('laptop', 'desktop') and scale != 1
        css_w, css_h = (round(w / scale), round(h / scale)) if zoomed else (w, h)
        tag = f'{label}{f" at {int(scale * 100)}% zoom" if zoomed else ""}{" dark" if dark else ""}'
        browser = pw.chromium.launch()
        ctx = browser.new_context(viewport={'width': css_w, 'height': css_h}, device_scale_factor=scale,
                                  is_mobile=label == 'phone', has_touch=label in ('phone', 'tablet'))
        if dark:
            ctx.add_init_script("try { localStorage.setItem('sensehive-dark', '1') } catch (e) {}")
        page = ctx.new_page()
        errors = []
        watch_errors(page, errors)
        print(f'== {tag}: {css_w}x{css_h} CSS px')
        errors.clear()
        page.goto(base + '/login')
        page.wait_for_selector('#submitBtn')
        rep.check(f'{tag} /login layout', not (i := layout(page)), '; '.join(i[:6]), page)
        login(page, base)
        for path in PAGES[1:]:
            errors.clear()
            page.goto(base + path)
            page.wait_for_selector('#hbTable tbody tr' if 'heartbeats' in path else
                                   '#secureView .sh-card' if 'secure' in path else '.sh-card', timeout=15000)
            settle(page)
            issues = layout(page)
            rep.check(f'{tag} {path} layout', not issues, '; '.join(issues[:6]), page)
            rep.check(f'{tag} {path} no JavaScript errors', not errors, '; '.join(errors[:3]), page)
        page.goto(base + '/')
        page.wait_for_selector('.sh-card')

        check_dialog(page, rep, tag, 'topic logs guide', ['#infoTopics'])
        check_dialog(page, rep, tag, 'heartbeats guide', ['#infoHeartbeats'])
        check_dialog(page, rep, tag, 'settings dialog', ['[title="Settings"]'])
        check_dialog(page, rep, tag, 'add-node dialog', ['#addNodeBtn'])
        check_dialog(page, rep, tag, 'topic history dialog', ['.sh-card >> text=Details'])
        check_dialog(page, rep, tag, 'password dialog', ['[title="Settings"]', '.sh-modal >> text=Change Password'])
        page.keyboard.press('Escape')
        check_dialog(page, rep, tag, 'secure topics guide', ['#infoSecure'])
        page.click('#kindSecure')
        page.wait_for_selector('#secureView .sh-card')
        check_dialog(page, rep, tag, 'generate keys dialog', ['#genKeysBtn'])
        check_dialog(page, rep, tag, 'show key dialog', ['#keyTable >> text=Show key'])
        check_dialog(page, rep, tag, 'secure topic history dialog', ['#secureView .sh-card >> text=Details'])
        page.click('#kindOpen')
        page.click('#viewHeartbeats')
        page.wait_for_selector('#hbTable tbody tr')
        check_dialog(page, rep, tag, 'heartbeat history dialog', ['.hb-history'], ranges=('1m', '1d', '7d', '30d'))
        check_dialog(page, rep, tag, 'add node dialog', ['#hbAddNode'])
        page.click('#hbAddNode')
        page.fill('#hbJoinName', 'layout-node')
        page.click('#hbJoinGo')
        page.wait_for_selector('#hbJoinToken')
        settle(page)
        rep.check(f'{tag} add node token fits the screen', not (i := layout(page)), '; '.join(i[:6]), page)
        page.keyboard.press('Escape')
        page.click('#hbBinOpen')
        page.wait_for_selector('#hbBinDialog')
        settle(page)
        rep.check(f'{tag} recycle bin fits the screen', not (i := layout(page)), '; '.join(i[:6]), page)
        browser.close()


def run_interactions(pw, base, rep, label, w, h, scale):
    browser = pw.chromium.launch()
    ctx = browser.new_context(viewport={'width': w, 'height': h}, device_scale_factor=scale,
                              is_mobile=label == 'phone', has_touch=label == 'phone')
    page = ctx.new_page()
    errors = []
    watch_errors(page, errors)
    page.on('dialog', lambda d: d.accept())
    print(f'== interactions on {label} ({w}x{h})')

    page.goto(base + '/')
    rep.check(f'{label}: signed-out visit goes to the sign-in page', '/login' in page.url, page.url, page)
    page.fill('#username', 'admin')
    page.fill('#password', 'wrong-password')
    page.click('#submitBtn')
    page.wait_for_selector('#loginError')
    rep.check(f'{label}: a wrong password shows an error', 'invalid' in page.inner_text('#loginError').lower(),
              page.inner_text('#loginError'), page)
    rep.check(f'{label}: the sign-in page shows no default password', 'admin123' not in page.content(), '', page)
    login(page, base)
    errors.clear()                               # the refused sign-in above logs a 401
    cards = page.locator('.sh-card')
    start = cards.count()                         # an earlier run may have added its own topic
    rep.check(f'{label}: every topic has a card', start >= len(TOPICS), start, page)
    rep.check(f'{label}: nested payloads render', page.locator('.payload-json').count() >= 1, '', page)

    page.select_option('#tagFilter', 'water')
    page.wait_for_timeout(300)
    rep.check(f'{label}: the tag filter narrows the cards', page.locator('.sh-card').count() == 2,
              page.locator('.sh-card').count(), page)
    page.select_option('#tagFilter', 'all')
    for status, want in (('active', 2), ('inactive', 2)):
        page.select_option('#statusFilter', status)
        page.wait_for_timeout(300)
        rep.check(f'{label}: the status filter shows {status} topics only', page.locator('.sh-card').count() == want,
                  page.locator('.sh-card').count(), page)
    page.select_option('#statusFilter', 'untracked')
    page.wait_for_timeout(300)
    rep.check(f'{label}: the status filter shows topics without a last will', page.locator('.sh-card').count() >= 2,
              page.locator('.sh-card').count(), page)
    page.select_option('#statusFilter', 'all')
    page.select_option('#sortBy', 'name')
    page.wait_for_timeout(300)
    first = page.locator('.sh-card h3').first.inner_text()
    rep.check(f'{label}: sorting by name puts the first topic first', first == sorted(t[0] for t in TOPICS)[0], first, page)
    page.check('#groupByNode')
    page.wait_for_timeout(300)
    rep.check(f'{label}: grouping by node shows one heading per node',
              page.locator('h2', has_text='gateway-01').count() == 1, '', page)
    rep.check(f'{label}: grouped layout', not (i := layout(page)), '; '.join(i[:4]), page)
    page.uncheck('#groupByNode')

    bg = page.evaluate("getComputedStyle(document.querySelector('#root > div')).backgroundColor")
    rep.check(f'{label}: light theme by default', bg in ('rgb(249, 250, 251)', 'rgb(241, 245, 249)'), bg, page)
    page.click('[title="Toggle theme"]')
    page.wait_for_timeout(300)
    page.reload()
    page.wait_for_selector('.sh-card')
    dark = page.evaluate("getComputedStyle(document.querySelector('#root > div')).backgroundColor")
    rep.check(f'{label}: the dark theme choice is remembered', dark != bg, dark, page)
    page.click('[title="Toggle theme"]')

    rep.check(f'{label}: the nav bar has no separate heartbeats button', page.locator('#heartbeatsLink').count() == 0, '', page)
    hb_card = page.inner_text('#viewHeartbeats')
    rep.check(f'{label}: the heartbeats card counts the nodes', f'{len(HB_NODES)} nodes' in hb_card, hb_card, page)
    page.click('#infoTopics')
    page.wait_for_selector('#guideBody')
    rep.check(f'{label}: the topic logs guide explains adding a topic', 'Add Node' in page.inner_text('#guideBody'), '', page)
    rep.check(f'{label}: the info button does not switch the view', 'view=heartbeats' not in page.url, page.url, page)
    page.keyboard.press('Escape')
    page.click('#infoHeartbeats')
    page.wait_for_selector('#guideLink')
    link = page.locator('#guideLink')
    rep.check(f'{label}: the heartbeats guide links the agent repository in a new tab',
              link.get_attribute('href') == 'https://github.com/855princekumar/mqtt-heartbeat-service'
              and link.get_attribute('target') == '_blank' and 'noopener' in (link.get_attribute('rel') or ''),
              link.get_attribute('href'), page)
    page.locator('.sh-modal button', has_text='Got it').click()
    rep.check(f'{label}: the guide closes', page.locator('.sh-modal').count() == 0, '', page)
    page.click('#viewHeartbeats')
    page.wait_for_selector('#hbTable tbody tr')
    settle(page)
    rep.check(f'{label}: the card switches the view (and the address)', 'view=heartbeats' in page.url, page.url, page)
    opacity = page.evaluate("getComputedStyle(document.querySelector('.sh-view')).opacity")
    rep.check(f'{label}: the view fades in fully', opacity == '1', opacity, page)
    rows = page.locator('#hbTable tbody tr').count()
    rep.check(f'{label}: the heartbeats view lists every node', rows == len(HB_NODES), rows, page)
    # Brokers panel: one row each, state in words (not colour alone), the reason, counts, never a login
    page.wait_for_selector('#hbBrokers .hb-broker')
    panel = page.inner_text('#hbBrokers')
    rep.check(f'{label}: the brokers panel lists every broker', page.locator('#hbBrokers .hb-broker').count() == len(BROKERS),
              panel[:200], page)
    good = page.locator('#hbBrokers .hb-broker[data-state="connected"]')
    bad = page.locator('#hbBrokers .hb-broker[data-state="down"]')
    rep.check(f'{label}: a connected broker says so in words, with host:port, messages and last message',
              good.count() == 1 and 'connected' in good.inner_text() and 'not connected' not in good.inner_text()
              and re.search(r'(^|\s)mqtt-a\.example\.com:8883\b', good.inner_text()) is not None
              and '1234' in good.inner_text()
              and 'ago' in good.inner_text(), good.inner_text() if good.count() else panel[:200], page)
    rep.check(f'{label}: a broker that is down says "not connected" and why',
              bad.count() == 1 and 'not connected' in bad.inner_text()
              and 'disconnected from the broker' in bad.inner_text() and 'ago' in bad.inner_text(),
              bad.inner_text() if bad.count() else panel[:200], page)
    rep.check(f'{label}: the brokers panel counts duplicates', 'Duplicates: 89' in panel, panel[:200], page)
    rep.check(f'{label}: the brokers panel never shows a broker login',
              BROKER_LOGIN[0] not in page.content() and BROKER_LOGIN[1] not in page.content(), '', page)
    for state in ('online', 'offline', 'silent'):
        rep.check(f'{label}: a {state} heartbeat node is shown', page.locator(f'.hb-state[data-state="{state}"]').count() >= 1, '', page)
    for state, want in (('online', 2), ('offline', 2), ('silent', 1)):
        page.select_option('#hbState', state)
        page.wait_for_timeout(300)
        shown = page.locator('#hbTable tbody tr').count()
        same = page.locator(f'.hb-state[data-state="{state}"]').count()
        rep.check(f'{label}: the heartbeat status filter shows {state} nodes only', shown == want == same, (shown, same), page)
    page.select_option('#hbState', 'all')

    page.locator('.hb-history').first.click()
    page.wait_for_selector('.sh-modal svg')
    settle(page)
    text = page.inner_text('.sh-modal')
    rep.check(f'{label}: heartbeat history shows the figures', 'Heartbeats received' in text and 'Longest break' in text, text[:200], page)
    page.click('.sh-modal [data-range="1d"]')
    for _ in range(60):                           # the day's figures arrive with the chart
        text = page.inner_text('.sh-modal')
        if '3 min' in text:
            break
        page.wait_for_timeout(250)
    rep.check(f'{label}: the 3-minute break is found', 'Breaks' in text and '3 min' in text, text[:300], page)
    page.click('.sh-modal [data-range="7d"]')
    for _ in range(60):                           # the chart draws when its data arrives (no eval: the CSP forbids it)
        if page.locator('.sh-modal svg rect').count() > 100:
            break
        page.wait_for_timeout(250)
    rep.check(f'{label}: 7 days shows hourly uptime bars', page.locator('.sh-modal svg rect').count() > 100,
              page.locator('.sh-modal svg rect').count(), page)
    rep.check(f'{label}: an online node has no outage banner', page.locator('#hbDownNow').count() == 0, '', page)
    with page.expect_download() as dl:
        page.click('#hbExportOne')
    one = dl.value
    body = read_text(one.path())
    rep.check(f'{label}: one node exports as CSV', one.suggested_filename.endswith('.csv') and body.startswith('node,'),
              one.suggested_filename, page)
    page.keyboard.press('Escape')

    page.locator('#hbTable tbody tr', has_text='old-pump-node').locator('.hb-history').click()
    page.wait_for_selector('.sh-modal svg')
    page.wait_for_timeout(800)
    down = page.locator('#hbDownNow')
    text = down.inner_text() if down.count() else ''
    rep.check(f'{label}: a node offline since before the range shows its outage',
              bool(re.search(r'Offline for 3\.\d h', text)) and 'before this range' in text, text, page)
    text = page.inner_text('.sh-modal')
    rep.check(f'{label}: the outage is listed as a break still going', '(still going)' in text, text[:300], page)
    page.click('.sh-modal [data-range="30d"]')
    try:
        page.wait_for_selector('#hbDownNow', timeout=15000)
    except Exception:                             # noqa: BLE001 - reported by the check below
        pass
    rep.check(f'{label}: the outage shows on 30 days too', page.locator('#hbDownNow').count() == 1, '', page)
    page.keyboard.press('Escape')
    page.wait_for_selector('.sh-modal', state='detached', timeout=10000)

    boxes = page.locator('#hbTable tbody input[type=checkbox]')
    boxes.nth(0).check()
    boxes.nth(1).check()
    with page.expect_download() as dl:
        page.click('#hbExportSelected')
    some = read_text(dl.value.path()).splitlines()
    names = {line.split(',')[0] for line in some[1:]}
    rep.check(f'{label}: the selected nodes export together', len(names) == 2, names, page)
    page.select_option('#hbWhat', 'events')
    with page.expect_download() as dl:
        page.click('#hbExportAll')
    every = read_text(dl.value.path()).splitlines()
    rep.check(f'{label}: all nodes export their status changes', every[0] == 'node,time_utc,unix_time,status'
              and len({line.split(',')[0] for line in every[1:]}) == len(HB_NODES), every[:2], page)

    # Recycle bin: a dead node waits there; "came back" when it sends heartbeats again; restore and bin again
    rep.check(f'{label}: a binned node is not in the list', page.locator('#hbTable tbody tr', has_text='retired-sensor').count() == 0,
              '', page)
    page.click('#hbBinOpen')
    page.wait_for_selector('#hbBinDialog')
    row = page.locator('#hbBinTable tbody tr', has_text='retired-sensor')
    rep.check(f'{label}: the recycle bin lists it' + (', marked came back' if label == 'desktop' else ''),
              row.count() == 1 and (label != 'desktop' or row.locator('.hb-came-back').count() == 1),
              page.inner_text('#hbBinDialog')[:200], page)        # binned again by the first run: no longer "came back"
    row.locator('input[type=checkbox]').check()
    page.click('#hbBinRestore')
    page.locator('#hbBinTable tbody tr', has_text='retired-sensor').wait_for(state='detached', timeout=10000)
    page.locator('#hbBinDialog button', has_text='Close').click()
    page.locator('#hbTable tbody tr', has_text='retired-sensor').wait_for(timeout=15000)
    rep.check(f'{label}: a restored node is back in the list', True, '', page)
    for box in page.locator('#hbTable tbody input[type=checkbox]').all():   # only this node: clear the export picks
        box.uncheck()
    page.locator('#hbTable tbody tr', has_text='retired-sensor').locator('input[type=checkbox]').check()
    rep.check(f'{label}: the bin button counts the selection', 'Move to bin (1)' in page.inner_text('#hbToBin'),
              page.inner_text('#hbToBin'), page)
    page.click('#hbToBin')
    page.locator('#hbTable tbody tr', has_text='retired-sensor').wait_for(state='detached', timeout=15000)
    rep.check(f'{label}: moving a node to the bin hides it', page.locator('#hbTable tbody tr').count() == len(HB_NODES),
              page.locator('#hbTable tbody tr').count(), page)

    # Add a node without EdgeShell: a join token, never the master key
    page.click('#hbAddNode')
    page.wait_for_selector('#hbJoinName')
    fleet = page.inner_text('#hbFleet').strip()
    rep.check(f'{label}: the add node dialog shows this fleet', re.fullmatch(r'[0-9a-f]{12}', fleet) is not None, fleet, page)
    page.fill('#hbJoinName', 'bad name')
    page.click('#hbJoinGo')
    page.wait_for_selector('#hbJoinDialog .text-red-600')
    rep.check(f'{label}: a bad node name is refused', 'node name' in page.inner_text('#hbJoinDialog'), '', page)
    page.fill('#hbJoinName', f'ui-{label}')
    page.click('#hbJoinGo')
    page.wait_for_selector('#hbJoinToken')
    token = page.inner_text('#hbJoinToken').strip()
    raw = token[5:]
    body = json.loads(base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4))) if token.startswith('hbj1.') else {}
    rep.check(f'{label}: a join token for the node, without the master key',
              body.get('node') == f'ui-{label}' and os.environ['HEARTBEAT_MASTER_KEY'] not in token
              and 'git clone https://github.com/855princekumar/mqtt-heartbeat-service' in page.inner_text('#hbJoinDialog'),
              token[:30], page)
    page.keyboard.press('Escape')
    page.wait_for_selector('#hbJoinDialog', state='detached')

    # Many nodes: a CSV of tokens, one per node, for the agent's bulk tool
    page.click('#hbAddNode')
    page.click('#hbJoinMany')
    page.fill('#hbJoinPrefix', f'ui-{label}-')
    page.fill('#hbJoinTo', '5')
    page.click('#hbJoinFill')
    rep.check(f'{label}: the list fills from a prefix', '5 listed' in page.inner_text('#hbJoinDialog'), '', page)
    page.click('#hbJoinMakeMany')
    page.wait_for_selector('#hbJoinMade')
    rep.check(f'{label}: the tokens dialog fits the screen', not (i := layout(page)), '; '.join(i[:6]), page)
    with page.expect_download() as dl:
        page.click('#hbJoinCsv')
    rows = read_text(dl.value.path()).splitlines()
    rep.check(f'{label}: the tokens download as CSV, one per node, never the master key',
              rows[0] == 'node,token' and len(rows) == 6 and rows[1].startswith(f'ui-{label}-01,hbj1.')
              and all(os.environ['HEARTBEAT_MASTER_KEY'] not in r for r in rows), rows[:2], page)
    page.keyboard.press('Escape')
    page.wait_for_selector('#hbJoinDialog', state='detached')
    page.click('#viewTopics')
    page.wait_for_selector('.sh-card')

    # Secure topics: apart from open ones, found by itself, keys generated (CSV), shown again with the password
    open_text = page.inner_text('#root')
    rep.check(f'{label}: a secure topic is not among the open topics', SECURE['topic'] not in open_text, '', page)
    page.click('#kindSecure')
    page.wait_for_selector('#secureView .sh-card')
    rep.check(f'{label}: the secure view has its own address', 'topics=secure' in page.url, page.url, page)
    card = page.inner_text('#secureView .sh-card')
    rep.check(f'{label}: the secure topic shows its decrypted value', SECURE['topic'] in card and '12.5' in card, card[:200], page)
    page.wait_for_selector('#keyTable tbody tr')
    before = page.locator('#keyTable tbody tr').count()
    page.click('#genKeysBtn')
    page.wait_for_selector('#genCount')
    page.fill('#genCount', '3')
    page.fill('#genLabel', f'ui-{label}')
    page.click('#genGo')
    page.wait_for_selector('#madeDialog')
    rep.check(f'{label}: three keys are shown once', page.locator('#madeDialog tbody tr').count() == 3, '', page)
    with page.expect_download() as dl:
        page.click('#madeCsv')
    csv_lines = read_text(dl.value.path()).splitlines()
    rep.check(f'{label}: the keys download as CSV', csv_lines[0].startswith('key_id,key,label,topic') and len(csv_lines) == 4,
              csv_lines[:2], page)
    page.locator('#madeDialog button', has_text='Done').click()
    page.wait_for_timeout(600)
    rep.check(f'{label}: the new keys are listed as pending', page.locator('#keyTable tbody tr').count() == before + 3,
              (before, page.locator('#keyTable tbody tr').count()), page)
    rep.check(f'{label}: no key secret is in the list', SECURE['key'] not in page.inner_text('#keyTable'), '', page)
    page.locator('#keyTable tbody tr', has_text=SECURE['kid']).locator('button', has_text='Show key').click()
    page.fill('#revealPassword', PASSWORD)
    page.click('#revealGo')
    try:
        page.wait_for_selector('#revealDialog code', timeout=10000)
        shown = page.inner_text('#revealDialog code').strip()
    except Exception:
        shown = page.inner_text('#revealDialog')
    rep.check(f'{label}: the key is shown again with the password', shown == SECURE['key'], shown[:200], page)
    page.keyboard.press('Escape')
    page.click('#infoSecure')
    page.wait_for_selector('#guideLink')
    rep.check(f'{label}: the secure guide links the device code',
              page.get_attribute('#guideLink', 'href').endswith('/docs/SECURE-TOPICS.md'), page.get_attribute('#guideLink', 'href'), page)
    page.keyboard.press('Escape')
    page.click('#kindOpen')
    page.wait_for_selector('.sh-card')

    page.click('#addNodeBtn')
    page.wait_for_selector('.sh-modal')
    fields = page.locator('.sh-modal input[type=text]')
    for k, value in enumerate((f'ui-test/{label}/new-topic', 'ui-test-node', 'ui')):
        fields.nth(k).fill(value)
    page.locator('.sh-modal button', has_text='Add').last.click()
    try:                                         # (no wait_for_function: the page's CSP forbids eval)
        page.locator('.sh-card').nth(start).wait_for(timeout=10000)
        added = True
    except Exception:
        added = False
    rep.check(f'{label}: adding a topic shows its card', added, page.locator('.sh-card').count(), page)
    rep.check(f'{label}: no JavaScript errors or CSP violations', not errors, '; '.join(errors[:3]), page)

    page.click('#logoutBtn')
    page.wait_for_url(lambda u: '/login' in u, timeout=10000)
    rep.check(f'{label}: signing out returns to the sign-in page', '/login' in page.url, page.url, page)
    browser.close()


def serve(port):
    """SenseHive on a fresh, seeded temporary database, in a background thread. Returns its URL."""
    for stream in (sys.stdout, sys.stderr):        # the app prints emoji; Windows consoles are cp1252
        try:
            stream.reconfigure(errors='replace')
        except (AttributeError, ValueError):
            pass
    tmp = tempfile.mkdtemp(prefix='sensehive-ui-')
    os.environ.update(DB_PATH=os.path.join(tmp, 'ui.db'), SENSEHIVE_ADMIN_PASSWORD=PASSWORD,
                      HEARTBEAT_MASTER_KEY=os.urandom(32).hex(), SECRET_KEY=os.urandom(16).hex(),
                      HEARTBEAT_BROKERS=json.dumps(BROKERS))
    import app
    app.init_db()
    seed(app)
    import logging
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    threading.Thread(target=lambda: app.app.run(port=port, threaded=True, use_reloader=False),
                     daemon=True).start()
    time.sleep(1.5)
    return f'http://127.0.0.1:{port}'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='ui-report')
    ap.add_argument('--port', type=int, default=5099)
    ap.add_argument('--quick', action='store_true', help='base screen sizes only, no zoom levels')
    ap.add_argument('--min-checks', type=int, default=0,
                    help='fail if fewer checks ran (guards against a suite that silently shrinks)')
    args = ap.parse_args()

    base = serve(args.port)
    rep = Report(args.out)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        run_layout(pw, base, rep, SCREENS + ([] if args.quick else ZOOMS))
        run_layout(pw, base, rep, [SCREENS[0], SCREENS[3]], dark=True)
        run_interactions(pw, base, rep, 'desktop', 1920, 1080, 1)
        run_interactions(pw, base, rep, 'phone', 390, 844, 3)
    total = rep.passes + len(rep.fails)
    short = args.min_checks and total < args.min_checks
    print(f'\n{rep.passes} checks passed, {len(rep.fails)} failed')
    if short:
        print(f'Only {total} checks ran, fewer than the required {args.min_checks}: part of the suite was skipped')
    if rep.fails:
        print(f'Screenshots of failures: {os.path.abspath(args.out)}')
    summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a', encoding='utf-8') as f:
            f.write(f'### Browser UI test\n\n| Checks | Passed | Failed | Required at least |\n|---|---|---|---|\n'
                    f'| {total} | {rep.passes} | {len(rep.fails)} | {args.min_checks or "-"} |\n\n'
                    'Phone, tablet, laptop and desktop; zoom 67 to 200 percent; light and dark.\n\n')
            for line in rep.fails[:40]:
                f.write(f'- FAIL {line}\n')
    return 1 if rep.fails or short else 0


if __name__ == '__main__':
    sys.exit(main())
