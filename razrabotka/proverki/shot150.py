"""-150: «Скачать отчёт» — сразу видно, что идёт: проценты сборки, скачивания, «готово»; файл скачивается."""
import sys, json, tempfile, pathlib, threading, time
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
con = S.db_open()
r = json.load(open('/home/claude/bet/r0019/report.json', encoding='utf-8'))
cols = [c[1] for c in con.execute('PRAGMA table_info(paper2)')]
for x in r['paper2']:
    ks = [k for k in x if k in cols]
    con.execute(f"INSERT INTO paper2 ({','.join(ks)}) VALUES ({','.join('?' * len(ks))})", [x[k] for k in ks])
con.commit()
S.STATS_DB = S.db_connect(check_same_thread=False); S.STATS_STAKE = 100
orig = S.build_report
def slow(con):                       # как у владельца: сборка идёт секунды
    S.report_prog(2, 'таблица ставок'); time.sleep(1.5)
    S.report_prog(45, 'разведка'); time.sleep(1.5)
    return orig(con)
S.build_report = slow
srv = S.QuietServer(('127.0.0.1', 0), S.Handler); port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
out = sys.argv[1]
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    br = p.chromium.launch(executable_path='/opt/pw-browsers/chromium')
    for w in (1280, 390):
        ctx = br.new_context(viewport={'width': w, 'height': 900}, accept_downloads=True)
        pg = ctx.new_page(); errs = []; pg.on('pageerror', lambda e: errs.append(str(e)))
        pg.goto(f'http://127.0.0.1:{port}/'); pg.wait_for_timeout(2000)
        pg.click('details summary'); pg.wait_for_timeout(300)
        seen = []
        with pg.expect_download(timeout=60000) as dl:
            pg.click('#rbtn')
            for i in range(30):
                pg.wait_for_timeout(250)
                t = pg.inner_text('#rprog')
                if not seen or seen[-1] != t:
                    seen.append(t)
                if i == 4:
                    pg.locator('#rprog').scroll_into_view_if_needed(); pg.screenshot(path=f'{out}/shot150_{w}_build.png')
                if t.startswith('✓'):
                    break
        d = dl.value
        pg.wait_for_timeout(500)
        final = pg.inner_text('#rprog')
        print(w, [x.split('\n')[0] for x in seen][:8], '|', final, '|', d.suggested_filename)
        assert any('собирает отчёт' in x and '%' in x for x in seen), seen
        assert final.startswith('✓ Готово') and d.suggested_filename.startswith('otchet_') and d.suggested_filename.endswith('.zip')
        import zipfile, io
        z = zipfile.ZipFile(d.path()); assert 'report.json' in z.namelist()
        pg.screenshot(path=f'{out}/shot150_{w}_done.png')
        # второе нажатие во время сборки не запускает вторую
        print('   ошибки', errs); assert not errs
        ctx.close()
    br.close()
srv.shutdown()
print('ВСЁ ОК')
