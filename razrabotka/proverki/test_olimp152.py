"""-152: чтение нового сайта Олимпа (platform-api) на настоящих ответах из отчёта 01.12 20:57."""
import sys, json, copy, pathlib
sys.path.insert(0, '/home/user/stavki')
import stavki as S
D = pathlib.Path('/home/user/stavki/razrabotka/proverki/olimp152')
LINE = json.loads((D / 'line.json').read_text()); FULL = json.loads((D / 'event.json').read_text())
CEMPTY = json.loads((D / 'corners_empty.json').read_text())
T = [1796140000.0]          # 01.12 ~20:46 МСК — матчи линии в будущем
S.time.time = lambda: T[0]
# угловые с ценами: роспись основного события, но как событие «Угловые» (порядок команд — как у настоящего: гости первыми)
CORN = copy.deepcopy(CEMPTY); CORN['probabilities'] = FULL['probabilities']
asked = []
class Page:
    url = 'https://www.olimp.bet/line/football-100'
    def evaluate(self, js, url):
        asked.append(url)
        if '/v2/events?' in url:
            return {'s': 200, 't': json.dumps(LINE)}
        if '/events/9427725' in url:
            return {'s': 200, 't': json.dumps(CORN)}
        if '/events/9374795' in url:
            return {'s': 200, 't': json.dumps(FULL)}
        return {'s': 404, 't': ''}
f = S.OlimpFeed(); f.page = Page()
f.poll()
assert 'platform-api/v2/events?locale=ru&sport-ids=100' in asked[0] and 'page-size=2000' in asked[0]
evs = f.football(); print('матчей', len(evs), evs[0]['team1'], '—', evs[0]['team2'])
assert len(evs) == 68 and evs[0]['team1'] == 'Динамо Махачкала' and evs[0]['team2'] == 'Крылья Советов'
eid = '9374795'
assert f.kid[eid] == '9427725'
o = f.odds_of(eid); print(o)
assert o[('1x2', None)] == [2.49, 3.38, 2.84] and o[('total', 2.5)] == [2.01, 1.77] and o[('ah', 0.0)] == [1.79, 1.99]
assert f.event_url(evs[0]) == 'https://www.olimp.bet/line/football-100/192/9374795'
assert f.match_odds(evs[0])[:3] == [2.49, 3.38, 2.84]
# второй опрос (через 30 с): чемпионат с ближайшим матчем и роспись угловых
T[0] = S.ol2_ts(FULL) - 1800; f.comp_ts = {}; f.last_full = T[0] - 60
f.cdet_try = {u: T[0] for u in f.cev if u != '9427725'}       # остальные угловые спрошены недавно
f.mdet_try = {u: T[0] for u in f.ev if u != eid}
f.match_map[eid] = 77                                         # -162: роспись — только сопоставленным матчам
asked.clear(); f.poll(); print(asked)
assert any('tournament-ids=' in u for u in asked) and any('/events/9427725?locale=ru' in u for u in asked)
o = f.odds_of(eid)
assert o[('c_total', 2.5)] == [2.01, 1.77] and o[('c_tt1', 0.5)] == [1.28, 3.56]
assert any('/events/9374795?locale=ru' in u for u in asked)           # полная роспись матча (≤3 ч)
assert o[('total', 3.5)] == [3.14, 1.28] and o[('tt1', 0.5)] == [1.28, 3.56] and o[('h1_1x2', None)] == [2.99, 2.17, 3.48]
assert not S.ol2_order_ok(CORN) and f.journal_keys(eid) == {'c_tt1', 'c_tt2', 'c_ah', 'c_1x2'} | set(S.OL2_NEW_FAMS)   # порядок команд другой — команды в журнал
CORN2 = copy.deepcopy(CORN); CORN2['competitors'] = CORN2['competitors'][::-1]; f.cdet['9427725'] = CORN2
assert f.journal_keys(eid) == set(S.OL2_NEW_FAMS)
# старше 2 мин — угловых нет
T[0] += 200; assert ('c_total', 2.5) not in f.odds_of(eid)
# пустые угловые (цен ещё нет) — без ошибки
f.cdet['9427725'] = CEMPTY; f.cdet_ts['9427725'] = T[0]; assert ('c_total', 2.5) not in f.odds_of(eid)
# сайт отдал страницу — понятная ошибка
class Bad(Page):
    def evaluate(self, js, url): return {'s': 200, 't': '<!doctype html><html>'}
g = S.OlimpFeed(); g.page = Bad(); g.page_url = 'https://www.olimp.bet/line/football-100'
try: g.poll(); raise AssertionError
except RuntimeError as e: assert 'не данными' in str(e)
print('ВСЁ ОК')
# --- вместе с остальной программой: цены Олимпа → ставки с перевесом; команды угловых при чужом порядке — только журнал
T[0] = S.ol2_ts(FULL) - 1800
f.cdet['9427725'] = CORN; f.cdet_ts['9427725'] = T[0]
st = S.ol2_ts(FULL)
S.STATE.matches.clear(); S.STATE.matches[77] = {'id': 77, 'start': st, 'home': 'Динамо Махачкала', 'away': 'Крылья Советов',
                                                 'title': 'Динамо Махачкала — Крылья Советов', 'start_str': ''}
def fair_for(mid, data):           # честная цена на 10% ниже кф Олимпа: везде перевес
    out = {}
    for key, bo in f.odds_of(eid).items():
        p = [1.1 / o for o in bo]
        out[key] = (p, [round(1 / x, 3) for x in p], T[0])
    return out
S.fair_for = fair_for
S.true_ev = lambda fair, fam, line, i, odd: (odd * fair[(fam, line)][0][i] - 1, fair[(fam, line)][0][i], 0.0)
C = S.Collector.__new__(S.Collector)
class Pin:
    fair_league = {}
    def hurry(self, mid): pass
C.pin = Pin()
f.last_ok = T[0]
C.direct_values_for(f)
dv = [v for k, v in S.STATE.direct_values.items() if k[1] == 'Олимп']
fams = {}
for v in dv:
    fams.setdefault(v['market'], set()).add(bool(v.get('jo')))
print({k: sorted(x) for k, x in fams.items()}, len(dv), S.STATE.status.get("feeds",{}).get("Олимп"))
assert fams['1x2'] == {False} and fams['c_total'] == {False} and fams['c_tt1'] == {True} and fams['c_1x2'] == {True}
assert fams['tt1'] == {True} and fams['h1_total'] == {True}          # из полной росписи матча — пока только журнал
assert fams['total'] == {False} and len({v['line'] for v in dv if v['market'] == 'total'}) > 5   # все линии тотала — в окно
snap = S.STATE.snapshot()['values']
assert snap and not any(v.get('jo') for v in snap) and any(v['market'] == 'c_total' for v in snap)
assert any(v.get('jo') for v in S.STATE.snapshot(journal=True)['values'])
print('ВСЁ ОК вместе с программой')
