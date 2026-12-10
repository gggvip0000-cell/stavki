"""-178: разведка английских названий контор (en_names_step, en_names_fetch PARI/Олимпа) и замер в universe —
свои пары против чужих (en_match_measure). Без сети и без записей."""
import sys, tempfile, pathlib, json
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
NOW = 1796500000.0
S.time.time = lambda: NOW

# --- PARI: lang=en, только события, которые уже есть в линии
d = S.DirectFeed.__new__(S.DirectFeed)
d.book = {'scope': 1600}
d.events = {11: {'id': 11}, 12: {'id': 12}}
asked = []
d.fetch = lambda path: asked.append(path) or {'events': [
    {'id': 11, 'team1': 'Spartak Moscow', 'team2': 'CSKA Moscow'},
    {'id': 13, 'team1': 'Other', 'team2': 'Team'},             # нет в линии — не берём
    {'id': 12, 'team1': 'Zenit'}]}                              # нет гостей — не берём
assert d.en_names_fetch() == {11: ('Spartak Moscow', 'CSKA Moscow')}
assert asked == ['/events/list?lang=en&version=0&scopeMarket=1600'], asked

# --- Олимп: locale=en в адресе линии, хозяева — по homeCompetitorIds
o = S.OlimpFeed.__new__(S.OlimpFeed)
o.ev = {'5': {}, '6': {}}
assert 'locale=ru' in o.line_url() and 'locale=en' in o.line_url(locale='en') and 'locale=ru' not in o.line_url(locale='en')
got = []
o.API = 'https://olimp.bet/platform-api/'
o.get = lambda path: 1 / 0                           # общий get() с его счётчиком сбоев не используется


class Page:
    def __init__(self, ans):
        self.ans = ans

    def evaluate(self, js, url):
        got.append(url)
        return self.ans
o.page = Page({'s': 200, 't': json.dumps({'items': [
    {'id': 5, 'competitors': [{'id': 2, 'name': 'Away FC'}, {'id': 1, 'name': 'Home FC'}], 'homeCompetitorIds': [1]},
    {'id': 7, 'competitors': [{'id': 1, 'name': 'X'}, {'id': 2, 'name': 'Y'}], 'homeCompetitorIds': [1]}]})})
assert o.en_names_fetch() == {'5': ('Home FC', 'Away FC')}
assert got[0].startswith(o.API) and 'locale=en' in got[0]
o.page = Page({'s': 404, 't': 'нет'})
try:
    o.en_names_fetch()
    raise SystemExit('404 — должна быть ошибка')
except RuntimeError as e:
    assert '404' in str(e)


# --- en_names_step: первый раз через 12 мин, потом раз в час; ошибка одной конторы не мешает другой
class F:
    def __init__(self, name, names=None, err=None, evs=()):
        self.name, self.names, self.err, self.evs, self.page = name, names, err, list(evs), object()

    def en_names_fetch(self):
        if self.err:
            raise RuntimeError(self.err)
        return self.names

    def football(self):
        return self.evs


pari = F('PARI', {11: ('Spartak Moscow', 'CSKA Moscow')},
         evs=[{'id': 11, 'team1': 'Спартак Москва', 'team2': 'ЦСКА Москва', 'startTime': NOW + 3600},
              {'id': 14, 'team1': 'Зенит', 'team2': 'Ростов', 'startTime': NOW + 3600}])
olimp = F('Олимп', err='Олимп ответил 500')
wl = F('Винлайн', {1: ('a', 'b')})                  # не из списка EN_RECON_BOOKS — не спрашивается
c = S.Collector.__new__(S.Collector)
c.feeds = [pari, olimp, wl]
c.en_names_step()
assert not hasattr(pari, 'en_stat')                  # рано
T = [NOW]
S.time.time = lambda: T[0]
T[0] = NOW + 7 * 60
c.en_names_step()
assert not hasattr(pari, 'en_stat')                  # 7 мин — рано
T[0] = NOW + 8 * 60 + 1
c.en_names_step()
assert pari.en_stat['ok'] and pari.en_stat['n'] == 1 and pari.en_stat['football'] == 2 and pari.en_stat['with_en'] == 1
assert pari.en_stat['sample'] == [['Спартак Москва', 'ЦСКА Москва', 'Spartak Moscow', 'CSKA Moscow']], pari.en_stat
assert pari.en_stat['same_as_ru'] == 0
assert pari.en_names == {11: ('Spartak Moscow', 'CSKA Moscow')}
assert olimp.en_stat['ok'] is False and '500' in olimp.en_stat['err'] and not hasattr(olimp, 'en_names')
assert not hasattr(wl, 'en_stat')
pari.names = {}
T[0] += 1800
c.en_names_step()
assert pari.en_stat['n'] == 1                        # через полчаса — не спрашивает
T[0] += 1801
c.en_names_step()
assert pari.en_stat['n'] == 0                        # через час — спросил снова
pari.blocked = True                                  # капча — не спрашиваем
pari.names = {1: ('x', 'y')}
T[0] += 3601
c.en_names_step()
assert pari.en_stat['n'] == 0
S.time.time = lambda: NOW


# --- замер: свои пары (через матч odds.ru) против чужих
class Pin:
    pass
pin = Pin()
pin.regular = {1: {'home': 'Spartak Moscow', 'away': 'CSKA Moscow', 'start': NOW + 3600, 'league': 7},    # своя пара события 11
               2: {'home': 'Spartak Kostroma', 'away': 'CSKA Sofia', 'start': NOW + 3900, 'league': 7},  # чужой: по общему слову
               3: {'home': 'Rubin Kazan', 'away': 'Krylia Sovetov', 'start': NOW + 3600, 'league': 7},   # нет в odds.ru
               4: {'home': 'Zenit St Petersburg', 'away': 'Rostov', 'start': NOW + 5 * 3600, 'league': 7},  # своя, начало +5 мин
               5: {'home': 'Akhmat Grozny', 'away': 'Sochi', 'start': NOW + 3600, 'league': 7},          # нет в odds.ru, не похож
               7: {'home': 'Spartak Moscow', 'away': 'CSKA Moscow', 'start': NOW + 3600 + 1500, 'league': 7},  # копия через 25 мин — вне окна
               8: {'home': 'Spartak Moscow', 'away': 'Torpedo Moscow', 'start': NOW + 3600, 'league': 7}}  # хозяин 1.0, гость слаб: min, не среднее
pin.match_map = {1: (55, False), 2: (56, False), 3: None, 4: (57, True), 5: None, 7: None, 8: (60, False)}
pin.leagues = {7: {'name': 'Russia - Premier League'}}


class G:
    def __init__(self, name, evs, mm, names, stat=True):
        self.name, self.evs, self.match_map, self.en_names = name, evs, mm, names
        if stat:
            self.en_stat = {'ok': True, 'n': len(names)}

    def football(self):
        return self.evs
g = G('PARI', [{'id': 11, 'team1': 'Спартак Москва', 'team2': 'ЦСКА Москва', 'startTime': NOW + 3600},
               {'id': 12, 'team1': 'Ростов', 'team2': 'Зенит', 'startTime': NOW + 5 * 3600 + 300},
               {'id': 13, 'team1': 'Рубин', 'team2': 'Крылья Советов', 'startTime': NOW + 3600},
               {'id': 15, 'team1': 'Нет', 'team2': 'Английских', 'startTime': NOW + 3600}],
      {11: 55, 12: 57, 13: None},
      {11: ('Spartak Moscow', 'CSKA Moscow'), 12: ('Rostov', 'Zenit'), 13: ('Rubin Kazan', 'Krylia Sovetov')})
g2 = G('Олимп', [], {}, {}, stat=False)              # нет разведки — в замер не попадает
matches = {55: {'start': NOW + 3600}, 56: {'start': NOW + 3900}, 57: {'start': NOW + 5 * 3600}}
u = S.universe_measure(pin, [g, g2], matches, NOW)
e = u['en_recon']['PARI']
assert set(u['en_recon']) == {'PARI'}
assert e['recon'] == {'ok': True, 'n': 3}
assert e['pairs'] == 2, e
assert e['th'] == [0.5, 0.6, 0.7, 0.8, 0.9]
assert e['true_ok'] == [2, 2, 2, 2, 2], e['true_ok']          # обе свои — полное совпадение (Ростов—Зенит наоборот)
assert e['false_any'] == [1, 1, 1, 0, 0], e['false_any']     # чужой матч сходится на 0.75 по общим словам
assert e['unique_07'] == 1, e                                # у Спартак—ЦСКА есть чужой ≥0.7
assert e['start_diff'] == {'0': 1, '≤5 мин': 1}, e['start_diff']
assert e['orient'] == {'ok': 2}, e['orient']         # Ростов—Зенит: у PARI наоборот, и у Pinnacle swapped — совпало
assert e['new_unique_07'] == 1 and e['new_samples'][0][5:] == ['Rubin Kazan', 'Krylia Sovetov'], e
assert [x[0] for x in e['false_top']] == [0.75], e['false_top']        # чужой — один, самый похожий из двух (оба 0.75)
# похожий — только один матч Pinnacle; два похожих — не «единственный»
pin.regular[6] = {'home': 'Rubin Kazan', 'away': 'Krylia Sovetov', 'start': NOW + 3700, 'league': 7}
pin.match_map[6] = None
u = S.universe_measure(pin, [g, g2], matches, NOW)
assert u['en_recon']['PARI']['new_unique_07'] == 0
# сопоставленный с odds.ru матч Pinnacle — не кандидат для события без пары (второй похожий сопоставлен — остаётся один)
pin.match_map[6] = (58, False)
u = S.universe_measure(pin, [g, g2], matches, NOW)
assert u['en_recon']['PARI']['new_unique_07'] == 1
pin.match_map[3] = (59, False)
u = S.universe_measure(pin, [g, g2], matches, NOW)
assert u['en_recon']['PARI']['new_unique_07'] == 0
# ориентация не та: Pinnacle считает хозяевами гостей odds.ru, а названия говорят обратное
pin.match_map[4] = (57, False)
u = S.universe_measure(pin, [g, g2], matches, NOW)
assert u['en_recon']['PARI']['orient'] == {'ok': 1, 'bad': 1}, u['en_recon']['PARI']['orient']
pin.match_map[4] = (57, True)
# ошибка замера названий не губит замер матчей суток
real = S.en_sim
S.en_sim = lambda a, b: 1 / 0
u = S.universe_measure(pin, [g, g2], matches, NOW)
S.en_sim = real
assert 'error' in u['en_recon'] and u['unmapped']['n'] >= 1 and u['pinnacle']['n'] == 8, u.get('en_recon')
# без разведки вообще — пустой раздел, остальной замер как был
u = S.universe_measure(pin, [G('PARI', g.evs, g.match_map, {}, stat=False)], matches, NOW)
assert u['en_recon'] == {} and u['pinnacle']['n'] == 8 and 'unmapped' in u
print('ok')
