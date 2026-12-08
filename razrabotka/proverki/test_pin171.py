"""-171: Pinnacle ↔ odds.ru — одно общее начало названия («Hapoel», «Bnei»…) больше не даёт сходства; матч odds.ru, занятый
чужим матчем Pinnacle, забирает свой (лучшее сходство), цены чужого из этого матча убираются, в одном опросе не смешиваются.
Без сети и без записей владельца."""
import sys, tempfile, pathlib
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
T = [1796000000.0]
S.time.time = lambda: T[0]
# 1) en_sim: общие начала названий
assert S.en_sim('Hapoel Kfar Saba', 'hapoel-afula') < 0.6, S.en_sim('Hapoel Kfar Saba', 'hapoel-afula')
assert S.en_sim('Bnei Reineh', 'bnei-yehuda') < 0.6
assert S.en_sim('Maccabi Tel Aviv', 'maccabi-petah-tikva') < 0.6
assert S.en_sim('Independiente Medellin', 'independiente-santa-fe') < 0.6
assert S.en_sim('Hapoel Tel Aviv', 'maccabi-tel-aviv') == 0 and S.en_sim('Maccabi Haifa', 'hapoel-haifa') == 0
assert S.en_sim('Ironi Kiryat Shmona', 'hapoel-ironi-kiryat-shmona') >= 0.9
assert S.en_sim('Ironi Kiryat Shmona', 'hapoel-kiryat-shmona') >= 0.9    # -175: ironi не «соперник» hapoel
for a, b in (('Hapoel Beer Sheva', 'hapoel-beer-sheva'), ('Maccabi Haifa', 'maccabi-haifa'), ('Bnei Sakhnin', 'bnei-sakhnin'),
             ('Universidad de Chile', 'universidad-de-chile'), ('Independiente', 'independiente-avellaneda')):
    assert S.en_sim(a, b) >= 0.9, (a, b, S.en_sim(a, b))
# 2) чужой матч занял — свой забирает, цены чужого убраны
P = S.PinnacleFeed()
st = T[0] + 3 * 3600
M = {7: {'id': 7, 'start': st, 'home_en': 'universitatea-cluj', 'away_en': 'dinamo-bucuresti', 'league': 'Румыния: Кубок'}}
P.regular[1] = {'home': 'CFR Cluj', 'away': 'Dinamo Bucuresti', 'start': st, 'league': 50}      # чужой: 0.75 / 1.0
P.regular[2] = {'home': 'Universitatea Cluj', 'away': 'Dinamo Bucuresti', 'start': st, 'league': 50}
assert P.map_match(1, M) == (7, False)
P.fair[7] = {('1x2', None): ((0.5, 0.3, 0.2), [2, 3.3, 5], T[0])}
P.fair_parts[7] = {50: dict(P.fair[7])}
assert P.map_match(2, M) == (7, False), P.match_map
assert P.match_map[1] is None and 7 not in P.fair and 7 in P.removed and P.taken[7] == 2
T[0] += 700                                              # через 10 мин чужой пробуется снова — не забирает
assert P.map_match(1, M) is None and P.map_match(2, M) == (7, False)
# 3) свой первым — чужой не забирает
P = S.PinnacleFeed()
P.regular[1] = {'home': 'CFR Cluj', 'away': 'Dinamo Bucuresti', 'start': st, 'league': 50}
P.regular[2] = {'home': 'Universitatea Cluj', 'away': 'Dinamo Bucuresti', 'start': st, 'league': 50}
assert P.map_match(2, M) == (7, False) and P.map_match(1, M) is None
# 4) в одном опросе лиги цены двух матчей Pinnacle не смешиваются
P = S.PinnacleFeed()
mu = [{'id': 1, 'type': 'matchup', 'units': 'Regular', 'startTime': '2026-12-01T00:00:00Z',
       'participants': [{'alignment': 'home', 'name': 'CFR Cluj'}, {'alignment': 'away', 'name': 'Dinamo Bucuresti'}]},
      {'id': 2, 'type': 'matchup', 'units': 'Regular', 'startTime': '2026-12-01T00:00:00Z',
       'participants': [{'alignment': 'home', 'name': 'Universitatea Cluj'}, {'alignment': 'away', 'name': 'Dinamo Bucuresti'}]}]
st2 = S.datetime.datetime.fromisoformat('2026-12-01T00:00:00+00:00').timestamp()
M2 = {7: dict(M[7], start=st2)}
T[0] = st2 - 3 * 3600


def tot(pid, pts, over):
    return {'matchupId': pid, 'type': 'total', 'period': 0, 'status': 'open',
            'prices': [{'designation': 'over', 'price': over, 'points': pts}, {'designation': 'under', 'price': -110, 'points': pts}]}
mk = [tot(1, 1.5, -300), tot(2, 2.5, 105)]               # чужой (1) идёт первым: линия 1.5, свой (2): 2.5
P.ingest(50, mu, mk, M2)
keys = set(P.fair.get(7, {}))
assert keys == {('total', 2.5)}, keys                    # линии чужого матча нет
assert P.taken[7] == 2 and P.match_map[1] is None
assert 7 not in P.removed                                   # -175: новая цена не удаляется следом (pin_apply)
# 4б) -175: перехватчик без пригодных рынков в той же лиге — опрос не падает
P = S.PinnacleFeed()
P.ingest(50, mu, [tot(1, 1.5, -300)], M2)                   # сначала только чужой
assert P.taken[7] == 1 and ('total', 1.5) in P.fair[7]
P.ingest(50, mu, [tot(1, 1.5, -300), {'matchupId': 2, 'type': 'moneyline', 'period': 0, 'status': 'open', 'prices': []}], M2)
assert P.taken[7] == 2 and 7 not in P.fair
# 5) сохранение перед перезапуском хранит и сходство
S.PIN_STATE = pathlib.Path(tempfile.mkdtemp()) / 'pin_state.pkl'
S.save_pin_state(P)
Q = S.PinnacleFeed(); S.load_pin_state(Q)
assert Q.taken_sc.get(7) == P.taken_sc.get(7) and Q.taken[7] == 2
print('ВСЁ ОК')
