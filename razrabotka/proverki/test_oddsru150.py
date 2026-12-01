"""-150: odds.ru отвечает 400 «TEAM_TO_SCORE требует известную команду» на матч — не ошибка пакета, матч в обычную очередь."""
import sys, time
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.time.sleep = lambda x: None
C = S.Collector.__new__(S.Collector)
C.cfg = {'markets': ['match_winner', 'total_points'], 'batch_matches': 6}
C.busy_log, C.batch_cur, C.extra_pause, C.ok_streak, C.rejected = [], 6, 0, 0, {}
class Con:
    def commit(self): pass
C.con = Con()
C.apply_match = lambda m, d: None
C.interval_for = lambda m, now: 120
ANS = {}
C.get_many = lambda urls: [ANS[u] for u in urls]
now = time.time()
S.STATE.matches[1] = {'id': 1, 'last_update': 0}
S.STATE.matches[2] = {'id': 2, 'last_update': 0}
for mk in C.cfg['markets']:
    ANS[C.match_url(1, mk)] = {'status': 400, 'text': '{"status":"error","reason":"TEAM_TO_SCORE требует известную команду"}'}
    ANS[C.match_url(2, mk)] = {'status': 500, 'text': 'oops'}
e, t = C.update_batch([{'id': 1}])
print('400:', e, t, C.rejected); assert e == 0 and 1 in C.rejected
assert S.STATE.matches[1]['last_update'] == 0          # не «повтор через 15 с»
e, t = C.update_batch([{'id': 2}])
print('500:', e, t); assert e == t == 2               # настоящая ошибка — по-прежнему ошибка
assert S.STATE.batch_diag if hasattr(S.STATE, 'batch_diag') else S.STATE.status['batch_diag']['samples'][0]['status'] == 500
print('ВСЁ ОК')
