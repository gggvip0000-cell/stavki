"""-167: сторож зависания, падения и Ctrl+C не молчат. Каждый случай — отдельный процесс (там os._exit)."""
import subprocess, sys, tempfile, pathlib, textwrap
HEAD = textwrap.dedent('''
    import sys, time, pathlib, threading
    sys.path.insert(0, '/home/user/stavki')
    import stavki as S
    S.HERE = pathlib.Path(sys.argv[1])
''')
def run(body, args=()):
    d = tempfile.mkdtemp()
    r = subprocess.run([sys.executable, '-c', HEAD + textwrap.dedent(body), d, *args], capture_output=True, text=True, timeout=120)
    files = {p.name: p.read_text(encoding='utf-8') for p in pathlib.Path(d).iterdir() if p.suffix == '.txt'}
    return r.returncode, files, r.stderr
# 1) круг стоит: 5 мин — стеки в hang.txt, 12 мин — выход с кодом 3 (перезапуск .bat)
code, f, err = run('''
    S.HANG_DUMP_SEC, S.HANG_RESTART_SEC = 1, 3
    S.HangGuard.STEP = 0.2
    S.STATE.loop_beat = time.time()
    threading.Thread(target=S.HangGuard().run, daemon=True, name='сторож').start()
    def stuck_here():
        time.sleep(30)
    stuck_here()
    print('НЕ ДОЛЖНО ДОЙТИ')
''')
assert code == 3, (code, err)
assert 'stuck_here' in f['hang.txt'] and 'поток MainThread' in f['hang.txt'], f
assert 'перезапускается сама' in f['log.txt'], f
assert (pathlib.Path(tempfile.gettempdir())).exists()
# 2) круг идёт — сторож молчит
code, f, err = run('''
    S.HANG_DUMP_SEC, S.HANG_RESTART_SEC = 1, 3
    S.HangGuard.STEP = 0.2
    threading.Thread(target=S.HangGuard().run, daemon=True).start()
    for _ in range(25):
        S.STATE.loop_beat = time.time(); time.sleep(0.2)
    print(S.STATE.status['loop_stand'])
''')
assert code == 0 and 'hang.txt' not in f, (code, f, err)
# 3) сон ноутбука (сторож сам не просыпался > 60 с) — не зависание
code, f, err = run('''
    S.HANG_DUMP_SEC, S.HANG_RESTART_SEC = 100, 200
    S.HangGuard.STEP = 0.2
    real = time.time; shift = [0]
    S.time.time = lambda: real() + shift[0]
    S.STATE.loop_beat = S.time.time()
    threading.Thread(target=S.HangGuard().run, daemon=True).start()
    time.sleep(0.5); shift[0] = 3600          # «проснулись» через час
    time.sleep(1.0)
    print(S.STATE.status['loop_stand'])
''')
assert code == 0 and 'hang.txt' not in f and 'перезапускается' not in f.get('log.txt', ''), (code, f, err)
# 4) Ctrl+C и падение после 3 мин — перезапуск с записью; ошибка в потоке — в log.txt
src = open('/home/user/stavki/stavki.py', encoding='utf-8').read()
tail = src[src.index("if __name__ == '__main__':"):]
for what, expect_code, expect in (('raise KeyboardInterrupt', 3, 'Ctrl+C'),
                                  ('time_shift(); raise ValueError("бах")', 3, 'ошибка: ValueError: бах'),
                                  ('raise ValueError("сразу")', None, 'Программа остановилась')):
    code, f, err = run('''
        import builtins
        builtins.input = lambda *a: None
        def time_shift():
            r = time.time; S.time.time = lambda: r() + 600
            globals()['time'] = S.time
        def main():
            threading.Thread(target=lambda: 1 / 0, name='поток-с-ошибкой').start(); time.sleep(0.3)
            ''' + what + '''
        S.main = main
        tail = open('/home/user/stavki/stavki.py', encoding='utf-8').read()
        tail = tail[tail.index("if __name__ == '__main__':"):].replace("if __name__ == '__main__':", "if True:")
        g = dict(vars(S)); g['main'] = main; g['time'] = time
        exec(tail, g)
    ''')
    log = f.get('log.txt', '')
    assert expect in log, (what, code, f, err)
    assert 'поток-с-ошибкой' in log and 'ZeroDivisionError' in log, (what, f)
    assert 'запуск' in f.get('crash.txt', ''), f
    if expect_code:
        assert code == expect_code, (what, code, err)
    else:
        assert code == 0, (what, code, err)
print('ВСЁ ОК')
