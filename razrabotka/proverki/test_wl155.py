"""-155: Винлайн — свой поток websocket с облегчённой вкладки (robots.txt), настоящий браузер, свой сервер websocket:
1) сайт открыт → вкладка на robots.txt, сайт больше не работает; свой поток отправил 5 команд сайта, кадры идут в очередь;
2) сервер закрыл поток 4001 (нужна капча) — свой поток не переподключается; через 90 с без кадров — сайт обратно, без облегчения;
3) нет robots.txt — сайт остаётся, кадры идут от сайта как раньше; 4) свой поток молчит 20 с — сайт обратно;
5) hide_page: страница не рисуется, но её скрипты работают."""
import sys, socket, threading, hashlib, base64, struct, time, tempfile, pathlib
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
CMDS, MODE = [], {'ws': 'ok', 'robots': True}
SITE = b"""<html><body><div id=x></div><script>window.ticks=0;
const ws=new WebSocket('ws://'+location.host+'/data_ng?client=newsite&nb=true'); ws.binaryType='arraybuffer';
ws.onopen=()=>ws.send('site');
setInterval(()=>{window.ticks++; document.getElementById('x').textContent=window.ticks},50)</script></body></html>"""

def handle(c):
    try:
        _handle(c)
    finally:
        try: c.close()
        except OSError: pass

def _handle(c):
    req = b''
    while b'\r\n\r\n' not in req:
        d = c.recv(4096)
        if not d: return
        req += d
    head = req.decode('latin1')
    path = head.split(' ')[1]
    if 'Upgrade: websocket' in head or 'upgrade: websocket' in head.lower():
        key = [l.split(':', 1)[1].strip() for l in head.split('\r\n') if l.lower().startswith('sec-websocket-key')][0]
        acc = base64.b64encode(hashlib.sha1((key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        c.sendall(f'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {acc}\r\n\r\n'.encode())
        c.settimeout(0.3); buf = b''; got = []
        while True:
            try:
                d = c.recv(4096)
                if not d: return
                buf += d
            except socket.timeout:
                pass
            while len(buf) >= 6:
                ln = buf[1] & 127; o = 2
                if ln == 126: ln = struct.unpack('>H', buf[2:4])[0]; o = 4
                if len(buf) < o + 4 + ln: break
                mask = buf[o:o + 4]; data = bytes(b ^ mask[i % 4] for i, b in enumerate(buf[o + 4:o + 4 + ln]))
                op = buf[0] & 15; buf = buf[o + 4 + ln:]
                if op == 1: got.append(data.decode()); CMDS.append(data.decode())
                if op == 8: return
            if MODE['ws'] == 'close4001' and len(got) >= 5:
                c.sendall(b'\x88\x02' + struct.pack('>H', 4001)); return
            if MODE['ws'] in ('ok', 'close4001') and got:
                pay = b'\x1f\x8b' + b'frame'
                try: c.sendall(b'\x82' + bytes([len(pay)]) + pay)
                except OSError: return
        return
    if path == '/robots.txt' and MODE['robots']:
        body, ct = b'User-agent: *\n', 'text/plain'
    elif path == '/robots.txt':
        body, ct = b'no', 'text/html'
    else:
        body, ct = SITE, 'text/html'
    c.sendall(f'HTTP/1.1 200 OK\r\nContent-Type: {ct}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n'.encode() + body)
    c.close()

srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind(('127.0.0.1', 0)); srv.listen(50)
port = srv.getsockname()[1]
def serve():
    while True:
        c, _ = srv.accept(); threading.Thread(target=handle, args=(c,), daemon=True).start()
threading.Thread(target=serve, daemon=True).start()
S.WS_URL = f'ws://127.0.0.1:{port}/data_ng?client=newsite&nb=true'

from playwright.sync_api import sync_playwright
pw = sync_playwright().start()
br = pw.chromium.launch(headless=True, args=list(S.BROWSER_ARGS), executable_path='/opt/pw-browsers/chromium')
def feed():
    f = S.WinlineFeed(); f.SITE = f'http://127.0.0.1:{port}/stavki/sport/futbol'; return f
# 1) облегчение
f = feed(); f.start(br, timeout=20000)
assert f.parked and f.page.url.endswith('/robots.txt'), f.page.url
assert ['lang', 'AA==', 'data', 'WINLINE', 'getdate'] == [x for x in CMDS if x != 'site'][:5], CMDS
n0 = len(f.queue); f.page.wait_for_timeout(1500); assert len(f.queue) > n0, 'кадры своего потока не идут'
assert f.page.evaluate('typeof window.ticks') == 'undefined'
print('1) свой поток с robots.txt: команды', CMDS[-5:], 'кадров', len(f.queue))
# 2) 4001 — не переподключается; 90 с тишины → сайт
MODE['ws'] = 'close4001'; c0 = len(CMDS)
f.page.evaluate('() => window.__wl.close()'); f.page.wait_for_timeout(5000)
assert f.page.evaluate('() => window.__wlclose') == 4001, f.page.evaluate('() => window.__wlclose')
c1 = len(CMDS); f.page.wait_for_timeout(4000); assert len(CMDS) == c1, 'после 4001 переподключился'
MODE['ws'] = 'ok'
f.queue = []; f.last_frame = 0; f.started = time.time() - 100
try: f.poll(); raise AssertionError('ждали ошибку')
except RuntimeError as e: print('2) 4001:', e)
assert not f.parked and f.no_park and f.page.url.endswith('/futbol'), f.page.url
f.page.wait_for_timeout(1500); assert f.page.evaluate('window.ticks') > 5 and 'site' in CMDS
print('   сайт открыт, причина:', S.STATE.status['park']['Винлайн']['why'])
# 3) нет robots.txt — сайт остаётся
MODE['robots'] = False
g = feed(); g.start(br, timeout=20000); g.page.wait_for_timeout(600)
print(g.parked, g.page.url, g.page.evaluate('typeof window.ticks')); assert not g.parked and g.page.url.endswith('/futbol') and g.page.evaluate('window.ticks') > 0
print('3) нет robots.txt — сайт:', S.STATE.status['park']['Винлайн']['why'])
# 4) свой поток молчит — сайт обратно
MODE['robots'] = True; MODE['ws'] = 'silent'
h = feed(); h.start(br, timeout=20000)
assert not h.parked and h.no_park and h.page.url.endswith('/futbol')
print('4) молчит 20 с:', S.STATE.status['park']['Винлайн']['why'])
# 5) hide_page
p = br.new_page(); MODE['ws'] = 'ok'; p.goto(f'http://127.0.0.1:{port}/x')
assert S.hide_page(p, 'fotmob')
t0 = p.evaluate('window.ticks'); p.wait_for_timeout(600)
assert p.evaluate('window.ticks') > t0 and p.evaluate("getComputedStyle(document.documentElement).display") == 'none'
r = p.evaluate(S.PAGE_FETCH_JS, f'http://127.0.0.1:{port}/robots.txt'); assert r['s'] == 200
print('5) не рисуется, скрипты и запросы работают')
br.close(); pw.stop()
print('ВСЁ ОК')
