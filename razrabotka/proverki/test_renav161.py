"""-161: копии ответов во вкладке (слежение Playwright за сетью). Настоящий браузер: облегчённая вкладка («robots.txt»)
сама запрашивает ответы по 4.8 МБ (как линия Олимпа) — память растёт и уборка мусора её не возвращает; renav_step заходит
на тот же адрес заново — память возвращается, вкладка снова получает данные. Вкладку Винлайна renav не трогает (её поток
оборвался бы); страница-сайт (FotMob) — только раз в RENAV_SITE_EVERY и снова не рисуется; капча — никогда."""
import sys, threading, json, tempfile, pathlib, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
BODY = json.dumps({'items': [{'id': i, 'n': 'команда %d' % i, 'o': [1.5, 2.5, 3.5] * 5} for i in range(30000)]}).encode()
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path.startswith('/api'):
            b, ct = BODY, 'application/json'
        elif self.path.startswith('/robots.txt'):
            b, ct = b'User-agent: *', 'text/plain'
        else:
            b, ct = b'<html><body><div id=a>site</div></body></html>', 'text/html'
        self.send_response(200); self.send_header('Content-Type', ct); self.end_headers(); self.wfile.write(b)
srv = ThreadingHTTPServer(('127.0.0.1', 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'
from playwright.sync_api import sync_playwright
pw = sync_playwright().start()
br = pw.chromium.launch(executable_path='/opt/pw-browsers/chromium', args=list(S.BROWSER_ARGS))
def chrome():
    return sum((S.proc_mem_mb(p) or {}).get('private', 0) for p, nm in S.descendants(S.os.getpid()) if 'chrom' in nm)
def page(url):
    p = br.new_page(); p.goto(url); return p
odds = page(base + '/robots.txt')
olimp = page(base + '/robots.txt')
wl = page(base + '/robots.txt'); wl.evaluate('window.__mark = 1')            # «поток» Винлайна живёт в этой странице
fot = page(base + '/'); cap = page(base + '/captcha.html?x=1')
class Pin: page = None
class Ext: pages = {'fotmob': fot, 'sofascore': cap}
class F:
    def __init__(s, name, pg): s.name, s.page = name, pg
W = S.WinlineFeed.__new__(S.WinlineFeed); W.name, W.page = 'Винлайн', wl
C = S.Collector.__new__(S.Collector); C.browser = br; C.page = odds; C.pin = Pin(); C.ext = Ext()
C.feeds = [F('Олимп', olimp), W]
C.gc_step()
def load(p, n=40):
    for i in range(n):
        assert p.evaluate(S.PAGE_FETCH_JS, f'{base}/api/{time.time()}_{i}')['s'] == 200
m0 = chrome(); load(odds); load(olimp)
C.gc_ts = 0; C.gc_step(); odds.wait_for_timeout(1500); m1 = chrome()
C.renav_step(); assert 'renav' not in S.STATE.status, 'первый раз — через 10 мин после запуска'
C.renav_ts = 0; C.renav_step(); r = S.STATE.status['renav']; odds.wait_for_timeout(1500); m2 = chrome()
print('Chrome, МБ: до', m0, '· после 2×40 ответов по 4.8 МБ и уборки мусора', m1, '· после захода заново', m2)
print('renav:', json.dumps({k: v for k, v in r.items() if k != 'hist'}, ensure_ascii=False))
assert m1 - m0 > 150, 'копии ответов должны копиться и после уборки мусора'
assert m1 - m2 > 150, 'заход заново должен вернуть память'
assert set(r['pages']) == {'odds.ru', 'Олимп'}, r['pages']                     # Винлайн, сайт (не пора), капча — нет
assert wl.evaluate('window.__mark') == 1, 'вкладку Винлайна трогать нельзя'
assert odds.url.endswith('/robots.txt') and odds.evaluate(S.PAGE_FETCH_JS, base + '/api/z')['s'] == 200
# через час — и сайт (снова не рисуется), капча — никогда
C.renav_ts = 0; C.renav_site_ts = 0; C.renav_step(); r = S.STATE.status['renav']
assert set(r['pages']) == {'odds.ru', 'Олимп', 'стат. fotmob'}, r['pages']
assert fot.evaluate("getComputedStyle(document.documentElement).display") == 'none'
assert len(r['hist']) == 2
# повтор сразу — ничего (раз в 30 мин)
ts = r['ts']; C.renav_step(); assert S.STATE.status['renav']['ts'] == ts
br.close(); pw.stop()
print('ВСЁ ОК')
