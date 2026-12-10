"""-179: матчи Pinnacle, которых нет в списке odds.ru, — заводятся как матчи программы (номер −pid), если у PARI ровно одно
такое же событие по английским названиям; Олимп привязывается так же; после перезапуска матчи берутся из базы; итог — по лайву
PARI «(a-b c-d) ИТОГ». Без сети и без записей владельца."""
import sys, tempfile, pathlib
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
NOW = float(int(S.time.time()))        # refresh_events считает «сейчас» по часам (datetime.now)
T = [NOW]
S.time.time = lambda: T[0]
S.log = lambda *a, **k: None
con = S.db_open()

# --- сходство: та же ориентация; женский матч — только с женским, без пометки W
r = {'home': 'Ismaily', 'away': 'Kahraba Ismailia'}
assert S.synth_sim(('Ismaily', 'Kahraba Ismailia'), r) == 1.0
assert S.synth_sim(('Kahraba Ismailia', 'Ismaily'), r) < 0.7                      # наоборот — не та пара
rw = {'home': 'Uniao', 'away': 'Estrela Potiguar'}
assert S.synth_sim(('Uniao (W)', 'Estrela Potiguar (W)'), rw, 'Brazil - Women Serie A2') == 1.0
assert S.synth_sim(('Uniao (W)', 'Estrela Potiguar (W)'), rw, 'Brazil - Serie A2') == 0.0     # женский ≠ мужской
assert S.synth_sim(('Uniao', 'Estrela Potiguar'), rw, 'Brazil - Women Serie A2') == 0.0       # и наоборот
assert S.synth_league('Egypt - Division 2') == 'Egypt: Division 2'

# --- Pinnacle
pin = S.PinnacleFeed()
pin.leagues = {100: {'name': 'Egypt - Division 2', 'last': 5}, 200: {'name': 'Brazil - Women Serie A2', 'last': 5}}
H = 3600


def reg(pid, home, away, start, lg=100, tried=True, mapped=None):
    pin.regular[pid] = {'home': home, 'away': away, 'start': start, 'league': lg}
    if tried:
        pin.match_map[pid] = mapped


reg(1, 'Ismaily', 'Kahraba Ismailia', NOW + 3 * H)
reg(2, 'Tanta', 'Baladiyyat Al Mehalla', NOW + 3 * H)                 # у PARI два таких события — не заводим
reg(3, 'Al Masry', 'Zamalek', NOW + 5 * H, mapped=(555, False))     # уже есть в odds.ru
reg(4, 'Uniao', 'Estrela Potiguar', NOW + 6 * H, lg=200)            # женский
reg(5, 'Palmeiras', 'Santos', NOW + 6 * H)                         # мужской у Pinnacle, женский у PARI
reg(6, 'La Viena', 'El Mansoura', NOW + 3 * H)                     # у PARI начало на 5 мин позже
reg(7, 'Haras El Hodood', 'El Gouna', NOW + 3 * H)                 # у PARI хозяева наоборот
reg(8, 'Pyramids', 'Ceramica', NOW + 3 * H, tried=False)            # ещё не сверялся с odds.ru — не берём
reg(9, 'ZED', 'Wadi Degla', NOW + 4 * H)                           # у события два одинаковых матча Pinnacle
reg(10, 'ZED', 'Wadi Degla', NOW + 4 * H + 60)
reg(11, 'Petrojet', 'Ghazl', NOW + 30 * H)                         # дальше 24 ч
reg(12, 'Tala Al Jaish', 'Aswan', NOW + 2 * H)                     # событие уже за другим матчем программы
reg(13, 'Smouha', 'Enppi', NOW + 2 * H)                            # событие PARI уже сопоставлено с odds.ru
reg(14, 'Ghazl El Mahalla', 'Modern Sport', NOW + 3 * H)           # у PARI начало на 5 мин раньше
reg(15, 'Enppi', 'Ceramica Cleopatra', NOW + 5 * H)                # «не нашёлся» устарел: матч уже в списке odds.ru (778)


class Feed(S.DirectFeed):
    def __init__(self, name, evs, names):
        super().__init__({'name': name, 'host': 'h'})
        self.evs, self.en_names = evs, names

    def football(self):
        return self.evs


def ev(eid, ru1, ru2, start):
    return {'id': eid, 'team1': ru1, 'team2': ru2, 'startTime': start}


pari = Feed('PARI', [ev(50, 'Исмаили', 'Кахраба Исмаилия', NOW + 3 * H),
                     ev(51, 'Танта', 'Баладиет', NOW + 3 * H), ev(52, 'Танта 2', 'Баладиет 2', NOW + 3 * H),
                     ev(53, 'Аль-Масри', 'Замалек', NOW + 5 * H),
                     ev(54, 'Униао (жен)', 'Эстрела Потигуар (жен)', NOW + 6 * H),
                     ev(55, 'Палмейрас (жен)', 'Сантос (жен)', NOW + 6 * H),
                     ev(56, 'Ла Виена', 'Эль-Мансура', NOW + 3 * H + 300),
                     ev(57, 'Эль-Гуна', 'Харас Эль-Ходуд', NOW + 3 * H),
                     ev(58, 'Пирамидз', 'Керамика', NOW + 3 * H),
                     ev(59, 'ЗЕД', 'Вади Дегла', NOW + 4 * H),
                     ev(60, 'Петроджет', 'Газль', NOW + 30 * H),
                     ev(61, 'Тала', 'Асуан', NOW + 2 * H), ev(62, 'Смуха', 'ЭНППИ', NOW + 2 * H),
                     ev(63, 'Газль', 'Модерн Спорт', NOW + 3 * H - 300),
                     ev(64, 'ЭНППИ', 'Керамика Клеопатра', NOW + 5 * H)],
            {50: ('Ismaily', 'Kahraba Ismailia'), 51: ('Tanta', 'Baladiyyat Al Mehalla'),
             52: ('Tanta', 'Baladiyyat Al Mehalla'), 53: ('Al Masry', 'Zamalek'),
             54: ('Uniao (W)', 'Estrela Potiguar (W)'), 55: ('Palmeiras (W)', 'Santos (W)'),
             56: ('La Viena', 'El Mansoura'), 57: ('El Gouna', 'Haras El Hodood'), 58: ('Pyramids', 'Ceramica'),
             59: ('ZED', 'Wadi Degla'), 60: ('Petrojet', 'Ghazl'), 61: ('Tala Al Jaish', 'Aswan'),
             62: ('Smouha', 'Enppi'), 63: ('Ghazl El Mahalla', 'Modern Sport'), 64: ('Enppi', 'Ceramica Cleopatra')})
pari.match_map[53] = 555                                            # PARI уже сопоставлен с odds.ru
pari.match_map[61] = -999                                           # уже за другим матчем программы
pari.match_map[62] = 556
olimp = Feed('Олимп', [ev('o1', 'Исмаилий', 'Кахраба', NOW + 3 * H), ev('o2', 'Танта', 'Баладият', NOW + 3 * H),
                       ev('o4', 'Униао', 'Эстрела', NOW + 6 * H)],
             {'o1': ('Ismaily', 'Kahraba Ismailia'), 'o2': ('Tanta', 'Baladiyyat Al Mehalla'),
              'o4': ('Uniao (W)', 'Estrela Potiguar (W)')})
S.STATE.matches = {555: {'id': 555, 'title': 'Аль-Масри — Замалек', 'start': NOW + 5 * H, 'league': 'Египет: 1',
                         'home': 'Аль-Масри', 'away': 'Замалек', 'home_en': 'al-masry', 'away_en': 'zamalek'},
                   778: {'id': 778, 'title': 'ЭНППИ — Керамика Клеопатра', 'start': NOW + 5 * H, 'league': 'Египет: 1',
                         'home': 'ЭНППИ', 'away': 'Керамика Клеопатра', 'home_en': 'enppi', 'away_en': 'ceramica-cleopatra'}}
pari.match_map[64], pari.match_tried[64] = None, NOW - 300          # «нет» 5 мин назад — ещё помнится

c = S.Collector.__new__(S.Collector)
c.con, c.pin, c.feeds, c.cfg = con, pin, [pari, olimp], {'hours_ahead': 24, 'leagues_only': [], 'pause_between_requests': 0}
for pid in pin.match_map:
    pin.match_tried[pid] = NOW - 300
# список odds.ru ещё не получали с тех пор, как матчи вошли в горизонт, — ничего не заводится
c.last_events = NOW - 23 * H
T[0] = NOW - 61
c.synth_step()
assert not [k for k in S.STATE.matches if k < 0]
T[0] = NOW
c.last_events = NOW - 30
c.synth_step()
got = sorted(k for k in S.STATE.matches if k < 0)
assert got == [-4, -1], got
m = S.STATE.matches[-1]
assert m['title'] == 'Исмаили — Кахраба Исмаилия' and m['home_en'] == 'Ismaily' and m['start'] == NOW + 3 * H, m
assert m['league'] == 'Egypt: Division 2' and m['url'] == '' and m['synth'] == 1
assert S.is_women(S.STATE.matches[-4]['league']), S.STATE.matches[-4]['league']
assert pin.match_map[1] == (-1, False) and pin.taken[-1] == 1 and pin.taken_sc[-1] == 1.0
assert pin.leagues[100]['last'] == 0                               # лига опрашивается сразу
assert pin.match_map[2] is None and pin.match_map[3] == (555, False) and 8 not in pin.match_map
assert pari.match_map[50] == -1 and pari.match_map[54] == -4 and pari.match_map[53] == 555 and pari.match_map[61] == -999
assert pari.match_map[62] == 556 and pin.match_map[13] is None
for eid in (51, 52, 55, 56, 57, 58, 59, 60, 63):
    assert not pari.match_map.get(eid), eid
assert olimp.match_map.get('o1') == -1 and olimp.match_map.get('o4') == -4 and not olimp.match_map.get('o2')
assert c.synth_stat['created'] == 2 and c.synth_stat['linked'] == {'PARI': 2, 'Олимп': 2}, c.synth_stat
assert c.synth_stat['conflict'] == 2 and c.synth_stat['active'] == 2    # событие 61 — в обоих проходах
# устаревшее «не нашёлся»: сверка заново находит матч odds.ru — копия не заводится, обе стороны привязаны к odds.ru
assert -15 not in S.STATE.matches and pin.match_map[15] == (778, False) and pari.match_map[64] == 778
assert c.synth_stat['in_oddsru'] >= 1
rows = con.execute('SELECT match_id, title, league, start_ts, url, home_en, away_en FROM matches WHERE match_id < 0'
                   ' ORDER BY match_id').fetchall()
assert [x[0] for x in rows] == [-4, -1] and rows[1][1] == 'Исмаили — Кахраба Исмаилия' and rows[1][5] == 'Ismaily'
# другое событие PARI по русским названиям матч не отберёт (сходство 1.0)
assert pari.claim_match(77, -1, 0.99) is None

# повтор через минуту — ничего нового; через минуту без паузы — не идёт
c.synth_step()
T[0] = NOW + 61
c.synth_step()
assert c.synth_stat['created'] == 2 and c.synth_stat['linked'] == {'PARI': 2, 'Олимп': 2}

# матч Pinnacle успел сопоставиться с odds.ru — заводить нельзя
pin.match_map[2] = (556, False)
assert c.synth_create(2, pari.evs[1], pari) is False and -2 not in S.STATE.matches

# --- odds.ru: в пакеты запросов матчи программы не попадают
S.STATE.pin_fair = {}
assert sorted(x['id'] for x in c.pick_batch(10)) == [555, 778]
best, _ = c.pick_next()
assert best['id'] > 0

# --- начало у Pinnacle сдвинули — сдвигается и у матча программы
pin.regular[1]['start'] = NOW + 3 * H + 1800
T[0] = NOW + 130
c.synth_step()
assert S.STATE.matches[-1]['start'] == NOW + 3 * H + 1800
assert con.execute('SELECT start_ts FROM matches WHERE match_id=-1').fetchone()[0] == NOW + 3 * H + 1800
pin.regular[1]['start'] = NOW + 3 * H
T[0] = NOW + 200
c.synth_step()
assert S.STATE.matches[-1]['start'] == NOW + 3 * H

# --- refresh_events: матчи программы живут до начала; после перезапуска — из базы
c.get_json = lambda path: {'leagues': []}
c.settle_paper = lambda: None
c.cfg['refresh_events_sec'] = 120
S.STATE.matches[-77] = {'id': -77, 'start': NOW - 60, 'title': 'началось'}         # уже начался — уходит
dt = S.datetime.datetime.fromtimestamp(NOW + 3 * H, S.MSK)
dt5 = S.datetime.datetime.fromtimestamp(NOW + 5 * H, S.MSK)
oddsru = {'leagues': [{'id': 1, 'region': 'Египет', 'title': '2', 'events': [
    {'id': 901, 'url': '/match/kahraba-ismailia-vs-ismaily/12-11/', 'home': {'id': 11, 'title': 'Исмаили'},
     'away': {'id': 12, 'title': 'Кахраба'}, 'date': dt.strftime('%Y-%m-%d'), 'time': dt.strftime('%H:%M'),
     'status': {'name': 'upcoming'}},                              # тот же матч появился в odds.ru — копию не берём
    {'id': 902, 'url': '/match/smouha-vs-enppi/21-22/', 'home': {'id': 21, 'title': 'Смуха'},
     'away': {'id': 22, 'title': 'ЭНППИ'}, 'date': dt5.strftime('%Y-%m-%d'), 'time': dt5.strftime('%H:%M'),
     'status': {'name': 'upcoming'}}]}]}
c.get_json = lambda path: oddsru
c.refresh_events()
assert sorted(S.STATE.matches) == [-4, -1, 902], sorted(S.STATE.matches)
assert [x[1:] for x in c.synth_dups] == [[901, -1]], c.synth_dups
c.get_json = lambda path: {'leagues': []}
c.refresh_events()
assert sorted(S.STATE.matches) == [-4, -1], sorted(S.STATE.matches)
con.execute('DELETE FROM matches WHERE match_id = -4')               # второй раз — уже не из базы, а из памяти
c.refresh_events()
assert sorted(S.STATE.matches) == [-4, -1], sorted(S.STATE.matches)
con.execute("INSERT INTO matches (match_id, title, league, start_ts, url, home_en, away_en) VALUES"
            " (-4, 'Униао (жен) — Эстрела Потигуар (жен)', 'Brazil: Women Serie A2', ?, '', 'Uniao', 'Estrela Potiguar')",
            (NOW + 6 * H,))
con.execute("INSERT INTO matches (match_id, title, league, start_ts, url, home_en, away_en) VALUES"
            " (-88, 'А — Б', 'X: Y', ?, '', 'a', 'b'), (-89, 'В — Г', 'X: Y', ?, '', 'c', 'd')",
            (NOW - 600, NOW + 40 * H))                              # прошедший и дальше горизонта — не берутся
con.commit()
S.STATE.matches = {}
c2 = S.Collector.__new__(S.Collector)
c2.con, c2.pin, c2.feeds, c2.cfg = con, S.PinnacleFeed(), [], dict(c.cfg)
c2.get_json, c2.settle_paper = c.get_json, c.settle_paper
c2.refresh_events()
assert sorted(S.STATE.matches) == [-4, -1], sorted(S.STATE.matches)
m = S.STATE.matches[-1]
assert (m['home'], m['away'], m['home_en'], m['away_en']) == ('Исмаили', 'Кахраба Исмаилия', 'Ismaily', 'Kahraba Ismailia')
assert m['start'] == NOW + 3 * H and m['synth'] == 1 and m['start_str']
# после перезапуска Pinnacle сам находит этот матч по английским названиям, PARI — по русским
pin2 = c2.pin
pin2.regular[1] = {'home': 'Ismaily', 'away': 'Kahraba Ismailia', 'start': NOW + 3 * H, 'league': 100}
assert pin2.map_match(1, dict(S.STATE.matches)) == (-1, False)
p2 = Feed('PARI', [], {})
assert p2.match_to_oddsru(ev(50, 'Исмаили', 'Кахраба Исмаилия', NOW + 3 * H), dict(S.STATE.matches)) == -1

# --- итог по лайву PARI: «(a-b c-d) ИТОГ», сумма таймов = счёт; иначе итога нет
T[0] = NOW + 6 * H
for mid, s1, s2, cm in ((-1, 2, 1, '(1-0 1-1) ИТОГ'), (-4, 1, 0, '(1-0) ИТОГ'), (-5, 2, 2, '(1-0 0-1 1-1) ИТОГ'),
                        (-6, 3, 1, '(1-0 1-1) ИТОГ'), (-7, 0, 0, '(0-0 0-0)'), (7, 2, 1, '(1-0 1-1) ИТОГ')):
    con.execute('INSERT INTO bk_scores (match_id, part, s1, s2, comment, ts) VALUES (?,?,?,?,?,?)', (mid, 'ft', s1, s2, cm, T[0]))


def bet(mid, outcome, line, fam='total'):
    con.execute('INSERT INTO paper2 (created, match_id, title, league, start_ts, strategy, event, src, bookmaker, market_name,'
                ' outcome, line, odds, fair, ev, rel, pin_age, fam, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (NOW, mid, 'матч', 'лига', NOW + 3 * H, 'У', fam, 'сайт', 'Олимп', 'Тотал', outcome, line, 1.9, 1.8, 0.05,
                 0.1, 30, fam, 'open'))


bet(-1, 'Больше 2.5', 2.5)
bet(-4, 'Меньше 2.5', 2.5)
c3 = S.Collector.__new__(S.Collector)
c3.con, c3.corner_fixed, c3.close_ts = con, True, None
c3.closing_fair = lambda *a, **k: (None, None)
c3.stats_result = c3.ext_result = c3.manual_result = lambda *a, **k: None
c3.settle_paper()
res = dict((r[0], r[1:3]) for r in con.execute('SELECT match_id, home, away FROM results'))
assert res == {-1: (2, 1)}, res                                     # один тайм, доп. время, не та сумма, без ИТОГ, odds.ru — нет
st = dict(con.execute('SELECT match_id, status FROM paper2'))
assert st == {-1: 'выигрыш', -4: 'open'}, st
assert c3.score_for('total', -1, NOW + 3 * H) == (2, 1)

# --- замер матчей суток: матчи программы считаются отдельно от odds.ru
S.STATE.matches[555] = {'id': 555, 'start': NOW + 7 * H}
T[0] = NOW
out = None
it = S.universe_iter(pin, [], dict(S.STATE.matches), NOW)
try:
    while True:
        next(it)
except StopIteration as e:
    out = e.value
assert out['oddsru'] == 1 and out['synth'] == 2, (out['oddsru'], out['synth'])
print('test_synth179: ВСЁ ОК')
