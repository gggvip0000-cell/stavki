"""-160: уборка мусора во вкладках программы. Настоящий браузер, вкладка на «robots.txt» сама запрашивает ответы по 1 МБ
(как линия Олимпа): без уборки память Chrome растёт с каждой пачкой, с gc_step раз в пачку — встаёт. gc_step не чаще GC_EVERY."""
import sys, threading, json, tempfile, pathlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
BODY = json.dumps({'x': 'y' * 1000000}).encode()
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        b = BODY if self.path.startswith('/api') else b'User-agent: *'
        self.send_response(200); self.send_header('Content-Type', 'application/json'); self.end_headers(); self.wfile.write(b)
srv = ThreadingHTTPServer(('127.0.0.1', 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'
from playwright.sync_api import sync_playwright
pw = sync_playwright().start()
def chrome():
    return sum((S.proc_mem_mb(p) or {}).get('private', 0) for p, nm in S.descendants(S.os.getpid()) if 'chrom' in nm)
class Pin: page = None
class Ext: pages = {}
def run(use_gc):
    br = pw.chromium.launch(executable_path='/opt/pw-browsers/chromium', args=list(S.BROWSER_ARGS))
    p = br.new_page(); p.goto(base + '/robots.txt')
    C = S.Collector.__new__(S.Collector); C.browser = br; C.page = p; C.pin = Pin(); C.ext = Ext(); C.feeds = []
    m = [chrome()]
    for k in range(5):
        for i in range(120):
            p.evaluate(S.PAGE_FETCH_JS, f'{base}/api/{k}_{i}')
        if use_gc:
            C.gc_ts = 0; C.gc_step(); p.wait_for_timeout(1500)
        m.append(chrome())
    if use_gc:                                           # второй вызов сразу — не делает ничего (раз в 5 мин)
        ts = S.STATE.status['gc']['ts']; C.gc_step(); assert S.STATE.status['gc']['ts'] == ts
    br.close()
    return m
a = run(False); b = run(True)
print('память Chrome, МБ, после каждых 120 ответов по 1 МБ: без уборки', a, '· с уборкой', b)
assert a[-1] - a[1] > 150 and b[-1] - b[2] < 30 and b[-1] < a[-1] - 150, (a, b)   # с уборкой — встаёт после второй пачки
pw.stop()
print('ВСЁ ОК')
