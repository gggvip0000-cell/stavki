"""-180: скрытый способ «Ц» — угловые PARI и Олимпа с налоговым порогом «У» (цена Олимпа ≤15 с, линия без возврата, кф до 4).
Только запись на бумагу: не видимый, не в Telegram. Без сети и без записей владельца."""
import sys, tempfile, pathlib
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())
T = [1796000000.0]
S.time.time = lambda: T[0]
now = T[0]


def row(mid, bk, market='c_tt2', line=4.5, ev=0.12, odds=2.0, chance=0.5, age=5, outcome=None):
    return {'bookmaker': bk, 'source': 'сайт', 'match_id': mid, 'market': market, 'line': line, 'market_name': 'Инд. тотал',
            'outcome': outcome or f'Меньше {line}', 'odds': odds, 'fair': round(odds / (1 + ev), 3), 'ev': ev, 'p_win': chance,
            'p_push': 0, 'chance': chance, 'rel': 0.1, 'start_ts': now + 3 * 3600, 'match': f'Матч {mid}', 'league': 'Лига',
            'pin_ts': now - 10, 'pin_age': 10, 'odds_ts': now - age, 'bk_url': ''}


# порог при шансе 0.5: max(5%, 15%·0.5 + 4 п.п.) = 11.5%
VALS = [row(1, 'PARI'),                              # да
        row(2, 'Олимп', age=10),                     # да: цена Олимпа 10 с
        row(3, 'Олимп', age=40),                     # нет: цена Олимпа старше 15 с
        row(4, 'Винлайн'),                           # нет: не та контора
        row(5, 'PARI', market='tt2', line=1.5),      # нет: голы, а не угловые
        row(6, 'PARI', line=4.0),                    # нет: линия с возвратом
        row(7, 'PARI', ev=0.10),                     # нет: ниже налогового порога 11.5%
        row(8, 'PARI', odds=4.5, chance=0.3),        # нет: кф выше 4 (порог при шансе 0.3 — 14.5%, ev 12% и так ниже)
        row(9, 'PARI', ev=0.07, chance=0.85, odds=1.3),  # да: при шансе 0.85 порог max(5%, 6.25%) = 6.25%
        row(10, 'PARI', market='ch_tt2'),            # нет: угловые 1-го тайма — только журнал
        dict(row(11, 'Олимп', age=3), jo=True)]      # нет: рынок Олимпа «только журнал» (команды не сверены)
# два кандидата одного события — берётся лучший по перевесу
VALS += [row(12, 'PARI', ev=0.13), row(12, 'Олимп', ev=0.20, age=2)]
S.MY_BOOKMAKERS[:] = ['PARI', 'Винлайн', 'Олимп']
S.STATE.snapshot = lambda journal=False: {'values': [dict(v) for v in VALS]}
con = S.db_open()
c = S.Collector.__new__(S.Collector); c.con = con
c.record_paper()
got = {}
for code, mid, bk in con.execute('SELECT strategy, match_id, bookmaker FROM paper2'):
    got.setdefault(code, {})[mid] = bk
assert set(got.get('Ц', {})) == {1, 2, 9, 12}, got.get('Ц')
assert got['Ц'][12] == 'Олимп', got['Ц']
# не видимый и не в Telegram, есть название для графиков
assert 'Ц' not in [k for k, _n in S.VIEW_CODES] and 'Ц' not in S.TG_CODES and 'Ц' not in S.CHART_VISIBLE
assert S.CHART_TITLES['Ц']
# задним числом не заполняется: backfill по умолчанию его не трогает
import inspect
assert "'Ц'" not in inspect.signature(S.backfill_new_strategies).parameters['codes'].default
# видимый У не изменился: на угловых Олимпа с теми же условиями берёт те же ставки
assert set(got.get('У', {})) >= {2}, got.get('У')
print('ВСЁ ОК')
