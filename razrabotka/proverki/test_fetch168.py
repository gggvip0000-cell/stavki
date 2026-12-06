"""-168: запрос изнутри страницы не держит программу дольше предела; сторож показывает место круга, где ждут браузер.
Настоящий браузер, свой сервер: /ok отвечает, /slow молчит 60 с. Без записей владельца."""
import sys, time, threading, pathlib, tempfile
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
sys.path.insert(0, '/home/user/stavki')
import stavki as S
from playwright.sync_api import sync_playwright


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/slow':
            time.sleep(60)
            return
        if self.path == '/half':                       # заголовки пришли, тело не идёт
            self.send_response(200); self.send_header('Content-Length', '1000'); self.end_headers()
            self.wfile.write(b'x'); self.wfile.flush(); time.sleep(60)
            return
        self.send_response(200); self.send_header('Content-Type', 'text/html'); self.end_headers()
        self.wfile.write(b'<p>ok')

    def log_message(self, *a):
        pass


srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
srv.daemon_threads = True
base = f'http://127.0.0.1:{srv.server_address[1]}'
threading.Thread(target=srv.serve_forever, daemon=True).start()

S.FETCH_TIMEOUT_MS = 3000
# JS строки собраны при загрузке с 40 с — пересобираем с 3 с тем же способом (проверяем сам JS, а не число)
for name in ('PAGE_FETCH_JS', 'FETCH_JS', 'FETCH_MANY_JS'):
    js = getattr(S, name)
    assert '40000' in js and 'нет ответа за 40 с' in js, name
    setattr(S, name, js.replace('40000', '3000').replace('за 40 с', 'за 3 с'))

import greenlet
S.MAIN_GLET = greenlet.getcurrent()
seen = {}


def peek():
    time.sleep(1.2)
    seen['st'] = S.all_stacks()


with sync_playwright() as p:
    b = p.chromium.launch(executable_path='/opt/pw-browsers/chromium')
    pg = b.new_page()
    pg.goto(base + '/ok')
    r = pg.evaluate(S.PAGE_FETCH_JS, base + '/ok')
    assert r['s'] == 200 and 'ok' in r['t'], r
    r = pg.evaluate(S.FETCH_JS, base + '/ok')
    assert r['status'] == 200, r
    for js, key, bad in ((S.PAGE_FETCH_JS, 's', 0), (S.FETCH_JS, 'status', -1)):
        for path in ('/slow', '/half'):
            t = time.time()
            r = pg.evaluate(js, base + path)
            dt = time.time() - t
            assert r[key] == bad and 'нет ответа за 3 с' in r[('t' if key == 's' else 'text')], (path, r)
            assert 2.5 < dt < 6, (path, dt)
    t = time.time()
    rs = pg.evaluate(S.FETCH_MANY_JS, [base + '/ok', base + '/slow'])
    assert time.time() - t < 6 and rs[0]['status'] == 200 and rs[1]['status'] == -1, rs
    assert -1 in S.BUSY_STATUSES                        # odds.ru: оборванный запрос — «сервер занят», как обрыв

    def waiting_in_loop_step():
        return pg.evaluate(S.PAGE_FETCH_JS, base + '/slow')
    threading.Thread(target=peek, daemon=True).start()
    waiting_in_loop_step()
    st = seen['st']
    assert '--- круг программы (где ждёт браузер)' in st and 'waiting_in_loop_step' in st, st[:1500]
    b.close()

S.MAIN_GLET = None                                      # без зелёной нити — как раньше, без ошибки
assert '--- круг' not in S.all_stacks().replace("'--- круг'", '')
print('ВСЁ ОК')
