"""-169: FotMob отказывает (401/403) — после 5 отказов подряд пауза 10 мин; поиск ссылок не держит круг дольше ~20 с.
Без браузера и без записей владельца: поддельная страница, своя база во временной папке."""
import sys, tempfile, pathlib
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
T = [1795700000.0]
S.time.time = lambda: T[0]


class Page:
    def __init__(self, status):
        self.status, self.n = status, 0

    def evaluate(self, js, url):
        self.n += 1
        T[0] += 0.5                       # каждый запрос — полсекунды
        return {'s': self.status, 't': '{"x":1}' if self.status == 200 else 'no'}


# 1) пауза после 5 отказов подряд, через 10 мин — одна проба; 404 (ответил) не считается отказом
x = S.ExtStats(); p = Page(401); x.pages['fotmob'] = p
for _ in range(20):
    assert x.get('fotmob', 'https://www.fotmob.com/api/data/matches?date=1') is None
assert p.n == 5, p.n
assert x.http['fotmob пауза']['last']['streak'] == 5
T[0] += 601
x.get('fotmob', 'https://www.fotmob.com/api/data/matches?date=1'); x.get('fotmob', 'u')
assert p.n == 6, p.n                       # проба не прошла — снова пауза
p.status = 200; T[0] += 601
assert x.get('fotmob', 'https://www.fotmob.com/api/data/matches?date=1') == {'x': 1}
assert x.fail_streak['fotmob'] == 0
y = S.ExtStats(); q = Page(404); y.pages['sofascore'] = q
for _ in range(10):
    y.get('sofascore', 'https://www.sofascore.com/api/v1/event/1')
assert q.n == 10, q.n
# 2) 300 ненайденных матчей при отказах FotMob: запросов не сотни, круг занят секунды
con = S.db_open()
c = S.Collector.__new__(S.Collector); c.con = con; c.browser = object()
c.ext = S.ExtStats(); fp = Page(403); c.ext.pages['fotmob'] = fp
c.ext.page = lambda b, k, u: c.ext.pages.get(k)
for i in range(300):
    mid = 900000 + i
    con.execute('INSERT OR REPLACE INTO matches (match_id, title, league, start_ts, url, home_en, away_en) VALUES (?,?,?,?,?,?,?)',
                (mid, 'x', 'лига', T[0] + i * 3600 * 9, '', 'home%d' % i, 'away%d' % i))   # разные дни
    con.execute('INSERT INTO paper2 (created, match_id, title, league, start_ts, strategy, event, src, bookmaker, market_name,'
                ' outcome, line, odds, fair, ev, rel, pin_age, fam) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (T[0], mid, 'x', 'лига', T[0] + i * 3600 * 9, 'Б', 'total', 'сайт', 'PARI', 'Тотал', 'Больше 2.5', 2.5,
                 1.9, 1.8, 0.05, 0.1, 30, 'total'))
con.commit()
t0 = T[0]
c.sofa_link_step()
print('запросов FotMob:', fp.n, 'занято с:', T[0] - t0)
assert fp.n == 5 and T[0] - t0 < 10, (fp.n, T[0] - t0)
# 3) FotMob отвечает, но медленно — проход обрывается по времени, остальные — в следующий раз
fp2 = Page(200); fp2.evaluate = lambda js, url, f=fp2: (setattr(f, 'n', f.n + 1), T.__setitem__(0, T[0] + 3),
                                                         {'s': 200, 't': '{"leagues": []}'})[2]
c.ext = S.ExtStats(); c.ext.pages['fotmob'] = fp2; c.ext.page = lambda b, k, u: c.ext.pages.get(k)
c.sofa_last = 0; con.execute('DELETE FROM sofa_link'); con.commit()
t0 = T[0]
c.sofa_link_step()
print('медленный FotMob: запросов', fp2.n, 'занято с:', T[0] - t0)
assert T[0] - t0 <= S.SOFA_LINK_BUDGET + 10, T[0] - t0
print('ВСЁ ОК')
