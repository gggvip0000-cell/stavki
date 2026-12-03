"""-159: отсечение лишнего на страницах (шрифты, видео, реклама и счётчики; у статистики — и стили). Настоящий браузер,
подставной «сайт» с шрифтом, стилем, видео и тремя рекламными рамками с чужих адресов (doubleclick, googlesyndication, adnxs —
подменены на 127.0.0.1): без отсечения — рамки грузятся отдельными процессами браузера; с отсечением — ни шрифта, ни видео,
ни рамок, процессов меньше, запрос данных сайта проходит как раньше; стиль отсекается только у страниц статистики."""
import sys, threading, tempfile, pathlib, collections, json, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
HITS = collections.Counter()
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        host = (self.headers.get('Host') or '').split(':')[0]
        HITS[(host if 'doubleclick' in host or 'googlesyndication' in host or 'adnxs' in host else 'site', self.path.split('?')[0])] += 1
        if self.path.startswith('/site'):
            port = self.server.server_address[1]
            body = f"""<html><head><link rel=stylesheet href="/app.css"><style>@font-face{{font-family:F;src:url(/f.woff2)}} body{{font-family:F}}</style></head>
<body>текст<video src="/v.mp4" autoplay muted></video>
<iframe src="http://ads.doubleclick.net:{port}/ad"></iframe><iframe src="http://tpc.googlesyndication.com:{port}/ad"></iframe>
<iframe src="http://ib.adnxs.com:{port}/ad"></iframe></body></html>""".encode()
            ct = 'text/html; charset=utf-8'
        elif self.path.startswith('/ad'):
            body, ct = b'<html><body>' + b'<div>ad</div>' * 3000 + b'<script>let a=[];for(let i=0;i<300000;i++)a.push({i})</script></body></html>', 'text/html'
        elif self.path.startswith('/api'):
            body, ct = b'{"ok": 1}', 'application/json'
        else:
            body, ct = b'x' * 2000, 'text/css' if self.path.endswith('.css') else 'application/octet-stream'
        self.send_response(200); self.send_header('Content-Type', ct); self.end_headers(); self.wfile.write(body)
srv = ThreadingHTTPServer(('0.0.0.0', 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
port = srv.server_address[1]; base = f'http://127.0.0.1:{port}'
from playwright.sync_api import sync_playwright
pw = sync_playwright().start()
args = list(S.BROWSER_ARGS) + ['--host-resolver-rules=MAP *.doubleclick.net 127.0.0.1, MAP *.googlesyndication.com 127.0.0.1, MAP *.adnxs.com 127.0.0.1']

def run(light, css=False):
    HITS.clear(); S.STATE.status.pop('blocked', None)
    br = pw.chromium.launch(headless=True, args=args, executable_path='/opt/pw-browsers/chromium')
    pg = br.new_page()
    if light:
        S.lighten_page(pg, 'тест', css=css)
    pg.goto(base + '/site', wait_until='domcontentloaded'); pg.wait_for_timeout(2500)
    r = pg.evaluate(S.PAGE_FETCH_JS, base + '/api/data')
    info = br.new_browser_cdp_session().send('SystemInfo.getProcessInfo')
    rend = sum(1 for p in info['processInfo'] if p['type'] == 'renderer')
    pid_mem = sum((S.proc_mem_mb(pid) or {}).get('private', 0) for pid, nm in S.descendants(S.os.getpid()) if 'chrom' in nm)
    out = dict(hits=dict(HITS), renderers=rend, chrome_private_mb=pid_mem, data=r, blocked=S.STATE.status.get('blocked'))
    br.close()
    return out
a = run(False); b = run(True); c = run(True, css=True)
for n, x in (('без отсечения', a), ('с отсечением', b), ('с отсечением и без стилей', c)):
    print(f"{n}: процессов-отрисовщиков {x['renderers']}, память Chrome {x['chrome_private_mb']} МБ, данные {x['data']['s']}, "
          f"запросы {sorted(k[0] + k[1] for k in x['hits'])}, отсечено {x['blocked']}")
ads = lambda x: sum(v for k, v in x['hits'].items() if k[0] != 'site')
assert ads(a) == 3 and ads(b) == 0 and ads(c) == 0
assert ('site', '/f.woff2') in a['hits'] and ('site', '/f.woff2') not in b['hits'] and ('site', '/v.mp4') not in b['hits']
assert ('site', '/app.css') in b['hits'] and ('site', '/app.css') not in c['hits']
assert all(x['data']['s'] == 200 for x in (a, b, c))
assert b['renderers'] < a['renderers'], (a['renderers'], b['renderers'])
assert b['blocked']['тест'].get('реклама/счётчик') == 3
pw.stop()
print('ВСЁ ОК')
