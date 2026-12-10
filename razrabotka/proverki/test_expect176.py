"""-176: (1) «ожидалось по честной цене после налога ± везение» под таблицами видимых способов — одиночные (expect_single) и
купоны (expr_view → expect); (2) замер матчей суток universe_measure / universe_step. Без сети и без записей."""
import sys, tempfile, pathlib, json, math
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
NOW = 1796500000.0
S.time.time = lambda: NOW
con = S.db_open()


def bet(pid, strat, odds, fair, ev, clv, status, profit, void=0):
    con.execute('INSERT INTO paper2 (id, created, match_id, title, league, start_ts, strategy, event, src, bookmaker, market_name,'
                ' outcome, line, odds, fair, ev, rel, pin_age, fam, status, profit, clv, void) VALUES'
                ' (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (pid, NOW - 9000, 100 + pid, 'матч', 'лига', NOW - 8000, strat, 'total', 'сайт', 'Олимп', 'Тотал',
                 'Больше 2.5', 2.5, odds, fair, ev, 0.1, 10, 'total', status, profit, clv, void))
bet(1, 'У', 2.0, 1.9, 0.05, 0.04, 'выигрыш', 1.0)        # p = 0.05/0.1 = 0.5
bet(2, 'У', 3.0, 2.5, 0.10, 0.10, 'проигрыш', -1.0)      # p = 0.1/0.5 = 0.2
bet(3, 'У', 2.0, 1.9, 0.05, None, 'выигрыш', 1.0)        # нет CLV — в «из», не в ожидание
bet(4, 'У', 2.0, 1.9, 0.05, 0.03, 'возврат', 0.0, 1)     # матч не состоялся — не считается
bet(5, 'Ф', 2.0, 1.9, 0.05, 0.04, 'выигрыш', 1.0)        # другой способ
bet(6, 'У', 2.0, 1.9, 0.05, 0.04, 'open', None)          # не рассчитана
con.commit()
e = S.expect_single(con, 'У', 100)
exp = 100 * (0.87 * 1.04 - 1 + 0.13 * 0.5) + 100 * (0.87 * 1.1 - 1 + 0.13 * 0.2)
var = (100 * (1 + 0.87 * 1.0)) ** 2 * 0.25 + (100 * (1 + 0.87 * 2.0)) ** 2 * 0.16
assert e == {'n': 2, 'of': 3, 'exp': round(exp), 'luck': round(math.sqrt(var)), 'fact': round(87 - 100)}, e
assert e['exp'] == -5 and e['luck'] == 144 and e['fact'] == -13, e


def leg(mid, odds, fair, clv, void=False):
    l = {'mid': mid, 'fam': 'total', 'outcome': 'Больше 2.5', 'line': 2.5, 'odds': odds, 'fair': fair, 'start_ts': NOW - 8000,
         'res': [2, 1], 'ev': 0.06}
    if clv is not None:
        l['clv'] = clv
    if void:
        l['void'] = True
    return l
cps = [('выигрыш', 2.1 * 2.6, [leg(1, 2.1, 2.0, 0.05), leg(2, 2.6, 2.5, 0.10)]),
       ('проигрыш', 0.0, [leg(3, 3.0, 2.8, None, True), leg(4, 1.9, 2.0, 0.02)]),    # нога «не состоялся» — не считается
       ('выигрыш', 3.0, [leg(5, 1.5, 1.4, 0.03), leg(6, 2.0, 1.9, None)]),            # нога без CLV — купон не берётся
       ('open', None, [leg(7, 1.5, 1.4, None), leg(8, 2.0, 1.9, None)])]
for i, (st, mult, legs) in enumerate(cps, 1):
    con.execute('INSERT INTO expr (id, created, size, bookmaker, legs, odds, status, mult, settled, kind) VALUES (?,?,?,?,?,?,?,?,?,?)',
                (i, NOW - 9000, 2, 'Олимп', json.dumps(legs), 5.0, st, mult, NOW - 100 if mult is not None else None, 'ЭБ'))
con.commit()
v = S.expr_view(con, 'ЭБ', 100, {}, ({}, {}))
ex = 100 * (0.87 * 1.05 * 1.1 - 1 + 0.13 * 0.2) + 100 * (0.87 * 1.02 - 1 + 0.13 * 0.5)
vr = (100 * (1 + 0.87 * (2.1 * 2.6 - 1))) ** 2 * 0.16 + (100 * (1 + 0.87 * 0.9)) ** 2 * 0.25
fact = 100 * (2.1 * 2.6 - 1) * 0.87 - 100
assert v['expect'] == {'n': 2, 'of': 3, 'exp': round(ex), 'luck': round(math.sqrt(vr)), 'fact': round(fact)}, v['expect']

# paper_stats отдаёт expect у каждой видимой вкладки
ps = S.paper_stats(con, 100)
assert ps['views']['У']['expect'] == e, ps['views']['У'].get('expect')
assert all('expect' in x for x in ps['expr_views'].values())

# --- замер матчей суток
class Pin:
    pass
pin = Pin()
pin.regular = {1: {'home': 'Spartak Moscow', 'away': 'CSKA Moscow', 'start': NOW + 3600, 'league': 7},      # нет в odds.ru, есть у Олимпа
               2: {'home': 'Boca Juniors', 'away': 'River Plate', 'start': NOW + 7200, 'league': 8},         # сопоставлен
               3: {'home': 'Lokomotiv Plovdiv', 'away': 'Botev Plovdiv', 'start': NOW + 7200, 'league': 7},  # ни у кого
               4: {'home': 'Zenit', 'away': 'Rostov', 'start': NOW + 30 * 3600, 'league': 7},                # дальше суток
               5: {'home': 'Rubin Kazan', 'away': 'Krylia Sovetov', 'start': NOW + 3600, 'league': 7},       # у PARI, время ±20 мин
               6: {'home': 'Akhmat Grozny', 'away': 'Sochi', 'start': NOW + 3600, 'league': 7}}             # совпал один хозяин — не пара
pin.match_map = {1: None, 2: (55, False), 3: None}
pin.leagues = {7: {'name': 'Russia - Premier League'}, 8: {'name': 'Argentina - Liga'}}


class Feed:
    def __init__(self, name, evs, mm):
        self.name, self.evs, self.match_map = name, evs, mm

    def football(self):
        return self.evs
ol = Feed('Олимп', [{'id': 'a', 'team1': 'Спартак Москва', 'team2': 'ЦСКА Москва', 'startTime': NOW + 3600},
                    {'id': 'b', 'team1': 'Бока Хуниорс', 'team2': 'Ривер Плейт', 'startTime': NOW + 7200},
                    {'id': 'c', 'team1': 'Спартак Москва', 'team2': 'ЦСКА Москва', 'startTime': NOW + 3600 * 40}], {'b': 55})
pari = Feed('PARI', [{'id': 9, 'team1': 'Крылья Советов', 'team2': 'Рубин', 'startTime': NOW + 3600 + 900},   # хозяева наоборот
                     {'id': 10, 'team1': 'Ахмат', 'team2': 'Оренбург', 'startTime': NOW + 3600}], {})


class Broken:
    name = 'Винлайн'

    def football(self):
        raise RuntimeError('нет страницы')
matches = {55: {'id': 55, 'start': NOW + 7200}, 56: {'id': 56, 'start': NOW + 3600 * 30}}
u = S.universe_measure(pin, [ol, pari, Broken()], matches, NOW)
assert u['oddsru'] == 1, u
assert u['pinnacle'] == {'n': 5, 'mapped': 1, 'not_tried': 2}, u['pinnacle']
assert u['Олимп'] == {'n': 2, 'mapped': 1} and u['PARI'] == {'n': 2, 'mapped': 0}, u
assert 'Винлайн' not in u
un = u['unmapped']
assert un['n'] == 4 and un['like_any'] == 2 and un['like_bk'] == {'Олимп': 1, 'PARI': 1}, un
assert un['leagues'] == [['Russia - Premier League', 4, 2]], un['leagues']
assert sorted(x[1] for x in un['samples']) == ['Rubin Kazan', 'Spartak Moscow'], un['samples']

# universe_step: список матчей — из STATE.matches; первый замер через 10 мин после запуска, дальше раз в 30 мин
with S.STATE.lock:
    S.STATE.matches = dict(matches)
c = S.Collector.__new__(S.Collector)
c.pin, c.feeds = pin, [ol, pari]
c.universe_step()
assert not hasattr(c, 'uni_hist')                             # сразу после запуска — не мерит
S.time.time = lambda: NOW + 601
S.UNIVERSE_SLICE = 0                                         # каждый круг — один шаг замера: замер идёт кусками
n = 0
while not hasattr(c, 'uni_hist'):
    c.universe_step(); n += 1
    assert n < 20
assert n >= 3, n                                              # 4 матча без пары → несколько кругов
u3 = S.STATE.universe
assert u3['unmapped']['passes'] == n and u3['unmapped']['like_any'] == 2, u3['unmapped']
assert u3['hist'][-1][1:] == [1, 5, 1, 2, 1, 2, 0, 2], u3['hist']
assert c.uni_job is None
S.UNIVERSE_SLICE = 1.0
assert 'universe' not in S.STATE.status                       # в /api/state не уходит
c.universe_step()
assert len(c.uni_hist) == 1                                   # раньше 30 мин — не мерит
S.time.time = lambda: NOW + 601 + 1801
c.universe_step()
assert len(c.uni_hist) == 2
# замер, не успевший за час, бросается (за 30 мин — ещё нет)
S.UNIVERSE_SLICE = 0
T = NOW + 10000
c.uni_ts, c.uni_job = T, {'it': iter([None] * 1000), 'sec': 0.0, 'passes': 0}
S.time.time = lambda: T + 1801
c.universe_step()
assert c.uni_job is not None and not getattr(c, 'uni_drop', 0) and c.uni_job['passes'] == 1
S.time.time = lambda: T + 3605
c.universe_step()                                             # прежний брошен, сразу начат новый
assert c.uni_drop == 1 and c.uni_ts == T + 3605                # новый замер начат сразу
# ошибка посреди замера: замер брошен, причина — в отчёте, следующий круг ошибку не повторяет
def bad():
    yield
    raise KeyError('сломано')
c.uni_job = {'it': bad(), 'sec': 0.0, 'passes': 0}
c.universe_step()
try:
    c.universe_step()
    assert False
except KeyError:
    pass
assert c.uni_job is None and 'сломано' in S.STATE.universe['error']
c.universe_step()                                             # нового замера ещё рано — тихо
print('ВСЁ ОК')
