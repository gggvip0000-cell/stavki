import sys, time, tempfile, pathlib
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
con = S.db_open()
START = 1795700000.0
clock = [START]
S.time.time = lambda: clock[0]
c = S.Collector.__new__(S.Collector); c.con = con
c.ext = S.ExtStats()
def bet(mid, fam, line, side, odds=1.9):
    names = S.outcome_names(fam, line)
    con.execute('INSERT INTO paper2 (created, match_id, title, league, start_ts, strategy, event, src, bookmaker,'
                ' market_name, outcome, line, odds, fair, ev, rel, pin_age, fam) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (START - 3600, mid, 'матч', 'лига', START, 'Б', fam, 'сайт', 'PARI',
                 S.market_label(fam), names[side], line, odds, odds / 1.06, 0.06, 0.1, 30, fam))
    return names[side]
# 1) bk_final_ok
assert S.bk_final_ok(2, 1, '(1-1 1-0) ИТОГ', 2, 1)
assert not S.bk_final_ok(2, 1, '(1-1 1-0) ИТОГ', 2, 2)          # odds.ru другой
assert not S.bk_final_ok(2, 2, '(1-1 1-0) ИТОГ', 2, 2)          # лайв не равен сумме таймов
assert not S.bk_final_ok(1, 0, '(1-0) ИТОГ', 1, 0)              # один тайм — не уверены
assert not S.bk_final_ok(2, 2, '(1-1 0-0 1-1) ИТОГ', 2, 2)      # доп. время
assert not S.bk_final_ok(2, 1, '(1-1 1-0)', 2, 1)               # не окончен
assert not S.bk_final_ok(None, 1, '(1-1 1-0) ИТОГ', 2, 1)
# 2) основные рынки по «ИТОГ» не ждут 6 ч
A, B = 778164, 778165
for m in (A, B):
    con.execute('INSERT OR REPLACE INTO matches (match_id, title, league, start_ts, url, home_en, away_en) VALUES (?,?,?,?,?,?,?)',
                (m, 'x', 'лига', START, '', 'aaa', 'bbb'))
    con.execute('INSERT INTO results VALUES (?,?,?,?)', (m, 2, 1, 0))
con.execute("INSERT INTO bk_scores (match_id, part, s1, s2, comment, ts) VALUES (?,?,?,?,?,?)", (A, 'ft', 2, 1, '(1-1 1-0) ИТОГ', START + 100 * 60))
con.execute("INSERT INTO bk_scores (match_id, part, s1, s2, comment, ts) VALUES (?,?,?,?,?,?)", (B, 'ft', 2, 1, '(1-1 1-0 0-0)', START + 100 * 60))
ta = bet(A, 'total', 2.5, 0); tb = bet(B, 'total', 2.5, 0)
con.commit()
clock[0] = START + 2 * 3600
c.settle_paper()
st = dict(con.execute("SELECT match_id, status FROM paper2 WHERE match_id IN (?,?) AND fam='total'", (A, B)).fetchall())
print('через 2 ч:', st)
assert st[A] == 'выигрыш' and st[B] == 'open', st
# 3) очередь ext_step: сначала непроверенный матч, а не старый с попытками
OLD, NEW = 778166, 778167
for m, t0 in ((OLD, START - 5 * 3600), (NEW, START)):
    con.execute('INSERT OR REPLACE INTO matches (match_id, title, league, start_ts, url, home_en, away_en) VALUES (?,?,?,?,?,?,?)',
                (m, 'x', 'лига', t0, '', 'h%d' % m, 'a%d' % m))
    con.execute('INSERT INTO paper2 (created, match_id, title, league, start_ts, strategy, event, src, bookmaker, market_name,'
                ' outcome, line, odds, fair, ev, rel, pin_age, fam) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (t0 - 3600, m, 'x', 'лига', t0, 'Б', 'total', 'сайт', 'PARI', 'Тотал', 'Больше 2.5', 2.5, 1.9, 1.8, 0.05, 0.1, 30, 'total'))
con.execute("INSERT INTO ext_scores (match_id, src, done, tries, last_try) VALUES (?,?,0,7,0)", (OLD, None))
con.commit()
asked = []
c.link_fid = lambda mid: None
c.ext.lookup = lambda b, h, a, s, fid=None: (asked.append(h), {})[1]
c.browser = object(); c.ext_last = 0
c.con.execute("UPDATE paper2 SET status='выигрыш' WHERE match_id NOT IN (?,?)", (OLD, NEW))
c.ext_step()
print('спрошен:', asked)
assert asked and asked[0] == 'h%d' % NEW, asked
# 4) ExtStats: нет страницы → None; учёт ответов; 8 неудач → переоткрытие
x = S.ExtStats()
S.FM_REOPEN = True                       # -165: в программе выключено, здесь проверяется само переоткрытие
S.EXT_FAIL_STREAK = 10 ** 6               # -169: пауза после 5 отказов опередила бы переоткрытие (8) — здесь без неё
assert x.get('fotmob', 'https://www.fotmob.com/api/data/matches?date=20261205') is None
class P:
    def __init__(s, resp, body=''): s.resp, s.body, s.closed = resp, body, False
    def evaluate(s, js, url=None): return s.body if url is None else s.resp
    def close(s): s.closed = True
p = P({'s': 200, 't': '<html>oops'}, 'FotMob')
x.pages['fotmob'] = p
for i in range(7):
    assert x.get('fotmob', 'https://www.fotmob.com/api/data/matches?date=2026120%d' % i) is None
assert 'fotmob' in x.pages and not p.closed
x.get('fotmob', 'https://www.fotmob.com/api/data/matches?date=20261209')
assert p.closed and 'fotmob' not in x.pages and x.page_try['fotmob'] == 0 and len(x.fm_reopens) == 1
h = x.http['fotmob /api/data/matches']; print(h)
assert h['n'] == 8 and h['codes'] == {'200 не JSON': 8}
# успех сбрасывает счётчик; капча — блок 30 мин
p2 = P({'s': 200, 't': '{"a":1}'}); x.pages['fotmob'] = p2
assert x.get('fotmob', 'https://www.fotmob.com/api/data/matches?date=1') == {'a': 1} and x.fm_bad == 0
p3 = P({'s': 403, 't': 'Just a moment...'}, 'Just a moment'); x.pages['fotmob'] = p3
x.fm_reopens[-1]['t'] -= 700
for i in range(8):
    x.get('fotmob', 'https://www.fotmob.com/api/data/matchDetails?matchId=%d' % i)
assert p3.closed and x.fm_reopens[-1]['challenge'] and x.blocked['fotmob'] > time.time() + 1700
# -165: выключено — 8 неудач страницу не закрывают
S.FM_REOPEN = False
S.EXT_FAIL_STREAK = 5
p4 = P({'s': 401, 't': ''}); x.pages['fotmob'] = p4; x.blocked = {}
for i in range(10):
    x.get('fotmob', 'https://www.fotmob.com/api/data/matches?date=%d' % i)
assert not p4.closed and 'fotmob' in x.pages
print('ВСЁ ОК')
