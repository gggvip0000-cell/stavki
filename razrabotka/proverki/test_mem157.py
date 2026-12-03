"""-157: (1) ответы context.request (PARI, Pinnacle через браузер) освобождаются — и при ошибке; (2) Олимп: запрос не дошёл
(«Failed to fetch») — тот же путь по адресу страницы (olimp.bet без www), дальше берётся оттуда; (3) слушатели запросов Олимпа
живут только пока сайт открывается; (4) в настоящем браузере 300 запросов PARI-образом не копят тела ответов в посреднике."""
import sys, json, tempfile, pathlib, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())

class Resp:
    def __init__(self, st, t, log): self.status, self._t, self.log = st, t, log
    def text(self): return self._t
    def dispose(self): self.log.append('dispose')
class Ctx:
    def __init__(self, st, t): self.log, self.st, self.t = [], st, t; self.request = self
    def get(self, url, **kw): return Resp(self.st, self.t, self.log)
class Pg:
    def __init__(self, ctx): self.context = ctx
# 1) PARI
f = S.DirectFeed(S.DIRECT_BOOKS[1]); c = Ctx(200, '{"a": 1}'); f.page = Pg(c)
assert f.fetch('/events/list') == {'a': 1} and c.log == ['dispose']
c2 = Ctx(500, 'err'); f.page = Pg(c2)
try: f.fetch('/x'); raise AssertionError
except RuntimeError: pass
assert c2.log == ['dispose']
# Pinnacle через браузер
p = S.PinnacleFeed(); p.mode = 'browser'; p.headers = {'x-api-key': 'k'}; c3 = Ctx(200, '[1, 2]'); p.page = Pg(c3)
assert p.get('/sports') == [1, 2] and c3.log == ['dispose']
print('1) ответы освобождаются')
# 2) Олимп: www не отвечает (0), olimp.bet отвечает
class OP:
    url = 'https://olimp.bet/robots.txt'
    def __init__(self): self.asked = []
    def evaluate(self, js, u):
        self.asked.append(u)
        if u.startswith('https://www.olimp.bet/'): return {'s': 0, 't': 'TypeError: Failed to fetch'}
        return {'s': 200, 't': '{"items": []}'}
o = S.OlimpFeed(); o.page = OP(); o.page_url = o.page.url
assert o.get('v2/events?x=1') == '{"items": []}' and o.API == 'https://olimp.bet/platform-api/', o.API
n = len(o.page.asked); o.get('v2/events?x=2'); assert len(o.page.asked) == n + 1   # дальше сразу верный адрес
print('2) Олимп переключился:', o.stat['api_switch'])
# 3) + 4) настоящий браузер
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        body = (b'<html>ok</html>' if self.path.startswith('/line') else b'{"x":"' + b'y' * 400000 + b'"}')
        self.send_response(200); self.send_header('Content-Type', 'text/html' if self.path.startswith('/line') else 'application/json')
        self.end_headers(); self.wfile.write(body)
srv = ThreadingHTTPServer(('127.0.0.1', 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'
from playwright.sync_api import sync_playwright
pw = sync_playwright().start()
br = pw.chromium.launch(headless=True, executable_path='/opt/pw-browsers/chromium')
o = S.OlimpFeed(); o.SITE = base + '/line/football-100'; o.API = base + '/platform-api/'
o.start(br, timeout=20000)
assert not o.page.listeners('request') if hasattr(o.page, 'listeners') else True
impl = o.page._impl_obj
cnt = sum(len(v) for k, v in impl._events.items() if k in ('request', 'response', 'websocket'))
assert cnt == 0, impl._events
print('3) слушатели Олимпа сняты после открытия')
def node_mb():
    return sum((S.proc_mem_mb(p) or {}).get('ws', 0) for p in S.child_pids('node'))
pg = br.new_page(); pg.goto(base + '/line')
def rounds(dispose, n=4):
    out = [node_mb()]
    for k in range(n):
        for i in range(250):
            r = pg.context.request.get(base + f'/d{k}_{i}')
            r.text()
            if dispose:
                S.api_dispose(r)
        out.append(node_mb())
    return out
a1 = rounds(True); a2 = rounds(False)
print('4) посредник, МБ после каждых 250 ответов по 400 КБ: с освобождением', a1, '· без', a2)
assert a1[-1] - a1[1] < 40, a1          # с освобождением — не растёт после первой пачки
assert a2[-1] - a2[0] > 250, a2         # без — растёт на ~100 МБ каждую пачку
br.close(); pw.stop()
print('ВСЁ ОК')
