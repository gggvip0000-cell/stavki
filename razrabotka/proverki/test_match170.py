"""-170: матч odds.ru — только одному событию конторы (PARI/Винлайн/Олимп), с лучшим сходством названий.
Без браузера и без записей владельца: случай из отчёта 08.12 (Аль-Сальт — Аль-Араби Ирбид ↔ Аль-Шамаль — Аль-Араби Доха)."""
import sys, tempfile, pathlib
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
T = [1796000000.0]
S.time.time = lambda: T[0]
M = {4801720: {'id': 4801720, 'start': T[0] + 3600, 'home': 'Аль-Шамаль', 'away': 'Аль-Араби Доха'}}
JOR = {'id': 70446578, 'team1': 'Аль-Сальт', 'team2': 'Аль-Араби Ирбид', 'startTime': T[0] + 3600}
QAT = {'id': 70379520, 'team1': 'Аль-Шамаль', 'team2': 'Аль-Араби Доха', 'startTime': T[0] + 3600}


def feed(cls):
    f = cls.__new__(cls); f.match_map, f.match_tried = {}, {}
    return f


# 1) чужое событие первым, своё потом — своё забирает матч, чужое отвязано
for cls in (S.DirectFeed, S.WinlineFeed):
    f = feed(cls)
    assert f.match_to_oddsru(JOR, M) == 4801720            # пока одно — как раньше (сходство 0.75)
    assert f.match_to_oddsru(QAT, M) == 4801720
    assert f.match_map[JOR['id']] is None, f.match_map
    T[0] += 700                                            # через 10 мин чужое пробуется снова — и не проходит
    assert f.match_to_oddsru(QAT, M) == 4801720 and f.match_to_oddsru(JOR, M) is None
# 2) своё первым — чужое не привязывается
f = feed(S.DirectFeed)
assert f.match_to_oddsru(QAT, M) == 4801720 and f.match_to_oddsru(JOR, M) is None
# 3) событие заменили новым (старое исчезло из выдачи) — новое забирает матч, даже если названия хуже
f = feed(S.DirectFeed)
OLD = dict(QAT, id=1); NEW = dict(QAT, id=2, team1='Аль Шамаль СК', team2='Аль-Араби')
assert f.match_to_oddsru(OLD, M) == 4801720
assert f.match_to_oddsru(NEW, M) is None                   # старое живо — новое с худшим сходством не берёт
T[0] += 700                                                # старое 10 мин не появлялось
assert f.match_to_oddsru(NEW, M) == 4801720
# 3б) -175: прежнее событие пропало (не показывается 10 мин), матч взял другой — прежнее отвязано; вернулось — не отбирает
f = feed(S.DirectFeed)
assert f.match_to_oddsru(QAT, M) == 4801720
T[0] += 700
assert f.match_to_oddsru(JOR, M) == 4801720 and f.match_map[QAT['id']] is None
assert f.match_to_oddsru(QAT, M) is None or f.match_map[JOR['id']] is None    # двойной привязки нет
assert sum(1 for v in f.match_map.values() if v == 4801720) == 1, f.match_map
T[0] += 700
assert f.match_to_oddsru(QAT, M) == 4801720 and f.match_map[JOR['id']] is None   # своё (1.0) забирает обратно
# 4) разные матчи в одно время не мешают друг другу
M2 = dict(M); M2[5] = {'id': 5, 'start': T[0] + 3600, 'home': 'Спартак', 'away': 'Зенит'}
f = feed(S.DirectFeed)
a = dict(QAT, startTime=T[0] + 3600); b = {'id': 9, 'team1': 'Спартак', 'team2': 'Зенит', 'startTime': T[0] + 3600}
M2[4801720] = dict(M[4801720], start=T[0] + 3600)
assert f.match_to_oddsru(a, M2) == 4801720 and f.match_to_oddsru(b, M2) == 5
# 5) Олимп: английские названия не отбирают матч, занятый другим событием Олимпа
o = feed(S.OlimpFeed)
q = dict(QAT, startTime=T[0] + 3600, team1='Аль-Шамаль СК', team2='Аль-Араби')   # по-русски 0.9
M3 = {4801720: dict(M[4801720], start=T[0] + 3600, home_en='al-shamal', away_en='al-arabi')}
assert o.match_to_oddsru(q, M3) == 4801720
j = dict(JOR, id=77, startTime=T[0] + 3600, team1='Х', team2='У', en=('Al Shamal', 'Al Arabi'))
assert o.match_to_oddsru(j, M3) is None, o.match_map           # по-английски 1.0 — всё равно не отбирает
assert o.match_map[q['id']] == 4801720
# 6) счёт лайва отвязанного события больше не пишется в чужой матч (bk_events)
con = S.db_open()
c = S.Collector.__new__(S.Collector); c.con = con
con.execute('INSERT INTO bk_events VALUES (?,?)', (JOR['id'], 4801720)); con.commit()
c.bk_known = {JOR['id']: 4801720}
f = feed(S.DirectFeed); f.match_map = {JOR['id']: None, QAT['id']: 4801720}; f.events, f.miscs = {}, {}
try:
    c.save_scores(f)
except Exception:
    pass                                                    # дальше save_scores нужен настоящий поток — здесь не важно
rows = dict(con.execute('SELECT event_id, match_id FROM bk_events').fetchall())
assert JOR['id'] not in rows and rows.get(QAT['id']) == 4801720 and JOR['id'] not in c.bk_known, rows
print('ВСЁ ОК')
