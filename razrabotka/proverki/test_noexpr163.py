"""-163: скрытые копии ЭА0/ЭБ0 — экспрессы Олимпа без ног «мало голов» (ничья, «Меньше» общего тотала голов матча и 1-го тайма);
вместо такой ноги берётся другая нога того же матча; ЭА/ЭБ не меняются; копии — без проверки цены, скрытые в окне и графиках."""
import sys, json, tempfile, pathlib
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
con = S.db_open()
T = [1795700000.0]
S.time.time = lambda: T[0]
def val(mid, ev, fam='total', oc='Меньше (2.5)', line=2.5, bk='Олимп', odds=2.1, age=3):
    return {'match_id': mid, 'bookmaker': bk, 'source': 'сайт', 'market': fam, 'market_name': 'x', 'outcome': oc,
            'line': line, 'odds': odds, 'fair': odds / (1 + ev), 'ev': ev, 'start_ts': T[0] + 3600, 'match': f'Матч {mid}',
            'odds_ts': T[0] - age, 'bk_url': ''}
VALS = []
S.STATE.snapshot = lambda journal=False: {'values': list(VALS)}
S.STATE.status['feeds'] = {'PARI': {'last_ok': T[0] - 500}, 'Винлайн': {'last_ok': T[0] - 500}}
C = S.Collector.__new__(S.Collector); C.con = con
class F:
    name = 'Олимп'; last_ok = None
C.feeds = [F()]
assert S.low_goal_leg('1x2', 'Х') and S.low_goal_leg('h1_1x2', 'Х') and S.low_goal_leg('total', 'Меньше (2.5)')
assert S.low_goal_leg('h1_total', 'Меньше (0.5)') and not S.low_goal_leg('total', 'Больше (2.5)')
assert not S.low_goal_leg('1x2', 'П1') and not S.low_goal_leg('c_total', 'Меньше (9.5)') and not S.low_goal_leg('tt1', 'Меньше (1.5)')
assert not S.low_goal_leg('c_1x2', 'Х')
VALS[:] = [val(1, 0.12, '1x2', 'Х', None), val(1, 0.09, '1x2', 'П1', None),   # матч 1: лучшая — ничья, вторая — П1
           val(2, 0.11),                                                       # матч 2: только «Меньше» голов — у копий нет
           val(3, 0.10, 'total', 'Больше (2.5)'),
           val(4, 0.09, 'c_tt2', 'Меньше (4.5)', 4.5),                         # угловые «Меньше» — можно
           val(5, 0.085, 'h1_total', 'Меньше (1.5)', 1.5), val(5, 0.083, 'ah', 'Ф1 (-0.5)', -0.5)]
C.olimp_expr_step()
got = {}
for k, lg in con.execute('SELECT kind, legs FROM expr ORDER BY id'):
    got.setdefault(k, []).append(sorted((l['mid'], l['outcome']) for l in json.loads(lg)))
print(got)
# оригиналы — как раньше: лучшая нога матча, ничьи и «Меньше» берутся
assert got['ЭБ'] == [[(1, 'Х'), (2, 'Меньше (2.5)')], [(3, 'Больше (2.5)'), (4, 'Меньше (4.5)')]], got['ЭБ']
assert got['ЭА'][0] == [(1, 'Х'), (2, 'Меньше (2.5)'), (3, 'Больше (2.5)')], got['ЭА']
# копии: у матча 1 — П1 вместо ничьей, матч 2 выпал, у матча 5 — фора вместо «Меньше» тайма
assert got['ЭБ0'] == [[(1, 'П1'), (3, 'Больше (2.5)')], [(4, 'Меньше (4.5)'), (5, 'Ф1 (-0.5)')]], got['ЭБ0']
assert got['ЭА0'] == [[(1, 'П1'), (3, 'Больше (2.5)'), (4, 'Меньше (4.5)')]], got['ЭА0']
assert {k for (k,) in con.execute('SELECT DISTINCT kind FROM leg_check')} == {'ЭА', 'ЭБ'}
# следующий опрос: матчи копий не повторяются
T[0] += 21
C.olimp_expr_step()
assert con.execute("SELECT COUNT(*) FROM expr WHERE kind='ЭБ0'").fetchone()[0] == 2
# графики и окно
cd = {x['code']: x for x in S.charts_data(con, 100)}
assert cd['ЭБ0']['title'] == 'Экспресс 2 ноги · Олимп · перевес от 8%, без ничьих и «меньше» голов' and not cd['ЭБ0']['visible']
assert 'без ног «ничья»' in cd['ЭА0']['desc'] and cd['ЭА0']['open'] == 1, cd['ЭА0']
ps = S.paper_stats(con, 100)
assert set(ps['expr_views']) == {'ЭА', 'ЭБ'}, set(ps['expr_views'])
print('ВСЁ ОК')
