"""-162: полная роспись матча Олимпа — только для матчей, сопоставленных с odds.ru (есть честная цена Pinnacle), в ближайшие
12 ч; по OL2_DET_PER_POLL за опрос; первыми — со ставкой с перевесом, потом самые запоздавшие; несопоставленные и дальше 12 ч — никогда."""
import sys, json, pathlib
sys.path.insert(0, '/home/user/stavki')
import stavki as S
D = pathlib.Path('/home/user/stavki/razrabotka/proverki/olimp152')
FULL = json.loads((D / 'event.json').read_text())
T = [1796140000.0]
S.time.time = lambda: T[0]
asked = []
class Page:
    url = 'https://www.olimp.bet/line/football-100'
    def evaluate(self, js, url):
        asked.append(url)
        if '/events/' in url:
            eid = url.split('/events/')[1].split('?')[0]
            e = dict(FULL); e['id'] = int(eid)
            return {'s': 200, 't': json.dumps(e)}
        return {'s': 200, 't': json.dumps({'items': []})}
f = S.OlimpFeed(); f.page = Page()
f.last_full = T[0]                      # вся линия только что получена — опрос идёт по чемпионатам и росписям
def ev(eid, hours):
    e = dict(FULL); e['id'] = int(eid)
    e['eventDate'] = S.time.strftime('%Y-%m-%dT%H:%M:%SZ', S.time.gmtime(T[0] + hours * 3600))
    e['tournament'] = {'id': 0}
    e['probabilities'] = {'markets': [m for m in FULL['probabilities']['markets'] if m['marketId'] == 1000]}   # как в линии
    return e
f.ev = {'1': ev(1, 0.5), '2': ev(2, 2), '3': ev(3, 8), '4': ev(4, 11.5), '5': ev(5, 13), '6': ev(6, 1), '7': ev(7, 5)}
assert abs(S.ol2_ts(f.ev['3']) - (T[0] + 8 * 3600)) < 2
f.match_map = {'1': 11, '2': 12, '3': 13, '4': 14, '5': 15, '6': None}     # 6 — не сопоставлен, 7 — ещё не сверяли
def det():
    return [u.split('/events/')[1].split('?')[0] for u in asked if '/events/' in u]
asked.clear(); f.poll(); a = det(); print('опрос 1:', a, 'ждут', f.stat['detail_due'])
assert len(a) == S.OL2_DET_PER_POLL and set(a) <= {'1', '2', '3', '4'} and f.stat['detail_due'] == 4
for _ in range(4 // S.OL2_DET_PER_POLL - 1):
    T[0] += 5; f.poll()
a = det(); print('за 4 опроса:', a)
assert sorted(a) == ['1', '2', '3', '4']                     # каждый сопоставленный ≤12 ч — по разу, 5/6/7 — никогда
assert ('total', 3.5) not in S.olimp2_markets(f.ev['3'])                           # в линии этой линии нет
assert all(k in f.mdet for k in '1234') and ('total', 3.5) in f.odds_of('3')     # роспись дальнего матча — все линии
# через 2 мин: ≤1 ч (раз в 90 с) и 1–3 ч (раз в 3 мин) — только ближний; дальние (раз в 10 мин) — ещё нет
T[0] += 120; asked.clear(); f.poll(); T[0] += 5; f.poll(); a = det(); print('через 2 мин:', a)
assert a == ['1']
# ставка с перевесом у дальнего — его роспись раз в 60 с и первой
f.hurry('4'); T[0] += 65; asked.clear(); f.poll(); a = det(); print('со ставкой:', a)
assert a[0] == '4'                                             # со ставкой — первым
# роспись старше 2 мин не берётся (как раньше)
T[0] += 200; assert ('total', 3.5) not in f.odds_of('3')
print('ВСЁ ОК')
