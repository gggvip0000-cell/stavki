"""-172: свежесть цены Pinnacle относительно цены конторы. pin_lag пишется в paper2/cand; скрытые копии Б1/У1/Ф1 берут ставку
только при свежей цене Pinnacle (≤30 с и, кроме Олимпа, снятой после изменения цены конторы); видимые У/Б не меняются;
ЭА1/ЭБ1 — экспрессы из таких ног. Без сети и без записей владельца."""
import sys, tempfile, pathlib
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
T = [1796000000.0]
S.time.time = lambda: T[0]
now = T[0]
# 1) pin_fresh_ok
assert S.pin_fresh_ok({'bookmaker': 'PARI', 'pin_age': 10, 'pin_lag': -3})
assert not S.pin_fresh_ok({'bookmaker': 'PARI', 'pin_age': 10, 'pin_lag': 4})      # контора сменила цену после Pinnacle
assert not S.pin_fresh_ok({'bookmaker': 'PARI', 'pin_age': 10, 'pin_lag': None})
assert not S.pin_fresh_ok({'bookmaker': 'PARI', 'pin_age': 45, 'pin_lag': -40})
assert S.pin_fresh_ok({'bookmaker': 'Олимп', 'pin_age': 20, 'pin_lag': 15})        # у Олимпа — только возраст
assert not S.pin_fresh_ok({'bookmaker': 'Олимп', 'pin_age': 31, 'pin_lag': -40})
assert not S.pin_fresh_ok({'bookmaker': 'Олимп', 'pin_age': None})
# 2) record_paper: видимый У и Б пишутся как раньше, копии — только со свежим Pinnacle; pin_lag в paper2 и cand


def row(mid, bk, pin_age, odds_ts_ago, ev=0.12, odds=2.0, chance=0.5):
    return {'bookmaker': bk, 'source': 'сайт', 'match_id': mid, 'market': 'total', 'line': 2.5, 'market_name': 'Тотал',
            'outcome': 'Больше 2.5', 'odds': odds, 'fair': round(odds / (1 + ev), 3), 'ev': ev, 'p_win': chance, 'p_push': 0,
            'chance': chance, 'rel': 0.1, 'start_ts': now + 3 * 3600, 'match': f'Матч {mid}', 'league': 'Лига',
            'pin_ts': now - pin_age, 'pin_age': pin_age, 'odds_ts': now - odds_ts_ago, 'bk_url': ''}
VALS = [row(1, 'Олимп', 12, 5),            # Олимп, Pinnacle 12 с — У и У1
        row(2, 'Олимп', 50, 5),            # Олимп, Pinnacle 50 с — У, не У1
        row(3, 'PARI', 10, 300),           # PARI сменил цену 300 с назад, Pinnacle 10 с назад — Ф и Ф1, Б и Б1
        row(4, 'PARI', 25, 3)]             # PARI сменил цену 3 с назад, Pinnacle 25 с назад — Ф, не Ф1; Б, не Б1
S.MY_BOOKMAKERS[:] = ['PARI', 'Винлайн', 'Олимп']
S.STATE.snapshot = lambda journal=False: {'values': [dict(v) for v in VALS]}
con = S.db_open()
c = S.Collector.__new__(S.Collector); c.con = con
c.record_paper()
got = {}
for code, mid, lag in con.execute('SELECT strategy, match_id, pin_lag FROM paper2'):
    got.setdefault(code, set()).add(mid)
    if mid == 4:
        assert lag == 22.0, lag                             # 25 − 3: контора новее на 22 с
print(sorted((k, sorted(v)) for k, v in got.items()))
assert got.get('У') == {1, 2} and got.get('У1') == {1}, got
assert got.get('Ф') == {3, 4} and got.get('Ф1') == {3}, got
assert got.get('Б1') == {1, 3}, got                        # Олимп 50 с — нет, PARI новее Pinnacle — нет
assert {1, 2, 3, 4} <= got.get('Б', set())
lags = dict(con.execute('SELECT match_id, pin_lag FROM cand WHERE bookmaker=?', ('PARI',)).fetchall())
assert lags == {3: -290.0, 4: 22.0}, lags
# 3) экспрессы: ЭА1/ЭБ1 — только ноги со свежим Pinnacle; копии не пишут проверку цены (leg_check)
legs_vals = []
for i in range(6):
    v = row(100 + i, 'Олимп', 10 if i < 3 else 60, 3, ev=0.10)
    v['start_ts'] = now + 3 * 3600
    legs_vals.append(v)
S.STATE.snapshot = lambda journal=False: {'values': [dict(v) for v in legs_vals]}
S.STATE.status.setdefault('feeds', {})
c.oexpr_ts = 0; c.lchk_ts = now + 10 ** 6
c.olimp_expr_step()
kinds = {}
for kind, lg in con.execute('SELECT kind, legs FROM expr'):
    kinds.setdefault(kind, []).append({l['mid'] for l in S.json.loads(lg)})
print({k: [sorted(x) for x in v] for k, v in kinds.items()})
assert kinds.get('ЭА1') == [{100, 101, 102}], kinds         # из свежих — ровно 3 ноги
assert not kinds.get('ЭБ1') or all(m <= {100, 101, 102} for m in kinds['ЭБ1'])
assert len(kinds.get('ЭА', [])) == 2                        # видимый ЭА — из всех 6 ног, как раньше
lc = {k for (k,) in con.execute('SELECT DISTINCT kind FROM leg_check')}
assert 'ЭА1' not in lc and 'ЭБ1' not in lc and 'ЭА' in lc, lc
# 4) контора сменила цену после опроса Pinnacle (Pinnacle свежий, 20 с) — лига Pinnacle этого матча опрашивается первой


class F:
    name, host, last_full, last_ok = 'PARI', '', now - 100, now

    def __init__(self, odds_ts):
        self.touched = {77: odds_ts}

    def football(self):
        return [{'id': 77, 'team1': 'А', 'team2': 'Б', 'startTime': now + 7200}]

    def match_to_oddsru(self, ev, m):
        return 9

    def odds_of(self, eid):
        return {('total', 2.5): [2.3, 1.6]}

    def event_url(self, ev):
        return ''

    def match_odds(self, ev):
        return [None] * 6


class Pin:
    def __init__(self):
        self.fair_league, self.hurried = {}, []

    def hurry(self, mid):
        self.hurried.append(mid)
for odds_ts, want in ((now - 60, []), (now - 2, [9])):       # контора: 60 с назад (до Pinnacle) / 2 с назад (после)
    S.STATE.matches = {9: {'id': 9, 'start': now + 7200, 'title': 'А — Б'}}
    S.STATE.pin_fair = {9: {('total', 2.5): ((0.5, 0.5), [1.95, 1.95], now - 20)}}
    S.STATE.direct_values = {}
    c.pin = Pin()
    c.direct_values_for(F(odds_ts))
    assert c.pin.hurried == want, (odds_ts - now, c.pin.hurried)
# 5) -175: PARI — время изменения цены не сбивается полной перезагрузкой линии без изменений; подсобытие (угловые) учитывается
d = S.DirectFeed.__new__(S.DirectFeed)
d.sports, d.events, d.factors, d.touched, d.miscs, d.lei, d.version = {}, {}, {}, {}, {}, {}, 0
d.merge({'customFactors': [{'e': 5, 'factors': [{'f': 921, 'v': 2.0}]}]})
t1 = d.touched[5]
T[0] += 300
d.merge({'customFactors': [{'e': 5, 'factors': [{'f': 921, 'v': 2.0}]}]})     # та же цена
assert d.touched[5] == t1
d.merge({'customFactors': [{'e': 5, 'factors': [{'f': 921, 'v': 2.1}]}]})
assert d.touched[5] == T[0]
assert S.pin_fresh_ok({'bookmaker': 'Винлайн', 'pin_age': 20, 'pin_lag': 999})   # у Винлайна — только возраст
print('ВСЁ ОК')
