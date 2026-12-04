"""-153: облегчение вкладок. Настоящий браузер, два подставных сайта на 127.0.0.1:
1) сайт с robots.txt — вкладка уходит на robots.txt, запрос изнутри страницы (как Олимп/odds.ru/FotMob) и запрос
   context.request (как PARI) проходят, куки сайта на месте; скрипты сайта больше не работают (счётчик не растёт);
2) сайт без robots.txt (404) и сайт, где robots.txt — страница-проверка (text/html) — вкладка остаётся на сайте;
3) unpark возвращает сайт и запрещает парковку; feed_start паркует контору, после 3 неудач подряд — возвращает сайт;
4) load_step пишет память/элементы/процессор вкладок и процессы браузера; браузер запускается с BROWSER_ARGS."""
import sys, threading, json, time as _t, tempfile, pathlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())

SITE = b"""<html><body><h1>site</h1><img src="/pic.png"><script>
document.cookie='sess=abc; path=/'; window.ticks=0; setInterval(()=>{window.ticks++; fetch('/tick')}, 100);
</script></body></html>"""
HITS = {'tick': 0, 'pic': 0}
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, ct, body):
        self.send_response(code); self.send_header('Content-Type', ct); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        mode = self.server.mode
        if self.path == '/tick':
            HITS['tick'] += 1; return self.send(200, 'text/plain', b'ok')
        if self.path == '/pic.png':
            HITS['pic'] += 1; return self.send(200, 'image/png', b'x')
        if self.path == '/robots.txt':
            if mode == 'ok': return self.send(200, 'text/plain; charset=utf-8', b'User-agent: *\n')
            if mode == 'html': return self.send(200, 'text/html', b'<html>check you are human</html>')
            return self.send(404, 'text/html', b'nope')
        if self.path.startswith('/api/'):
            ck = self.headers.get('Cookie', '')
            return self.send(200, 'application/json', json.dumps({'cookie': ck}).encode())
        return self.send(200, 'text/html; charset=utf-8', SITE)
srv = {}
for mode in ('ok', 'html', '404'):
    s = ThreadingHTTPServer(('127.0.0.1', 0), H); s.mode = mode
    threading.Thread(target=s.serve_forever, daemon=True).start()
    srv[mode] = f'http://127.0.0.1:{s.server_address[1]}'

from playwright.sync_api import sync_playwright
pw = sync_playwright().start()
br = pw.chromium.launch(headless=True, args=list(S.BROWSER_ARGS), executable_path='/opt/pw-browsers/chromium')
# 1) парковка удалась
pg = br.new_page()
pg.goto(srv['ok'] + '/line', wait_until='domcontentloaded'); pg.wait_for_timeout(800)
assert HITS['pic'] == 0, 'картинки должны быть выключены'
assert S.park_page(pg, 'тест') is True and pg.url.endswith('/robots.txt'), pg.url
t0 = HITS['tick']; pg.wait_for_timeout(1000)
assert HITS['tick'] - t0 <= 1, ('скрипты сайта работают после парковки', HITS['tick'] - t0)
r = pg.evaluate(S.PAGE_FETCH_JS, srv['ok'] + '/api/x')
assert r['s'] == 200 and 'sess=abc' in r['t'], r
rr = pg.context.request.get(srv['ok'] + '/api/y')
assert rr.status == 200 and 'sess=abc' in rr.text()
assert S.STATE.status['park']['тест']['ok'] is True
print('1) облегчено: запросы изнутри страницы и context.request идут, куки на месте, скрипты сайта стоят')
# 2) нет robots.txt / проверка вместо него — остаётся на сайте
for mode in ('404', 'html'):
    p2 = br.new_page(); p2.goto(srv[mode] + '/line', wait_until='domcontentloaded')
    assert S.park_page(p2, 'тест-' + mode) is False and p2.url.endswith('/line'), (mode, p2.url)
    assert p2.evaluate('typeof window.ticks') == 'number'
    print(f'2) robots.txt {mode}: вкладка осталась на сайте —', S.STATE.status['park']['тест-' + mode]['why'])
# 3) feed_start паркует, 3 неудачи подряд — сайт обратно, повторно не паркует
class Feed:
    name = 'PARI'
    def __init__(self): self.page, self.fails, self.last_poll, self.page_url, self.host = None, 0, 0, '', ''
    def start(self, browser, timeout=90000):
        self.page = browser.new_page(); self.page.goto(srv['ok'] + '/sports', wait_until='domcontentloaded')
    def poll(self):
        raise RuntimeError('ответ 403')
C = S.Collector.__new__(S.Collector)
C.browser = br; C.cfg = {'direct_poll_sec': 0}; C.poll_pin = lambda: None
f = Feed(); C.feeds = [f]
assert C.feed_start(f) and f.parked and f.page.url.endswith('/robots.txt')
for _ in range(3):
    f.last_poll = 0; C.poll_feeds()
assert not f.parked and f.no_park and f.page.url.endswith('/sports'), f.page.url
assert S.park_feed(f, 'PARI') is False and f.page.url.endswith('/sports')
print('3) контора: облегчена → 3 неудачи → вернул сайт —', S.STATE.status['park']['PARI']['why'])
# 4) замер нагрузки
class Pin: page = None; parked = False
class Ext: pages = {}
C.page, C.pin, C.ext = pg, Pin(), Ext()
C.load_step(); S.time.sleep(0)
C.load_ts = 0
_t.sleep(1)
C.load_step()
ld = S.STATE.status['load']
print('4) нагрузка:', json.dumps(ld, ensure_ascii=False)[:600])
assert ld['pages']['odds.ru']['heap_mb'] >= 0 and ld['pages']['PARI']['nodes'] > 0 and ld['pages']['Pinnacle'] == {'closed': True}
assert ld['browser']['n_pages'] == 4, ld['browser']
mh = ld['browser']['mem_hist']
assert len(mh) == 2 and mh[-1][2] > 30 and mh[-1][3] > 50 and mh[-1][4] >= 3, mh   # -158: Node, Chrome, процессы
print('   память:', ld['browser']['mem_mb'])
ph = ld['browser']['proc_hist']                     # -162: память каждого процесса браузера; что живёт в браузере
assert len(ph) == 2 and any(t == 'renderer' and (m or 0) > 5 for t, pid, m in ph[-1][1]), ph[-1]
tg = ld['browser']['targets']; print('   процессы:', ph[-1][1][:4], '· цели:', tg[:5])
assert sum(1 for t, u in tg if t == 'page') == 4, tg
assert ld['pages']['PARI']['cpu_pct'] is not None and ld['browser'].get('processes'), ld
br.close(); pw.stop()
print('ВСЁ ОК')
