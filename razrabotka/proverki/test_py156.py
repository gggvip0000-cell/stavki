"""-156: замер нагрузки программы. Поток, считающий json (работа), и поток, который спит и ждёт сеть (ожидание):
работа видна в сводке с именем своей функции, ожидание — нет; процессор программы ~ одно ядро занятым потоком."""
import sys, threading, time, json, socket, tempfile, pathlib
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
stop = [False]
def busy_work():
    while not stop[0]:
        json.loads(json.dumps({'a': list(range(2000))}))
def lazy():
    while not stop[0]:
        time.sleep(0.2)
def net():
    a, b = socket.socketpair()
    a.settimeout(5)
    try: a.recv(10)
    except Exception: pass
threading.Thread(target=busy_work, name='работа', daemon=True).start()
threading.Thread(target=lazy, name='сон', daemon=True).start()
threading.Thread(target=net, name='сеть', daemon=True).start()
P = S.PySampler(); P.WINDOW = 3
t = threading.Thread(target=P.run, daemon=True); t.start()
time.sleep(3.6); stop[0] = True
s = S.STATE.status['py_load']
print(s)
thr = s['threads_cpu_pct']
assert thr.get('работа', 0) > 60 and thr.get('сон', 0) < 5 and thr.get('сеть', 0) < 5, thr
assert s['cpu_pct_one_core'] > 60, s
top = dict(s['top_busy_pct'])
assert not any(w.startswith('сон') or w.startswith('сеть') for w in top), top
assert sum(v for w, v in top.items() if w.startswith('работа')) > 60, top
print('ВСЁ ОК')
