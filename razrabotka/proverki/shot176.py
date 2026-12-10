"""-176: под таблицей каждой видимой вкладки — «ожидалось по честной цене после налога · вышло · разброс везения»."""
import sys, json, tempfile, pathlib, threading
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
con = S.db_open()
r = json.load(open(sys.argv[2], encoding='utf-8'))
for t, rows in (('paper2', r['paper2']), ('expr', r['expr']['rows'])):
    cols = [c[1] for c in con.execute(f'PRAGMA table_info({t})')]
    for x in rows:
        ks = [k for k in x if k in cols]
        con.execute(f"INSERT INTO {t} ({','.join(ks)}) VALUES ({','.join('?' * len(ks))})", [x[k] for k in ks])
con.commit()
S.STATS_DB = S.db_connect(check_same_thread=False); S.STATS_STAKE = 100
srv = S.QuietServer(('127.0.0.1', 0), S.Handler); port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
out = sys.argv[1]
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    br = p.chromium.launch(executable_path='/opt/pw-browsers/chromium')
    for w in (1280, 390):
        pg = br.new_page(viewport={'width': w, 'height': 900})
        errs = []; pg.on('pageerror', lambda e: errs.append(str(e)))
        pg.goto(f'http://127.0.0.1:{port}/'); pg.wait_for_timeout(2500)
        for i, code in enumerate(('У', 'ЭБ', 'ЭА')):
            pg.evaluate(f"document.querySelectorAll('.pvb')[{i}].click()"); pg.wait_for_timeout(1500)
            st = pg.evaluate("[...document.querySelectorAll('#paper .st')].map(x=>x.innerText.replace(/\\s+/g,' '))")
            line = [x for x in st if 'ожидалось' in x]
            print(w, code, line)
            assert len(line) == 1 and 'вышло после налога' in line[0] and 'на тех же' in line[0] and 'разброс везения' in line[0], st
            pg.evaluate("document.querySelector('#paper .st b').scrollIntoView({block:'center'})")
            pg.screenshot(path=f'{out}/shot176_{w}_{code}.png')
        print('   ошибки', errs); assert not errs
        pg.close()
    br.close()
srv.shutdown()
print('ВСЁ ОК')
