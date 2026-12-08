"""-173: угловые из лайва конторы — только если их видели до конца матча (не раньше чем за 2 мин до последнего показа счёта);
уже рассчитанные по застывшему лайву — один раз пересчитываются, если другой источник даёт другой счёт угловых.
Без сети и без записей владельца."""
import sys, tempfile, pathlib
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
START = 1796000000.0
T = [START + 4 * 3600]
S.time.time = lambda: T[0]
con = S.db_open()
c = S.Collector.__new__(S.Collector); c.con = con
c.closing_fair = lambda *a, **k: (None, None); c.close_ts = None


def bet(mid, line=9.5, outcome='Меньше 9.5', status='open', res=None):
    con.execute('INSERT INTO paper2 (created, match_id, title, league, start_ts, strategy, event, src, bookmaker, market_name,'
                ' outcome, line, odds, fair, ev, rel, pin_age, fam, status, profit, res_h, res_a) VALUES'
                ' (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (START - 3600, mid, 'матч', 'лига', START, 'Д', 'c_total', 'сайт', 'PARI', 'Угловые', outcome, line,
                 1.9, 1.8, 0.05, 0.1, 30, 'c_total', status,
                 (0.9 if status == 'выигрыш' else -1.0) if status != 'open' else None,
                 res[0] if res else None, res[1] if res else None))


def live(mid, ft_ts, c_ts, corners=(4, 2), goals=(1, 0)):
    con.execute('INSERT OR REPLACE INTO bk_scores (match_id, part, s1, s2, comment, ts) VALUES (?,?,?,?,?,?)',
                (mid, 'ft', goals[0], goals[1], '', ft_ts))
    con.execute('INSERT OR REPLACE INTO bk_scores (match_id, part, s1, s2, comment, ts) VALUES (?,?,?,?,?,?)',
                (mid, 'c', corners[0], corners[1], '', c_ts))
    con.execute('INSERT OR REPLACE INTO results VALUES (?,?,?,?)', (mid, goals[0], goals[1], 0))


# 1) bk_result: застывшие угловые (видели на 106-й мин от начала, счёт матча — до 118-й) не берутся; дошедшие до конца — берутся
live(1, START + 118 * 60, START + 106 * 60)
live(2, START + 118 * 60, START + 117 * 60)
assert c.bk_result(1, START)['hc'] is None
assert (c.bk_result(2, START)['hc'], c.bk_result(2, START)['ac']) == (4, 2)
# 2) расчёт: застывший лайв 4:2, FotMob 5:5 — ставка «Меньше 9.5» считается по FotMob (проигрыш), а не по лайву (выигрыш)
con.execute("INSERT INTO ext_scores (match_id, src, done, ft1, ft2, c1, c2, tries, last_try) VALUES (1,'fotmob',1,1,0,5,5,1,0)")
bet(1)
c.corner_fixed = True
c.settle_paper()
st, h, a = con.execute('SELECT status, res_h, res_a FROM paper2 WHERE match_id=1').fetchone()
assert (st, h, a) == ('проигрыш', 5, 5), (st, h, a)
# 3) пересчёт уже рассчитанных по застывшему лайву (один раз)
live(3, START + 118 * 60, START + 106 * 60, corners=(3, 2))
con.execute("INSERT INTO ext_scores (match_id, src, done, ft1, ft2, c1, c2, tries, last_try) VALUES (3,'fotmob',1,1,0,6,5,1,0)")
bet(3, status='выигрыш', res=(3, 2))                       # было рассчитано по застывшим 3:2
live(4, START + 118 * 60, START + 106 * 60, corners=(3, 2))
bet(4, status='выигрыш', res=(3, 2))                       # застыло, другого источника нет — не трогать
live(5, START + 118 * 60, START + 117 * 60, corners=(3, 2))
con.execute("INSERT INTO ext_scores (match_id, src, done, ft1, ft2, c1, c2, tries, last_try) VALUES (5,'fotmob',1,1,0,6,5,1,0)")
bet(5, status='выигрыш', res=(3, 2))                       # лайв дошёл до конца — он главнее, не трогать
con.commit()
c.corner_fixed = False
c.settle_paper()
got = {m: (s, h, a) for m, s, h, a in con.execute('SELECT match_id, status, res_h, res_a FROM paper2 WHERE match_id IN (3,4,5)')}
assert got[3] == ('проигрыш', 6, 5), got
assert got[4] == ('выигрыш', 3, 2) and got[5] == ('выигрыш', 3, 2), got
assert con.execute("SELECT 1 FROM fixes WHERE name='corner173'").fetchone()
con.execute("UPDATE paper2 SET status='выигрыш', res_h=3, res_a=2 WHERE match_id=3"); con.commit()
c.corner_fixed = False
c.settle_paper()                                           # второй раз пересчёт не идёт
assert con.execute('SELECT status FROM paper2 WHERE match_id=3').fetchone()[0] == 'выигрыш'
# 4) -175: пересчёт открывает только угловые, CLV и время расчёта не стираются (цен Pinnacle старше 4 дней уже нет)
live(6, START + 118 * 60, START + 106 * 60, corners=(3, 2))
con.execute("INSERT INTO ext_scores (match_id, src, done, ft1, ft2, c1, c2, tries, last_try) VALUES (6,'fotmob',1,1,0,6,5,1,0)")
bet(6, status='выигрыш', res=(3, 2))
con.execute("UPDATE paper2 SET clv=0.07, closing_fair=1.77, settled=111 WHERE match_id=6")
con.execute('INSERT INTO paper2 (created, match_id, title, league, start_ts, strategy, event, src, bookmaker, market_name, outcome,'
            " line, odds, fair, ev, rel, pin_age, fam, status, profit, res_h, res_a, clv, settled) VALUES"
            " (?,6,'матч','лига',?,'У','total','сайт','Олимп','Тотал','Больше 0.5',0.5,1.5,1.4,0.07,0.1,5,'total','выигрыш',0.5,1,0,0.081,111)",
            (START - 3600, START))
con.execute("DELETE FROM fixes"); con.commit()
c.corner_fixed = False
c.settle_paper()
rows = {f: (st, clv, sett, h) for f, st, clv, sett, h in con.execute('SELECT fam, status, clv, settled, res_h FROM paper2 WHERE match_id=6')}
assert rows['c_total'] == ('проигрыш', 0.07, 111, 6), rows        # пересчитана, CLV и время расчёта прежние
assert rows['total'] == ('выигрыш', 0.081, 111, 1), rows          # ставка не на угловые не тронута
# 5) -175: после свистка матч висит в лайве с «ИТОГ» — угловые, видимые до свистка, не считаются застывшими
con.execute('INSERT OR REPLACE INTO bk_scores (match_id, part, s1, s2, comment, ts, fin_ts) VALUES (8,?,1,0,?,?,?)',
            ('ft', '(1-0 0-0) ИТОГ', START + 125 * 60, START + 112 * 60))
con.execute('INSERT OR REPLACE INTO bk_scores (match_id, part, s1, s2, comment, ts) VALUES (8,?,7,3,?,?)', ('c', '', START + 112 * 60))
con.execute('INSERT OR REPLACE INTO results VALUES (8,1,0,0)'); con.commit()
assert not c.corners_frozen(8) and c.bk_result(8, START)['hc'] == 7
print('ВСЁ ОК')
