"""-174: досрочная ставка (и купон, решённый досрочными ногами), не подтверждённая итогом за 2 дня, — «нет данных», как
ставки того же матча без итога. Проигрыш купона, подтверждённый итогом другой ноги, остаётся. Без сети и без записей."""
import sys, tempfile, pathlib, json
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
NOW = 1796500000.0
S.time.time = lambda: NOW
con = S.db_open()
c = S.Collector.__new__(S.Collector); c.con = con
c.closing_fair = lambda *a, **k: (None, None); c.close_ts = None; c.corner_fixed = True


def bet(pid, mid, start, status, early, outcome='Меньше 9.5'):
    con.execute('INSERT INTO paper2 (id, created, match_id, title, league, start_ts, strategy, event, src, bookmaker, market_name,'
                ' outcome, line, odds, fair, ev, rel, pin_age, fam, status, profit, early, res_h, res_a, settled) VALUES'
                ' (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (pid, start - 3600, mid, 'матч', 'лига', start, 'Д', 'c_total', 'сайт', 'PARI', 'Угловые', outcome, 9.5,
                 1.9, 1.8, 0.05, 0.1, 30, 'c_total', status, -1.0 if status == 'проигрыш' else 0.9, early, 6, 4, start + 5000))
bet(1, 11, NOW - 3 * 86400, 'проигрыш', 1)             # досрочный, итога нет 3 дня — «нет данных»
bet(2, 12, NOW - 1 * 86400, 'проигрыш', 1)             # досрочный, сутки — ждём итог
bet(3, 13, NOW - 3 * 86400, 'проигрыш', 0)             # обычный расчёт — не трогать
bet(4, 14, NOW - 3 * 86400, 'проигрыш', 1)             # -175: матч отмечен «не состоялся» — возврат, а не «нет данных»
con.execute("INSERT INTO manual_scores (match_id, part, h, a, ts) VALUES (14, 'x', 0, 0, ?)", (NOW,))
con.commit()
c.settle_paper()
st = dict(con.execute('SELECT id, status FROM paper2').fetchall())
assert st == {1: 'нет данных', 2: 'проигрыш', 3: 'проигрыш', 4: 'возврат'}, st
c.settle_paper()
assert con.execute('SELECT status FROM paper2 WHERE id=4').fetchone()[0] == 'возврат'
assert con.execute('SELECT profit FROM paper2 WHERE id=1').fetchone()[0] is None


def leg(mid, start, early, res, outcome='Меньше 4.5'):
    l = {'mid': mid, 'fam': 'c_tt1', 'outcome': outcome, 'line': S.line_of(outcome) or float(outcome.split()[-1]), 'odds': 1.9,
         'start_ts': start, 'res': res}
    if early:
        l['early'] = True
    return l
old = NOW - 3 * 86400
cps = {
    1: ('проигрыш', [leg(21, old, True, [5, 1]), leg(22, old, False, [2, 3], 'Больше 1.5')]),   # только досрочная нога → нет данных
    2: ('проигрыш', [leg(23, old, True, [5, 1]), leg(24, old, False, [6, 3])]),                  # вторая нога проиграла по итогу
    3: ('проигрыш', [leg(25, NOW - 3600 * 20, True, [5, 1]), leg(26, old, False, [2, 3], 'Больше 1.5')]),   # меньше 2 дней
    4: ('проигрыш', [leg(27, NOW - 6 * 86400, True, [5, 1]), leg(28, NOW - 6 * 86400, False, [2, 3], 'Больше 1.5')]),  # старый
}
for eid, (stt, legs) in cps.items():
    con.execute('INSERT INTO expr (id, created, size, bookmaker, legs, status, mult, settled, kind) VALUES (?,?,?,?,?,?,?,?,?)',
                (eid, old - 3600, 2, 'Олимп', json.dumps(legs), stt, 0,
                 (NOW - 6 * 86400 + 5000) if eid == 4 else old + 5000, 'ЭБ'))
con.commit()
c.expr_ts = NOW; c.expr_set_ts = 0
c.expr_step()
est = dict(con.execute('SELECT id, status FROM expr').fetchall())
assert est == {1: 'нет данных', 2: 'проигрыш', 3: 'проигрыш', 4: 'нет данных'}, est   # 4 — первый проход по всем
print('ВСЁ ОК')
