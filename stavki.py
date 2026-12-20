# -*- coding: utf-8 -*-
"""Ставки v1 — «на что можно поставить прямо сейчас».

Берёт коэффициенты с odds.ru (15 контор, в том числе Pinnacle) через обычный браузер,
считает честную цену по Pinnacle и показывает ставки российских контор, где коэффициент
выше честной цены. Окно программы: http://localhost:8770 — обновляется само.
Ничего не ставит и никуда не входит.
"""
import datetime
import difflib
import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
import sqlite3
import subprocess
import gzip
import io
import bisect
import collections
import struct
import zipfile
import zlib
import os
import base64
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "2026.12.20-180"
REPO_RAW = "https://raw.githubusercontent.com/gggvip0000-cell/stavki/main/"
HERE = Path(__file__).resolve().parent
RESTART_EXIT_CODE = 3            # Stavki.bat на этот код скачивает свежую версию и запускает снова
MSK = datetime.timezone(datetime.timedelta(hours=3))
PINNACLE_ID = 18
MONTAZH_PORT = 8765             # адрес программы монтажа владельца — не занимать

DEFAULT_CONFIG = {
    "port": 8770,                 # 8765 занят программой монтажа владельца (24.11)
    "hours_ahead": 24,            # какие матчи брать: начало в ближайшие N часов
    "markets": ["match_winner", "total_points"],
    "leagues_only": [],           # пусто = все лиги, где есть Pinnacle; иначе список id лиг odds.ru
    "my_bookmakers": [],          # пусто = все российские конторы на odds.ru; иначе названия как на сайте
    "pause_between_requests": 0.5,
    "batch_matches": 6,           # сколько матчей запрашивать одновременно
    "direct_poll_sec": 5,
    "paper_stake_rub": 100,       # условная ставка на бумаге; пороги способов — в STRATEGIES
    "my_bookmakers_list": ["Фонбет", "PARI", "Винлайн", "Олимп"],   # конторы, где есть счёт (выбор владельца 21.11)
    "refresh_events_sec": 120,
    "headless": True,
    "telegram_token": "",         # заполняется кнопкой «Подключить Telegram» в окне
    "telegram_chat_id": "",
}

# ---------------------------------------------------------------- расчёт

def fair_power(odds):
    """Честные вероятности из коэффициентов Pinnacle: p_i = (1/o_i)^k, сумма = 1.
    Проверено на 45 685 матчах: точнее, чем делить маржу поровну."""
    inv = [1.0 / o for o in odds]
    lo, hi = 0.3, 4.0
    for _ in range(80):
        k = (lo + hi) / 2
        s = sum(x ** k for x in inv)
        if s > 1:
            lo = k
        else:
            hi = k
    return [x ** ((lo + hi) / 2) for x in inv]


def values_from_rates(data, pinnacle_id=PINNACLE_ID, fair_ext=None, market=None):
    """Из ответа odds.ru (data) делает список: исход × контора с перевесом над честной ценой.
    Если Pinnacle в ответе нет — берётся честная цена с сайта Pinnacle (fair_ext)."""
    data = data if isinstance(data, dict) else {}
    names = {b.get('id'): b.get('name', '') for b in (data.get('bookmakers') or []) if isinstance(b, dict)}
    out = []
    pin_rows = 0
    for r in (data.get('rates') or []):
        if not isinstance(r, dict):
            continue
        outcomes = [(o or {}).get('name', '?') for o in (r.get('outcomes') or [])]
        bks = [b for b in (r.get('bookmakers') or []) if isinstance(b, dict)]
        r = dict(r, bookmakers=bks)
        pin = next((b for b in bks if b.get('id') == pinnacle_id), None)
        if pin:
            try:
                po = [None] * len(outcomes)
                for o in (pin.get('odds') or []):
                    po[o['outcome']] = float(o['value'])
                if any(v is None or v <= 1.0 for v in po):
                    continue
            except (ValueError, KeyError, IndexError, TypeError):
                continue
            pin_rows += 1
            p = fair_power(po)
        else:
            key = None
            if market == 'match_winner' and outcomes == ['П1', 'Х', 'П2']:
                key = ('1x2', None)
            elif market == 'total_points' and len(outcomes) == 2 and outcomes[0].startswith('Больше'):
                ln = line_of(outcomes[0])
                key = ('total', ln) if ln is not None else None
            if not fair_ext or key not in fair_ext:
                continue
            p, po, pin_ts = fair_ext[key]
            if key[0] == 'total':
                adj = [true_ev(fair_ext, 'total', key[1], i, 2.0) for i in (0, 1)]
                if any(a is None for a in adj):
                    continue
                adj_pw = [a[1] for a in adj]
                adj_pp = [a[2] for a in adj]
            else:
                adj_pw, adj_pp = None, None
        for b in r.get('bookmakers', []):
            if b.get('id') == pinnacle_id:
                continue
            for o in (b.get('odds') or []):
                try:
                    odd = float(o['value'])
                    i = o['outcome']
                except (ValueError, KeyError, TypeError):
                    continue
                if odd <= 1.0 or i >= len(p):
                    continue
                if not pin and adj_pw is not None:
                    pw, pu = adj_pw[i], adj_pp[i]
                    if pw <= 0:
                        continue
                    out.append({
                        'outcome': outcomes[i], 'bookmaker': names.get(b['id'], str(b['id'])), 'bk_id': b['id'],
                        'odds': odd, 'fair': round((1 - pu) / pw, 3), 'pin_odds': po[i],
                        'ev': odd * pw + pu - 1, 'p_win': pw, 'p_push': pu, 'pin_ts': pin_ts})
                    continue
                out.append({
                    'outcome': outcomes[i], 'bookmaker': names.get(b['id'], str(b['id'])), 'bk_id': b['id'],
                    'odds': odd, 'fair': round(1 / p[i], 3), 'pin_odds': po[i],
                    'ev': odd * p[i] - 1,
                    **({'pin_ts': pin_ts} if not pin else {}),
                })
    return out, pin_rows

def margins_from_rates(data):
    """Маржа каждой конторы по каждой строке рынка: сумма 1/кф − 1."""
    data = data if isinstance(data, dict) else {}
    names = {b.get('id'): b.get('name', '') for b in (data.get('bookmakers') or []) if isinstance(b, dict)}
    out = []
    for r in (data.get('rates') or []):
        if not isinstance(r, dict):
            continue
        n = len(r.get('outcomes') or [])
        for b in (r.get('bookmakers') or []):
            if not isinstance(b, dict):
                continue
            try:
                vals = [float(o['value']) for o in (b.get('odds') or [])]
            except (ValueError, KeyError, TypeError):
                continue
            if n and len(vals) == n and all(v > 1 for v in vals):
                m = sum(1 / v for v in vals) - 1
                if -0.05 < m < 0.3:
                    out.append((names.get(b.get('id'), str(b.get('id'))), m))
    return out

# ---------------------------------------------------------------- прямые цены с сайтов контор

# Фонбет и PARI работают на одной платформе: одинаковые коды ставок (проверено разведкой 21.11).
F_1X2 = (921, 922, 923)
# пары кодов «больше/меньше» и «фора 1/фора 2» из каталога Фонбета (factorsCatalog/tables, разведка 21.11);
# линия = p/100 у первого кода (у форы — фора первой команды). Подсобытия «1-й тайм» и «угловые» — те же коды.
F_TOTALS = [(930, 931), (940, 941), (1848, 1849), (1696, 1697), (1727, 1728), (1730, 1731), (1733, 1734), (1736, 1737), (1739, 1791), (1793, 1794), (1796, 1797), (1799, 1800), (1802, 1803), (1805, 1806)]
F_AH = [(1851, 1852), (910, 912), (927, 928), (937, 938), (989, 991), (1569, 1572), (1672, 1675), (1677, 1678), (1680, 1681), (1683, 1684), (1686, 1687), (1689, 1690), (1692, 1718), (1723, 1724), (1845, 1846)]
F_TT1 = [(974, 976), (1809, 1810), (1812, 1813), (1815, 1816), (1818, 1819), (1821, 1822), (1824, 1825), (1827, 1828), (1830, 1831), (2203, 2204)]
F_TT2 = [(978, 980), (1854, 1871), (1873, 1874), (1880, 1881), (1883, 1884), (1886, 1887), (1893, 1894), (1896, 1897), (1899, 1900), (2209, 2210)]
F_MATCH_ODDS = (921, 922, 923, 924, 1571, 925)   # П1 Х П2 1Х 12 Х2 (каталог Фонбета, таблица «Исходы»)
FB_PARTS = {'1-й тайм': 'h1_', 'угловые': 'c_', '1-й тайм угловые': 'ch_'}
# -113 (штурм 22.11, perekos: у Фонбета 1-й тайм угловых всегда 0.480 тотала матча, у Pinnacle 0.467): угловые 1-го тайма —
# ТОЛЬКО в журнал CLV (cand); в окно, на бумагу и в Telegram не идут (рассчитывать нечем — счёта угловых по таймам нет)
JOURNAL_FAMS = ('ch_',)
MARKET_LABEL = {'1x2': '1Х2', 'total': 'Тотал', 'ah': 'Фора', 'tt1': 'Инд. тотал хозяев', 'tt2': 'Инд. тотал гостей'}
PART_LABEL = {'': '', 'h1_': '1-й тайм: ', 'c_': 'Угловые: ', 'ch_': 'Угловые 1-й тайм: '}
SETTLEABLE = {'1x2', 'total', 'ah', 'tt1', 'tt2'}     # рассчитываются по счёту матча → идут на бумагу


def lei_corners(info):
    """-128: угловые матча (c1, c2) из табло PARI/Фонбета (liveEventInfos.subscores: alias Score.Corners, kindId 400100);
    нет — None. «1-й тайм угловые» (10100201) — не они."""
    for x in ((info or {}).get('subscores') or []):
        if isinstance(x, dict) and (x.get('alias') == 'Score.Corners' or str(x.get('kindId')) == '400100'):
            try:
                return int(x['c1']), int(x['c2'])
            except (KeyError, TypeError, ValueError):
                return None
    return None


def split_fam(fam):
    for pre in ('h1_', 'c_', 'ch_'):
        if fam.startswith(pre):
            return pre, fam[len(pre):]
    return '', fam


def market_label(fam):
    pre, base = split_fam(fam)
    return PART_LABEL[pre] + MARKET_LABEL.get(base, base)


def fmt_ln(x):
    return '%+g' % x if x else '0'


def outcome_names(fam, line):
    """названия исходов по порядку цен: одинаковые у Pinnacle, Фонбета и в базе (по ним ищется цена закрытия)"""
    base = split_fam(fam)[1]
    if base == '1x2':
        return ['П1', 'Х', 'П2']
    if base == 'ah':
        return [f'Ф1 ({fmt_ln(line)})', f'Ф2 ({fmt_ln(-line)})']
    ln = '%g' % line
    return [f'Больше ({ln})', f'Меньше ({ln})']


def bet_info(v):
    """(ставка как на сайте конторы, где искать): «Тотал 3 Больше», «Ф1 (−1.5) · Мельбурн»; «Угловые → Инд. тоталы»"""
    t = (v.get('match') or '').split(' — ')
    home, away = t[0], t[-1]
    pre, base = split_fam(event_of(v))
    out = v.get('outcome', '')
    ln = line_of(out)
    lns = '%g' % ln if ln is not None else ''
    bm = 'Б' if out.startswith('Больше') else 'М'       # владелец 21.11: «просто Б или М»
    if base == '1x2':
        bet, sec = {'П1': 'П1 · ' + home, 'Х': 'Х · ничья', 'П2': 'П2 · ' + away}.get(out, out), 'Исходы'
    elif base == 'ah':
        side = out[:2]
        bet, sec = f"{side} ({fmt_ln(ln)}) · {home if side == 'Ф1' else away}", 'Форы'
    elif base in ('tt1', 'tt2'):
        bet, sec = f"{home if base == 'tt1' else away} · {bm} {lns}", 'Инд. тоталы'   # «ИНД. ТОТАЛ» — в пометке
    else:
        bet, sec = f'{bm} {lns}', 'Тоталы'
    where = {'': '', 'h1_': '1-й тайм → ', 'c_': 'Угловые → ', 'ch_': 'Угловые 1-й тайм → '}[pre] + sec
    return bet, where


def bet_kind(fam):
    """крупная пометка над ставкой — сразу видно, что это: «ГОЛЫ · ТОТАЛ», «1-Й ТАЙМ · ИСХОД», «УГЛОВЫЕ · ФОРА»"""
    pre, base = split_fam(fam)
    goals = pre not in ('c_', 'ch_')
    kind = {'1x2': 'ИСХОД', 'ah': 'ФОРА', 'total': 'ТОТАЛ ГОЛОВ' if goals else 'ТОТАЛ',
            'tt1': 'ИНД. ТОТАЛ ГОЛОВ' if goals else 'ИНД. ТОТАЛ',
            'tt2': 'ИНД. ТОТАЛ ГОЛОВ' if goals else 'ИНД. ТОТАЛ'}.get(base, base.upper())
    part = {'': 'МАТЧ', 'h1_': '1-Й ТАЙМ', 'c_': 'УГЛОВЫЕ', 'ch_': 'УГЛОВЫЕ 1-Й ТАЙМ'}[pre]
    return f'{part} · {kind}', {'': 'm', 'h1_': 'h1', 'c_': 'c', 'ch_': 'c'}[pre]


def bet_view(fam, outcome):
    """(раздел окна, к какой команде ставка h/a/'' , заголовок рынка) — для карточек по разделам (владелец 21.11)"""
    pre, base = split_fam(fam)
    o = outcome or ''
    side = ''
    if base == '1x2':
        side = {'П1': 'h', 'П2': 'a'}.get(o, '')
    elif base == 'ah':
        side = 'h' if o.startswith('Ф1') else ('a' if o.startswith('Ф2') else '')
    elif base in ('tt1', 'tt2'):
        side = 'h' if base == 'tt1' else 'a'
    title = {'': {'1x2': 'Исход матча', 'total': 'Тотал голов', 'ah': 'Фора', 'tt1': 'Инд. тотал', 'tt2': 'Инд. тотал'},
             'h1_': {'1x2': 'Исход 1-го тайма', 'total': 'Тотал 1-го тайма', 'ah': 'Фора 1-го тайма',
                     'tt1': 'Инд. тотал 1-го тайма', 'tt2': 'Инд. тотал 1-го тайма'},
             'c_': {'1x2': 'Исход по угловым', 'total': 'Тотал угловых', 'ah': 'Фора по угловым',
                    'tt1': 'Инд. тотал угловых', 'tt2': 'Инд. тотал угловых'}}.get(pre, {}).get(base, market_label(fam))
    sec = {'': 'm', 'h1_': 'h1', 'c_': 'c'}.get(pre, 'm')
    order = ['1x2', 'total', 'ah', 'tt1', 'tt2'].index(base) if base in ('1x2', 'total', 'ah', 'tt1', 'tt2') else 9
    return sec, side, title, order


def db_market(fam):
    return {'1x2': 'match_winner', 'total': 'total_points'}.get(fam, fam)


DIRECT_BOOKS = [
    # название как на odds.ru, сайт, адрес линии по умолчанию, scopeMarket
    {'name': 'Фонбет', 'site': 'https://fon.bet/', 'host': 'https://line-vk01-w.bk6bba-resources.ru',
     'host_mark': 'bk6bba-resources', 'scope': 1600},
    {'name': 'PARI', 'site': 'https://pari.ru/', 'host': 'https://line-vk01-w.pb06e2-resources.ru',
     'host_mark': 'pb06e2-resources', 'scope': 2300},
]


def norm_team(t):
    t = (t or '').lower().replace('ё', 'е')
    t = re.sub(r'[^a-zа-я0-9 ]+', ' ', t)
    words = [w for w in t.split() if w not in ('фк', 'fc', 'пфк', 'футбольный', 'клуб', 'ск', 'фс')]
    return ' '.join(words)


# -84 (пункт 3, Совет 22.11: «Зенит-2» ⊃ «Зенит» давало 0.9): вторая команда, дубль, молодёжь — разные команды.
# Пометку «женщины» здесь не сравниваем: у odds.ru в названии её нет, пол проверяется по турниру (is_women).
TEAM_MARK = {'2', '3', 'ii', 'iii', 'b', 'б', 'мол', 'молодежь', 'молодежная', 'дубль', 'рез', 'резерв', 'reserves',
             'res', 'u17', 'u18', 'u19', 'u20', 'u21', 'u22', 'u23', 'youth', 'jong'}


def team_marks(t):
    return {w for w in t.split() if w in TEAM_MARK}


def team_sim(a, b):
    # -170: убрать «аль» из сравнения пробовали — на отчёте 08.12 из 16 потерянных пар 14 настоящих («Аль-Айн Абу-Даби» =
    # «Аль-Айн»). Склейку чужого матча закрывает «один матч — одно событие» (DirectFeed.claim_match).
    a, b = norm_team(a), norm_team(b)
    if not a or not b:
        return 0.0
    if team_marks(a) != team_marks(b):
        return 0.0
    if a == b:
        return 1.0
    if (a in b or b in a) and min(len(a), len(b)) >= 4:
        return 0.9
    return difflib.SequenceMatcher(None, a, b).ratio()


def line_of(name):
    m = re.search(r'\(([-+]?\d+(?:\.\d+)?)\)', name or '')
    return float(m.group(1)) if m else None


def win_push(fair, fam, line, side):
    """шанс выигрыша и возврата для линии семейства fam по честным ценам Pinnacle (fair: ключ → (p, po, ts)).
    Половинные линии (x.5) — прямо из цены; целые — по соседним половинным: возврат = их разница.
    side: 0 — больше / фора хозяев, 1 — меньше / фора гостей. None — нет нужных соседних линий."""
    base = split_fam(fam)[1]

    def p_first(l):                          # шанс первого исхода (больше / хозяева) на половинной линии
        d = fair.get((fam, round(l, 2)))
        return d[0][0] if d else None
    if round(line * 2) % 2 == 1:              # половинная линия: 2.5, -0.5 (нет возврата)
        p1 = p_first(line)
        if p1 is None:
            return None
        return (p1 if side == 0 else 1 - p1), 0.0
    if base == 'ah':                          # фора хозяев h: хозяева выигрывают при разнице > −h
        hi, lo = p_first(line + 0.5), p_first(line - 0.5)   # хозяева покрывают h+0.5 и h−0.5
        if hi is None or lo is None:
            return None
        push = max(0.0, hi - lo)
        return (lo, push) if side == 0 else (1 - hi, push)
    hi, lo = p_first(line - 0.5), p_first(line + 0.5)       # больше L−0.5 и больше L+0.5
    if hi is None or lo is None:
        return None
    push = max(0.0, hi - lo)
    return (lo, push) if side == 0 else (1 - hi, push)


def true_ev(fair, fam, line, side, odds):
    """перевес ставки на линию с возможным возвратом; четвертная линия = половина на соседние.
    Возвращает (перевес, шанс выигрыша, шанс возврата) или None."""
    if split_fam(fam)[1] == '1x2' or line is None:
        d = fair.get((fam, None))
        if not d:
            return None
        p = d[0][side]
        return odds * p - 1, p, 0.0
    frac = round((abs(line) * 4) % 2)
    parts = [line - 0.25, line + 0.25] if frac == 1 else [line]
    ev = pw = pp = 0.0
    for l in parts:
        r = win_push(fair, fam, l, side)
        if r is None:
            return None
        w, u = r
        ev += (w * odds + u - 1) / len(parts)
        pw += w / len(parts)
        pp += u / len(parts)
    return ev, pw, pp


def chance_rel(odds, fair, p_win=None, p_push=0.0):
    """шанс по честной цене и «надёжность» = перевес / разброс ставки (чем выше, тем чаще ставки
    такого вида приводят к плюсу на коротком отрезке; расчёт 21.11 на 5+ сезонах)"""
    if p_win is None:
        p = 1.0 / fair if fair else 0.0
        ev = odds * p - 1
        sd = odds * math.sqrt(p * (1 - p)) if 0 < p < 1 else 0
        return p, (ev / sd if sd else 0.0)
    p, u = p_win, p_push or 0.0                 # с возвратом: исходы +(кф−1) / 0 / −1
    ev = p * odds + u - 1
    var = p * (odds - 1) ** 2 + (1 - p - u) * 1.0 - ev ** 2
    return p, (ev / math.sqrt(var) if var > 0 else 0.0)


# способы отбора на бумаге — записаны заранее и на ходу не меняются (решение владельца 21.11)
# -172 (диагностика 08.12, ошибка 3): цена Pinnacle старше цены конторы — ложный перевес. PARI: если контора сменила цену после
# последнего опроса Pinnacle (pin_lag > 0), CLV по матчам −0.3%, иначе +3.5%; Олимп: CLV +4.4% при цене Pinnacle ≤10 с, +1.3% при
# >60 с. Видимые способы не меняются (на ходу не меняем) — рядом скрытые копии с этим условием, сравнить через 1–2 недели.
PIN_FRESH_SEC = 30


UNIVERSE_SLICE = 1.0       # -176: замер матчей суток — не больше 1 с за круг программы (круг 30–60 с), остальное — в следующих
UNIVERSE_EVERY = 1800      # -176: замер матчей суток (Pinnacle/конторы против списка odds.ru) — раз в 30 мин
# -178 (владелец 10.12 «да»: брать и матчи Pinnacle, которых нет в списке odds.ru): названия у Pinnacle английские, у контор русские,
# а сверка «русское против английского» по звучанию на записях (1586 матчей) при отсеве чужих (≤1 ложный) находит лишь 67% своих.
# Шаг 1 — разведка: отдают ли PARI (lang=en) и Олимп (locale=en) ту же линию по-английски; раз в час, первый раз через 12 мин после
# запуска; и в замере матчей суток — насколько английские названия контор сходятся с Pinnacle (свои пары и чужие). Только запись.
EN_RECON_EVERY = 3600
EN_RECON_BOOKS = ('PARI', 'Олимп')
EN_TH = (0.5, 0.6, 0.7, 0.8, 0.9)
# -179 (владелец 10.12 «да»: брать в работу и матчи Pinnacle, которых нет в списке odds.ru; отчёт 11.12 01:16 — по английским
# названиям PARI/Олимпа свои пары находятся у 88–91%, чужих 0 при любом пороге, начало совпадает до секунды у всех 137 пар):
# матч Pinnacle без пары в odds.ru, у которого PARI показывает ровно одно такое же событие (обе команды по-английски ≥0.7, в той
# же ориентации, начало ±2 мин, пара единственная с обеих сторон), заводится как свой матч программы с номером −(номер Pinnacle).
# Итог — по лайву PARI («(a-b c-d) ИТОГ»), иначе вручную. Олимп привязывается к такому матчу так же, по английским названиям.
SYNTH_ON = True
SYNTH_EVERY = 60
SYNTH_SIM = 0.7
SYNTH_DT = 120
SYNTH_ANCHOR = 'PARI'               # без события PARI матч не заводится: итог нужен из лайва PARI
SYNTH_LINK = ('Олимп',)
BK_CORNER_TOL = 120        # -173: угловые лайва — не раньше чем за 2 мин до последнего показа счёта матча
# -175: у Олимпа odds_ts — время снятия цены опросом, у Винлайна — время запуска потока (поток шлёт цену сам): для них
# «Pinnacle после изменения цены конторы» не проверить, свежесть — только по возрасту цены Pinnacle, pin_lag не пишется у Винлайна
AGE_ONLY_BK = ('Олимп', 'Винлайн')


def pin_fresh_ok(v):
    """цена Pinnacle не старше PIN_FRESH_SEC и (кроме Олимпа) снята после последнего изменения цены конторы. У Олимпа odds_ts —
    когда цена снята опросом (не изменение), поэтому для него — только возраст цены Pinnacle"""
    pa = v.get('pin_age')
    if pa is None or pa > PIN_FRESH_SEC:
        return False
    return v['bookmaker'] in AGE_ONLY_BK or (v.get('pin_lag') is not None and v['pin_lag'] <= 0)


def u_cond(v):
    return (v['bookmaker'] == 'Олимп' and v['odds'] <= 4.0 and v.get('odds_age') is not None and v['odds_age'] <= 15
            and half_line(v) and v['ev'] >= max(0.05, 0.15 * (1 - v['chance']) + 0.04))


def c_cond(v):
    """-180: угловые PARI и Олимпа с налоговым порогом «У»: цена Олимпа не старше 15 с, линия без возврата, кф до 4"""
    return (v['bookmaker'] in ('PARI', 'Олимп') and split_fam(event_of(v))[0] == 'c_' and v['odds'] <= 4.0
            and (v['bookmaker'] != 'Олимп' or (v.get('odds_age') is not None and v['odds_age'] <= 15))
            and half_line(v) and v['ev'] >= max(0.05, 0.15 * (1 - v['chance']) + 0.04))


def f_cond(v):
    return (v['bookmaker'] in ('PARI', 'Винлайн') and v['odds'] <= 4.0 and half_line(v)
            and v['ev'] >= max(0.05, 0.15 * (1 - v['chance']) + 0.04))


STRATEGIES = [
    ('Б', 'перевес от 5%, кф до 4, лучший по надёжности (основной)',
     lambda v: v['ev'] >= 0.05 and v['odds'] <= 4.0, 'rel'),
    ('А', 'перевес от 5%, кф до 4, лучший по перевесу',
     lambda v: v['ev'] >= 0.05 and v['odds'] <= 4.0, 'ev'),
    ('В', 'перевес от 3%, шанс от 55%, лучший по перевесу',
     lambda v: v['ev'] >= 0.03 and v['chance'] >= 0.55 and v['odds'] <= 4.0, 'ev'),
    # -103 (владелец 22.11 «да», по поиску правил на прошлых матчах): только для проверки, владельцу не показываются.
    # Г — перевес 8%+ (в истории CLV в 2.5 раза выше среднего на обеих половинах); Д — только угловые от 3%
    # (вживую угловые в плюсе по CLV при любом перевесе; Б на угловых — то же, но от 5%)
    ('Г', 'перевес от 8%, кф до 4, лучший по надёжности (проверка)',
     lambda v: v['ev'] >= 0.08 and v['odds'] <= 4.0, 'rel'),
    ('Д', 'только угловые: перевес от 3%, кф до 4, лучший по надёжности (проверка)',
     lambda v: v['ev'] >= 0.03 and v['odds'] <= 4.0 and split_fam(event_of(v))[0] == 'c_', 'rel'),
    # -104 (владелец 22.11: «золотая середина между Б и В… а можно эти все добавить?»): на прошлых матчах держались на обеих
    # половинах — Е: перевес от 5% и шанс от 45% (~53% выигрышей, CLV +7.5%); Ж: «надёжность» от 0.05 (CLV +7.7%);
    # З: «надёжность» от 0.08 (CLV +12.5%, ставок мало). Только для проверки, владельцу не показываются.
    ('Е', 'перевес от 5% и шанс от 45%, кф до 4, лучший по надёжности (проверка)',
     lambda v: v['ev'] >= 0.05 and v['chance'] >= 0.45 and v['odds'] <= 4.0, 'rel'),
    # -115 (владелец 24.11 «да»): Олимп с перевесом от 8% — отчёт 24.11: CLV +10.6% (26 записей, 17 матчей), после налога +2.5%
    ('И', 'только Олимп: перевес от 8%, кф до 4, лучший по надёжности (проверка)',
     lambda v: v['ev'] >= 0.08 and v['odds'] <= 4.0 and v['bookmaker'] == 'Олимп', 'rel'),
    ('Ж', 'надёжность от 0.05, кф до 4 (проверка)',
     lambda v: v['rel'] >= 0.05 and v['odds'] <= 4.0, 'rel'),
    ('З', 'надёжность от 0.08, кф до 4 (проверка)',
     lambda v: v['rel'] >= 0.08 and v['odds'] <= 4.0, 'rel'),
    # -122 (владелец 24.11 «давай добавим все 3»; разбор отчёта 21:14: ставки на фаворита (шанс ≥50%) выиграли 35 раз
    # из обещанных 51 во всех частях, на аутсайдера — 31 из 24; одна ставка на матч — пары вроде «тотал М 3.5» +
    # «инд. тотал М 2.5» — одна и та же ставка дважды; перед началом цена Pinnacle точнее всего)
    ('К', 'как Б, но без ставок на фаворита (шанс до 50%) (проверка)',
     lambda v: v['ev'] >= 0.05 and v['odds'] <= 4.0 and v['chance'] < 0.5, 'rel'),
    ('Л', 'как Б, но только за 5–15 мин до начала матча (проверка)',
     lambda v: v['ev'] >= 0.05 and v['odds'] <= 4.0 and 300 <= (v.get('start_ts') or 0) - time.time() <= 900, 'rel'),
    ('Н', 'как Б, но одна ставка на матч — лучшая по надёжности (проверка)',
     lambda v: v['ev'] >= 0.05 and v['odds'] <= 4.0, 'match'),
    # -123 (владелец 24.11: «изменить видимую мной таблицу, собрав туда лучший способ»; выбор по отчёту 21:14 — CLV +3.3% на обеих
    # половинах, 74% лучше закрытия, ~49 ставок в день): угловые при любом шансе (лучше закрытия и на фаворитах, 77%) + в МАТЧЕ
    # и 1-м тайме только на аутсайдера (на фаворита 35 побед из 51 обещанных). «Р» — то же, но ставка за 5–15 мин до начала
    # (владелец: «две таблицы… одна принимает ставки, как было, а вторая именно перед матчем», переключаются в окне)
    ('П', 'угловые + в МАТЧЕ и 1-м тайме только на аутсайдера (шанс до 50%), перевес от 5%, кф до 4 — видимый, как появилась',
     lambda v: v['ev'] >= 0.05 and v['odds'] <= 4.0 and (split_fam(event_of(v))[0] == 'c_' or v['chance'] < 0.5), 'rel'),
    ('Р', 'то же, что П, но только за 5–15 мин до начала матча — видимый, перед матчем',
     lambda v: v['ev'] >= 0.05 and v['odds'] <= 4.0 and (split_fam(event_of(v))[0] == 'c_' or v['chance'] < 0.5)
     and 300 <= (v.get('start_ts') or 0) - time.time() <= 900, 'rel'),
    # -125 (владелец 24.11: «почему МАТЧ остался? ты же его убрать хотел»): видимый способ без МАТЧА — угловые при любом шансе +
    # 1-й тайм только на аутсайдера (отчёт 21:14: CLV +4.2% / +4.5% по половинам, 84% лучше закрытия, ~32 ставки в день;
    # с МАТЧЕМ-аутсайдером было +3.3%, у самого МАТЧА-аутсайдера +1.2%). МАТЧ на аутсайдера по-прежнему пишется в П и К.
    ('С', 'угловые + 1-й тайм только на аутсайдера (шанс до 50%), без МАТЧА, перевес от 5%, кф до 4 — видимый, как появилась',
     lambda v: v['ev'] >= 0.05 and v['odds'] <= 4.0 and (split_fam(event_of(v))[0] == 'c_'
                                                          or (split_fam(event_of(v))[0] == 'h1_' and v['chance'] < 0.5)), 'rel'),
    ('Т', 'то же, что С, но только за 5–15 мин до начала матча — видимый, перед матчем',
     lambda v: v['ev'] >= 0.05 and v['odds'] <= 4.0 and (split_fam(event_of(v))[0] == 'c_'
                                                          or (split_fam(event_of(v))[0] == 'h1_' and v['chance'] < 0.5))
     and 300 <= (v.get('start_ts') or 0) - time.time() <= 900, 'rel'),
    # -130 (владелец 26.11, Совет 26.11, вариант «В»): одиночные Олимпа с налоговым порогом. Налог 13% с выигрыша съедает
    # ~15%·(1 − шанс) перевеса, поэтому порог зависит от шанса: перевес ≥ 15%·(1−шанс) + 4 п.п. и не меньше 5%; цена Олимпа
    # не старше 15 с (у более старых цен CLV завышен — их на сайте могло уже не быть), линии без возврата. Журнал 21–26.11:
    # +5.1% после налога, при цене ≤15 с +1.8%±2.1 (15 ставок) — проверка, держится ли.
    ('У', 'Олимп, одиночные с налоговым порогом: перевес ≥ 15%·(1−шанс)+4 п.п. и ≥5%, цена ≤15 с, кф до 4 — видимый «В»',
     lambda v: v['bookmaker'] == 'Олимп' and v['odds'] <= 4.0 and v.get('odds_age') is not None
     and v['odds_age'] <= 15 and half_line(v) and v['ev'] >= max(0.05, 0.15 * (1 - v['chance']) + 0.04), 'ev'),
    # -135 (владелец 26.11: «а почему в одиночный с налоговым порогом мы не можем и другие бк включить?»): тот же порог у PARI и
    # Винлайна — только запись (журнал 21–26.11: PARI 11 ставок / 4 матча −0.3%±5.1, половины −14.5/+4.4; Винлайн 8 / 5 матчей
    # +6.6%±5.3, половины −12.1/+11.2 — данных нет); если на новых ставках порог держится — добавить их в «В»
    ('Ф', 'PARI и Винлайн, одиночные с налоговым порогом (как «У», без требования свежести Олимпа) — проверка',
     lambda v: v['bookmaker'] in ('PARI', 'Винлайн') and v['odds'] <= 4.0 and half_line(v)
     and v['ev'] >= max(0.05, 0.15 * (1 - v['chance']) + 0.04), 'ev'),
    # -172: скрытые копии со свежей ценой Pinnacle (pin_fresh_ok) — только запись, не в окне и не в Telegram
    ('Б1', 'как Б, но цена Pinnacle свежая (≤30 с, после изменения цены конторы) — проверка',
     lambda v: v['ev'] >= 0.05 and v['odds'] <= 4.0 and pin_fresh_ok(v), 'rel'),
    ('У1', 'как У, но цена Pinnacle не старше 30 с — проверка', lambda v: u_cond(v) and pin_fresh_ok(v), 'ev'),
    ('Ф1', 'как Ф, но цена Pinnacle свежая (≤30 с, после изменения цены конторы) — проверка',
     lambda v: f_cond(v) and pin_fresh_ok(v), 'ev'),
    # -180 (владелец 20.12 «да»; отчёт 20.12 11:59: с 01.12 у Олимпа нет перевеса на основных рынках, угловые держатся): угловые PARI
    # и Олимпа с налоговым порогом — журнал (по одной ставке на матч+рынок, первая подходящая цена): после налога +2.9±2.9 / +5.9±3.4 /
    # +9.1±3.7 (21–30.11 / 01–10.12 / 11–20.12; 41 ставка, 37 матчей, CLV +14.2%). Правило найдено на тех же данных — поэтому только
    # запись, задним числом не заполняется; сравнивать по новым ставкам через 1–2 недели. Не в окне и не в Telegram, графики — в чат.
    ('Ц', 'угловые PARI и Олимпа, одиночные с налоговым порогом (как «У»; цена Олимпа ≤15 с) — проверка', c_cond, 'ev'),
]
# -129 (владелец 25.11: «МАТЧ на аутсайдера вернуть в видимую таблицу, если примерно на 100 ставках CLV держится от +3% на
# обеих половинах»; отчёт 26.11 00:58: МАТЧ-аутсайдер способа П — 154 ставки с CLV, +5.0%, половины +4.3% (71) / +5.5% (83),
# цена закрытия = цене входа лишь у 11%): видимые снова П и Р. С и Т пишутся дальше (способы на ходу не меняем).
# -146 (владелец 28.11: «в программе я хочу видеть только плюсовые, без тех, которым везёт»; отчёт 28.11 00:19, ожидание после
# налога по CLV: ЭБ +9.1%, Ф +6.6%, У +5.9%, ЭА +4.3%; П −3.3%, Р — не мерило): видимые — У и Ф (одиночные), ЭБ и ЭА — экспрессы
# (OLIMP_EXPR). П, Р и остальные пишутся дальше как проверочные (способы на ходу не меняем — только показ).
# -148 (владелец 29.11 «убери»; отчёт 29.11 04:50: Ф на 26 матчах — ожидание после налога +0.2% ±1.3, +88 ₽ на 38 рассчитанных,
# факт −467 ₽): «Одиночные · PARI и Винлайн» скрыт — пишется дальше как проверочный; видимые — У и экспрессы Олимпа ЭБ/ЭА.
VIEW_CODES = (('У', 'одиночные · Олимп · налоговый порог'),)   # способы, которые видит владелец (переключатель)
# -130: бумажные экспрессы Олимпа против налога (Совет 26.11, варианты «А» и «Б»): (вид, ног, перевес ноги от)
OLIMP_EXPR = (('ЭА', 3, 0.05), ('ЭБ', 2, 0.08))
OLIMP_EXPR_AGE = 15      # цена ноги не старше 15 с
# -147 (владелец 28.11 «да» на «почему экспрессы только из Олимпа»): скрытые испытательные экспрессы PARI и Винлайна — 2 ноги,
# каждая с перевесом от 8%, как «ЭБ» (отчёт 28.11 00:19, ноги без повторов: PARI CLV +5.4% ±2.4 на 30 матчах, половины +1.3 / +8.5;
# Винлайн +9.2% ±6.2 на 13, половины +2.5 / +13.5 — мало и неустойчиво). Только запись: не в окне, не в Telegram; графики — в чат.
# Цена ноги — пока поток конторы жив (опрос ≤60 с назад): у PARI и Винлайна odds_ts — время последнего ИЗМЕНЕНИЯ цены, не свежесть.
TEST_EXPR = (('ЭП', 2, 0.08, 'PARI'), ('ЭВ', 2, 0.08, 'Винлайн'),
             ('ЭА0', 3, 0.05, 'Олимп'), ('ЭБ0', 2, 0.08, 'Олимп'),
             ('ЭА1', 3, 0.05, 'Олимп'), ('ЭБ1', 2, 0.08, 'Олимп'))
FRESH_PIN_EXPR = ('ЭА1', 'ЭБ1')        # -172: как ЭА/ЭБ, но у каждой ноги цена Pinnacle не старше 30 с (pin_fresh_ok)
# -163 (владелец 05.12: «ни одного выигравшего экспресса с ничьей»; «да» на скрытые копии): ЭА0/ЭБ0 — те же экспрессы Олимпа,
# но без ног «мало голов» (low_goal_leg): ничья (матч и 1-й тайм) и «Меньше» общего тотала голов (матч и 1-й тайм). Отчёт 05.12 23:31:
# ноги-ничьи 29 — сыграло 4 при ожидании 9.5 ±2.5, купонов с ничьей 28 — 0 при 3.0; «Меньше» голов в ногах 59 — 19 при 30.4,
# в одиночных 205 — 108 при 125.1; CLV у них плюсовой — не доказано (много разрезов). Видимые ЭА/ЭБ не меняются; сравнивать
# копии с ними на купонах, собранных после запуска -163, через 1–2 недели. Только запись: не в окне, не в Telegram; графики — в чат.
NO_LOW_EXPR = ('ЭА0', 'ЭБ0')


def low_goal_leg(fam, outcome):
    """-163: нога «мало голов» — ничья (1x2 матча или 1-го тайма) или «Меньше» общего тотала голов (матча или 1-го тайма)"""
    if fam in ('1x2', 'h1_1x2'):
        return outcome == 'Х'
    if fam in ('total', 'h1_total'):
        return outcome.startswith('Меньше')
    return False


def view_fits(v, now):
    """-135 (владелец 26.11: «в этих списках ставок для каждого способа — только те ставки, которые они могут взять»): каким
    вкладкам окна подходит ставка «Можно ставить сейчас» — по тем же правилам, по которым способ записывает ставку на бумагу
    (П, Р, У — условия STRATEGIES; ЭА/ЭБ — условия ноги экспресса olimp_legs)"""
    out = []
    try:
        fam = event_of(v)
        pre, base = split_fam(fam)
        if base not in SETTLEABLE or pre in JOURNAL_FAMS:
            return out
        w = dict(v, odds_age=v.get('age'))
        conds = {c: f for c, _d, f, _k in STRATEGIES}
        for code, _n in VIEW_CODES:
            if code in conds and conds[code](w):
                out.append(code)
        if (v['bookmaker'] == 'Олимп' and v.get('source') == 'сайт' and v.get('odds_ts')
                and now - v['odds_ts'] <= OLIMP_EXPR_AGE and v['odds'] <= 4.0 and half_line(v)
                and (v.get('start_ts') or 0) >= now + 600):
            for kind, _n, thr in OLIMP_EXPR:
                if v['ev'] >= thr:
                    out.append(kind)
    except Exception:
        pass
    return out


def half_line(v):
    """-130: линия без возврата — исход 1Х2 или половинная (x.5)"""
    ln = v.get('line')
    if ln is None:
        ln = line_of(v.get('outcome') or '') if not event_of(v).endswith('1x2') else None
    return ln is None or abs((ln * 2) % 2 - 1) < 1e-9
BK_PAGE_RECON = False              # -129: разведка страницы матча PARI выключена (см. отчёт 26.11 00:58)
# -153 (владелец 02.12: «всё время открываются вкладки Google Chrome… ноутбук не вывозит»): облегчение браузера программы
PARK = True                        # страница сайта после входа «паркуется» на его robots.txt (скрипты сайта не работают)
DROP_FEEDS = {'Фонбет'}            # Фонбет = линия PARI (518 из 521 пар кф совпали, владелец 24.11) — своей страницы нет
OLIMP_RECON = False                # разведка старого сайта Олимпа (v4) — сайт переделан 30.11, разведка не нужна
WL_EVENT_RECON = False             # разведка страниц матчей Винлайна (-68) — раз в 6 ч две страницы; шаги 2–3 не начаты
WL_LIGHT = True                    # -155: Винлайн — свой поток websocket с облегчённой вкладки вместо всего сайта
HIDE_PAGES = True                  # -155: FotMob (облегчить нельзя — 401) — страница не рисуется (display:none)
BROWSER_ARGS = ['--blink-settings=imagesEnabled=false', '--mute-audio', '--disable-extensions']   # без картинок
MAIN_CODE = 'У'                    # основной: сводка Telegram (-146: был П — его владелец больше не видит)
TG_CODES = ('У',)                  # -146: новые ставки видимых одиночных способов — в Telegram (-148: Ф скрыт)
CAND_MIN_EV = 0.03          # журнал CLV: все ставки моих контор с перевесом от 3% и кф до 4


EVENT_GROUP = {'ah': '1x2'}        # фора и исход — одна ставка по сути (Ф1 −0.5 = П1, Ф2 +0.5 = Х2)


def event_group(fam):
    pre, base = split_fam(fam)
    return pre + EVENT_GROUP.get(base, base)


def event_of(v):
    """семейство рынка строки: 1x2, total, ah, tt1, tt2 (с приставкой h1_/c_)"""
    m = v.get('market')
    if m in ('match_winner', 'total_points'):
        return '1x2' if m == 'match_winner' else 'total'
    if m:
        return m
    return '1x2' if v['market_name'] == '1Х2' else 'total'


def pinnacle_fair(odds_data):
    """Из сохранённых ответов odds.ru по матчу: честные цены Pinnacle.
    Возвращает {('1x2', None): [p1,px,p2], ('total', 2.5): [p_over, p_under]} и цены Pinnacle."""
    out = {}
    for market, (data, ts) in odds_data.items():
        for r in (data.get('rates') or []):
            if not isinstance(r, dict):
                continue
            names = [(o or {}).get('name', '') for o in (r.get('outcomes') or [])]
            pin = next((b for b in (r.get('bookmakers') or []) if isinstance(b, dict) and b.get('id') == PINNACLE_ID), None)
            if not pin:
                continue
            try:
                po = [None] * len(names)
                for o in (pin.get('odds') or []):
                    po[o['outcome']] = float(o['value'])
                if any(v is None or v <= 1 for v in po):
                    continue
            except (ValueError, KeyError, IndexError, TypeError):
                continue
            p = fair_power(po)
            if market == 'match_winner' and len(po) == 3:
                out[('1x2', None)] = (p, po, ts)
            elif market == 'total_points' and len(po) == 2:
                ln = line_of(names[0])
                if ln is not None:
                    out[('total', ln)] = (p, po, ts)
    return out


# ---------------------------------------------------------------- Pinnacle прямо с сайта (с 21.11: на odds.ru его больше нет)

PIN_API = 'https://guest.api.arcadia.pinnacle.com/0.1'
PIN_SITE = 'https://www.pinnacle.com/en/soccer/matchups/'
PIN_PUBLIC_KEY = 'CmX2KcMrXuFmNg6YFbmTxE0y9CIrOi0R'   # открытый ключ, который сайт сам шлёт гостям (разведка 21.11)
EN_DROP = {'fc', 'cf', 'sc', 'ac', 'afc', 'cd', 'sd', 'ud', 'fk', 'sk', 'club', 'de', 'the', 'calcio', 'football',
           'futbol', 'clube', 'cp', 'sv', 'vfb', 'vfl', 'tsg', 'bk', 'if', 'ik', 'aik', 'ca', 'cs', 'as', 'ss', 'us',
           'rc', 'rcd', 'og', 'nk', 'hnk', 'fsv', 'spvgg', 'balompie', 'real', '1', '1913', '1899', 's', 'r', 'l',
           'al'}   # -121: арабское «Аль-» — у любых двух «Al X» / «Al Y» сходство было 0.75 (24.11 Аль-Сиб — Аль-Шорта
                   # рассчитан по чужому матчу FotMob 1:5 вместо 2:0)
EN_ALIAS = {'internazionale': 'inter', 'utd': 'united', 'st': 'saint', 'munchen': 'munich', 'monchengladbach': 'gladbach',
            'koln': 'cologne', 'psg': 'paris', 'man': 'manchester', 'brom': 'bromwich', 'wolves': 'wolverhampton',
            'peterboro': 'peterborough', 'hearts': 'heart', 'nottm': 'nottingham', 'nott': 'nottingham',
            'spurs': 'tottenham', 'qpr': 'queens', 'sheff': 'sheffield', 'weds': 'wednesday', 'mgladbach': 'gladbach'}
EN_MARK = {'women', 'w', 'u17', 'u18', 'u19', 'u20', 'u21', 'u23', 'ii', 'b', 'reserves', 'res', 'youth', 'jong',
           'castilla', 'atletic', 'reserve', 'academy', 'u22'}
EN_COMMON = {'united', 'city', 'town', 'county', 'athletic', 'atletico', 'sporting', 'olympique', 'racing', 'dynamo',
             'dinamo', 'inter', 'saint', 'san', 'santa', 'union', 'rovers', 'wanderers', 'albion', 'deportivo', 'young',
             'boys', 'new', 'north', 'south', 'west', 'east', 'central', 'la', 'el', 'los', 'del', 'royal'}
# -171 (диагностика 08.12): общие начала названий клубов. Одно такое слово давало 0.75, а похожее написание — 0.64
# («Hapoel Kfar Saba» ~ hapoel-afula, «Bnei Reineh» ~ bnei-yehuda), и Pinnacle сопоставлялся с чужим матчем того же часа.
# Теперь сходство считается по остальной части названия, а разные начала («Hapoel» и «Maccabi») — не одна команда.
EN_PREFIX = {'hapoel', 'maccabi', 'bnei', 'beitar', 'ironi', 'hakoah', 'independiente', 'universidad', 'universitatea',
             'deportes', 'sportivo', 'sport', 'esporte'}
EN_RIVAL = {'hapoel', 'maccabi', 'bnei', 'beitar'}     # -175: разные из них — разные клубы одного города


def pin_interval(start_ts, now):
    left = start_ts - now
    return 60 if left < 3 * 3600 else 180 if left < 12 * 3600 else 600


def pin_fresh(start_ts, ts, now):
    """цена Pinnacle годится, пока она не старше двух кругов опроса своей лиги (минимум 3 мин)"""
    return now - ts <= max(180, 2 * pin_interval(start_ts, now))


def am_to_dec(price):
    """американский кф Pinnacle → десятичный"""
    price = float(price)
    return round(1 + (price / 100 if price > 0 else 100 / -price), 4)


def en_tokens(name):
    import unicodedata
    t = (name or '').lower().replace('ß', 'ss').replace("'", '').replace('-', ' ')
    t = ''.join(ch for ch in unicodedata.normalize('NFKD', t) if not unicodedata.combining(ch))
    t = re.sub(r'\(([^)]*)\)', r' \1 ', t)
    t = re.sub(r'[^a-z0-9 ]+', ' ', t)
    words = [EN_ALIAS.get(w, w) for w in t.split()]
    marks = {w for w in words if w in EN_MARK}
    core = [w for w in words if w not in EN_DROP and w not in EN_MARK]
    return core or words, marks


def is_women(league):
    """женский турнир: у odds.ru «Женская …»/«…, женщины», у Pinnacle «… Women»"""
    return bool(re.search(r'женск|женщ|women', league or '', re.I))


def no_w(name):
    """название без пометки «женщины» (W, Women, -w) — для сравнения внутри уже проверенного женского турнира"""
    return re.sub(r'(?:^|[\s(\-])(?:w|women)(?:\)|$|(?=[\s\-]))', ' ', name or '', flags=re.I).strip()


def en_sim(a, b):
    (ca, ma), (cb, mb) = en_tokens(a), en_tokens(b)
    if ma != mb:
        return 0.0
    pa, pb = set(ca) & EN_RIVAL, set(cb) & EN_RIVAL
    if pa and pb and not pa & pb:                  # -171: Hapoel Tel Aviv ≠ Maccabi Tel Aviv (-175: только эти начала —
        return 0.0                                 # «Ironi Kiryat Shmona» = «Hapoel Ironi Kiryat Shmona»)
    ra = [w for w in ca if w not in EN_PREFIX] or ca
    rb = [w for w in cb if w not in EN_PREFIX] or cb
    sa, sb = ' '.join(ra), ' '.join(rb)
    r = difflib.SequenceMatcher(None, sa, sb).ratio()
    if set(ca) <= set(cb) or set(cb) <= set(ca):
        r = max(r, 0.9)
    elif (set(ra) & set(rb)) - EN_COMMON:
        r = max(r, 0.75)
    return r


def en_names_any(home_en, away_en, url):
    """английские названия для поиска страницы матча. Нет home_en (матч записан до -11 или уже начался и пропал
    из списка odds.ru) — берём обе части адреса odds.ru без ориентации: для ссылки хозяева/гости не важны,
    find_fotmob сверяет оба порядка (22.11: 14 из 54 матчей не искались вовсе)."""
    if home_en and away_en:
        return home_en, away_en
    m = re.search(r'/match/([^/]+)-vs-([^/]+)/\d+-\d+/?$', url or '')
    return (m.group(1), m.group(2)) if m else (None, None)


def en_names_of(ev):
    """английские названия команд odds.ru — из адреса матча: /match/<a>-vs-<b>/<idA>-<idB>/ (порядок по номерам)"""
    m = re.search(r'/match/([^/]+)/(\d+)-(\d+)/?$', ev.get('url') or '')
    if not m or '-vs-' not in m.group(1):
        return None, None
    a, b = m.group(1).split('-vs-', 1)
    ida, idb = int(m.group(2)), int(m.group(3))
    hid, aid = (ev.get('home') or {}).get('id'), (ev.get('away') or {}).get('id')
    if (hid, aid) == (ida, idb):
        return a, b
    if (hid, aid) == (idb, ida):
        return b, a
    return None, None


def pin_diag_text(d, err):
    """-116: понятная причина отказа Pinnacle по тому, что видела страница сайта"""
    api = d.get('page_api') or []
    codes = [c for c, _ in api]
    txt = (d.get('title', '') + ' ' + d.get('text', '')).lower()
    if any(w in txt for w in ('not available in your', 'restricted', 'jurisdiction', 'недоступ', 'your location', 'region')):
        why = 'сайт Pinnacle пишет, что недоступен из этой страны — смените страну/сервер VPN'
    elif codes and all(c in (401, 403) for c in codes):
        why = 'Pinnacle отказал и самому своему сайту (403) — дело в адресе VPN, не в программе; смените сервер VPN'
    elif codes and any(c == 200 for c in codes):
        why = 'сам сайт цены получил, а программе отказ — пришлите отчёт для разработки'
    elif d.get('page_error'):
        why = 'страница pinnacle.com не открылась — включён ли VPN?'
    else:
        why = ('страница pinnacle.com открылась без цен — включён ли VPN и не закрыта ли его страна для Pinnacle '
               '(не принимает США, Великобританию, Францию, Германию, Нидерланды, Испанию, Италию, Португалию, Австралию)')
    return f'{why} ({err})'


def _pin_diag_short(d):
    d = d or {}
    return {k: d.get(k) for k in ('ts', 'page_url', 'title', 'text', 'page_error', 'page_api', 'keys', 'last_http',
                                  'last_page_fetch') if d.get(k)}


class PinnacleFeed:
    """Цены Pinnacle с его сайта (через VPN владельца): лиги по очереди, ближайшие матчи — чаще."""
    name = 'Pinnacle'

    def __init__(self):
        self.page = None
        self.headers = {}
        self.leagues = {}           # id -> {'name', 'count', 'last', 'next_start'}
        self.leagues_ts = 0
        self.regular = {}           # id матча Pinnacle -> {'home','away','start','league'}
        self.special = {}           # угловые/карточки: id -> {'parent','units'}
        self.markets = {}           # id матча Pinnacle -> [рынки как есть] (для следующих частей)
        self.match_map = {}         # id Pinnacle -> (id odds.ru, перевёрнуто ли) или None
        self.match_tried = {}
        self.fair = {}              # id odds.ru -> {ключ: (p, цены, когда)}
        self.fair_parts = {}        # id odds.ru -> {лига: {ключ: ...}} (угловые приходят из отдельной лиги)
        self.pin_written = {}       # id odds.ru -> когда последний раз записали в базу
        self.fair_league = {}       # id odds.ru -> лига Pinnacle
        self.taken = {}             # id odds.ru -> id Pinnacle (один матч odds.ru — один матч Pinnacle)
        self.taken_sc = {}          # -171: id odds.ru -> сходство названий, с которым его забрали
        self.removed = []           # id odds.ru, у которых рынок закрылся
        self.last_req = 0
        self.last_ok = None
        self.fails = 0
        self.last_error = ''
        self.page_url = ''
        self.host = PIN_API
        self.lock = threading.Lock()
        self.mode = None            # 'thread' — свой поток напрямую; 'browser' — через окно браузера
        self.pending = set()        # id odds.ru с новой ценой — забирает основной цикл
        self.thread = None
        self.diag = {}              # -116: что видели при последнем запуске (страница, её запросы к API, ключи)

    def http_get(self, path):
        import gzip
        req = urllib.request.Request(PIN_API + path, headers=dict(
            self.headers, **{'Accept-Encoding': 'gzip', 'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                             'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0 Safari/537.36'}))
        try:
            r = urllib.request.urlopen(req, timeout=20)
        except urllib.error.HTTPError as e:      # -116: в ошибке — и начало ответа (ключ? страна?), для разбора
            try:
                t = e.read()[:300]
                if e.headers.get('Content-Encoding') == 'gzip':
                    t = gzip.decompress(t)
                t = t.decode('utf-8', 'replace')
            except Exception:
                t = ''
            self.diag['last_http'] = {'s': e.code, 'path': path[:60], 't': t[:200], 'ts': time.time()}
            raise RuntimeError(f'Pinnacle ответил {e.code} на {path[:60]}' + (f': {t[:80]}' if t else ''))
        with r:
            body = r.read()
            if r.headers.get('Content-Encoding') == 'gzip':
                body = gzip.decompress(body)
        j = json.loads(body.decode('utf-8'))
        if not isinstance(j, list):
            raise RuntimeError(f'Pinnacle прислал не то на {path[:60]}')
        return j

    def run_thread(self):
        """свой поток: лиги по очереди, не задерживая Фонбет и PARI"""
        while self.mode == 'thread':
            with STATE.lock:
                matches = dict(STATE.matches)
            try:
                changed = self.poll(matches)
                with self.lock:
                    self.pending |= set(changed)
                time.sleep(0.5)
            except Exception as e:
                self.fails += 1
                self.last_error = str(e).splitlines()[0][:160]
                if self.fails in (1, 5) or self.fails % 20 == 0:
                    add_error('Pinnacle: ' + self.last_error, 'Pinnacle')
                if self.fails >= 10:                 # напрямую не выходит — дальше через окно браузера
                    log('Pinnacle: напрямую не отвечает, перехожу на загрузку через браузер')
                    self.mode = 'browser'
                    break
                time.sleep(min(30, 2 * self.fails))

    def start(self, browser):
        """-116 (24.11: «Pinnacle ответил 403», у владельца VPN включён): ключ — из запросов самой страницы, иначе
        сохранённый, иначе открытый; пробуются по очереди. Записывается, что получила от Pinnacle сама страница
        (её собственные запросы к API): отказ и ей — дело в адресе (VPN), а не в программе."""
        self.page = browser.new_page(locale='en-US')
        lighten_page(self.page, 'Pinnacle')         # -159
        hdr = {}
        seen = []                               # ответы API на запросы самой страницы: (код, адрес)

        def on_req(r):
            if 'arcadia.pinnacle.com' in r.url and 'x-api-key' in r.headers:
                hdr.update({k: v for k, v in r.headers.items() if k.lower() in ('x-api-key', 'x-device-uuid')})

        def on_resp(r):
            try:
                if 'arcadia.pinnacle.com' in r.url and len(seen) < 40:
                    seen.append((r.status, r.url.split('/0.1', 1)[-1][:60]))
            except Exception:
                pass
        self.page.on('request', on_req)
        self.page.on('response', on_resp)
        d = {'ts': time.time(), 'page_url': '', 'title': '', 'text': '', 'page_api': seen, 'keys': []}
        self.diag = d
        try:
            self.page.goto(PIN_SITE, wait_until='domcontentloaded', timeout=90000)
            self.page.wait_for_timeout(8000)
            self.page_url = self.page.url
            d['page_url'] = self.page.url[:120]
            try:
                d['title'] = (self.page.title() or '')[:120]
                d['text'] = re.sub(r'\s+', ' ', self.page.inner_text('body', timeout=3000) or '')[:300]
            except Exception:
                pass
        except Exception as e:
            d['page_error'] = str(e).splitlines()[0][:120]
            log('Pinnacle: страница сайта не открылась (' + str(e).splitlines()[0][:80] + '), пробую напрямую')
        keys = []
        for k, src in ((hdr.get('x-api-key'), 'страница'), (load_config().get('pinnacle_key'), 'сохранённый'),
                       (PIN_PUBLIC_KEY, 'открытый')):
            if k and k not in [x for x, _ in keys]:
                keys.append((k, src))
        base = {k: v for k, v in hdr.items() if k.lower() != 'x-api-key'}
        self.mode = None
        for key, src in keys:
            self.headers = dict(base, **{'x-api-key': key}, Referer='https://www.pinnacle.com/', Accept='application/json')
            try:
                self.http_get('/sports/29/leagues?all=false')
                d['keys'].append((src, 200))
                self.mode = 'thread'
                if key != load_config().get('pinnacle_key'):
                    save_config_keys({'pinnacle_key': key})
                break
            except Exception as e:
                d['keys'].append((src, (self.diag.get('last_http') or {}).get('s') or str(e)[:60]))
                log(f'Pinnacle напрямую (ключ: {src}) не ответил: ' + str(e).splitlines()[0][:100])
        if self.mode is None:
            self.mode = 'browser'
            self.headers = dict(base, **{'x-api-key': keys[0][0]}, Referer='https://www.pinnacle.com/', Accept='application/json')
            try:
                self.get('/sports/29/leagues?all=false')
            except Exception as e:
                raise RuntimeError(pin_diag_text(d, str(e).splitlines()[0][:80]))
        else:
            if not (self.thread and self.thread.is_alive()):
                self.thread = threading.Thread(target=self.run_thread, daemon=True)
                self.thread.start()
        log('Pinnacle: цены берутся напрямую с сайта' + (' (свой поток)' if self.mode == 'thread' else ' (через браузер)'))

    def get(self, path):
        if self.mode == 'thread':
            return self.http_get(path)
        r = self.page.context.request.get(PIN_API + path, headers=self.headers, timeout=15000)
        try:                                    # -157: ответ освободить, иначе его тело живёт в браузере до закрытия
            st, body = r.status, None
            txt = r.text() if st == 200 else None
        finally:
            api_dispose(r)
        if st != 200:
            # -116: как сам сайт — запросом изнутри страницы (её адрес, её куки)
            hd = {k: v for k, v in self.headers.items() if k.lower() in ('x-api-key', 'x-device-uuid', 'accept')}
            try:
                rr = self.page.evaluate("""async ([u, h, ms]) => { const c = new AbortController(); const tm = setTimeout(() => c.abort(), ms);
                    try { const r = await fetch(u, {headers: h, signal: c.signal});
                    return {s: r.status, t: await r.text()} } catch (e) { return {s: 0, t: c.signal.aborted ? 'нет ответа за ' + ms / 1000 + ' с' : String(e)} }
                    finally { clearTimeout(tm) } }""",
                                        [PIN_API + path, hd, FETCH_TIMEOUT_MS]) or {}
            except Exception as e:
                rr = {'s': 0, 't': str(e)[:100]}
            self.diag['last_page_fetch'] = {'s': rr.get('s'), 'path': path[:60], 't': str(rr.get('t'))[:200],
                                            'ctx': st, 'ts': time.time()}
            if rr.get('s') == 200:
                body = rr.get('t')
            else:
                raise RuntimeError(f'Pinnacle ответил {st} на {path[:60]}')
        j = json.loads(body if body is not None else txt)
        if not isinstance(j, list):
            raise RuntimeError(f'Pinnacle прислал не то на {path[:60]}')
        return j

    def hurry(self, mid):
        """цена по матчу нужна срочно — его лиги (основную и угловых) опросить первыми (не чаще раза в 30 с)"""
        for lid in list((self.fair_parts.get(mid) or {}).keys()) or [self.fair_league.get(mid)]:
            lg = self.leagues.get(lid)
            if lg and time.time() - lg.get('last', 0) > 30:
                lg['last'] = 0

    def pick_leagues(self, now, k):
        def interval(lg):
            ns = lg.get('next_start')
            base = 1 if ns is None else pin_interval(ns, now)
            if lg.get('errors'):                       # сбойная лига: ждать дольше с каждой ошибкой
                base = max(base, min(600, 30 * 2 ** min(lg['errors'], 5)))
            return base
        scored = sorted(self.leagues.items(), key=lambda kv: -(now - kv[1]['last']) / interval(kv[1]))
        return [lid for lid, lg in scored[:k] if now - lg['last'] >= interval(lg)]

    def poll(self, matches, k=3):
        """одна-три лиги за вызов; возвращает id матчей odds.ru, у которых обновилась честная цена"""
        now = time.time()
        if now - self.last_req < 1.0:
            return []
        self.last_req = now
        if now - self.leagues_ts > 600:
            lgs = self.get('/sports/29/leagues?all=false')
            for lg in lgs:
                if lg.get('matchupCount', 0) > 0 and not lg.get('isHidden'):
                    old = self.leagues.get(lg['id'], {'last': 0, 'next_start': None})
                    self.leagues[lg['id']] = dict(old, name=lg.get('name', ''), count=lg.get('matchupCount', 0))
            self.leagues_ts = now
        changed, errors, tried = [], [], 0
        for lid in self.pick_leagues(now, k):
            tried += 1
            try:
                mu = self.get(f'/leagues/{lid}/matchups')
                mk = self.get(f'/leagues/{lid}/markets/straight')
            except Exception as e:
                lg = self.leagues[lid]
                lg['last'] = time.time()                 # сбойная лига ждёт свой круг, а не держит очередь
                lg['errors'] = lg.get('errors', 0) + 1
                errors.append(str(e).splitlines()[0][:120])
                continue
            with self.lock:
                changed += self.ingest(lid, mu, mk, matches)
        if tried and len(errors) == tried:
            raise RuntimeError(errors[-1])
        self.last_ok = time.time()
        self.fails = 0
        return changed

    def ingest(self, lid, matchups, markets, matches):
        now = time.time()
        starts = []
        for x in matchups or []:
            if x.get('type') != 'matchup' or x.get('isLive'):
                continue
            try:
                st = datetime.datetime.fromisoformat(x['startTime'].replace('Z', '+00:00')).timestamp()
            except Exception:
                continue
            if x.get('parentId'):
                self.special[x['id']] = {'parent': x['parentId'], 'units': x.get('units')}
                if x.get('units') == 'Corners' and st > now:
                    starts.append(st)
                continue
            if x.get('units') != 'Regular':
                continue
            ps = {p.get('alignment'): p.get('name') for p in x.get('participants') or []}
            if not ps.get('home') or not ps.get('away'):
                continue
            self.regular[x['id']] = {'home': ps['home'], 'away': ps['away'], 'start': st, 'league': lid}
            if st > now:
                starts.append(st)
        lg = self.leagues.setdefault(lid, {'name': '', 'count': 0})
        lg['last'] = now
        lg['errors'] = 0
        clear_error('Pinnacle')
        lg['next_start'] = min(starts) if starts else now + 86400
        by = {}
        for k in markets or []:
            if k.get('status', 'open') == 'open':
                by.setdefault(k.get('matchupId'), []).append(k)
        changed = set()
        had = {mid for mid, parts in self.fair_parts.items() if lid in parts}
        got_parts, owner = {}, {}
        for pid, ks in by.items():
            self.markets[pid] = ks
            if pid in self.regular:
                base, pre_of = pid, {0: '', 1: 'h1_'}
            elif (self.special.get(pid) or {}).get('units') == 'Corners':
                base, pre_of = self.special[pid]['parent'], {0: 'c_', 1: 'ch_'}   # -113: и 1-й тайм угловых
            else:
                continue
            if base not in self.regular:
                continue
            got = self.map_match(base, matches)
            if not got:
                continue
            mid, swapped = got
            if owner.get(mid, base) != base:          # -171: матч odds.ru забрал другой матч Pinnacle в этом же опросе —
                got_parts[mid] = {}                   # цены прежнего сюда не попадают
            owner[mid] = base
            fair = got_parts.setdefault(mid, {})
            for k in ks:
                pre = pre_of.get(k.get('period'))
                if pre is None:
                    continue
                pr = {p.get('designation'): p for p in k.get('prices') or []}
                try:
                    if k['type'] == 'moneyline' and {'home', 'away', 'draw'} <= set(pr):
                        h, d, a = (am_to_dec(pr[x]['price']) for x in ('home', 'draw', 'away'))
                        po = [a, d, h] if swapped else [h, d, a]
                        fair[(pre + '1x2', None)] = (fair_power(po), po, now)
                    elif k['type'] == 'total' and {'over', 'under'} <= set(pr):
                        po = [am_to_dec(pr['over']['price']), am_to_dec(pr['under']['price'])]
                        fair[(pre + 'total', float(pr['over']['points']))] = (fair_power(po), po, now)
                    elif k['type'] == 'team_total' and {'over', 'under'} <= set(pr) and k.get('side') in ('home', 'away'):
                        side = k['side'] if not swapped else ('away' if k['side'] == 'home' else 'home')
                        po = [am_to_dec(pr['over']['price']), am_to_dec(pr['under']['price'])]
                        fam = 'tt1' if side == 'home' else 'tt2'
                        fair[(pre + fam, float(pr['over']['points']))] = (fair_power(po), po, now)
                    elif k['type'] == 'spread' and {'home', 'away'} <= set(pr):
                        hl = float(pr['home']['points'])
                        h, a = am_to_dec(pr['home']['price']), am_to_dec(pr['away']['price'])
                        if swapped:                       # хозяева odds.ru = гости Pinnacle
                            fair[(pre + 'ah', -hl)] = (fair_power([a, h]), [a, h], now)
                        else:
                            fair[(pre + 'ah', hl)] = (fair_power([h, a]), [h, a], now)
                except (KeyError, TypeError, ValueError, ZeroDivisionError):
                    continue
            if pid in self.regular:
                self.fair_league[mid] = lid
        for mid, fair in got_parts.items():
            if fair:
                self.fair_parts.setdefault(mid, {})[lid] = fair
                changed.add(mid)
        for mid in had - changed:                       # рынок закрыт или матч убран — цену этой лиги не держим
            (self.fair_parts.get(mid) or {}).pop(lid, None)   # -175: матч мог уйти к другому матчу Pinnacle (-171)
            changed.add(mid)
        out = []
        for mid in changed:
            if mid in self.removed and mid in got_parts:     # -175: матч перехвачен в этом опросе — новая цена не удаляется
                self.removed = [x for x in self.removed if x != mid]
            parts = self.fair_parts.get(mid) or {}
            merged = {}
            for d in parts.values():
                merged.update(d)
            if merged:
                self.fair[mid] = merged
                out.append(mid)
            else:
                self.fair.pop(mid, None)
                self.fair_parts.pop(mid, None)
                self.fair_league.pop(mid, None)
                self.removed.append(mid)
        return out

    def map_match(self, pid, matches):
        if pid in self.match_map and (self.match_map[pid] or time.time() - self.match_tried.get(pid, 0) < 600):
            return self.match_map[pid]
        r = self.regular[pid]
        best, best_s = None, 0.0
        # -84 (пункт 3, «Зенит-2 ⊃ Зенит»): женский матч — только с женским. 22.11 Мельбурн Виктори — Перт Глори (женская
        # W-лига): цена Pinnacle за 9 ч до начала сдвинулась на 52% (1.40 → 2.13) — похоже на чужой матч. У odds.ru в адресе
        # пометки «женщины» нет, у Pinnacle она в названии лиги/команд; сравниваем пол турнира, а названия — без пометки
        p_lg = (self.leagues.get(r.get('league')) or {}).get('name', '')
        p_w = is_women(p_lg) or bool((en_tokens(r['home'])[1] | en_tokens(r['away'])[1]) & {'w', 'women'})
        for m in matches.values():
            if not m.get('home_en') or abs(m['start'] - r['start']) > 20 * 60:
                continue
            own = self.taken.get(m['id'], pid)
            o_w = is_women(m.get('league'))
            if o_w != p_w:
                continue
            for swapped, (h, a) in ((False, (r['home'], r['away'])), (True, (r['away'], r['home']))):
                if o_w:
                    s1, s2 = en_sim(no_w(h), no_w(m['home_en'])), en_sim(no_w(a), no_w(m['away_en']))
                else:
                    s1, s2 = en_sim(h, m['home_en']), en_sim(a, m['away_en'])
                sc = (s1 + s2) / 2
                # -171: матч odds.ru, занятый другим матчем Pinnacle, можно забрать только лучшим сходством (раньше —
                # кто первый: чужой матч того же часа держал матч, пока свой ещё не появился в списке odds.ru/Pinnacle)
                if own != pid and (self.match_map.get(own) or (None,))[0] == m['id'] and self.taken_sc.get(m['id'], 0.9) >= sc:
                    continue
                if min(s1, s2) >= 0.5 and sc > best_s:
                    best, best_s = (m['id'], swapped), sc
        res = best if best_s >= 0.7 else None
        if res:
            old = self.taken.get(res[0])
            if old not in (None, pid) and (self.match_map.get(old) or (None,))[0] == res[0]:
                self.match_map[old] = None                # проигравший матч Pinnacle отвязан, его цены этого матча — долой
                self.match_tried[old] = time.time()
                self.fair.pop(res[0], None)
                self.fair_parts.pop(res[0], None)
                self.fair_league.pop(res[0], None)
                self.removed.append(res[0])
                self.taken_lost = getattr(self, 'taken_lost', 0) + 1
            self.taken[res[0]] = pid
            self.taken_sc[res[0]] = best_s
        self.match_map[pid] = res
        self.match_tried[pid] = time.time()
        return res

    def compact(self, mid, fresh_since=0):
        """для таблицы pin (цена закрытия): {рынок: [[названия исходов], [кф]]} — только цены не старше fresh_since"""
        out = {}
        for key, (p, po, ts) in self.fair.get(mid, {}).items():
            if ts < fresh_since:
                continue
            out.setdefault(db_market(key[0]), []).append([outcome_names(key[0], key[1]), po])
        return out


def fair_for(mid, odds_data):
    """честная цена матча: Pinnacle с его сайта (свежая, до 20 мин), иначе — как раньше, с odds.ru"""
    with STATE.lock:
        d = STATE.pin_fair.get(mid)
        m = STATE.matches.get(mid)
    if d and m:
        now = time.time()
        d = {k: v for k, v in d.items() if pin_fresh(m['start'], v[2], now)}
        if d:
            return d
    return pinnacle_fair(odds_data or {})


class DirectFeed:
    """Линия конторы напрямую с её сайта: полный снимок + изменения каждые несколько секунд."""

    def __init__(self, book):
        self.book = book
        self.name = book['name']
        self.page = None
        self.host = book['host']
        self.version = None
        self.sports = {}
        self.events = {}
        self.factors = {}          # id события -> {код: ставка}
        self.touched = {}          # id события -> когда последний раз пришло изменение
        self.last_poll = 0
        self.last_full = 0
        self.last_ok = None
        self.fails = 0
        self.match_map = {}        # id события -> id матча odds.ru или None
        self.match_tried = {}
        self.page_url = ''
        self.last_error = ''
        self.miscs = {}            # id события -> счёт из лайва (score1, score2, comment)
        self.lei = {}              # -128: id события -> liveEventInfos (табло: счёт по таймам, угловые, карточки)

    def start(self, browser, timeout=90000):
        self.page = browser.new_page(locale='ru-RU')
        lighten_page(self.page, self.name)          # -159
        seen = []

        def on_req(r):
            if self.book['host_mark'] in r.url and '/events/' in r.url:
                seen.append(r.url)
        self.page.on('request', on_req)
        self.page.goto(self.book['site'], wait_until='domcontentloaded', timeout=timeout)
        self.page.wait_for_timeout(6000)
        try:
            self.page.remove_listener('request', on_req)    # -157: дальше не нужен (каждый запрос — лишнее событие)
        except Exception:
            pass
        self.page_url = self.page.url
        if seen:
            m = re.match(r'(https://[^/]+(?:/ma)?)/events/', seen[0])
            if m:
                self.host = m.group(1)
        log(f'{self.name}: сайт открыт, адрес линии {self.host}')

    def fetch(self, path):
        url = self.host + path
        site = self.book['site'].rstrip('/')
        try:
            r = self.page.context.request.get(url, headers={'Referer': site + '/', 'Origin': site}, timeout=30000)
            try:
                status, text = r.status, r.text()
            finally:
                api_dispose(r)                  # -157
        except Exception as e:
            res = self.page.evaluate(FETCH_JS, url)      # запасной путь — как это делает сам сайт
            status, text = res['status'], res['text']
            if status != 200:
                raise RuntimeError(f'нет ответа ({str(e).splitlines()[0][:80]}; {text[:80]})')
        if status != 200:
            raise RuntimeError(f'ответ {status} с {url.split("/events")[0]}: {text[:80]}')
        return json.loads(text)

    def merge(self, j):
        for sp in (j.get('sports') or []):
            if isinstance(sp, dict) and 'id' in sp:
                self.sports[sp['id']] = sp
        now = time.time()
        for e in (j.get('events') or []):
            if isinstance(e, dict) and 'id' in e:
                self.events[e['id']] = dict(self.events.get(e['id'], {}), **e)
        for c in (j.get('customFactors') or []):
            if not isinstance(c, dict) or 'e' not in c:
                continue
            d = self.factors.setdefault(c['e'], {})
            moved = False
            for f in (c.get('factors') or []):
                if isinstance(f, dict) and 'f' in f:
                    if (d.get(f['f']) or {}).get('v') != f.get('v'):
                        moved = True
                    d[f['f']] = f
            if moved or c['e'] not in self.touched:
                self.touched[c['e']] = now          # -175: время ИЗМЕНЕНИЯ цены (полная линия раз в 15 мин его не сбивает)
        for b in (j.get('eventBlocks') or []):
            if isinstance(b, dict) and b.get('eventId') in self.events:
                self.events[b['eventId']]['_blocked'] = b.get('state') == 'blocked'
        for m in (j.get('eventMiscs') or []):
            if isinstance(m, dict) and 'id' in m:
                self.miscs[m['id']] = dict(self.miscs.get(m['id'], {}), **m)
        # -128: табло идущего матча (то же, что сайт показывает над росписью: счёт таймов, «угловые», «желтые карты»)
        for x in (j.get('liveEventInfos') or []):
            if isinstance(x, dict) and 'eventId' in x:
                self.lei[x['eventId']] = dict(self.lei.get(x['eventId'], {}), **x)
        if j.get('packetVersion'):
            self.version = j['packetVersion']
        kids = {}
        for e in self.events.values():
            if e.get('parentId') and e.get('name') in FB_PARTS and not e.get('_blocked'):
                root = e['parentId']
                # -115: «1-й тайм угловые» — подсобытие «угловых» (level 3), а не самого матча — относим к матчу
                pe = self.events.get(root)
                if pe and pe.get('parentId') and (pe.get('level') or 1) > 1:
                    root = pe['parentId']
                kids.setdefault(root, []).append((e['id'], FB_PARTS[e['name']]))
        self.kids = kids

    def en_names_fetch(self):
        """-178: та же линия по-английски → {id события: (хозяева, гости)} для событий, которые уже есть в линии"""
        j = self.fetch(f"/events/list?lang=en&version=0&scopeMarket={self.book['scope']}")
        out = {}
        for e in (j.get('events') or []):
            if isinstance(e, dict) and e.get('id') in self.events and e.get('team1') and e.get('team2'):
                out[e['id']] = (e['team1'], e['team2'])
        return out

    def event_detail(self, eid):
        """-128: тот же запрос, которым страница матча на сайте PARI получает табло матча (разведка -127, отчёт 25.11
        22:03: events/event?eventId=… → liveEventInfos.subscores с «угловые» Score.Corners). Возвращает угловые (c1, c2)
        или None и названия всего, что есть на табло (для отчёта: есть ли угловые у матчей без подсобытия «угловые»)."""
        j = self.fetch(f"/events/event?lang=ru&version=0&eventId={eid}&scopeMarket={self.book['scope']}")
        info = next((x for x in (j.get('liveEventInfos') or []) if isinstance(x, dict) and x.get('eventId') == eid), None)
        cor = lei_corners(info)
        if cor is None:                        # в ответе есть подсобытие «угловые» со своим счётом
            kid = next((e.get('id') for e in (j.get('events') or []) if isinstance(e, dict)
                        and e.get('parentId') == eid and e.get('name') == 'угловые'), None)
            m = next((x for x in (j.get('eventMiscs') or []) if isinstance(x, dict) and x.get('id') == kid), None)
            if kid and m and isinstance(m.get('score1'), int) and isinstance(m.get('score2'), int):
                cor = (m['score1'], m['score2'])
        kinds = [str(x.get('kindName') or x.get('kindId')) for x in ((info or {}).get('subscores') or [])
                 if isinstance(x, dict)]
        return cor, kinds, info is not None

    def load_geo(self):
        """страны турниров (для ссылки на страницу матча): geoCategoryId → routeAlias"""
        if getattr(self, 'geo', None) or time.time() - getattr(self, 'geo_try', 0) < 1800:
            return
        self.geo_try = time.time()
        try:
            j = self.fetch(f"/sportEvent/geoCategories?version=0&lang=ru&scopeMarket={self.book['scope']}")
            self.geo = {str(g.get('id')): g.get('routeAlias') for g in (j.get('geoCategories') or []) if g.get('routeAlias')}
        except Exception as e:
            log(f'{self.name}: страны турниров не получены ({str(e).splitlines()[0][:80]}) — ссылки будут на odds.ru')

    def event_url(self, ev):
        sp = self.sports.get(ev.get('sportId')) or {}
        alias = (getattr(self, 'geo', None) or {}).get(str(sp.get('geoCategoryId')))
        if not alias:
            return None
        return f"{self.book['site']}sports/football/country/{alias}/{ev['sportId']}/{ev['id']}"

    def poll(self):
        self.load_geo()
        sc = self.book['scope']
        if self.version is None or time.time() - self.last_full > 900:
            j = self.fetch(f'/events/list?lang=ru&version=0&scopeMarket={sc}')
            n = len(j.get('events') or [])
            if n < 300:
                j2 = self.fetch(f'/events/list?lang=ru&scopeMarket={sc}')
                if len(j2.get('events') or []) > n:
                    j = j2
            self.events, self.factors, self.miscs, self.lei = {}, {}, {}, {}
            self.merge(j)
            self.last_full = time.time()
            log(f'{self.name}: полная линия — событий {len(self.events)}, футбол до матча: {len(self.football())}')
        else:
            self.merge(self.fetch(f'/events/list?lang=ru&version={self.version}&scopeMarket={sc}'))
        self.last_poll = time.time()
        self.last_ok = time.time()
        self.fails = 0

    def is_football(self, sport_id):
        s, hops = self.sports.get(sport_id), 0
        while s and hops < 6:
            if s.get('id') == 1 or s.get('parentId') == 1:
                return True
            s = self.sports.get(s.get('parentId'))
            hops += 1
        return False

    def football(self):
        now = time.time()
        return [e for e in self.events.values()
                if e.get('level') == 1 and e.get('place') == 'line' and not e.get('_blocked')
                and e.get('startTime', 0) > now + 60 and self.is_football(e.get('sportId'))]

    @staticmethod
    def odds_one(fs, pre, out):
        v = [fs.get(k, {}).get('v') for k in F_1X2]
        if all(isinstance(x, (int, float)) and x > 1 for x in v):
            out[(pre + '1x2', None)] = v
        for fam, plist in (('total', F_TOTALS), ('ah', F_AH), ('tt1', F_TT1), ('tt2', F_TT2)):
            for a, b in plist:
                fa, fb = fs.get(a), fs.get(b)
                if not (fa and fb and isinstance(fa.get('v'), (int, float)) and isinstance(fb.get('v'), (int, float))):
                    continue
                if fa['v'] <= 1 or fb['v'] <= 1:
                    continue
                try:
                    ln = fa.get('p', 0) / 100
                except TypeError:
                    continue
                out[(pre + fam, ln)] = [fa['v'], fb['v']]

    def odds_of(self, eid):
        out = {}
        self.odds_one(self.factors.get(eid, {}), '', out)
        for cid, pre in getattr(self, 'kids', {}).get(eid, []):
            self.odds_one(self.factors.get(cid, {}), pre, out)
        return out

    def match_to_oddsru(self, ev, matches):
        eid = ev['id']
        self.ev_seen = getattr(self, 'ev_seen', {})
        self.ev_seen[eid] = time.time()                 # -170: событие ещё есть у конторы (для claim_match)
        if eid in self.match_map and (self.match_map[eid] or time.time() - self.match_tried.get(eid, 0) < 600):
            return self.match_map[eid]
        best, best_s = None, 0
        for m in matches.values():
            if abs(m['start'] - ev.get('startTime', 0)) > 20 * 60:
                continue
            s1 = team_sim(ev.get('team1'), m.get('home'))
            s2 = team_sim(ev.get('team2'), m.get('away'))
            sc = (s1 + s2) / 2
            if min(s1, s2) >= 0.55 and sc > best_s:
                best, best_s = m['id'], sc
        res = self.claim_match(eid, best, best_s) if best_s >= 0.72 else None
        self.match_map[eid] = res
        self.match_tried[eid] = time.time()
        return res

    def claim_match(self, eid, mid, sc):
        """-170 (диагностика 08.12: два события PARI — иорданское и катарское — привязались к одному матчу odds.ru, 70 ставок
        с чужими ценами Pinnacle): матч odds.ru — только одному событию конторы, с лучшим сходством. Проигравшее событие
        отвязывается (его счёт лайва больше не пишется в этот матч), равное или худшее — не привязывается."""
        if not hasattr(self, 'claims'):
            self.claims, self.claim_sc = {}, {}
        old = self.claims.get(mid)
        if old is not None and old != eid and self.claim_alive(old, mid):
            if self.claim_sc.get(old, 0) >= sc:
                self.claim_lost = getattr(self, 'claim_lost', 0) + 1
                return None
            self.match_map[old] = None                 # отвязать проигравшее событие
            self.match_tried[old] = time.time()
            self.claim_lost = getattr(self, 'claim_lost', 0) + 1
        elif old is not None and old != eid and self.match_map.get(old) == mid:
            self.match_map[old] = None                 # -175: прежнее событие пропало из выдачи — тоже отвязать: вернётся —
            self.match_tried[old] = time.time()        # сопоставится заново и отберёт матч, только если сходство лучше
        self.claims[mid], self.claim_sc[eid] = eid, sc
        return mid

    def claim_alive(self, old, mid):
        """событие old держит матч mid: оно к нему привязано и контора показывала его последние 10 мин
        (событие заменили новым — матч переходит к новому, даже если сходство названий хуже)"""
        return self.match_map.get(old) == mid and time.time() - getattr(self, 'ev_seen', {}).get(old, 0) < 600


SOFA_API = 'https://www.sofascore.com/api/v1'
# -168 (отчёт 06.12 07:48: круг программы дважды стоял >5 мин, оба раза — в ожидании браузера, пока у владельца подвисала связь):
# у запроса изнутри страницы нет своего предела времени — подвисшее соединение держало всю программу. Теперь каждый такой
# запрос обрывается через FETCH_TIMEOUT_MS (и ожидание ответа, и чтение тела) и возвращается как неудачный.
FETCH_TIMEOUT_MS = 40000
PAGE_FETCH_JS = """async (u) => { const c = new AbortController(); const tm = setTimeout(() => c.abort(), %d);
    try { const r = await fetch(u, {credentials: 'include', signal: c.signal});
    return {s: r.status, t: await r.text()} } catch (e) { return {s: 0, t: c.signal.aborted ? 'нет ответа за %d с' : String(e)} }
    finally { clearTimeout(tm) } }""" % (FETCH_TIMEOUT_MS, FETCH_TIMEOUT_MS // 1000)


# -159 (шаг 2 облегчения): не грузить на сайтах шрифты, видео/звук, рекламу и счётчики. Отсекается по образцу адреса:
# браузер сам решает, какой запрос отдать программе, остальные идут без задержки (проверено: обычный запрос 7 мс, пока
# Python занят). Картинки выключены раньше (BROWSER_ARGS). Стили — только у FotMob и Sofascore: их страницы и так не рисуются,
# данные программа берёт своими запросами. Сайты контор (их проверки и куки) и капча не трогаются.
BLOCK_JUNK = True
GC_EVERY = 300                     # -160: раз в 5 мин вкладки программы убирают мусор в памяти
RENAV_EVERY = 1800                 # -161: раз в 30 мин облегчённая вкладка заходит на свою страницу заново
RENAV_SITE_EVERY = 3600            # -161: страница-сайт (FotMob) — раз в час
JUNK_FONT = r'\.(woff2?|ttf|otf|eot)(\?|#|$)'
JUNK_MEDIA = r'\.(mp4|webm|m3u8|mp3|ogg|wav)(\?|#|$)'
JUNK_AD = (r'^https?://[^/?#]*(doubleclick|googlesyndication|google-analytics|googletagmanager|googletagservices|'
           r'adservice\.google|amazon-adsystem|criteo|taboola|outbrain|mc\.yandex|an\.yandex|top-fwz|scorecardresearch|'
           r'hotjar|onesignal|adnxs|rubiconproject|pubmatic|openx|casalemedia|teads|smartadserver|quantserve|chartbeat|'
           r'clarity\.ms|adform|adfox|betweendigital|admixer|sentry|bidswitch|adriver|top\.mail\.ru|tns-counter|cxense|'
           r'permutive|moatads|everesttech|seedtag|connect\.facebook|facebook\.net|tiktok)[^/?#]*')
# образец без именованных групп: его проверяет сам браузер (синтаксис JS), а не программа
JUNK_RE = re.compile('|'.join((JUNK_FONT, JUNK_MEDIA, JUNK_AD)), re.I)
CSS_RE = re.compile(r'\.css(\?|#|$)', re.I)


def lighten_page(page, name, css=False):
    """-159: отсечь на странице лишнее (JUNK_RE, у FotMob/Sofascore — и стили); счётчик отсечённого — в status.blocked"""
    if not BLOCK_JUNK or page is None:
        return

    def kind_of(u):
        if re.search(JUNK_FONT, u, re.I):
            return 'шрифт'
        if re.search(JUNK_MEDIA, u, re.I):
            return 'видео/звук'
        return 'реклама/счётчик' if re.search(JUNK_AD, u, re.I) else 'стиль'

    def handler(route):
        try:
            k = kind_of(route.request.url)
            with STATE.lock:
                b = STATE.status.setdefault('blocked', {}).setdefault(name, {})
                b[k] = b.get(k, 0) + 1
        except Exception:
            pass
        try:
            route.abort()
        except Exception:
            pass
    try:
        page.route(JUNK_RE, handler)
        if css:
            page.route(CSS_RE, handler)
    except Exception as e:
        log(f'{name}: отсечение лишнего не включилось ({str(e).splitlines()[0][:80]})')


def api_dispose(r):
    """-157 (отчёт 03.12 19:37, снимок владельца: Node.js — 2.36 ГБ, Python — 690 МБ после суток работы): ответ запроса
    context.request (PARI раз в несколько секунд) держит тело в памяти браузера до закрытия страницы, если его не освободить
    (справка Playwright: APIResponse.dispose). Освобождаем сразу после чтения."""
    try:
        r.dispose()
    except Exception:
        pass


def park_page(page, name):
    """-153 (владелец 02.12: «всё время открываются вкладки Google Chrome… требуют пиздец как много ресурсов… ноутбук не
    вывозит»): страница сайта нужна программе только ради его адреса и кук — данные она берёт своими запросами. Сам сайт
    (odds.ru, pari.ru, olimp.bet, fotmob.com) в скрытой вкладке всё время работает: скрипты, лайв, перерисовка. После входа
    вкладка переходит на robots.txt того же сайта — маленький текстовый файл без скриптов; адрес и куки те же, запросы
    программы идут как раньше. Не вышло (нет файла, проверка сайта, другой адрес) — страница возвращается на сайт.
    Если после этого запросы перестанут проходить — `unpark` вернёт сайт и больше эту страницу не паркует."""
    if not PARK or page is None:
        return False
    back = page.url or ''
    m = re.match(r'(https?://[^/?#]+)', back)
    if not m:
        return False
    origin, why = m.group(1), ''
    try:
        r = page.goto(origin + '/robots.txt', wait_until='domcontentloaded', timeout=20000)
        ct = (r.headers.get('content-type') or '') if r is not None else ''
        ok = r is not None and r.status == 200 and 'text/plain' in ct and (page.url or '').startswith(origin)
        if not ok:
            why = f"ответ {r.status if r is not None else '—'} {ct[:30]} {(page.url or '')[:60]}"
    except Exception as e:
        ok, why = False, str(e).splitlines()[0][:120]
    if not ok:
        try:
            page.goto(back, wait_until='domcontentloaded', timeout=60000)
        except Exception:
            pass
    with STATE.lock:
        STATE.status.setdefault('park', {})[name] = {'ok': ok, 'ts': now_str(), 'why': why, 'site': back[:100]}
    log(f'{name}: вкладка ' + ('облегчена (robots.txt сайта)' if ok else f'оставлена на сайте ({why})'))
    return ok


def hide_page(page, name):
    """-155: страница остаётся сайтом (его скрипты нужны программе), но не рисуется: display:none на всём документе —
    браузер не считает раскладку и не рисует элементы (у FotMob — 18 тыс.). Скрипты и запросы сайта работают как были."""
    if not HIDE_PAGES or page is None:
        return False
    try:
        page.add_style_tag(content='html{display:none!important}*{animation:none!important;transition:none!important}')
        with STATE.lock:
            STATE.status.setdefault('park', {})[name + ' (не рисуется)'] = {'ok': True, 'ts': now_str()}
        return True
    except Exception as e:
        log(f'{name}: не спрятал страницу ({str(e).splitlines()[0][:80]})')
        return False


def unpark(obj, name, why=''):
    """-153: запросы с припаркованной страницы не проходят — вернуть сайт и больше не парковать (до перезапуска)"""
    obj.parked, obj.no_park = False, True
    try:
        obj.page.goto(obj.park_back, wait_until='domcontentloaded', timeout=60000)
        obj.page.wait_for_timeout(4000)
    except Exception:
        pass
    with STATE.lock:
        STATE.status.setdefault('park', {})[name] = {'ok': False, 'ts': now_str(), 'why': 'вернул сайт: ' + why[:100],
                                                     'site': (obj.park_back or '')[:100]}
    log(f'{name}: с облегчённой вкладки данные не идут — вернул сайт')


def park_feed(obj, name):
    """-153: припарковать страницу источника (если не запрещено после неудачи)"""
    if getattr(obj, 'no_park', False) or getattr(obj, 'page', None) is None:
        obj.parked = False
        return False
    try:
        obj.park_back = obj.page.url
        obj.parked = park_page(obj.page, name)
    except Exception as e:                      # облегчение — не повод останавливать источник
        obj.parked = False
        log(f'{name}: вкладку не облегчил ({str(e).splitlines()[0][:100]})')
    return obj.parked


# -165 (отчёт 06.12 00:33): FotMob отказывает программе 401, потому что его сайт подписывает свои запросы (заголовок x-mas),
# а запросы программы идут без подписи — переоткрытие страницы (-164) этого не лечит, а каждое открытие держит цикл
# программы до минуты (прямые цены всех контор на это время «устаревают»). Выключено; учёт ответов (ext_http) остаётся.
FM_REOPEN = False


def bk_final_ok(s1, s2, comment, rh, ra):
    """-164: «(1-1 0-0) ИТОГ» — ровно два тайма, их сумма = счёт лайва = итог odds.ru → это итог основного времени"""
    m = re.match(r'\s*\((\d+)-(\d+) (\d+)-(\d+)\)\s*ИТОГ\s*$', comment or '')
    if not m or None in (s1, s2, rh, ra):
        return False
    a, b, c, d = map(int, m.groups())
    return a + c == s1 == rh and b + d == s2 == ra


EXT_FAIL_CODES = (0, 401, 403, 429)    # -169: сайт не пускает / не ответил (404 — ответил: такого нет)
EXT_FAIL_STREAK = 5
EXT_PAUSE_SEC = 600
SOFA_LINK_BUDGET = 20                   # -169: поиск ссылок занимает круг не дольше ~20 с за проход


class ExtStats:
    """Sofascore, затем FotMob (разведка 21.11: оба открываются у владельца, запросы — изнутри страницы сайта):
    счёт основного времени (без доп. времени), первого тайма и угловые сыгранного матча."""

    def __init__(self):
        self.pages = {}
        self.page_try = {}
        self.fm_days = {}           # дата -> (когда получено, матчи FotMob)
        self.fail_streak, self.pause_until, self.pauses = {}, {}, {}      # -169
        self.last_error = ''

    def page(self, browser, key, url):
        if getattr(self, 'blocked', {}).get(key, 0) > time.time():
            return None
        p = self.pages.get(key)
        if p is not None or browser is None:
            return p
        if time.time() - self.page_try.get(key, 0) < 1800:
            return None
        self.page_try[key] = time.time()
        try:
            p = browser.new_page(locale='ru-RU')
            lighten_page(p, key, css=True)          # -159: страница статистики не рисуется — стили не нужны
            self.watch_api(p, key)                  # -164: какие запросы данных делает сам сайт
            p.goto(url, wait_until='domcontentloaded', timeout=60000)
            p.wait_for_timeout(4000)
            self.pages[key] = p
            if key not in getattr(self, 'no_park', set()):          # -153: облегчить вкладку
                if park_page(p, key):
                    self.parked = getattr(self, 'parked', set()) | {key}
            if key not in getattr(self, 'parked', set()):
                hide_page(p, key)                   # -155: сайт остался (FotMob: 401 с robots.txt) — хотя бы не рисовать
            return p
        except Exception as e:
            self.last_error = f'{key}: {str(e).splitlines()[0][:100]}'
            log(f'статистика матчей: {key} не открылся — попробую через 30 мин')
            try:
                p.close()
            except Exception:
                pass
            return None

    def watch_api(self, p, key):
        """-164 (отчёт 05.12 23:31: FotMob отдаёт программе итоги только первые часы после запуска; с 01.12 по 05.12 —
        ни одного): запросы данных, которые делает САМ сайт (адрес, код ответа, имена заголовков запроса, начало ответа) —
        первые 40 после открытия → site_api в отчёте. По ним видно, каким запросом сайт сейчас берёт матчи дня."""
        if not hasattr(self, 'site_api'):
            self.site_api = {}
        rec = self.site_api[key] = []

        def on_resp(r):
            try:
                if len(rec) >= 40 or '/api/' not in r.url or r.request.resource_type not in ('xhr', 'fetch'):
                    return
                try:
                    head = r.text()[:300]
                except Exception:
                    head = ''
                rec.append({'ts': now_str(), 'url': r.url[:300], 'status': r.status,
                            'req_headers': sorted(k for k in (r.request.headers or {}) if not k.startswith(':'))[:30],
                            'head': head})
            except Exception:
                pass
        try:
            p.on('response', on_resp)
        except Exception:
            pass

    def note_http(self, key, url, status, text):
        """-164: ответы сайтов статистики по видам запроса (адрес без чисел и параметров) → ext_http в отчёте; подряд
        неудачи FotMob → страница открывается заново (fm_reopen)"""
        ep = key + ' ' + re.sub(r'\d+', 'N', url.split('?')[0].split('.com', 1)[-1])
        if not hasattr(self, 'http'):
            self.http = {}
        h = self.http.setdefault(ep, {'n': 0, 'codes': {}})
        h['n'] += 1
        ok = status == 200 and str(text).lstrip()[:1] in ('{', '[')
        code = str(status) if ok or status != 200 else '200 не JSON'
        h['codes'][code] = h['codes'].get(code, 0) + 1
        if ok:
            h['last_ok'] = now_str()
        else:
            h['last_bad'] = {'ts': now_str(), 'status': status, 'url': url[:200], 'head': str(text)[:300]}
        return ok

    def get(self, key, url):
        if key not in self.pages:                   # -164: страницы нет (не открылась) — без ошибки KeyError
            return None
        # -169 (отчёт 06.12 08:11: круг стоял >5 мин в sofa_link_step → fm_list): FotMob отказывает программе на каждый
        # запрос (401/403), а неудачный день не запоминается — каждый ненайденный матч (до 300) снова спрашивал 3 дня, сотни
        # запросов за проход. Теперь EXT_FAIL_STREAK отказов подряд — сайт не спрашивается EXT_PAUSE_SEC, потом одна проба.
        if time.time() < self.pause_until.get(key, 0):
            return None
        try:
            r = self.pages[key].evaluate(PAGE_FETCH_JS, url)
        except Exception as e:
            self.last_error = f'{key}: {str(e).splitlines()[0][:100]}'
            try:                               # -154: сломанную страницу закрыть (раньше оставалась открытой навсегда —
                self.pages.pop(key).close()    # каждые 30 мин +1 вкладка сайта в браузере программы)
            except Exception:
                pass
            return None
        ok = self.note_http(key, url, r.get('s'), r.get('t') or '')
        if r.get('s') in EXT_FAIL_CODES or (isinstance(r.get('s'), int) and r.get('s') >= 500):
            self.fail_streak[key] = self.fail_streak.get(key, 0) + 1
            if self.fail_streak[key] >= EXT_FAIL_STREAK:
                self.pause_until[key] = time.time() + EXT_PAUSE_SEC
                self.pauses[key] = self.pauses.get(key, 0) + 1
                self.http.setdefault(key + ' пауза', {})['last'] = {
                    'ts': now_str(), 'streak': self.fail_streak[key], 'status': r.get('s'), 'n': self.pauses[key]}
        else:
            self.fail_streak[key] = 0
        if FM_REOPEN and key == 'fotmob' and key not in getattr(self, 'parked', set()):
            self.fm_reopen(ok, r)
        if key in getattr(self, 'parked', set()) and r.get('s') in (0, 401, 403):
            # -153: с облегчённой вкладки запрос не прошёл — сайт откроется заново как раньше и больше не паркуется
            self.parked.discard(key)
            self.no_park = getattr(self, 'no_park', set()) | {key}
            try:
                self.pages.pop(key).close()
            except Exception:
                pass
            self.page_try[key] = 0
            with STATE.lock:
                STATE.status.setdefault('park', {})[key] = {'ok': False, 'ts': now_str(),
                                                            'why': f"вернул сайт: ответ {r.get('s')}"}
            return None
        if r.get('s') == 403 and 'challenge' in str(r.get('t')):
            # 22.11 у владельца: Sofascore отвечает программе «403 challenge» (проверка «вы не робот») — 30 мин не дёргать
            self.blocked = dict(getattr(self, 'blocked', {}), **{key: time.time() + 1800})
            self.last_http = f'{key} не пускает программу (проверка «вы не робот») — пока ищем на FotMob'
            return None
        if r.get('s') != 200:
            self.last_http = f"{url.split('?')[0][-60:]} → ответ {r.get('s')}: {str(r.get('t'))[:80]}"
            return None
        try:
            return json.loads(r['t'])
        except ValueError:
            self.last_http = f"{url.split('?')[0][-60:]} → не JSON: {str(r.get('t'))[:80]}"
            return None

    def fm_reopen(self, ok, r):
        """-164: страница FotMob работает первые часы после открытия, потом его запросы данных перестают проходить
        (отчёт 05.12 23:31: итоги FotMob 01.12–05.12 — ноль, после перезапусков — снова идут). 8 неудач подряд —
        закрыть страницу и открыть заново, как при запуске (не чаще раза в 10 мин; сайт показал проверку «вы не робот» —
        не трогать 30 мин, как Sofascore)"""
        if ok:
            self.fm_bad = 0
            return
        self.fm_bad = getattr(self, 'fm_bad', 0) + 1
        if self.fm_bad < 8:
            return
        self.fm_bad = 0
        now = time.time()
        rs = getattr(self, 'fm_reopens', [])
        if rs and now - rs[-1]['t'] < 600:
            return
        t = str(r.get('t') or '')
        try:
            body = self.pages['fotmob'].evaluate('() => (document.title || \'\') + \' \' + (document.body ? document.body.innerText.slice(0, 300) : \'\')')
        except Exception:
            body = ''
        chal = bool(re.search(r'not a robot|verify you are human|just a moment|не робот|captcha', t + ' ' + body, re.I))
        self.fm_reopens = (rs + [{'t': now, 'ts': now_str(), 'status': r.get('s'), 'head': t[:200], 'page': body[:200],
                                  'challenge': chal}])[-20:]
        try:
            self.pages.pop('fotmob').close()
        except Exception:
            pass
        self.fm_days = {}
        if chal:
            self.blocked = dict(getattr(self, 'blocked', {}), fotmob=now + 1800)
            log('FotMob показал проверку «вы не робот» — 30 мин не спрашиваю')
        else:
            self.page_try['fotmob'] = 0            # открыть заново при следующем запросе
            log(f"FotMob: 8 запросов подряд без данных (ответ {r.get('s')}) — открываю страницу заново")

    @staticmethod
    def pair(h, a, home_en, away_en):
        """True — та же ориентация, False — хозяева и гости наоборот, None — не тот матч"""
        if min(en_sim(home_en, h), en_sim(away_en, a)) >= 0.6:
            return True
        if min(en_sim(home_en, a), en_sim(away_en, h)) >= 0.6:
            return False
        return None

    def find_sofa(self, home_en, away_en, start_ts):
        """матч на Sofascore по английским названиям и времени ±20 мин → (событие, та же ориентация) или (None, None)"""
        q_home, q_away = home_en.replace('-', ' '), away_en.replace('-', ' ')
        log_ = {'home': home_en, 'away': away_en, 'start': start_ts, 'tries': []}
        if not hasattr(self, 'sofa_log'):
            self.sofa_log = []
        self.sofa_log = (self.sofa_log + [log_])[-40:]
        for q in (f'{q_home} {q_away}', q_home, q_away):
            self.last_http = ''
            j = self.get('sofascore', f'{SOFA_API}/search/events?q={urllib.parse.quote(q)}&page=0')
            res = (j or {}).get('results') or []
            near = sorted(((abs((r.get('entity') or {}).get('startTimestamp', 0) - start_ts),
                            (r.get('entity') or {}).get('name', '')) for r in res))[:3]
            log_['tries'].append({'q': q, 'ok': j is not None, 'http': self.last_http, 'n': len(res),
                                  'nearest': [(round(dt / 60), nm) for dt, nm in near]})
            for r in res:
                e = r.get('entity') or {}
                if abs((e.get('startTimestamp') or 0) - start_ts) > 20 * 60:
                    continue
                same = self.pair((e.get('homeTeam') or {}).get('name', ''), (e.get('awayTeam') or {}).get('name', ''),
                                 home_en, away_en)
                if same is not None:
                    log_['found'] = e.get('name')
                    return e, same
        return None, None

    def sofa_page(self, browser, home_en, away_en, start_ts):
        """адрес страницы матча на Sofascore (формат проверен разведкой 21.11: /ru/football/match/<slug>/<customId>)"""
        if self.page(browser, 'sofascore', 'https://www.sofascore.com/ru/football') is None:
            return None
        e, _ = self.find_sofa(home_en, away_en, start_ts)
        if not e or not e.get('slug') or not e.get('customId'):
            return ''
        return f"https://www.sofascore.com/ru/football/match/{e['slug']}/{e['customId']}"

    def sofa(self, home_en, away_en, start_ts):
        q_home, q_away = home_en.replace('-', ' '), away_en.replace('-', ' ')
        ev, same = None, None
        for q in (f'{q_home} {q_away}', q_home, q_away):
            j = self.get('sofascore', f'{SOFA_API}/search/events?q={urllib.parse.quote(q)}&page=0') or {}
            for r in j.get('results') or []:
                e = r.get('entity') or {}
                if abs((e.get('startTimestamp') or 0) - start_ts) > 20 * 60:
                    continue
                same = self.pair((e.get('homeTeam') or {}).get('name', ''), (e.get('awayTeam') or {}).get('name', ''),
                                 home_en, away_en)
                if same is not None:
                    ev = e
                    break
            if ev:
                break
        if not ev:
            return None
        d = {'src': 'sofascore', 'ext_id': str(ev['id'])}
        j = (self.get('sofascore', f"{SOFA_API}/event/{ev['id']}") or {}).get('event') or {}
        if (j.get('status') or {}).get('type') != 'finished':
            return dict(d, finished=False)
        hs, as_ = j.get('homeScore') or {}, j.get('awayScore') or {}
        d.update(finished=True, ft=(hs.get('normaltime'), as_.get('normaltime')),
                 ht=(hs.get('period1'), as_.get('period1')))
        st = self.get('sofascore', f"{SOFA_API}/event/{ev['id']}/statistics") or {}
        for per in st.get('statistics') or []:
            if per.get('period') != 'ALL':
                continue
            for g in per.get('groups') or []:
                for it in g.get('statisticsItems') or []:
                    if it.get('key') == 'cornerKicks' or it.get('name') == 'Corner kicks':
                        d['c'] = (it.get('homeValue'), it.get('awayValue'))
        if not same:
            d = {k: (v[1], v[0]) if isinstance(v, tuple) else v for k, v in d.items()}
        return d

    def fm_list(self, start_ts):
        """матчи FotMob за день начала (и соседние сутки — сайт считает день по своему часовому поясу); кэш 30 мин"""
        out = []
        for dd in (-1, 0, 1):
            day = (datetime.datetime.fromtimestamp(start_ts, MSK) + datetime.timedelta(days=dd)).strftime('%Y%m%d')
            got = self.fm_days.get(day)
            if not got or time.time() - got[0] > 1800:
                j = self.get('fotmob', f'https://www.fotmob.com/api/data/matches?date={day}')
                if j is None:
                    continue                    # не ответил — не запоминать пустой день
                got = (time.time(), [m for lg in j.get('leagues') or [] for m in lg.get('matches') or []])
                self.fm_days[day] = got
            out += got[1]
        return out

    def find_fotmob(self, home_en, away_en, start_ts):
        """матч FotMob по времени ±20 мин и названиям (полное и короткое). С -56: если обе команды не сошлись на 0.6,
        достаточно одной почти точно (≥0.9) — при условии, что в это время такой матч ровно один (команда не играет
        два матча сразу). Промахи с ближайшими по времени матчами — в fm_miss (отчёт для разработки)."""
        def sim(name, x):
            return max(en_sim(name, x.get('name') or ''), en_sim(name, x.get('shortName') or '') if x.get('shortName') else 0)
        best, loose, near = None, [], []
        for x in self.fm_list(start_ts):
            dt = abs((x.get('timeTS') or 0) / 1000 - start_ts)
            if dt > 20 * 60:
                continue
            h, a = x.get('home') or {}, x.get('away') or {}
            near.append((round(dt / 60), h.get('name'), a.get('name')))
            for same, s1, s2 in ((True, sim(home_en, h), sim(away_en, a)), (False, sim(home_en, a), sim(away_en, h))):
                if min(s1, s2) >= 0.6:
                    if best is None or s1 + s2 > best[0]:
                        best = (s1 + s2, x, same)
                elif max(s1, s2) >= 0.9:
                    loose.append((x, same))
        if best:
            return best[1], best[2]
        if len({x.get('id') for x, _ in loose}) == 1:
            return loose[0]
        if not hasattr(self, 'fm_miss'):
            self.fm_miss = []
        self.fm_miss = ([m for m in self.fm_miss if (m['home'], m['away']) != (home_en, away_en)]
                        + [{'home': home_en, 'away': away_en, 'start': start_ts, 'near': sorted(near)[:5]}])[-40:]
        return None, None

    def stats_page(self, browser, home_en, away_en, start_ts):
        """страница матча со статистикой: FotMob (весь день одним запросом; /match/<id> — проверено разведкой 21.11:
        владение, удары, удары в створ…), иначе Sofascore. None — ни один сайт не открылся, '' — матч не нашёлся."""
        opened = False
        if self.page(browser, 'fotmob', 'https://www.fotmob.com/') is not None:
            opened = True
            m, _ = self.find_fotmob(home_en, away_en, start_ts)
            if m and m.get('id'):
                return f"https://www.fotmob.com/match/{m['id']}"
        if self.page(browser, 'sofascore', 'https://www.sofascore.com/ru/football') is not None:
            opened = True
            e, _ = self.find_sofa(home_en, away_en, start_ts)
            if e and e.get('slug') and e.get('customId'):
                return f"https://www.sofascore.com/ru/football/match/{e['slug']}/{e['customId']}"
        return '' if opened else None

    def fotmob(self, home_en, away_en, start_ts, fid=None):
        # -121: был первый попавшийся матч ±20 мин с похожими названиями (24.11 Аль-Сиб — Аль-Шорта: взят чужой матч
        # «Al … — Al …» 1:5). Теперь — матч из найденной ссылки (fid), иначе лучший по сходству (find_fotmob)
        m, same = None, None
        if fid:
            for x in self.fm_list(start_ts):
                if str(x.get('id')) == str(fid):
                    m = x
                    h, a = (x.get('home') or {}), (x.get('away') or {})
                    same = self.pair(h.get('name', ''), a.get('name', ''), home_en, away_en)
                    if same is None:
                        same = self.pair(h.get('shortName') or '', a.get('shortName') or '', home_en, away_en)
                    break
            if m is not None and same is None:
                m = None
        if m is None:
            m, same = self.find_fotmob(home_en, away_en, start_ts)
        if not m:
            return None
        d = {'src': 'fotmob', 'ext_id': str(m['id'])}
        # -64: статус в списке дня — из кэша (до 30 мин), 22.11 Пачука—Толука из-за этого ждала расчёта ~10 мин;
        # окончен ли матч — по свежим matchDetails
        j = self.get('fotmob', f"https://www.fotmob.com/api/data/matchDetails?matchId={m['id']}") or {}
        if not (((j.get('header') or {}).get('status') or {}).get('finished')
                or ((m.get('status') or {}).get('finished') and j)):
            return dict(d, finished=False)
        d['finished'] = True
        content = j.get('content') or {}
        for e in ((content.get('matchFacts') or {}).get('events') or {}).get('events') or []:
            if e.get('type') == 'Half' and e.get('halfStrShort') == 'HT':
                d['ht'] = (e.get('homeScore'), e.get('awayScore'))
            if e.get('type') == 'Half' and e.get('halfStrShort') == 'FT':
                d['ft'] = (e.get('homeScore'), e.get('awayScore'))     # конец основного времени
        # -111 (владелец 22.11: Абия Уорриорс — Эньимба, Нигерия: «матч окончен», «счёта матча нет ни в одном источнике»):
        # у мелких лиг на FotMob нет событий матча (Half HT/FT) — счёт основного времени берём из шапки, если матч окончен
        # в основное время: status.reason.shortKey 'fulltime_short' и не было доп. времени (формат проверен по записям 21.11)
        st = ((j.get('header') or {}).get('status') or {})
        if 'ft' not in d and (st.get('reason') or {}).get('shortKey') == 'fulltime_short' \
                and not ((st.get('halfs') or {}).get('firstExtraHalfStarted')):
            tm = (j.get('header') or {}).get('teams') or []
            if len(tm) == 2 and all(isinstance(t.get('score'), int) for t in tm):
                d['ft'] = (tm[0]['score'], tm[1]['score'])
        for g in (((content.get('stats') or {}).get('Periods') or {}).get('All') or {}).get('stats') or []:
            for it in g.get('stats') or []:
                if it.get('key') == 'corners' and isinstance(it.get('stats'), list) and len(it['stats']) == 2:
                    d['c'] = tuple(it['stats'])
        if not same:
            d = {k: (v[1], v[0]) if isinstance(v, tuple) else v for k, v in d.items()}
        return d

    def lookup(self, browser, home_en, away_en, start_ts, fid=None):
        """объединяет Sofascore и FotMob: недостающее у первого берётся у второго"""
        out = {}
        for key, url, fn in (('sofascore', 'https://www.sofascore.com/ru/football', self.sofa),
                             ('fotmob', 'https://www.fotmob.com/', self.fotmob)):
            if all(isinstance(out.get(k), tuple) and None not in out[k] for k in ('ft', 'ht', 'c')):
                break
            if self.page(browser, key, url) is None:
                continue
            d = fn(home_en, away_en, start_ts, fid) if key == 'fotmob' else fn(home_en, away_en, start_ts)
            if not d or not d.get('finished'):
                continue
            for k, v in d.items():
                if k in ('ft', 'ht', 'c'):
                    if isinstance(v, tuple) and None not in v and not (isinstance(out.get(k), tuple) and None not in out[k]):
                        out[k] = tuple(int(x) for x in v)
                elif k not in out:
                    out[k] = v
        return out

# ================================================================ Винлайн: разбор потока websocket (версия -42)
# Формат восстановлен по коду сайта и проверен на записанных кадрах разведки 21.11 (176 совпадений с DOM, 0 расхождений).
# Рынки с пометкой 'dom' сверены со страницей сайта, 'name' — только по названию из справочника;
# программа берёт ТОЛЬКО сверенные (verified_only=True): 1x2, тотал, фора, то же на 1-й тайм.

STEP_PACK = 20000          # пачка сообщений
STEP_GZIP = 0x8B1F         # 35615: первые байты 1f 8b — сообщение сжато gzip
STEP_PREMATCH = 3
STEP_LIVE = 4
STEP_MENU = 16
STEP_EVENT_FILL = 18       # ответ на 'event.plus' (по коду сайта; в записи не встречался)
STEP_EVENT_FILL_NEW = 1118
STEP_GET_DATE = 38
STEP_INITIALIZED = 51

STEP_NAMES = {
    3: 'GET_PREMATCH', 4: 'LIVE', 7: 'LIVE_OUTRIGHTS', 16: 'GET_MENU', 18: 'GET_EVENT_FILL',
    38: 'GET_DATE', 44: 'GET_BOUNUS_KOEF', 51: 'CLIENT_IS_INITIALIZED', 76: 'SPECIAL_EVENTS_PLUS',
    86: 'GET_SPECIAL_EVENTS_CASH', 94: 'PING', 110: 'GET_MULTIPLICATION', 1118: 'GET_EVENT_FILL_NEW',
    1180: 'TACTICAL_MARKETING', 1181: 'IGNORED_1181', 1348: 'CONTENT_VERSION',
    1399: 'INTERNATIONAL2025_COMMON_DATA', 2000: 'CUPIS_GATEWAY_CONFIG', 2001: 'CUPIS_2001',
    2002: 'CUPIS_2002', 20000: 'STEP_PACK',
}

# Сервер шлёт время как «московские часы, записанные как UTC» (в коде сайта TZ_OFFSET_MS = 108e5).
TZ_OFFSET = 10800

# Команды, которые сайт отправляет текстом сразу после открытия websocket (initCommands).
INIT_COMMANDS = ['lang', 'AA==', 'data', 'WINLINE', 'getdate']
KEEPALIVE_COMMAND = 'getdate'     # сайт шлёт его, если 5 с не было входящих; >40 с тишины — переподключение
WS_URL = 'wss://wss.winline.ru/data_ng?client=newsite&nb=true'


class WinlineDecodeError(Exception):
    pass


# ---------------------------------------------------------------- чтение байтов
class _R:
    __slots__ = ('b', 'p')

    def __init__(self, b, p=0):
        self.b = b
        self.p = p

    def left(self):
        return len(self.b) - self.p

    def u8(self):
        v = self.b[self.p]
        self.p += 1
        return v

    def u16(self):
        v = struct.unpack_from('<H', self.b, self.p)[0]
        self.p += 2
        return v

    def u32(self):
        v = struct.unpack_from('<I', self.b, self.p)[0]
        self.p += 4
        return v

    def i32(self):
        v = struct.unpack_from('<i', self.b, self.p)[0]
        self.p += 4
        return v

    def utf(self):
        n = self.u16()
        raw = self.b[self.p:self.p + n]
        if len(raw) < n:
            raise WinlineDecodeError('строка выходит за конец сообщения')
        self.p += n
        k = raw.find(b'\x1b')
        if k >= 0:
            raw = raw[:k]
        return raw.decode('utf-8', 'replace')

    def skip_block16(self):
        """Блок виджетов события (Re в коде сайта): [длина u16][TLV...] — нам не нужен."""
        n = self.u16()
        self.p += n


# ---------------------------------------------------------------- распаковка
def _gunzip(b):
    # сайт отрезает 10 байт заголовка gzip и распаковывает «сырой» deflate
    try:
        return zlib.decompressobj(-15).decompress(b[10:])
    except zlib.error:
        return gzip.decompress(b)


def unpack_messages(data):
    """bytes кадра -> список (шаг, данные_без_шага). Пачки и gzip раскрываются."""
    out = []
    _unpack(bytes(data), out, 0)
    return out


def _unpack(b, out, depth):
    if depth > 8 or len(b) < 2:
        if len(b) == 1:
            out.append((b[0], b''))
        return
    step = b[0] | (b[1] << 8)
    if step == STEP_GZIP:
        _unpack(_gunzip(b), out, depth + 1)
        return
    if step != STEP_PACK:
        out.append((step, b[2:]))
        return
    i = 2
    while i + 4 <= len(b):
        n = struct.unpack_from('<I', b, i)[0]
        _unpack(b[i + 4:i + 4 + n], out, depth + 1)
        i += 4 + n


# ---------------------------------------------------------------- коэффициенты
def _js_round2(x):
    return math.floor(x * 100 + 0.5) / 100        # Math.round(x*100)/100


def _js_num(x):
    """Как JS превращает число в строку: 2.5 -> '2.5', 3.0 -> '3'."""
    if x == int(x):
        return str(int(x))
    return repr(x)


def set_coeff(V, p, tip_id, is_live):
    """Порт setCoeff сайта: наценка p (обычно 1 — без изменений)."""
    V = list(V)
    if p == 1 or is_live == 1:
        return V
    V = [_js_round2(1 + (g - 1) * p) if g > 1 else g for g in V]
    if tip_id in (114, 115, 116, 117, 181) and len(V) >= 3 and all(V[:3]):
        g0, g1, g2 = V[0], V[1], V[2]
        s = 1 / g0 + 1 / g1 + 1 / g2
        V[0] = 1 / (s - 1 / g2) if g2 != 0 else 1
        V[1] = 1 / (s - 1 / g1) if g1 != 0 else 1
        V[2] = 1 / (s - 1 / g0) if g0 != 0 else 1
        V[:3] = [_js_round2(max(v, 1)) for v in V[:3]]
    out = []
    for g in V:
        if g > 0:
            if g >= 10:
                g = float(math.floor(g))
            elif g < 1.01:
                g = 1.0
        out.append(g)
    return out


# ---------------------------------------------------------------- шаг 16: справочник
def _parse_menu(p):
    r = _R(p)
    recs = []
    for _ in range(r.u32()):
        sid = r.i32()
        sort = r.i32()
        name = r.utf()
        strings = dict(zip(['NP', 'RT', 'FT', 'HT', 'P', 'OT', 'PEN', 'Z', 'W'],
                           [r.utf() for _ in range(9)]))
        recs.append({'kind': 'sport', 'id': sid, 'sort': sort, 'name': name, 'strings': strings})
    for _ in range(r.u32()):
        t = {'kind': 'tipline', 'id': r.u32(), 'sports': r.utf(), 'favorite': r.u32(),
             'count_v': r.u32(), 'src': r.u32(), 'name': r.utf()}
        t['outcomes'] = [r.utf() for _ in range(30)]
        recs.append(t)
    for _ in range(r.u32()):
        recs.append({'kind': 'tv', 'id': r.u32(), 'name': r.utf()})
    variables = {}
    for _ in range(r.u32()):
        k = r.u8()
        variables[k] = r.u32()
    recs.append({'kind': 'vars', 'vars': variables})
    return recs


# ---------------------------------------------------------------- шаг 3: прематч
def _pm_line(r, tip_src, ev_id, with_event):
    L = {'id': r.u32()}
    L['event_id'] = r.u32() if with_event else ev_id
    L['tip'] = r.u16()
    m1 = r.u16()
    m2 = r.u16()
    L['margin'] = m2 / 1e4          # клиент CUPIS берёт второе число (Xe.read)
    L['margin_raw'] = (m1, m2)
    src = tip_src.get(L['tip'])
    if src is None:
        raise WinlineDecodeError('нет типа рынка %d в справочнике (шаг 16 не получен?)' % L['tip'])
    fav = 0
    koef = ''
    if src in (3, 6):
        fav = r.u8()
        koef = _js_num(r.u16() / 100)
    elif src in (4, 7):
        koef = _js_num(r.u16() / 100)
    elif src in (51, 151):
        koef = '1'
    elif src == 61:
        fav = r.u8()
        koef = '1/' + _js_num(r.u16() / 100)
    elif src == 71:
        koef = '1/' + _js_num(r.u16() / 100)
    V = [r.u16() / 100, r.u16() / 100]
    if src in (2, 5, 51):
        V.append(r.u16() / 100)
    elif src == 9:
        V += [r.u16() / 100, r.u16() / 100]
    L['favorite'] = fav
    L['koef'] = koef
    L['V_raw'] = V
    L['V'] = set_coeff(V, L['margin'], L['tip'], 0)
    return L


def _pm_event(r, champ_id, update):
    e = {'id': r.u32(), 'id_radar': r.u32(), 'id_native': r.u32(), 'provider': r.u8(),
         'category': r.u8(), 'id_live': r.u8(), 'lines_availability': r.u8()}
    r.u8()
    r.u8()
    r.skip_block16()
    e['champ_id'] = r.u32() if update else champ_id
    t = r.u32()
    e['t_raw'] = t
    e['start_ts'] = _pm_ts(t)
    e['count_add_line'] = r.u8()
    e['is_od'] = r.u8()
    e['home'] = r.utf()
    e['away'] = r.utf()
    return e


def _pm_ts(t):
    # setDate(1e3*t + 29999 - TZ_OFFSET_MS), затем setSeconds(0): округление до минуты
    return ((t * 1000 + 29999 - TZ_OFFSET * 1000) // 60000) * 60


def _parse_prematch(p, tip_src):
    r = _R(p, 16)                      # 16 байт заголовка (в записи — нули)
    recs = []
    champ = None
    ev = None
    while r.left() > 0:
        s = r.u8()
        if s == 1:
            recs.append({'kind': 'pm_country', 'id': r.u32(), 'is_region': r.u32(), 'name': r.utf(),
                         'sort': r.u32(), 'continent': r.u8(), 'x': r.u16(), 'y': r.u16(),
                         'show_group': r.u8()})
        elif s == 2:
            c = {'kind': 'pm_champ', 'id': r.u32(), 'sport_id': r.u32(), 'country_id': r.u32(),
                 'name': r.utf(), 'sort': r.i32(), 'code': r.u32(), 'count_special': r.u32(),
                 'level': r.u8(), 'sort_level': r.u32(), 'sort_new_level': r.u32()}
            champ = c['id']
            recs.append(c)
        elif s == 3 or s == 34:
            e = _pm_event(r, champ, s == 34)
            e['kind'] = 'pm_event' if s == 3 else 'pm_event_update'
            ev = e['id']
            recs.append(e)
        elif s == 4 or s == 43:
            L = _pm_line(r, tip_src, ev, s == 43)
            L['kind'] = 'pm_line' if s == 4 else 'pm_line_update'
            recs.append(L)
        elif s == 31:
            eid = r.u32()
            t = r.u32()
            recs.append({'kind': 'pm_event_time', 'id': eid, 't_raw': t, 'start_ts': _pm_ts(t)})
        elif s == 32:
            recs.append({'kind': 'pm_event_delete', 'id': r.u32()})
        elif s == 33:
            recs.append({'kind': 'pm_event_add', 'id': r.u32(), 'count_add_line': r.u8(),
                         'is_od': r.u8()})
        elif s == 42:
            recs.append({'kind': 'pm_line_delete', 'id': r.u32()})
        else:
            raise WinlineDecodeError('прематч: неизвестный подшаг %d на %d/%d' % (s, r.p, len(p)))
    return recs


# ---------------------------------------------------------------- шаг 4: лайв
def _parse_live(p):
    r = _R(p, 0)
    n_ch, n_ev, n_ln = r.u32(), r.u32(), r.u32()      # заголовок: число турниров, событий, линий
    recs = [{'kind': 'live_header', 'champs': n_ch, 'events': n_ev, 'lines': n_ln}]
    while r.left() > 0:
        s = r.u8()
        if s == 2:
            recs.append({'kind': 'live_champ', 'id': r.u32(), 'sport_id': r.u32(), 'sort': r.i32(),
                         'country_id': r.u32(), 'code': r.u8(), 'name': r.utf(), 'level': r.u8(),
                         'sort_level': r.u32(), 'sort_new_level': r.u32()})
        elif s == 3 or s == 4:
            e = {'id': r.i32()}
            if s == 3:
                e.update(id_radar=r.u32(), id_native=r.u32(), provider=r.u8(), category=r.u8())
            r.skip_block16()
            e['is_od'] = r.u8()
            r.u8()
            e['duration'] = r.u8()
            e['state'] = r.i32()
            if e['state'] > 3:                         # > STATUSES.DELETE -> событие удалено
                recs.append({'kind': 'live_event_delete', 'id': e['id'], 'state': e['state']})
                continue
            if s == 3:
                e['champ_id'] = r.u32()
                e['home'] = r.utf()
                e['away'] = r.utf()
                t = r.u32()
                e['t_raw'] = t
                e['start_ts'] = t - TZ_OFFSET
            e['time'] = r.utf()
            e['cards'] = {'Y1': r.u8(), 'Y2': r.u8(), 'R1': r.u8(), 'R2': r.u8()}
            e['feed'] = r.u8()
            e['score'] = r.utf()
            e['set_scores'] = r.utf()
            e['add_info'] = r.utf()          # для футбола — угловые «3:3»
            e['line_count'] = r.u8()
            e['kind'] = 'live_event' if s == 3 else 'live_event_update'
            recs.append(e)
        elif s == 5:
            lid = r.u32()
            st = r.u8()
            if st == 5:                                # STATUSES.DELETE линии
                recs.append({'kind': 'live_line_delete', 'id': lid})
                continue
            L = {'kind': 'live_line', 'id': lid, 'state': st, 'event_id': r.u32()}
            n = r.u8()
            L['V'] = [r.u16() / 100 for _ in range(n)]
            L['tip'] = r.u16()
            L['koef'] = r.utf()
            L['favorite'] = r.u8()
            recs.append(L)
        elif s == 6:
            recs.append({'kind': 'live_count', 'event_id': r.u32(), 'n': r.u8()})
        else:
            raise WinlineDecodeError('лайв: неизвестный подшаг %d на %d/%d' % (s, r.p, len(p)))
    return recs


# ---------------------------------------------------------------- шаг 18/1118: роспись события
def _parse_event_fill(p, new_format):
    """По коду сайта (класс Le). В записанной разведке такого ответа нет — НЕ ПРОВЕРЕНО на данных."""
    r = _R(p)
    eid = r.u32()
    rec = {'kind': 'fill_event', 'event_id': eid}
    if new_format:
        rec['team_ids'] = (r.u32(), r.u32())
    recs = [rec]
    while r.left() > 0:
        L = {'kind': 'fill_line', 'event_id': eid, 'id': r.u32(), 'tip': r.u16()}
        r.u16()
        L['margin'] = r.u16() / 1e4
        L['favorite'] = r.u8()
        L['koef'] = r.utf()
        kol = r.u32()
        V = [r.u32() / 1e4 for _ in range(min(kol, 30))]
        L['V_raw'] = V
        L['V'] = set_coeff(V, L['margin'], L['tip'], 0)
        recs.append(L)
    return recs


# ---------------------------------------------------------------- общий вход
_DEFAULT_TIP_SRC = {}


def decode_frame(data, tip_src=None):
    """Двоичный кадр websocket (как пришёл, gzip) -> список записей (dict с полем 'kind' и 'step').

    tip_src — {id типа рынка: idTipEventSrc} из справочника (шаг 16). Нужен для разбора линий
    прематча (длина записи зависит от типа). Если не передан — берётся из последнего справочника,
    который проходил через decode_frame.
    """
    if isinstance(data, str):
        return [{'kind': 'text', 'step': None, 'text': data}]
    if tip_src is None:
        tip_src = _DEFAULT_TIP_SRC
    out = []
    for step, p in unpack_messages(data):
        if step == STEP_MENU:
            recs = _parse_menu(p)
            src = {t['id']: t['src'] for t in recs if t['kind'] == 'tipline'}
            tip_src.update(src)
            if tip_src is not _DEFAULT_TIP_SRC:
                _DEFAULT_TIP_SRC.update(src)
        elif step == STEP_PREMATCH:
            recs = _parse_prematch(p, tip_src)
        elif step == STEP_LIVE:
            recs = _parse_live(p)
        elif step in (STEP_EVENT_FILL, STEP_EVENT_FILL_NEW):
            recs = _parse_event_fill(p, step == STEP_EVENT_FILL_NEW)
        elif step == STEP_GET_DATE and len(p) >= 4:
            t = struct.unpack_from('<I', p, 0)[0]
            recs = [{'kind': 'server_date', 't_raw': t, 'ts': t - TZ_OFFSET}]
        elif step == STEP_INITIALIZED:
            recs = [{'kind': 'initialized'}]
        else:
            recs = [{'kind': 'other', 'name': STEP_NAMES.get(step, ''), 'size': len(p)}]
        for x in recs:
            x['step'] = step
        out.extend(recs)
    return out


# ---------------------------------------------------------------- рынки футбола
# tip -> (семейство, где линия, как читать исходы). Каждая строка подтверждена:
#   'dom'  — коэффициенты совпали со страницей (line.html / match.html);
#   'name' — только по названию рынка и исходов в справочнике сайта (шаг 16), с DOM не сверено.
# Линия: 'none' — без линии; 'a' — koef целиком; 'b' — вторая часть 'период/линия';
# '_fav' — фора: знак по байту favorite (1 — минус у хозяев, 2 — плюс у хозяев).
# Семейство с '{p}' — период из первой части koef: 1 -> 'h1_', 2 -> 'h2_'.
_O_1X2 = ['1', 'X', '2']
_O_AH = ['1', '2']
_O_TOT = ['Больше', 'Меньше']
_O_DC = ['1X', '12', 'X2']

WL_MARKETS = {
    490:  ('1x2', 'none', _O_1X2, 'dom'),          # Исход 1X2 (@NP@)
    2:    ('h1_1x2', 'none', _O_1X2, 'dom'),       # @1HT@ исход 1X2
    956:  ('h2_1x2', 'none', _O_1X2, 'dom'),       # @2HT@ исход 1X2
    939:  ('{p}1x2', 'p', _O_1X2, 'dom'),          # @[a]P@ исход 1X2 (a = номер тайма)
    1049: ('total', 'a', _O_TOT, 'dom'),           # Тотал [a] (@NP@)
    985:  ('h1_total', 'a', _O_TOT, 'dom'),        # @1HT@ тотал [a]
    960:  ('h2_total', 'a', _O_TOT, 'name'),       # @2HT@ тотал [a]
    933:  ('{p}total', 'b', _O_TOT, 'dom'),        # @[a]P@ тотал [b]
    1073: ('ah', 'a_fav', _O_AH, 'dom'),           # Фора [a] (@NP@)
    988:  ('h1_ah', 'a_fav', _O_AH, 'dom'),        # @1HT@ фора [a]
    958:  ('h2_ah', 'a_fav', _O_AH, 'name'),       # @2HT@ фора [a]
    932:  ('{p}ah', 'b_fav', _O_AH, 'dom'),        # @[a]P@ фора [b]
    1050: ('tt1', 'a', _O_TOT, 'name'),            # Тотал [a] (@NP@) @1
    1051: ('tt2', 'a', _O_TOT, 'name'),            # Тотал [a] (@NP@) @2
    986:  ('h1_tt1', 'a', _O_TOT, 'name'),         # @1HT@ тотал [a] @1
    987:  ('h1_tt2', 'a', _O_TOT, 'name'),         # @1HT@ тотал [a] @2
    961:  ('h2_tt1', 'a', _O_TOT, 'name'),
    962:  ('h2_tt2', 'a', _O_TOT, 'name'),
    947:  ('{p}tt1', 'b', _O_TOT, 'name'),         # @[a]P@ тотал [b] @1
    948:  ('{p}tt2', 'b', _O_TOT, 'name'),
    114:  ('dc', 'none', _O_DC, 'name'),           # Двойной шанс (@NP@)
    115:  ('h1_dc', 'none', _O_DC, 'name'),        # @1HT@ двойной шанс
    966:  ('h2_dc', 'none', _O_DC, 'name'),
    978:  ('{p}dc', 'p', _O_DC, 'name'),           # @[a]P@ двойной шанс
    80:   ('c_1x2', 'none', _O_1X2, 'name'),       # Исход 1X2 угловые (@NP@)
    1070: ('c_total', 'a', _O_TOT, 'name'),        # Тотал угловых [a] (@NP@)
    1071: ('c_tt1', 'a', _O_TOT, 'name'),          # Тотал угловых [a] (@NP@) @1
    1072: ('c_tt2', 'a', _O_TOT, 'name'),          # Тотал угловых [a] (@NP@) @2
    1079: ('c_ah', 'a_fav', _O_AH, 'name'),        # Фора угловых [a] (@NP@)
    81:   ('c_h1_1x2', 'none', _O_1X2, 'name'),    # @1P@ исход 1X2 угловые
    1006: ('c_h1_total', 'a', _O_TOT, 'name'),     # @1P@ тотал угловых [a]
    1007: ('c_h1_tt1', 'a', _O_TOT, 'name'),
    1008: ('c_h1_tt2', 'a', _O_TOT, 'name'),
    1010: ('c_h1_ah', 'a_fav', _O_AH, 'name'),     # @1P@ фора угловых [a]
}

FOOTBALL_SPORT_ID = 1


def _num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def market_key(tip, koef, favorite, tipline=None):
    """(семейство, линия, перестановка исходов) или None, если рынок нам не нужен/не распознан."""
    m = WL_MARKETS.get(tip)
    if m is None:
        return None
    fam, how, want, _proof = m
    # порядок исходов берём по названиям из справочника сайта, а не «по привычке»
    if tipline is not None:
        names = [x.strip() for x in tipline['outcomes'][:max(tipline['count_v'], len(want))]]
        try:
            order = [names.index(w) for w in want]
        except ValueError:
            return None
    else:
        order = list(range(len(want)))
    parts = (koef or '').split('/')
    if '{p}' in fam:
        per = parts[0] if parts else ''
        if per not in ('1', '2'):
            return None
        fam = fam.replace('{p}', 'h%s_' % per)
    line = None
    if how in ('a', 'a_fav'):
        line = _num(parts[0])
        if line is None:
            return None
    elif how in ('b', 'b_fav'):
        if len(parts) < 2:
            return None
        line = _num(parts[1])
        if line is None:
            return None
    if how.endswith('_fav'):
        x = abs(line)
        if favorite == 1:
            line = -x
        elif favorite == 2:
            line = x
        line = line + 0.0
        if line == 0:
            line = 0.0
    return fam, line, order


def _odds_out(V, order):
    out = []
    for i in order:
        v = V[i] if i < len(V) else None
        out.append(v if (v is not None and v > 1.0) else None)   # 1.0 = исход закрыт («-» на сайте)
    return out


class WinlineLine:
    """Состояние линии Винлайна, собранное из кадров websocket."""

    def __init__(self):
        self.reset(full=True)

    def reset(self, full=False):
        if full:
            self.sports = {}
            self.tiplines = {}
            self.tip_src = {}
        self.countries = {}
        self.pm_champs = {}
        self.pm_events = {}
        self.pm_lines = {}
        self.live_champs = {}
        self.live_events = {}
        self.live_lines = {}
        self.server_ts = None
        self.initialized = False
        self.frames = 0

    # ---- приём кадров
    def feed(self, frame_bytes):
        if isinstance(frame_bytes, str):
            return []
        recs = decode_frame(frame_bytes, self.tip_src)
        self.frames += 1
        for x in recs:
            self._apply(x)
        return recs

    def _apply(self, x):
        k = x['kind']
        if k == 'sport':
            self.sports[x['id']] = x
        elif k == 'tipline':
            self.tiplines[x['id']] = x
        elif k == 'vars':
            # справочник приходит первым в каждом новом подключении: старое состояние выбрасываем,
            # как сайт (clearDB при переподключении)
            self.reset(full=False)
        elif k == 'server_date':
            self.server_ts = x['ts']
        elif k == 'initialized':
            self.initialized = True
        elif k == 'pm_country':
            self.countries[x['id']] = x
        elif k == 'pm_champ':
            self.pm_champs[x['id']] = x
        elif k == 'pm_event':
            self.pm_events[x['id']] = x
        elif k == 'pm_event_update':
            e = self.pm_events.setdefault(x['id'], {})
            e.update(x)
        elif k in ('pm_event_time', 'pm_event_add'):
            e = self.pm_events.get(x['id'])
            if e is not None:
                e.update({kk: vv for kk, vv in x.items() if kk not in ('kind', 'step')})
        elif k == 'pm_event_delete':
            self.pm_events.pop(x['id'], None)
            for lid in [lid for lid, L in self.pm_lines.items() if L['event_id'] == x['id']]:
                del self.pm_lines[lid]
        elif k in ('pm_line', 'pm_line_update', 'fill_line'):
            self.pm_lines[x['id']] = x
        elif k == 'fill_event':
            for lid in [lid for lid, L in self.pm_lines.items() if L['event_id'] == x['event_id']]:
                del self.pm_lines[lid]
        elif k == 'pm_line_delete':
            self.pm_lines.pop(x['id'], None)
        elif k == 'live_champ':
            self.live_champs[x['id']] = x
        elif k == 'live_event':
            self.live_events[x['id']] = x
        elif k == 'live_event_update':
            e = self.live_events.get(x['id'])
            if e is not None:
                e.update({kk: vv for kk, vv in x.items() if kk not in ('kind', 'step')})
        elif k == 'live_event_delete':
            self.live_events.pop(x['id'], None)
            for lid in [lid for lid, L in self.live_lines.items() if L['event_id'] == x['id']]:
                del self.live_lines[lid]
        elif k == 'live_line':
            self.live_lines[x['id']] = x
        elif k == 'live_line_delete':
            self.live_lines.pop(x['id'], None)

    # ---- выдача
    def _markets(self, lines, verified_only):
        mk = {}
        for L in sorted(lines, key=lambda L: L['id']):
            m = WL_MARKETS.get(L['tip'])
            if m is None or (verified_only and m[3] != 'dom'):
                continue
            key = market_key(L['tip'], L['koef'], L['favorite'], self.tiplines.get(L['tip']))
            if key is None:
                continue
            fam, line, order = key
            odds = _odds_out(L['V'], order)
            if any(o is not None for o in odds):
                mk[(fam, line)] = odds
        return mk

    def football(self, live=None, verified_only=False):
        """Список футбольных событий.

        live=None — все; False — только прематч; True — только лайв.
        verified_only=True — только рынки, сверенные с DOM (см. WL_MARKETS).
        Исход, закрытый на сайте (кф 1.0, на странице «-»), отдаётся как None.
        """
        by_ev_pm = {}
        for L in self.pm_lines.values():
            by_ev_pm.setdefault(L['event_id'], []).append(L)
        by_ev_live = {}
        for L in self.live_lines.values():
            by_ev_live.setdefault(L['event_id'], []).append(L)
        out = []
        if live is not True:
            for e in self.pm_events.values():
                if e['id'] in self.live_events or 'champ_id' not in e:
                    continue
                ch = self.pm_champs.get(e['champ_id'])
                if not ch or ch['sport_id'] != FOOTBALL_SPORT_ID:
                    continue
                out.append(self._ev(e, ch, False, by_ev_pm.get(e['id'], []), verified_only))
        if live is not False:
            for e in self.live_events.values():
                ch = self.live_champs.get(e.get('champ_id')) or self.pm_champs.get(e.get('champ_id'))
                if not ch or ch['sport_id'] != FOOTBALL_SPORT_ID:
                    continue
                out.append(self._ev(e, ch, True, by_ev_live.get(e['id'], []), verified_only))
        out.sort(key=lambda d: (d['start_ts'], d['id']))
        return out

    def _ev(self, e, ch, is_live, lines, verified_only):
        c = self.countries.get(ch.get('country_id'))
        d = {
            'id': e['id'], 'home': e.get('home', ''), 'away': e.get('away', ''),
            'start_ts': e.get('start_ts'), 'league': ch.get('name'),
            'country': c['name'] if c else None, 'champ_id': ch['id'], 'live': is_live,
            'url': 'https://winline.ru/stavki/event/%d' % e['id'],
            'markets': self._markets(lines, verified_only),
        }
        if is_live:
            d['score'] = e.get('score')
            d['time'] = e.get('time')
        else:
            d['count_add_line'] = e.get('count_add_line')    # на сайте «+N» = это число − 1
        return d


def event_plus_command(event_id, kind=0):
    """Два текстовых кадра, которыми сайт просит полную роспись события (по коду сайта, не проверено):
    'event.plus', затем base64([event_id u32 LE][kind u8]); kind 0 — все рынки, 1 — игроки, 2 — спецставки.
    Ответ — шаг 18/1118 (_parse_event_fill)."""
    import base64
    return ['event.plus', base64.b64encode(struct.pack('<IB', event_id, kind)).decode()]


# -155: поток Винлайна без сайта. Отчёт 02.12 20:17: вкладка Винлайна — 27 тыс. элементов, 11% ядра (самая тяжёлая):
# сайт перерисовывает линию на каждое изменение (~3 раза в секунду). Программе нужен только поток websocket, а он
# устроен просто (winline_protocol.md): после открытия сайт шлёт 5 текстовых команд (INIT_COMMANDS), дальше сервер
# сам присылает всё; «getdate» — если 5 с тишины. Тот же поток открывается с robots.txt Винлайна (тот же адрес и
# куки), сайт не грузится. Закрытие 4001 (нужна капча) / 4003 (проверка IP) — не переподключаемся: программа вернёт сайт.
WL_WS_JS = """([url, cmds]) => { if (window.__wl) return 'уже';
  window.__wlclose = null; window.__wln = 0;
  const go = () => { const ws = new WebSocket(url); ws.binaryType = 'arraybuffer'; window.__wl = ws; let last = Date.now();
    ws.onopen = () => { last = Date.now(); for (const c of cmds) ws.send(c); };
    ws.onmessage = () => { last = Date.now(); window.__wln++; };
    const t = setInterval(() => { if (ws.readyState !== 1) return;
      if (Date.now() - last > 40000) { ws.close(); return; }
      if (Date.now() - last > 5000) ws.send('getdate'); }, 2500);
    ws.onclose = (e) => { clearInterval(t); window.__wlclose = e.code;
      if (e.code !== 4001 && e.code !== 4003) setTimeout(go, 3000); }; };
  go(); return 'ok'; }"""


class WinlineFeed:
    """Винлайн напрямую: страница линии футбола в браузере программы, кадры websocket data_ng → WinlineLine.
    Ничего не отправляет сама — подписку делает сайт. Интерфейс как у DirectFeed (для direct_values_for)."""
    name = 'Винлайн'
    SITE = 'https://winline.ru/stavki/sport/futbol'

    def __init__(self):
        self.page = None
        self.host = 'wss.winline.ru'
        self.page_url = ''
        self.line = WinlineLine()
        self.queue = []
        self.last_frame = 0
        self.last_poll = 0
        self.last_full = 0
        self.last_ok = None
        self.fails = 0
        self.version = None
        self.last_error = ''
        self.match_map = {}
        self.match_tried = {}
        self.events, self.miscs, self.factors, self.touched = {}, {}, {}, {}
        self._evs = {}
        self.started = 0

    def start(self, browser, timeout=90000):
        self.page = browser.new_page(locale='ru-RU')
        lighten_page(self.page, self.name)          # -159

        def on_ws(ws):
            if 'data_ng' not in ws.url:
                return

            def rec(payload):
                if isinstance(payload, (bytes, bytearray)):
                    self.queue.append(bytes(payload))
            ws.on('framereceived', rec)
        self.page.on('websocket', on_ws)
        self.line = WinlineLine()
        self.queue = []
        self.started = time.time()
        self.page.goto(self.SITE, wait_until='domcontentloaded', timeout=timeout)
        self.page.wait_for_timeout(5000)
        self.page_url = self.page.url
        log(f'Винлайн: сайт открыт, кадров получено {len(self.queue)}')
        self.light_start()

    def light_start(self):
        """-155: вкладка → robots.txt Винлайна, там свой поток (WL_WS_JS). Нет кадров 20 с — сайт обратно, без облегчения."""
        self.parked = False
        if not WL_LIGHT or getattr(self, 'no_park', False) or not park_feed(self, self.name):
            return False
        self.line, self.queue, self.started = WinlineLine(), [], time.time()
        try:
            self.page.evaluate(WL_WS_JS, [WS_URL, INIT_COMMANDS])
            for _ in range(20):
                self.page.wait_for_timeout(1000)
                if self.queue:
                    break
        except Exception as e:
            self.last_error = str(e).splitlines()[0][:120]
        if not self.queue:
            unpark(self, self.name, 'свой поток не дал кадров за 20 с')
            self.line, self.queue, self.started = WinlineLine(), [], time.time()
            return False
        log(f'Винлайн: свой поток без сайта, кадров за первые секунды {len(self.queue)}')
        return True

    def poll(self):
        try:
            self.page.wait_for_timeout(1)          # дать браузеру передать накопившиеся кадры
        except Exception as e:
            raise RuntimeError('страница Винлайна не отвечает: ' + str(e).splitlines()[0][:80])
        q, self.queue = self.queue, []
        bad = 0
        for fr in q:
            try:
                self.line.feed(fr)
            except Exception:
                bad += 1
        if q:
            self.last_frame = time.time()
        if bad and bad == len(q):
            raise RuntimeError(f'кадры Винлайна не разбираются ({bad} шт.) — сайт мог сменить формат')
        if time.time() - max(self.last_frame, self.started) > 90:
            self.line = WinlineLine()
            self.started = time.time()
            if getattr(self, 'parked', False):         # -155: свой поток встал (или 4001/4003) — сайт обратно
                try:
                    code = self.page.evaluate('() => window.__wlclose')
                except Exception:
                    code = None
                unpark(self, self.name, f'свой поток встал (код закрытия {code})')
                raise RuntimeError('от Винлайна нет данных 90 с — открыт сайт')
            self.page.reload(wait_until='domcontentloaded', timeout=90000)     # поток встал — открыть заново
            raise RuntimeError('от Винлайна нет данных 90 с — страница открыта заново')
        if not self.line.pm_events:
            raise RuntimeError('Винлайн ещё не прислал линию')
        now = time.time()
        self._evs = {e['id']: e for e in self.line.football(live=False, verified_only=True) if e.get('start_ts')}
        self.last_poll = now
        self.last_ok = now
        self.last_full = self.started
        self.fails = 0

    def football(self):
        now = time.time()
        return [{'id': e['id'], 'team1': e['home'], 'team2': e['away'], 'startTime': e['start_ts'], '_wl': e}
                for e in self._evs.values() if e['start_ts'] > now + 60]

    def odds_of(self, eid):
        out = {}
        for key, odds in ((self._evs.get(eid) or {}).get('markets') or {}).items():
            if odds and all(isinstance(x, (int, float)) and x > 1 for x in odds):
                out[key] = list(odds)
        return out

    def match_odds(self, ev):
        m = ((self._evs.get(ev['id']) or {}).get('markets') or {}).get(('1x2', None)) or [None] * 3
        return list(m) + [None, None, None]       # двойной шанс у Винлайна не сверен — не показываем

    def event_url(self, ev):
        return ev['_wl']['url']

    match_to_oddsru = DirectFeed.match_to_oddsru
    claim_match = DirectFeed.claim_match                # -170
    claim_alive = DirectFeed.claim_alive


# -97, пункт 2 (владелец 22.11: «давай подключим» Олимп вместо Фонбета): цены Олимпа с его сайта — ПОКА ТОЛЬКО В ЖУРНАЛ
# CLV (`cand`), не в окно и не на бумагу (`JOURNAL_ONLY`): сначала проверить, совпадают ли цены и есть ли перевес.
# Разведка 22.11 16:53: вся линия футбола одним запросом изнутри страницы сайта
# /api/v4/0/line/sports-with-competitions-with-events?vids[]=1: (~17 МБ, ~1930 матчей, основные исходы, 381 «УГЛ»-матч);
# чемпионат — /api/v4/0/line/competitions-with-events?vids[]=<id>: . marketId сверены по разведке 16:07/16:31.
OL_MK = {1: ('1x2', 'res'), 5: ('total', 'tot'), 166: ('total', 'tot'), 4: ('ah', 'ah'), 168: ('ah', 'ah'),
         7: ('tt1', 'tot'), 8: ('tt2', 'tot'), 2412: ('tt1', 'tot'), 2413: ('tt2', 'tot'),
         10: ('h1_1x2', 'res'), 12: ('h1_total', 'tot'), 171: ('h1_total', 'tot'), 169: ('h1_ah', 'ah'),
         43: ('h1_tt1', 'tot'), 44: ('h1_tt2', 'tot')}
# -115 (владелец 24.11 «да»): Олимп — в окно, на бумагу и в Telegram вместо Фонбета (отчёт 24.11: свежие цены Олимпа ≤2 мин,
# основные рынки CLV +5.3%, 79% лучше закрытия, 74 матча); Фонбет = та же линия, что PARI, — только журнал (и лайв/ссылки)
JOURNAL_ONLY = {'Фонбет'}
OLIMP_MAX_AGE = 120     # -108: цена Олимпа в журнал — не старше 2 мин (иначе на сайте её могло уже не быть)
OL2_DET_HOURS = 12      # -162: полная роспись матча Олимпа — для сопоставленных матчей в ближайшие 12 ч
OL2_DET_PER_POLL = 1    # -162: росписей матча за опрос (опрос раз в ~5 с; ~0.5 МБ каждая — не больше 6 МБ в минуту)


def olimp_markets(ev):
    """исходы события Олимпа → {(семейство, линия): [кф по порядку outcome_names]}; «УГЛ»-матч → рынки c_…"""
    is_c = bool(ev.get('parentId')) and str(ev.get('name', '')).startswith('УГЛ ')
    if ev.get('parentId') and not is_c:
        return {}
    acc = {}
    for o in ev.get('outcomes') or []:
        mk = OL_MK.get(o.get('marketId'))
        try:
            k = float(o.get('probability'))
        except (TypeError, ValueError):
            continue
        if not mk or k <= 1:
            continue
        fam, kind = mk
        if is_c and fam.startswith('h1_'):
            continue
        fam = ('c_' if is_c else '') + fam
        sn, un = o.get('shortName') or '', (o.get('unprocessedName') or '').lower()
        try:
            if kind == 'res':
                i = {'П1': 0, 'Х': 1, 'П2': 2, 'Т1П1': 0, 'Т1Н': 1, 'Т1П2': 2}.get(sn)
                if i is None:
                    continue
                acc.setdefault((fam, None), [None] * 3)[i] = k
            elif kind == 'tot':
                ln = float(o.get('param'))
                i = 0 if un.endswith(' бол') else (1 if un.endswith(' мен') else None)
                if i is None:
                    continue
                acc.setdefault((fam, ln), [None, None])[i] = k
            else:                     # фора: param — фора своей команды; ключ — фора хозяев; сторона — 5-я часть basketId
                ln = float(o.get('param'))
                bid = str(o.get('basketId') or '').split(':')
                side = {'1': 0, '2': 1}.get(bid[4] if len(bid) > 4 else '')
                if side is None:
                    continue
                acc.setdefault((fam, ln if side == 0 else -ln), [None, None])[side] = k
        except (TypeError, ValueError):
            continue
    return {key: v for key, v in acc.items() if all(v)}


def olimp_events(data):
    """все события (словари с outcomes и team1Name) из ответа Олимпа любой формы"""
    out, st = [], [data]
    while st:
        x = st.pop()
        if isinstance(x, dict):
            if 'team1Name' in x and 'outcomes' in x and x.get('id'):
                out.append(x)
                continue
            st.extend(x.values())
        elif isinstance(x, list):
            st.extend(x)
    return out


OL_TR = dict(zip('абвгдеёжзийклмнопрстуфхцчшщъыьэюя',
                 ['a', 'b', 'v', 'g', 'd', 'e', 'e', 'zh', 'z', 'i', 'y', 'k', 'l', 'm', 'n', 'o', 'p', 'r', 's', 't', 'u', 'f',
                  'h', 'ts', 'ch', 'sh', 'sch', '', 'y', '', 'e', 'yu', 'ya']))


def olimp_slug(s):
    """«Лига Чемпионов UEFA. Общий этап» → liga-chempionov-uefa-obschiy-etap; «1/8 финала» → 18-finala (по адресам сайта)"""
    s = ''.join(OL_TR.get(ch, ch) for ch in (s or '').lower().replace('/', ''))
    return re.sub(r'[^a-z0-9]+', '-', s).strip('-')


# -152 (отчёт 01.12 20:57, справочник /platform-api/markets): рынок → (семейство, вид, {исход: место}); места — как у
# outcome_names: исход П1/Х/П2; тотал [Больше, Меньше]; фора [хозяева, гости] (VALUE — фора своей команды)
OL2_MK = {1000: ('1x2', 'res', {1000: 0, 1001: 1, 1002: 2}), 1003: ('total', 'tot', {1007: 0, 1006: 1}),
          1024: ('total', 'tot', {1071: 0, 1070: 1}), 1004: ('ah', 'ah', {1008: 0, 1009: 1}),
          1048: ('ah', 'ah', {1121: 0, 1122: 1}), 1038: ('tt1', 'tot', {1102: 0, 1101: 1}),
          1039: ('tt2', 'tot', {1104: 0, 1103: 1}), 1014: ('h1_1x2', 'res', {1043: 0, 1044: 1, 1045: 2}),
          1027: ('h1_total', 'tot', {1078: 0, 1077: 1}), 1073: ('h1_total', 'tot', {1184: 0, 1183: 1}),
          1050: ('h1_ah', 'ah', {1126: 0, 1127: 1}), 1051: ('h1_ah', 'ah', {1128: 0, 1129: 1}),
          1040: ('h1_tt1', 'tot', {1106: 0, 1105: 1}), 1041: ('h1_tt2', 'tot', {1108: 0, 1107: 1})}


OL2_NEW_FAMS = ('tt1', 'tt2', 'h1_1x2', 'h1_total', 'h1_ah', 'h1_tt1', 'h1_tt2')   # -152: у Олимпа — пока только журнал


def ol2_ts(e):
    """время начала события нового сайта Олимпа (eventDate «2026-12-04T16:30:00Z») → секунды"""
    if '_start' in e:
        return e['_start'] or 0
    try:
        return datetime.datetime.fromisoformat(str(e.get('eventDate')).replace('Z', '+00:00')).timestamp()
    except Exception:
        return 0


def ol2_teams(e):
    """(хозяева, гости) — по homeCompetitorIds, а не по порядку в списке (у «Угловых» порядок бывает обратный)"""
    cs = e.get('competitors') or []
    hid = (e.get('homeCompetitorIds') or [None])[0]
    h = next((c for c in cs if c.get('id') == hid), cs[0] if cs else None)
    a = next((c for c in cs if c is not h), None)
    return h, a


def ol2_order_ok(e):
    """первый в списке команд — хозяева (тогда «{$competitor1}» в рынках — точно хозяева)"""
    cs = e.get('competitors') or []
    return bool(cs) and cs[0].get('id') == (e.get('homeCompetitorIds') or [None])[0]


def olimp2_markets(ev, corners=False):
    """-152: рынки события нового сайта Олимпа → {(семейство, линия): [кф по порядку outcome_names]}; corners — приставка c_"""
    acc = {}
    for mk in ((ev.get('probabilities') or {}).get('markets') or []):
        d = OL2_MK.get(mk.get('marketId'))
        if not d:
            continue
        fam, kind, places = d
        if corners and fam.startswith('h1_'):
            continue
        fam = ('c_' if corners else '') + fam
        for p in mk.get('probabilities') or []:
            i = places.get(p.get('outcomeTypeId'))
            try:
                k = float(p.get('odd'))
            except (TypeError, ValueError):
                continue
            if i is None or k <= 1 or p.get('suspended') or p.get('tradingStatus') not in (None, 'PROBABILITY_TRADING'):
                continue
            prm = {q.get('type'): q.get('value') for q in p.get('parameters') or []}
            half = prm.pop('PARAMETER_HALF_NUMBER', None)
            if (half != '1') if fam.replace('c_', '', 1).startswith('h1_') else (half is not None):
                continue
            val = prm.pop('PARAMETER_VALUE', None)
            if prm:                        # другие параметры (минуты, номер гола…) — не наш рынок
                continue
            try:
                if kind == 'res':
                    if val is not None:
                        continue
                    acc.setdefault((fam, None), [None] * 3)[i] = k
                elif kind == 'tot':
                    acc.setdefault((fam, float(val)), [None, None])[i] = k
                else:
                    ln = float(val)
                    acc.setdefault((fam, (ln if i == 0 else -ln) + 0.0), [None, None])[i] = k
            except (TypeError, ValueError):
                continue
    return {key: v for key, v in acc.items() if all(v)}


class OlimpFeed:
    """Олимп напрямую: страница линии футбола в браузере программы, запросы — изнутри неё (как делает сам сайт).
    Вся линия — раз в 20 мин; чемпионаты с матчами в ближайший час — раз в 60 с, 3 ч — 90 с, 12 ч — 6 мин (по 4 за опрос, -108).
    Интерфейс как у DirectFeed (для direct_values_for). Капча на странице — стоп навсегда (обходить не делаем)."""
    name = 'Олимп'
    SITE = 'https://www.olimp.bet/line/football-100'
    claim_match = DirectFeed.claim_match                # -170: матч odds.ru — одному событию Олимпа
    claim_alive = DirectFeed.claim_alive
    SAMPLES = 0             # -151: сколько полных ответов platform-api класть в отчёт (0 — не класть)
    API = 'https://www.olimp.bet/platform-api/'      # -152: новый сайт (с 30.11); старый /api/v4/0/line/ отдаёт страницу

    def __init__(self):
        self.page = None
        self.host = 'www.olimp.bet'
        self.page_url = ''
        self.last_poll = self.last_full = 0
        self.last_ok = None
        self.fails = 0
        self.version = None
        self.last_error = ''
        self.blocked = False
        self.match_map, self.match_tried = {}, {}
        self.events, self.miscs, self.factors, self.touched = {}, {}, {}, {}
        self.ev = {}            # id → основное событие Олимпа
        self.kid = {}           # id основного → id «УГЛ»-события
        self.cev = {}           # id «УГЛ»-события → событие
        self.comp_ts = {}       # id чемпионата → когда обновлён
        self.comp_start = {}    # id чемпионата → ближайшее начало матча
        self.cdet, self.cdet_ts, self.cdet_try = {}, {}, {}   # -110: роспись «УГЛ»-события, когда получена, когда пробовали
        self.hot = {}           # -120: id чемпионата / «УГЛ»-события → когда в нём нашлась ставка с перевесом
        self.stat = {'full_bytes': 0, 'full_events': 0, 'comp_fetches': 0, 'corner_details': 0}
        self.page_api = []      # -149: адреса /api/, которые запрашивает сама страница Олимпа
        self.bad_streak = 0     # -149: сколько ответов подряд пришло не данными (страница вместо json)
        self.reload_ts = 0
        self.bad_until = 0      # -150: старый адрес не отвечает данными — спрашивать его раз в 5 мин, не каждые 5 с
        self.net = []           # -150: все запросы данных страницы (xhr/fetch) — откуда новый сайт берёт линию
        self.mdet, self.mdet_ts, self.mdet_try = {}, {}, {}   # -152: полная роспись матча (рынки), когда получена/спрошена
        self.samples = {}       # -151: ПОЛНЫЕ ответы platform-api нового сайта (по одному на вид запроса) — для нового чтения
        self.event_visit = None # -151: страница одного матча — какие запросы она делает (роспись всех рынков)
        self.ws = []            # -150: websocket страницы и первые кадры

    def _on_request(self, req):
        try:
            u = req.url
            if '/api/' in u and len(self.page_api) < 60 and u not in self.page_api:
                self.page_api.append(u[:300])
        except Exception:
            pass

    def _on_response(self, resp):
        """-150 (отчёт 01.12 19:55: сайт Олимпа сменился — /line/futbol-1 → /line/football-100, страница больше не спрашивает
        /api/v4/…/line/, а по старому адресу отдаёт саму страницу): какие запросы данных делает новая страница — в отчёт"""
        try:
            req = resp.request
            if req.resource_type not in ('xhr', 'fetch', 'eventsource') or len(self.net) >= 120:
                return
            u = resp.url
            if re.search(r'sentry|webim|metrika|analytics|google|yandex|mc\.|top-fwz|counter', u):
                return
            rec = {'url': u[:300], 'method': req.method, 'status': resp.status,
                   'ctype': (resp.headers or {}).get('content-type', '')[:60]}
            try:
                if req.method == 'POST':
                    rec['post'] = (req.post_data or '')[:300]
                if 'json' in rec['ctype'] or 'text' in rec['ctype']:
                    t = resp.text()
                    rec['len'] = len(t)
                    rec['head'] = t[:600]
                    rec['teams'] = bool(re.search(r'team1|teams?"|homeTeam|competitor|outcome|coef|odds|"price"', t[:200000]))
            except Exception as e:
                rec['err'] = str(e)[:80]
            self.net.append(rec)
            # -151: полный образец каждого вида запроса platform-api (отчёт 01.12 20:22: линия теперь — /platform-api/v2/events,
            # справочник рынков — /platform-api/markets; по 600 знакам формат не понять)
            try:
                if ('platform-api' in u and 'json' in rec['ctype'] and resp.status == 200
                        and not re.search(r'logos|promotions|partners|appbar|currencies|countries|entity-tags|profiles|marketing|'
                                          r'media|url-metadata|hot-probabilities', u)):
                    path = u.split('?')[0]
                    key = path + ('#t' if 'tournament-ids' in u else '') + ('#e' if 'event-ids' in u else '')
                    if key not in self.samples and len(self.samples) < self.SAMPLES:   # -152: формат разобран — не копить
                        t = resp.text()
                        self.samples[key] = {'url': u[:1000], 'len': len(t), 'text': t[:1500000]}
            except Exception:
                pass
        except Exception:
            pass

    def _on_ws(self, ws):
        try:
            rec = {'url': ws.url[:300], 'frames': []}
            self.ws.append(rec)
            del self.ws[:-6]

            def fr(payload, sent=False):
                if len(rec['frames']) < 8:
                    p = payload if isinstance(payload, str) else '<двоичный кадр %d байт>' % len(payload or b'')
                    rec['frames'].append(('→ ' if sent else '← ') + str(p)[:600])
            ws.on('framereceived', lambda p: fr(p))
            ws.on('framesent', lambda p: fr(p, True))
        except Exception:
            pass

    def open_site(self, timeout):
        """-150: открыть страницу линии и подождать, пока новый сайт сделает свои запросы (он тяжелее старого: 19:54
        «Page.goto: Timeout 60000ms exceeded»); список матчей пролистать — сайт догружает линию при прокрутке"""
        self.page_api, self.net, self.ws = [], [], []
        evs = (('request', self._on_request), ('response', self._on_response), ('websocket', self._on_ws))
        for ev, fn in evs:                      # -157: слушать запросы сайта только пока он открывается
            self.page.on(ev, fn)
        try:
            self.page.goto(self.SITE, wait_until='commit', timeout=timeout)
        except Exception as e:
            self.stat['open_error'] = str(e).splitlines()[0][:200]
        self.page.wait_for_timeout(15000 if self.SAMPLES else 6000)
        for _ in range(4 if self.SAMPLES else 0):        # -152: разведка закончена — не листать
            try:
                self.page.mouse.wheel(0, 2500)
            except Exception:
                pass
            self.page.wait_for_timeout(2500)
        self.page_url = self.page.url
        try:
            body = self.page.inner_text('body')[:5000]
        except Exception:
            body = ''
        try:
            title = (self.page.title() or '')[:120]
        except Exception:
            title = ''
        self.stat.update(page_url=self.page_url, page_title=title, page_text=body[:300], page_api=self.page_api[:30],
                         api_alt=self.api_bases(), net=self.net, ws=self.ws, opened=now_str(), samples=self.samples)
        if self.event_visit is None and self.SAMPLES:
            self.visit_event()
        for ev, fn in evs:
            try:
                self.page.remove_listener(ev, fn)
            except Exception:
                pass
        return body

    def visit_event(self):
        """-151: один раз открыть страницу одного матча новой линии (самая длинная ссылка /line/football-…/…/…) — её запросы
        (роспись матча со всеми рынками, угловые) в отчёт; потом вернуться на линию"""
        self.event_visit = {'ts': now_str()}
        try:
            hrefs = self.page.eval_on_selector_all('a[href*="/line/"]', 'els => els.map(e => e.getAttribute("href"))') or []
            hrefs = [h for h in hrefs if h and re.search(r'/line/[^/]+/[^/]+/[^/]+', h)]
            self.event_visit['links'] = hrefs[:10]
            if not hrefs:
                return
            href = max(hrefs, key=len)
            n0 = len(self.net)
            self.page.goto(urllib.parse.urljoin(self.page.url, href), wait_until='commit', timeout=60000)
            self.page.wait_for_timeout(15000)
            self.event_visit.update(url=self.page.url, net=self.net[n0:n0 + 60],
                                    text=(self.page.inner_text('body') or '')[:1500])
            self.page.goto(self.SITE, wait_until='commit', timeout=60000)
            self.page.wait_for_timeout(8000)
        except Exception as e:
            self.event_visit['error'] = str(e).splitlines()[0][:200]
        self.stat['event_visit'] = self.event_visit

    def api_bases(self):
        """-149 (владелец 01.12: «не работает второй день» — с 30.11 ~10:30 на запрос /api/v4/0/line/… Олимп отвечает 200, но
        не данными): другие возможные базы адреса данных — из запросов самой страницы (…/api/vN/…/line/, самые частые первыми)
        и тот же путь на адресе, где сейчас открыта страница (если сайт переехал)"""
        cnt = {}
        for u in self.page_api:
            m = re.search(r'^(https?://[^/?#]+/api/v\d+/[^/?#]+/line/)', u)
            if m:
                cnt[m.group(1)] = cnt.get(m.group(1), 0) + 1
        out = sorted(cnt, key=lambda b: -cnt[b])
        m = re.match(r'(https?://[^/?#]+)', self.page_url or '')
        if m:
            tail = re.sub(r'^https?://[^/?#]+', '', self.API)
            out.append(m.group(1) + tail)
        out += ['https://olimp.bet/platform-api/', 'https://www.olimp.bet/platform-api/']     # -157
        return [b for i, b in enumerate(out) if b != self.API and b not in out[:i]]

    def start(self, browser, timeout=90000):
        self.page = browser.new_page(locale='ru-RU')
        lighten_page(self.page, self.name)          # -159
        body = self.open_site(timeout)
        if re.search(r'не робот|капч|captcha', body, re.I):
            self.blocked = True
            raise RuntimeError('сайт Олимпа показал проверку «вы не робот» — Олимп не читаем')
        self.stat['api'] = self.API
        log('Олимп: сайт открыт')

    def get(self, path):
        r = self.page.evaluate(PAGE_FETCH_JS, self.API + path) or {}
        t = r.get('t') or ''
        if r.get('s') == 0:
            # -157 (отчёт 03.12 19:37: с 13:25 «TypeError: Failed to fetch (www.olimp.bet)» 2804 раза подряд, страница — на
            # olimp.bet без www): запрос не дошёл (сеть или запрет чужого адреса) — тот же путь по другим адресам Олимпа
            for base in self.api_bases()[:4]:
                r2 = self.page.evaluate(PAGE_FETCH_JS, base + path) or {}
                t2 = r2.get('t') or ''
                if r2.get('s') == 200 and t2.lstrip()[:1] in ('{', '['):
                    log(f'Олимп: адрес данных сменился — {self.API} → {base}')
                    self.stat['api_switch'] = {'ts': now_str(), 'from': self.API, 'to': base, 'why': str(t)[:120]}
                    self.API = self.stat['api'] = base
                    return t2
        if r.get('s') != 200:
            raise RuntimeError(f"Олимп ответил {r.get('s')}: {str(r.get('t'))[:80]}")
        if not t.lstrip()[:1] in ('{', '['):
            # -149: 200, но не данные (страница сайта, пусто, проверка) — пробуем те же данные по адресам, которые спрашивает
            # сама страница; ответил данными — дальше берём оттуда. Нет — что именно пришло, в отчёт; 3 раза подряд —
            # страница Олимпа открывается заново (не чаще раза в 10 мин)
            for base in self.api_bases()[:3]:
                r2 = self.page.evaluate(PAGE_FETCH_JS, base + path) or {}
                t2 = r2.get('t') or ''
                if r2.get('s') == 200 and t2.lstrip()[:1] in ('{', '['):
                    log(f'Олимп: адрес данных сменился — {self.API} → {base}')
                    self.stat['api_switch'] = {'ts': now_str(), 'from': self.API, 'to': base}
                    self.API = self.stat['api'] = base
                    self.bad_streak = 0
                    return t2
            self.bad_streak += 1
            self.stat['bad'] = {'ts': now_str(), 'url': (self.API + path)[:200], 'len': len(t), 'head': t[:400],
                                'streak': self.bad_streak}
            if self.bad_streak >= 10:
                self.bad_until = time.time() + 300        # -150: дальше спрашивать раз в 5 мин, а не каждые 5 с
            if self.bad_streak >= 3 and time.time() - self.reload_ts > 1800:
                self.reload_ts = time.time()           # -150: раз в 30 мин (страница нового сайта открывается долго)
                try:
                    self.open_site(90000)
                    self.stat['reloaded'] = now_str()
                    park_feed(self, self.name)          # -153: снова облегчить (после неудачи с ней — не паркуется)
                except Exception as e:
                    self.stat['reload_error'] = str(e).splitlines()[0][:200]
            head = re.sub(r'\s+', ' ', t[:60]) or 'пусто'
            self.bad_text = (f'Олимп ответил не данными ({len(t)} байт: «{head}») — похоже, сайт Олимпа переделан; что он'
                             f' присылает теперь — в отчёте')
            raise RuntimeError(self.bad_text)
        self.bad_streak = 0
        return t

    def en_names_fetch(self):
        """-178: вся линия по-английски (locale=en) → {id события: (хозяева, гости)} для событий, которые уже есть в линии"""
        # не через get(): у того при ответе «не данными» — счётчик сбоев, запасные адреса и переоткрытие сайта (это для основной линии)
        r = self.page.evaluate(PAGE_FETCH_JS, self.API + self.line_url(locale='en')) or {}
        if r.get('s') != 200:
            raise RuntimeError(f"Олимп ответил {r.get('s')}: {str(r.get('t'))[:80]}")
        d = json.loads(r.get('t') or '')
        out = {}
        for e in (d.get('items') or []):
            eid = str(e.get('id'))
            h, a = ol2_teams(e)
            if eid in self.ev and h and a and h.get('name') and a.get('name'):
                out[eid] = (h['name'], a['name'])
        return out

    def take(self, evs, now):
        """-152: события новой линии (platform-api) — основное событие в ev, его «Угловые» (связанное событие STATISTICS) — в kid"""
        for e in evs:
            eid = str(e.get('id'))
            if not eid or e.get('kind') != 'GENERAL':
                continue
            self.ev[eid] = e
            self.touched[eid] = now
            for le in e.get('linkedEvents') or []:
                if ((le.get('eventType') or {}).get('code') == 'Corners') and le.get('eventId'):
                    self.kid[eid] = str(le['eventId'])
                    self.cev[str(le['eventId'])] = dict(le, _start=ol2_ts(e), _tid=str((e.get('tournament') or {})
                                                                                       .get('id') or ''))

    def line_url(self, tids=None, locale='ru'):
        now = datetime.datetime.now(MSK).replace(second=0, microsecond=0)
        q = (f'v2/events?locale={locale}&sport-ids=100&include-subsports=true&statuses=SUSPENDED%2CTRADING%2CPLANNING%2COPEN'
             '&live=false&scheduled-from=' + urllib.parse.quote(now.isoformat(timespec='minutes'), safe='')
             + '&has-line-outcomes=true&kinds=GENERAL&sort=scheduledAt.asc&page-size=2000')
        if tids:
            q += '&tournament-ids=' + urllib.parse.quote(','.join(tids), safe='')
        return q

    def poll(self):
        """-152 (сайт Олимпа переделан 30.11, отчёт 01.12 20:57): линия — /platform-api/v2/events (основные рынки: исход, тотал и
        фора центральной линии, двойной шанс), роспись матча / «Угловые» — /platform-api/events/<id>. Вся линия — раз в 20 мин;
        чемпионаты с матчем ≤1 ч — раз в 60 с, ≤3 ч — 90 с, ≤12 ч — 6 мин (по 4 за опрос); угловые — по 2 росписи за опрос"""
        if self.blocked:
            raise RuntimeError('Олимп не читаем: сайт показал проверку «вы не робот»')
        now = time.time()
        self.last_poll = now
        if now < self.bad_until:
            raise RuntimeError(getattr(self, 'bad_text', 'Олимп не отвечает данными'))
        if now - self.last_full > 20 * 60:
            t = self.get(self.line_url())
            d = json.loads(t)
            evs = d.get('items') or []
            self.ev, self.kid, self.cev = {}, {}, {}
            self.take(evs, now)
            self.last_full = now
            self.stat.update(full_bytes=len(t), full_events=len(evs), full_at=now_str(),
                             full_more=bool(d.get('paginationKeyForward')) or len(evs) >= 2000)
            for e in evs:
                self.comp_ts[str((e.get('tournament') or {}).get('id') or '')] = now
        else:
            self.comp_start = {}
            for e in self.ev.values():
                st, cid = ol2_ts(e), str((e.get('tournament') or {}).get('id') or '')
                if cid and st > now:
                    self.comp_start[cid] = min(self.comp_start.get(cid, st), st)
            due = []
            for cid, st in self.comp_start.items():
                left = st - now
                every = 60 if left < 3600 else (90 if left < 3 * 3600 else (360 if left < 12 * 3600 else None))
                hot = now - self.hot.get(cid, 0) < 600
                if hot:
                    every = 60
                if every and now - self.comp_ts.get(cid, 0) > every:
                    due.append((0 if hot else 1, left, cid))
            pick = [cid for _, _, cid in sorted(due)[:4]]
            if pick:
                for cid in pick:
                    self.comp_ts[cid] = now
                self.take(json.loads(self.get(self.line_url(pick))).get('items') or [], now)
                self.stat['comp_fetches'] += 1
            cdue = []
            for uid, le in self.cev.items():
                left = (le.get('_start') or 0) - now
                if left <= 60:
                    continue
                every = 60 if left < 3600 else (90 if left < 3 * 3600 else (600 if left < 12 * 3600 else None))
                hot = now - self.hot.get('u' + uid, 0) < 600
                if hot:
                    every = 60
                if every and now - self.cdet_try.get(uid, 0) > every:
                    cdue.append((0 if hot else 1, left, uid))
            for _, _, uid in sorted(cdue)[:2]:
                self.cdet_try[uid] = now
                try:                       # роспись одних угловых не пришла — не повод бросать весь опрос
                    e = json.loads(self.get(f'events/{uid}?locale=ru&with-linked-events=true'))
                except Exception as ex:
                    self.stat['corner_error'] = str(ex).splitlines()[0][:160]
                    continue
                if isinstance(e, dict) and str(e.get('id')) == uid:
                    self.cdet[uid], self.cdet_ts[uid] = e, time.time()
                    if e.get('baseEventId'):
                        self.touched[str(e['baseEventId'])] = now
                    if e.get('probabilities') and len(self.stat.setdefault('corner_samples', [])) < 2:
                        self.stat['corner_samples'].append(json.dumps(e, ensure_ascii=False)[:60000])
                self.stat['corner_details'] += 1
            # -152: в общей линии нового сайта — только центральные тотал и фора; полная роспись матча (все линии, инд. тоталы,
            # 1-й тайм; ~0.5 МБ). -162 (отчёт 04.12 06:58: у Олимпа 1 линия тотала и 1 форы на матч против 9 и 7 у PARI, в журнал
            # 40–66 строк в день против ~350 до переделки сайта): роспись бралась для ЛЮБОГО из ~1600 матчей Олимпа в ближайшие
            # 3 ч, по одной за опрос — до матчей с ценой Pinnacle очередь почти не доходила. Теперь — только матчи, сопоставленные
            # с odds.ru (там есть честная цена), в ближайшие 12 ч (OL2_DET_HOURS): ≤1 ч — раз в 90 с, ≤3 ч — 3 мин, дальше 10 мин,
            # со ставкой с перевесом — 60 с; по одной за опрос (как было), первыми — самые запоздавшие.
            mdue = []
            for eid, e in self.ev.items():
                left = ol2_ts(e) - now
                if left <= 60 or left > OL2_DET_HOURS * 3600 or not self.match_map.get(eid):
                    continue
                every = 90 if left < 3600 else (180 if left < 3 * 3600 else 600)
                hot = now - self.hot.get('m' + eid, 0) < 600
                if hot:
                    every = 60
                late = now - self.mdet_try.get(eid, 0) - every
                if late > 0:
                    mdue.append((0 if hot else 1, -late, eid))
            self.stat['detail_due'] = len(mdue)
            for _, _, eid in sorted(mdue)[:OL2_DET_PER_POLL]:
                self.mdet_try[eid] = now
                try:
                    e = json.loads(self.get(f'events/{eid}?locale=ru&with-linked-events=true'))
                except Exception as ex:
                    self.stat['detail_error'] = str(ex).splitlines()[0][:160]
                    continue
                if isinstance(e, dict) and str(e.get('id')) == eid:
                    self.mdet[eid], self.mdet_ts[eid] = olimp2_markets(e), time.time()
                    self.touched[eid] = now
                    self.stat['match_details'] = self.stat.get('match_details', 0) + 1
            for eid in [k for k in self.mdet if k not in self.ev]:
                self.mdet.pop(eid, None)
                self.mdet_ts.pop(eid, None)
                self.mdet_try.pop(eid, None)
        for d in (self.ev, self.cdet):
            for eid in [k for k, e in d.items() if ol2_ts(e) < now - 3 * 3600]:
                d.pop(eid, None)
        for uid in [k for k, le in self.cev.items() if (le.get('_start') or 0) < now - 3 * 3600]:
            self.cev.pop(uid, None)
        for uid in [k for k in self.cdet_try if k not in self.cev and k not in self.cdet]:
            self.cdet_try.pop(uid, None)
            self.cdet_ts.pop(uid, None)
        self.last_ok = now
        self.fails = 0

    def hurry(self, eid, corners=False):
        """-120: в матче нашлась ставка с перевесом — его чемпионат (и угловые) обновлять раз в 60 с, 10 мин"""
        now = time.time()
        e = self.ev.get(str(eid))
        if not e:
            return
        if not corners:
            self.hot[str((e.get('tournament') or {}).get('id') or '')] = now
            self.hot['m' + str(eid)] = now
            return
        uid = self.kid.get(str(eid))
        if uid:
            self.hot['u' + uid] = now

    def football(self):
        now = time.time()
        out = []
        for eid, e in self.ev.items():
            st = ol2_ts(e)
            if st > now + 60:
                h, a = ol2_teams(e)
                if not h or not a:
                    continue
                out.append({'id': eid, 'team1': h.get('name'), 'team2': a.get('name'), 'startTime': st, 'en': None, '_ol': e})
        return out

    def odds_of(self, eid):
        out = olimp2_markets(self.ev.get(eid) or {})
        if eid in self.mdet and time.time() - self.mdet_ts.get(eid, 0) <= OLIMP_MAX_AGE:
            out.update(self.mdet[eid])     # -152: полная роспись матча (свежая) — все линии
        uid = self.kid.get(eid)
        d = self.cdet.get(uid)            # -110: роспись угловых — только свежая (не старше OLIMP_MAX_AGE), иначе цены не берём
        if d and time.time() - self.cdet_ts.get(uid, 0) <= OLIMP_MAX_AGE:
            out.update(olimp2_markets(d, corners=True))
        return out

    def journal_keys(self, eid):
        """-152: рынки, которые идут только в журнал CLV (не в окно и не на бумагу): у «Угловых», где порядок команд в событии
        не совпадает с «хозяева первыми», — рынки команд (чьи они — не проверено)"""
        # рынки, которых у Олимпа раньше в программе не было (инд. тоталы и 1-й тайм из полной росписи матча): способы окна
        # проверены без них — сначала журнал CLV, на бумагу и в окно — после проверки по журналу
        out = set(OL2_NEW_FAMS)
        uid = self.kid.get(eid)
        d = self.cdet.get(uid)
        if d and not ol2_order_ok(d):
            out |= {'c_tt1', 'c_tt2', 'c_ah', 'c_1x2'}
        return out

    def match_odds(self, ev):
        m = olimp2_markets(ev['_ol']).get(('1x2', None)) or [None] * 3
        return list(m) + [None, None, None]

    def event_url(self, ev):
        """-152: страница матча нового сайта — /line/football-100/<id чемпионата>/<id матча> (отчёт 01.12 20:57)"""
        o = ev.get('_ol') or {}
        try:
            return f"https://www.olimp.bet/line/football-100/{o['tournament']['id']}/{o['id']}"
        except Exception:
            return None
    def match_to_oddsru(self, ev, matches):
        eid = ev['id']
        self.ev_seen = getattr(self, 'ev_seen', {})
        self.ev_seen[eid] = time.time()                 # -170: событие ещё есть у конторы (для claim_match)
        if eid in self.match_map and (self.match_map[eid] or time.time() - self.match_tried.get(eid, 0) < 600):
            return self.match_map[eid]
        res = DirectFeed.match_to_oddsru(self, ev, matches)
        if res is None and ev.get('en'):          # русские названия не сошлись — английские (из названия Олимпа)
            best, best_s = None, 0
            cl = getattr(self, 'claims', {})
            for m in matches.values():
                if not m.get('home_en') or abs(m['start'] - ev['startTime']) > 20 * 60:
                    continue
                own = cl.get(m['id'])
                if own not in (None, eid) and self.claim_alive(own, m['id']):
                    continue                      # -170: матч уже за другим событием Олимпа (по русским названиям)
                s1, s2 = en_sim(ev['en'][0], m['home_en']), en_sim(ev['en'][1], m['away_en'])
                if min(s1, s2) >= 0.6 and (s1 + s2) / 2 > best_s:
                    best, best_s = m['id'], (s1 + s2) / 2
            res = self.claim_match(eid, best, best_s) if best_s >= 0.7 else None      # -170: один к одному
            self.match_map[eid] = res
        return res


def settle_ah(margin, hcap, odds):
    """азиатская фора: margin — разница мячей своей команды, hcap — её фора; четверти делятся пополам"""
    frac = round((abs(hcap) * 4) % 2)
    parts = [hcap - 0.25, hcap + 0.25] if frac == 1 else [hcap]
    total = 0.0
    for h in parts:
        x = margin + h
        total += (odds - 1 if x > 0 else (0.0 if x == 0 else -1.0)) / len(parts)
    return total


def settle_one(market, outcome, line, odds, home, away):
    """Прибыль ставки в долях ставки (1 = ставка). Учитывает возврат и «азиатские» линии x.25/x.75."""
    if market == '1x2':
        res = 'П1' if home > away else ('П2' if away > home else 'Х')
        return odds - 1 if outcome == res else -1.0
    if market == 'ah':                         # line — фора хозяев
        if outcome.startswith('Ф1'):
            return settle_ah(home - away, line, odds)
        return settle_ah(away - home, -line, odds)
    goals = home if market == 'tt1' else away if market == 'tt2' else home + away
    over = outcome.startswith('Больше')
    frac = round((line * 4) % 4)
    lines = [line - 0.25, line + 0.25] if frac in (1, 3) else [line]
    total = 0.0
    for ln in lines:
        part = 1 / len(lines)
        if goals == ln:
            r = 0.0
        elif (goals > ln) == over:
            r = odds - 1
        else:
            r = -1.0
        total += part * r
    return total


# ---------------------------------------------------------------- состояние

class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.matches = {}        # id -> dict(match info, last_update, markets{})
        self.values = {}         # key -> value row
        self.status = {'started': now_str(), 'events_updated': None, 'errors': [], 'requests': 0,
                       'cycle_info': '', 'last_ok': None, 'version': VERSION, 'update_available': None,
                       'restarting': False, 'avg_request': None, 'razvedka': None, 'feeds': {}}
        self.odds_data = {}      # id матча odds.ru -> {рынок: (ответ, когда)}
        self.direct_values = {}  # прямые цены контор: ключ -> строка
        self.direct_cover = {}   # контора -> матчи odds.ru, по которым есть прямые цены
        self.restart_requested = False
        self.razvedka_requested = False
        self.manual_q = []       # -92: счёт, введённый владельцем: (match_id, part, h, a)
        self.margins = {}        # (контора, рынок) -> [сумма, число строк]
        self.pin_fair = {}       # id матча odds.ru -> честные цены Pinnacle с его сайта

    def snapshot(self, journal=False):
        with self.lock:
            now = time.time()
            # пока прямая линия конторы жива, её цены с odds.ru не показываются вовсе: они отстают
            # (21.11: odds.ru 2.85 при 2.50 на сайте PARI), а матчи, которые не удалось сопоставить, всё равно не сверены
            alive = {n for n, f in self.status['feeds'].items() if n != 'Pinnacle' and f.get('last_ok')
                     and now - f['last_ok'] < 90}
            vals = [v for v in self.values.values() if v['bookmaker'] not in alive]
            vals += [v for v in self.direct_values.values() if journal or (v['bookmaker'] not in JOURNAL_ONLY
                     and split_fam(event_of(v))[0] not in JOURNAL_FAMS and not v.get('jo'))]
            vals.sort(key=lambda v: -v['ev'])
            rows = []
            for v in vals:
                m = self.matches.get(v['match_id'], {})
                if m and m.get('start', 0) < now + 60:
                    continue
                rows.append(dict(v, age=int(now - (v.get('odds_ts') if v['bookmaker'] == 'Олимп' and v.get('odds_ts')
                                                  else v['updated'])),   # -115: у Олимпа — когда цена матча снята (опрос по очереди) held=int(now - v['first_seen']),
                                 match=v.get('bk_title') or m.get('title', ''), league=m.get('league', ''),
                                 start=m.get('start_str', ''), start_ts=m.get('start', 0), url=m.get('url', ''),
                                 source=v.get('source', 'odds.ru'),
                                 pin_age=int(now - v['pin_ts']) if v.get('pin_ts') else None,
                                 bet=bet_info(dict(v, match=v.get('bk_title') or m.get('title', '')))[0],
                                 where=bet_info(dict(v, match=v.get('bk_title') or m.get('title', '')))[1],
                                 kind=bet_kind(event_of(v))[0], kc=bet_kind(event_of(v))[1],
                                 view=bet_view(event_of(v), v.get('outcome')),
                                 chance=round(chance_rel(v['odds'], v['fair'], v.get('p_win'), v.get('p_push'))[0], 4),
                                 rel=round(chance_rel(v['odds'], v['fair'], v.get('p_win'), v.get('p_push'))[1], 4)))
            tracked = len(self.matches)
            fresh = sum(1 for m in self.matches.values() if m.get('last_update') and now - m['last_update'] < 300)
            near = [now - m['last_update'] for m in self.matches.values()
                    if m.get('last_update') and 0 < m.get('start', 0) - now < 3 * 3600 and not m.get('no_pin')]
            st = dict(self.status, tracked=tracked, fresh=fresh, now=now_str(),
                      near=len(near), near_age=int(sum(near) / len(near)) if near else None,
                      near_max=int(max(near)) if near else None)
            marg = {}
            for (bk, market), (sm, n) in self.margins.items():
                marg.setdefault(bk, {})[MARKET_NAMES.get(market, market)] = [round(100 * sm / n, 1), n]
        return {'values': rows, 'status': st, 'margins': marg, 'mine': MY_BOOKMAKERS}


def now_str():
    return datetime.datetime.now(MSK).strftime('%d.%m %H:%M:%S')


STATE = State()
MY_BOOKMAKERS = []
STATS_DB = None
EXT_VER = 121        # -121: версия сопоставления итогов внешних сайтов (ext_scores.ver)
COLLECTOR = None     # работающий сборщик (для строки о Sofascore в окне и отчёта)
STATS_STAKE = 100

# ---------------------------------------------------------------- база для учёта (CLV потом)

DB_TIMEOUT = 30          # -137: сколько секунд ждать, пока база занята другой частью программы (было 5 — «database is locked»)


def db_connect(**kw):
    """-137 (владелец 26.11, снимок: «ошибка: database is locked»): база открывается тремя частями программы — цикл,
    окно (/api/state раз в 3 с с каждого открытого окна и телефона), статистика football-data. Журнал WAL: чтение окна не
    мешает записи цикла и наоборот; если всё же занято — ждать до 30 с, а не 5."""
    con = sqlite3.connect(str(HERE / 'stavki.sqlite3'), timeout=DB_TIMEOUT, **kw)
    try:
        con.execute('PRAGMA journal_mode=WAL')
        con.execute('PRAGMA synchronous=NORMAL')   # с WAL надёжно и быстрее: база цела и при падении программы
    except sqlite3.OperationalError as e:
        log('база: журнал WAL не включён — ' + str(e)[:80])
    return con


def db_open():
    con = db_connect(check_same_thread=False)
    con.execute('CREATE TABLE IF NOT EXISTS pin (ts REAL, match_id INT, market TEXT, raw TEXT)')
    con.execute('CREATE TABLE IF NOT EXISTS value_seen (match_id INT, market TEXT, outcome TEXT, bookmaker TEXT,'
                ' first_seen REAL, last_seen REAL, best_ev REAL, odds_at_best REAL, fair_at_best REAL,'
                ' PRIMARY KEY (match_id, market, outcome, bookmaker))')
    con.execute('CREATE TABLE IF NOT EXISTS matches (match_id INT PRIMARY KEY, title TEXT, league TEXT,'
                ' start_ts REAL, url TEXT)')
    for col in ('home_en', 'away_en'):
        try:
            con.execute(f'ALTER TABLE matches ADD COLUMN {col} TEXT')
        except sqlite3.OperationalError:
            pass
    # статистика сыгранных матчей (football-data.co.uk): счёт тайма, угловые, карточки, фолы, удары
    con.execute('CREATE TABLE IF NOT EXISTS stats (div TEXT, date TEXT, home TEXT, away TEXT, fthg INT, ftag INT,'
                ' hthg INT, htag INT, hc INT, ac INT, hy INT, ay INT, hf INT, af INT, hs INT, as_ INT, hst INT, ast INT,'
                ' PRIMARY KEY (div, date, home, away))')
    con.execute('CREATE TABLE IF NOT EXISTS results (match_id INT PRIMARY KEY, home INT, away INT, ts REAL)')
    # бумага с 21.11 (версия -8): одна ставка на событие (матч + рынок) для каждого способа отбора,
    # в конторе с лучшим кф; цены с сайта конторы и с odds.ru считаются раздельно
    con.execute('CREATE TABLE IF NOT EXISTS paper2 (id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL, match_id INT,'
                ' title TEXT, league TEXT, start_ts REAL, strategy TEXT, event TEXT, src TEXT, bookmaker TEXT,'
                ' market_name TEXT, outcome TEXT, line REAL, odds REAL, fair REAL, ev REAL, rel REAL, pin_age REAL,'
                ' status TEXT DEFAULT "open", profit REAL, closing_fair REAL, clv REAL, settled REAL,'
                ' UNIQUE (match_id, event, strategy, src))')
    # журнал CLV: каждая подходящая ставка каждой моей конторы — по первой увиденной цене
    con.execute('CREATE TABLE IF NOT EXISTS cand (match_id INT, bookmaker TEXT, src TEXT, market_name TEXT,'
                ' outcome TEXT, line REAL, start_ts REAL, first_seen REAL, odds REAL, fair REAL, ev REAL,'
                ' pin_age REAL, closing_fair REAL, clv REAL, done INT DEFAULT 0,'
                ' PRIMARY KEY (match_id, bookmaker, market_name, outcome))')
    for t in ('cand', 'paper2'):
        try:
            con.execute(f'ALTER TABLE {t} ADD COLUMN fam TEXT')
        except sqlite3.OperationalError:
            pass                               # столбец уже есть
    for col in ('tsec', 'tdir', 'tupd'):        # таймер матча из лайва Фонбета (timerSeconds/Direction/UpdateTimestampMsec)
        try:
            con.execute(f'ALTER TABLE bk_scores ADD COLUMN {col} REAL')
        except sqlite3.OperationalError:
            pass
    try:                                       # страница матча у конторы — кнопка «к конторе» у идущего матча
        con.execute('ALTER TABLE paper2 ADD COLUMN bk_url TEXT')
    except sqlite3.OperationalError:
        pass
    try:                                       # -108: сколько секунд было цене конторы, когда строка записана в журнал
        con.execute('ALTER TABLE cand ADD COLUMN odds_age REAL')
    except sqlite3.OperationalError:
        pass
    for t in ('cand', 'paper2'):               # -84: когда снята цена закрытия Pinnacle (насколько она свежая к началу)
        try:
            con.execute(f'ALTER TABLE {t} ADD COLUMN close_ts REAL')
        except sqlite3.OperationalError:
            pass
    for col in ('res_h', 'res_a', 'early'):    # фактический счёт, по которому рассчитана ставка (голы/тайм/угловые);
        try:                                   # early — -101: рассчитана досрочно по счёту лайва (итог ещё не пришёл)
            con.execute(f'ALTER TABLE paper2 ADD COLUMN {col} INT')
        except sqlite3.OperationalError:
            pass
    # -139: досрочно закрытая ставка — на какой минуте (early_at) и при каком счёте (early_h/early_a); остаются и после итога
    for col, typ in (('early_at', 'TEXT'), ('early_h', 'INT'), ('early_a', 'INT')):
        try:
            con.execute(f'ALTER TABLE paper2 ADD COLUMN {col} {typ}')
        except sqlite3.OperationalError:
            pass
    # счёт из лайва Фонбета/PARI (eventMiscs): матч, первый тайм, угловые — расчёт ставок любой лиги
    con.execute('CREATE TABLE IF NOT EXISTS bk_events (event_id INT PRIMARY KEY, match_id INT)')
    con.execute('CREATE TABLE IF NOT EXISTS bk_scores (match_id INT, part TEXT, s1 INT, s2 INT, comment TEXT,'
                ' ts REAL, tsec REAL, tdir REAL, tupd REAL, PRIMARY KEY (match_id, part))')
    # Sofascore / FotMob: счёт основного времени, тайм, угловые — запасной источник для расчёта
    con.execute('CREATE TABLE IF NOT EXISTS ext_scores (match_id INT PRIMARY KEY, src TEXT, ext_id TEXT, ft1 INT,'
                ' ft2 INT, ht1 INT, ht2 INT, c1 INT, c2 INT, done INT DEFAULT 0, tries INT DEFAULT 0, last_try REAL)')
    con.execute('CREATE TABLE IF NOT EXISTS sofa_link (match_id INT PRIMARY KEY, url TEXT, tries INT, last_try REAL)')
    try:                                       # -121: итог перепроверен новым сопоставлением (номер версии)
        con.execute('ALTER TABLE ext_scores ADD COLUMN ver INT DEFAULT 0')
    except sqlite3.OperationalError:
        pass
    # -92 (владелец 22.11: угловые Чоннам — Ансан «всё ждёт и ждёт»): счёт угловых/тайма, введённый владельцем вручную,
    # когда ни один источник его не дал (FotMob без статистики, Sofascore не пускает, в потоке PARI угловых не было)
    # -114 (штурм 22.11, владелец «да»): бумажные экспрессы из «Меньше» инд. тоталов угловых — без акций (страховки нет);
    # налог берётся один раз с выигрыша экспресса, перевес ног перемножается. legs — JSON ног; mult — во сколько раз вернулась
    # ставка (0 — проигрыш); legs_now — сколько матчей с подходящей ногой в момент сборки (поток по часам и дням недели)
    con.execute('CREATE TABLE IF NOT EXISTS expr (id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL, size INT,'
                ' bookmaker TEXT, legs TEXT, odds REAL, ev_prod REAL, status TEXT DEFAULT "open", mult REAL,'
                ' settled REAL, legs_now INT)')
    if 'kind' not in [r[1] for r in con.execute('PRAGMA table_info(expr)')]:
        con.execute('ALTER TABLE expr ADD COLUMN kind TEXT')       # -130: ЭА/ЭБ — экспрессы Олимпа; пусто — угловые (-114)
    # -130 (Совет 26.11: «главный неизвестный — держится ли цена, пока владелец ставит руками»): цена каждой ноги экспресса
    # и ставки «У» ещё раз через 60/90/120 с; -1 — Олимп за это время цену не обновлял, 0 — исхода больше нет
    con.execute('CREATE TABLE IF NOT EXISTS leg_check (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, ref INT,'
                ' match_id INT, fam TEXT, outcome TEXT, line REAL, odds0 REAL, t0 REAL, o60 REAL, o90 REAL, o120 REAL)')
    con.execute('CREATE TABLE IF NOT EXISTS manual_scores (match_id INT, part TEXT, h INT, a INT, ts REAL,'
                ' PRIMARY KEY (match_id, part))')
    # счёт и угловые идущих матчей с FotMob — когда у Фонбета в лайве угловых нет (владелец 22.11: «на FotMob вижу, в программе нет»)
    con.execute('CREATE TABLE IF NOT EXISTS ext_live (match_id INT PRIMARY KEY, ft1 INT, ft2 INT, c1 INT, c2 INT, ts REAL)')
    if 'fin' not in [r[1] for r in con.execute('PRAGMA table_info(ext_live)')]:
        con.execute('ALTER TABLE ext_live ADD COLUMN fin INT')     # -63: FotMob считает матч оконченным
    if 'note' not in [r[1] for r in con.execute('PRAGMA table_info(ext_live)')]:
        con.execute('ALTER TABLE ext_live ADD COLUMN note TEXT')   # -144: FotMob пишет «перенесён / отменён / прерван»
    if 'void' not in [r[1] for r in con.execute('PRAGMA table_info(paper2)')]:
        con.execute('ALTER TABLE paper2 ADD COLUMN void INT')      # -144: матч не состоялся — возврат
    if 'fin_ts' not in [r[1] for r in con.execute('PRAGMA table_info(bk_scores)')]:
        con.execute('ALTER TABLE bk_scores ADD COLUMN fin_ts REAL')  # -175: когда в счёте матча впервые появилось «ИТОГ»
    for t in ('paper2', 'cand'):                                   # -172: на сколько с цена конторы новее цены Pinnacle
        if 'pin_lag' not in [r[1] for r in con.execute(f'PRAGMA table_info({t})')]:
            con.execute(f'ALTER TABLE {t} ADD COLUMN pin_lag REAL')
    con.execute('CREATE INDEX IF NOT EXISTS pin_idx ON pin (match_id, market, ts)')
    con.execute('DELETE FROM pin WHERE ts < ?', (time.time() - 4 * 86400,))   # цены старше 4 дней не нужны
    con.commit()
    migrate_old_paper(con)
    try:
        backfill_new_strategies(con)
    except Exception as e:
        log('способы Г/Д по журналу: ' + str(e)[:150])
    try:
        copy_view_rows(con)
    except Exception as e:
        log('перенос таблиц П/Р в С/Т: ' + str(e)[:150])
    return con


def copy_view_rows(con):
    """-126 (владелец 24.11: «ты сохранишь тут то, что осталось, убрав лишнее?»): новые видимые таблицы без МАТЧА начинаются
    с того, что уже было в прежних: С ← ставки П на угловые и 1-й тайм, Т ← то же из Р (перед матчем; иначе Т пришлось бы
    копить с нуля). Выбор ставки в событии угловых/1-го тайма у П и С (Р и Т) одинаков — это те же самые ставки.
    Один раз: только если у нового способа ещё нет ни одной ставки."""
    cols = [r[1] for r in con.execute('PRAGMA table_info(paper2)') if r[1] not in ('id', 'strategy')]
    part = "(substr(COALESCE(fam, event), 1, 2) = 'c_' OR substr(COALESCE(fam, event), 1, 3) = 'h1_')"
    n = 0
    for src_code, dst_code in (('П', 'С'), ('Р', 'Т')):
        if con.execute('SELECT 1 FROM paper2 WHERE strategy=? LIMIT 1', (dst_code,)).fetchone():
            continue
        n += con.execute(f"INSERT OR IGNORE INTO paper2 (strategy, {', '.join(cols)}) SELECT ?, {', '.join(cols)}"
                         f" FROM paper2 WHERE strategy=? AND {part}", (dst_code, src_code)).rowcount
    con.commit()
    if n:
        log(f'таблицы без МАТЧА: перенесено {n} ставок из П/Р')


def pick_for_strategies(rows):
    """rows — строки «ставка в конторе»; возвращает [(способ, строка)]: по одной на событие и источник цены"""
    groups = {}
    for v in rows:
        pre, base = split_fam(event_of(v))
        if base not in SETTLEABLE or pre in JOURNAL_FAMS:
            continue                           # первый тайм и угловые рассчитываются по лайву конторы или football-data
        groups.setdefault((v['match_id'], event_group(event_of(v)), v['src']), []).append(v)
    out = []
    for vs in groups.values():
        for code, _desc, cond, key in STRATEGIES:
            if key == 'match':
                continue
            c = [v for v in vs if cond(v)]
            if c:
                out.append((code, max(c, key=lambda v: (v[key], v['odds']))))
    # -122: способ «одна ставка на матч» — лучшая по надёжности среди всех событий матча (запись — только если у матча
    # ещё нет ставки этого способа, проверяет record_paper / backfill)
    for code, _desc, cond, key in STRATEGIES:
        if key != 'match':
            continue
        by = {}
        for vs in groups.values():
            for v in vs:
                if cond(v):
                    by.setdefault((v['match_id'], v['src']), []).append(v)
        for c in by.values():
            out.append((code, max(c, key=lambda v: (v['rel'], v['odds']))))
    return out


ONE_PER_MATCH = {c for c, _d, _f, k in STRATEGIES if k == 'match'}


def backfill_new_strategies(con, codes=('Г', 'Д', 'Е', 'Ж', 'З', 'К', 'Н', 'П')):
    """-103: новые способы проверки — один раз задним числом по журналу cand (там первая цена каждой ставки от 3%;
    для «Г» берутся только случаи, где уже первая цена была от 8%). Дальше они пишутся вживую, как остальные."""
    have = {c for (c,) in con.execute('SELECT DISTINCT strategy FROM paper2')}
    codes = tuple(c for c in codes if c not in have)       # заполняется задним числом только способ, у которого ещё пусто
    if not codes:
        return
    meta = {m: (t, lg) for m, t, lg in con.execute('SELECT match_id, title, league FROM matches')}
    rows = []
    for r in con.execute('SELECT first_seen, match_id, bookmaker, src, market_name, outcome, line, start_ts, odds, fair,'
                         ' ev, pin_age, fam, odds_age FROM cand WHERE fair IS NOT NULL AND odds IS NOT NULL').fetchall():
        v = dict(zip(['created', 'match_id', 'bookmaker', 'src', 'market_name', 'outcome', 'line', 'start_ts', 'odds',
                      'fair', 'ev', 'pin_age', 'market', 'odds_age'], r))
        if v['bookmaker'] in JOURNAL_ONLY:
            continue
        if v['bookmaker'] == 'Олимп' and (v['odds_age'] is None or v['odds_age'] > OLIMP_MAX_AGE):
            continue                           # -122: старые строки Олимпа без проверки свежести цены — не берём
        v['match'], v['league'] = meta.get(v['match_id'], ('', ''))
        v['chance'], v['rel'] = chance_rel(v['odds'], v['fair'])
        rows.append(v)
    picks = []
    one = set()
    for t in sorted({v['created'] for v in rows}):
        for code, v in pick_for_strategies([v for v in rows if v['created'] == t]):
            if code in codes:
                if code in ONE_PER_MATCH:
                    if (code, v['match_id'], v['src']) in one:
                        continue
                    one.add((code, v['match_id'], v['src']))
                picks.append((code, v))
    n = 0
    for code, v in picks:
        n += con.execute('INSERT OR IGNORE INTO paper2 (created, match_id, title, league, start_ts, strategy, event, src,'
                         ' bookmaker, market_name, outcome, line, odds, fair, ev, rel, pin_age, fam) VALUES'
                         ' (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                         (v['created'], v['match_id'], v['match'], v['league'], v['start_ts'], code,
                          event_group(event_of(v)), v['src'], v['bookmaker'], v['market_name'], v['outcome'], v['line'],
                          v['odds'], v['fair'], v['ev'], v['rel'], v.get('pin_age'), event_of(v))).rowcount
    con.commit()
    if n:
        log(f'способы {"/".join(codes)}: по журналу записано задним числом {n} ставок')


def migrate_old_paper(con):
    """старые записи (каждая линия × каждая контора) пересчитываются в новую бумагу; старая таблица — в архив"""
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'paper' not in names or 'paper_old' in names:
        return
    rows = []
    for r in con.execute('SELECT created, match_id, title, league, start_ts, bookmaker, source, market_name, outcome,'
                         ' line, odds, fair, ev FROM paper ORDER BY created').fetchall():
        v = dict(zip(['created', 'match_id', 'match', 'league', 'start_ts', 'bookmaker', 'source', 'market_name',
                      'outcome', 'line', 'odds', 'fair', 'ev'], r))
        if not v['fair'] or not v['odds']:
            continue
        v['src'] = 'сайт' if v['source'] == 'сайт' else 'odds.ru'
        v['ev'] = v['odds'] / v['fair'] - 1
        v['chance'], v['rel'] = chance_rel(v['odds'], v['fair'])
        rows.append(v)
    picks = []
    for t in sorted({v['created'] for v in rows}):       # как при живой записи: побеждает первая подходящая цена
        picks += pick_for_strategies([v for v in rows if v['created'] == t])
    for code, v in picks:
        con.execute('INSERT OR IGNORE INTO paper2 (created, match_id, title, league, start_ts, strategy, event, src,'
                    ' bookmaker, market_name, outcome, line, odds, fair, ev, rel, pin_age) VALUES'
                    ' (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (v['created'], v['match_id'], v['match'], v['league'], v['start_ts'], code, event_of(v), v['src'],
                     v['bookmaker'], v['market_name'], v['outcome'], v['line'], v['odds'], v['fair'], v['ev'],
                     v['rel'], None))
    con.execute('ALTER TABLE paper RENAME TO paper_old')
    con.commit()
    log(f'бумажные ставки пересчитаны по новым правилам (старых строк: {len(rows)})')

# ---------------------------------------------------------------- окно программы

PAGE = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Ставки — можно ставить сейчас</title>
<style>
*{box-sizing:border-box}
body{font-family:Segoe UI,Arial,sans-serif;margin:0;background:#0f1419;color:#e6e6e6;-webkit-text-size-adjust:100%;text-size-adjust:100%}
header{position:sticky;top:0;z-index:40;padding:12px 20px;background:#151c24;border-bottom:1px solid #253040;display:flex;gap:18px;align-items:center;flex-wrap:wrap}
h1{font-size:20px;margin:0}
.st{font-size:12px;color:#8696a6}
.bad{color:#ff6b6b}
input{width:56px;background:#0f1419;color:#e6e6e6;border:1px solid #33414f;padding:3px 5px;border-radius:4px}
label{font-size:13px;color:#9fb0c0}
.ubtn{background:#2f7d4f;color:#fff;border:0;padding:7px 14px;border-radius:6px;font-size:14px;cursor:pointer}
.lbtn{background:#24313f;color:#cfd8e3;border:1px solid #33414f;padding:4px 10px;border-radius:6px;font-size:12px;cursor:pointer}
.ver{font-size:12px;color:#5f6e7c}
main{padding:16px 20px}
.cols{display:grid;grid-template-columns:repeat(3,minmax(300px,1fr));gap:16px;align-items:start}
@media(max-width:1000px){.cols{grid-template-columns:1fr}}
.col{background:#131a22;border-radius:10px;border-top:6px solid var(--c);min-height:120px}
.colh{display:flex;justify-content:space-between;align-items:baseline;padding:12px 14px 8px}
.bk{font-size:22px;font-weight:800;color:var(--c)}
.cnt{font-size:13px;color:#9fb0c0}
.feed{font-size:12px;padding:0 14px 10px;color:#8696a6}
.feed.ok{color:#5fd38d}.feed.warn{color:#d8a657}
.card{margin:0 10px 10px;background:#1a232d;border-radius:8px;padding:10px 12px;border-left:4px solid var(--c)}
.card.stale{opacity:.55}
.r1{display:flex;justify-content:space-between;align-items:baseline;gap:10px}
.mh{font-size:15px;font-weight:700}.mh a{color:#cfe1ff;text-decoration:none}
.var{display:grid;grid-template-columns:1fr auto auto;gap:4px 12px;align-items:baseline;padding:7px 0 6px;border-top:1px solid #26313d;margin-top:6px}
.var>div:first-child{min-width:0}
.bl{white-space:nowrap;overflow:hidden;font-size:16px}.var.best .bl{font-size:18px}.bl .bet,.bl .odd{font-size:1em}
.star{color:#f2c230;font-size:12px;font-weight:700;margin-right:4px}
.kind{display:inline-block;font-size:13px;font-weight:800;padding:2px 8px;border-radius:5px;margin-bottom:3px;color:#111;background:#4cd18a}
.kind.h1{background:#5ab0ff}.kind.c{background:#f2c230}
.ch{font-size:20px;font-weight:800;color:#fff;text-align:right;white-space:nowrap}
.ch small{font-size:11px;color:#8696a6;font-weight:400;display:block;text-align:right}
.var .ev{font-size:15px;text-align:right}
.var .need{grid-column:1/4;margin-top:0;font-size:12px}
.var:not(.best){opacity:.85}
.bet{font-size:18px;font-weight:700}
.odd{font-size:18px;font-weight:800;color:#fff;margin-left:10px}.kf{font-size:.7em;font-weight:600;color:#8b98a5;margin-right:3px}
.ev{font-size:20px;font-weight:800;color:#5fd38d;white-space:nowrap}
.m{font-size:14px;margin-top:4px}
.m a{color:#cfe1ff;text-decoration:none}
.sm{font-size:12px;color:#8696a6;margin-top:3px}
.need{font-size:13px;margin-top:6px;color:#cfd8e3}
.src{font-size:12px;margin-top:3px}
.src.ok{color:#5fd38d}.src.warn{color:#d8a657}
.empty{padding:6px 14px 16px;color:#7d8b99;font-size:13px}
.sec{display:flex;align-items:center;gap:12px;background:#1b2430;border-radius:10px;padding:10px 14px;margin:14px 0 10px;cursor:pointer;user-select:none}
.sec:hover{background:#212c3a}.sec .bkn{min-width:26px;text-align:center;font-size:15px;font-weight:800;color:#fff;background:var(--c);border-radius:6px;padding:2px 7px}.sec .ar{color:#8b98a5;width:16px}.sec .kind{font-size:14px;margin:0;padding:3px 10px;min-width:96px;text-align:center;box-sizing:border-box}.sec .sn{color:#aab4be;font-size:14px}.sec .sn b{color:#fff}
.top{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}.tl{min-width:0}
.mh .th{color:#9be15d}.mh .ta{color:#c69cff}.mh .td{color:#6b7785}
.lgl{display:flex;gap:6px;align-items:center;margin-top:4px;flex-wrap:wrap}
.lgl .cty{font-size:11px;font-weight:800;color:#0f1419;background:#9fb3c8;border-radius:4px;padding:1px 6px;text-transform:uppercase;letter-spacing:.3px}
.lgl .cty:empty{display:none}.lgl .lgn{font-size:13px;font-weight:700;color:#e6e6e6}
.mo{display:grid;grid-template-columns:repeat(3,auto);gap:2px 10px;font-size:12px;color:#8b98a5;padding:4px 8px;background:#141920;border-radius:6px;white-space:nowrap}
.mo b{color:#e6e6e6}.mo .h b{color:#9be15d}.mo .a b{color:#c69cff}
.bet{background:#232a34;border-radius:8px;padding:6px 10px 8px;margin-top:10px;border:1px solid #2e3744}
.mkt{font-size:11px;color:#7fd1b9;font-weight:700;text-transform:uppercase;letter-spacing:.3px}
a.btn{display:flex;justify-content:space-between;align-items:center;gap:10px;background:#353c48;border-radius:6px;padding:8px 12px;margin-top:6px;border-left:4px solid #5d6876;text-decoration:none;color:#e6e6e6}
a.btn:hover{background:#3d4553}a.btn.h{border-left-color:#9be15d}a.btn.a{border-left-color:#c69cff}a.btn.best{box-shadow:0 0 0 2px #f2c230 inset}
a.btn .nm{font-size:15px;white-space:nowrap;overflow:hidden;min-width:0;text-decoration:underline;text-decoration-color:#ffffff33;text-underline-offset:3px}
a.btn.h .nm{color:#9be15d}a.btn.a .nm{color:#c69cff}a.btn .od{font-size:16px;font-weight:800;flex:none}
.info{display:flex;flex-wrap:wrap;gap:2px 12px;font-size:12px;color:#9aa6b2;margin:5px 2px 0}.info b{color:#e6e6e6}.info .evx{color:#5fd38d;font-weight:800}
.okm{color:#5fd38d;font-weight:800;font-size:14px}
/* -77 (владелец 22.11: «обведи цифры чёрной рамкой, чтобы читались лучше»): белый текст на цветных плашках — с чёрным контуром */
.sec .bkn,.livebtn,.bkbtn{text-shadow:-1px -1px 0 #000,1px -1px 0 #000,-1px 1px 0 #000,1px 1px 0 #000,0 0 2px #000}.bkbtn{white-space:nowrap}
.lvr td{border:none!important;background:none!important;padding:0 0 4px!important;text-align:center}.livebtn{display:inline-block;margin-left:40px;vertical-align:2px;font-size:13px;line-height:18px;background:#e5484d;color:#fff;font-weight:700;padding:3px 12px;border-radius:12px;cursor:pointer;text-decoration:none!important}.livebtn.off{background:#3a4250;color:#9aa4b2;cursor:default}
.updon{display:inline-block;background:#c9a400;color:#111;padding:7px 14px;border-radius:6px;font-size:14px;animation:updb 1.2s ease-in-out infinite}@keyframes updb{50%{opacity:.6}}
.updok{display:inline-block;background:#2f7d4f;color:#fff;padding:7px 14px;border-radius:6px;font-size:14px}
.ptab .sh{display:none}
/* -79: вёрстка под телефон (владелец 22.11) */
@media(max-width:700px){
 header{padding:8px 10px;gap:8px}header h1{font-size:18px}main{padding:8px!important}
 .sec{flex-wrap:wrap;gap:6px}.sec .kind{min-width:auto}
 .pp{padding:10px!important}.pp h2{font-size:15px}
 .pp .ptab th,.pp .ptab td{padding:6px 3px;font-size:13px}.pp .ptab th{font-size:10px}.ptab tr.sub td:first-child{padding-left:14px}
 .ptab .gn{display:none}.ptab .lg{display:none}.ptab .sh{display:inline}.pp .ptab td{font-size:13px}.ptab td:last-child{white-space:nowrap;font-size:12px}
 .ptab tr.sub td:first-child{font-size:12px}.ptab .num{min-width:14px;padding:1px 3px}.ptab tr.grp .kind.ks{min-width:0;font-size:11px;padding:2px 6px}
 #pop{padding:0}.mbox{max-height:100vh;height:100vh;border-radius:0}
 .mt tr:first-child{display:none}.mt tr{display:block;border-bottom:1px solid #2a3542;padding:6px 4px}
 .mt td{display:inline-block;border:0!important;padding:2px 6px!important;vertical-align:middle}
 .mt td:first-child,.mt td.bcell,.mt td.rcell{display:block;width:auto;max-width:none}.mt tr.mg td{display:block}
 .mt.ext tr.exl{border-left:3px solid #ffd400}.mt.ext tr.exh td{display:block}.mt.ext tr.exsp{border:0;padding:4px}
 .bet .bl{font-size:14px}.mo{font-size:11px}
 .pp{padding:8px!important}.pp .ptab th,.pp .ptab td{padding:5px 2px}.ptab .chev{width:12px}
 .ptab tr.sub td:first-child{padding-left:8px;white-space:nowrap}.ptab tr.grp td:first-child{white-space:nowrap}
 .ptab tr.grp .kind.ks{font-size:10px;padding:2px 4px;min-width:0!important}
 .ptab th{width:auto!important}
 header{position:static}.livebtn{margin-left:8px}header h1{font-size:16px}header .st{font-size:11px}
}
/* -80: телефон — три колонки контор, короткие карточки */
.mcols{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:5px;align-items:start;margin-bottom:6px}
.mcol{min-width:0}
.mch{font-size:13px;font-weight:800;color:var(--c);border-bottom:3px solid var(--c);padding:0 2px 3px;margin-bottom:5px;white-space:nowrap;overflow:hidden}
.mem{font-size:11px;color:#6b7785;padding:4px 2px}
.mc{background:#1a232d;border-radius:7px;padding:6px 5px 5px;margin-bottom:5px}.mc.stale{opacity:.55}
.mtm{display:block;text-decoration:none;font-size:12px;font-weight:700;line-height:15px}
.mtm span{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.mtm .th{color:#9be15d}.mtm .ta{color:#c69cff}
.mw{font-size:10px;color:#8696a6;margin:1px 0 2px}
.mcol a.bet.mb{display:block;background:#353c48;border-radius:6px;padding:3px 5px 4px;margin:4px 0 0;border:0;border-left:3px solid #5d6876;text-decoration:none;color:#e6e6e6;font-size:inherit;font-weight:400}
.mcol a.bet.mb.h{border-left-color:#9be15d}.mcol a.bet.mb.a{border-left-color:#c69cff}.mcol a.bet.mb.best{box-shadow:0 0 0 2px #f2c230 inset}
.mcol a.bet.mb.nbet{box-shadow:0 0 0 2px #ffd400 inset,0 0 8px #ffd40088}
.mk{font-size:9px;font-weight:800;color:#7fd1b9;letter-spacing:.2px;white-space:nowrap;overflow:hidden}.mk .star{font-size:10px;margin:0}
.mr{display:flex;justify-content:space-between;align-items:baseline;gap:4px}
.mbt{font-size:14px;font-weight:700;white-space:nowrap;overflow:hidden;min-width:0}.mod{flex:none}.mb.h .mbt{color:#9be15d}.mb.a .mbt{color:#c69cff}.mod{font-size:14px;font-weight:800;color:#fff}
.mi{display:flex;gap:4px;align-items:center;font-size:11px;margin-top:1px}.mi .evx{color:#5fd38d;font-weight:800}.mi .chp{padding:0 4px;font-size:10px}
tr.chg>td{background:#ffd40026!important;box-shadow:inset 0 0 0 2px #ffd400aa!important;animation:chgf 1.2s ease-in-out infinite}@keyframes chgf{50%{background:#ffd40059!important}}
td.dch{background:#ffd4001f!important;box-shadow:inset 0 0 0 2px #ffd400!important}td.dch.dneg{background:transparent!important;box-shadow:none!important;outline:2px dashed #ffd400;outline-offset:-3px}
.dl{font-size:11px;font-weight:800;color:#ffd400;margin-left:4px;white-space:nowrap;text-shadow:0 0 2px #000}
@media(max-width:700px){.dl{display:block;margin-left:0;font-size:10px;line-height:1.1}}
.bet.nbet{border:2px solid #ffd400;box-shadow:0 0 12px #ffd40055}.newb2{font-size:11px;font-weight:800;color:#111;background:#ffd400;border-radius:4px;padding:1px 6px;animation:blink 1.2s ease-in-out infinite}
.ptab .num{cursor:pointer;display:inline-block;min-width:22px;padding:1px 6px;border-radius:5px;text-decoration:underline;text-decoration-color:#ffffff40;text-underline-offset:3px}.ptab .num:hover{background:#3a4a5e}
.fact{font-size:12px;color:#aab4be;margin-top:2px}.ewhen{color:#ffd166;margin-top:2px}.livem{color:#ff6b6b;font-weight:700;font-size:13px}.fact b{color:#fff}
#pop{display:none;position:fixed;inset:0;background:#000a;z-index:50;align-items:flex-start;justify-content:center;padding:40px 16px}
.mbox{background:#131a22;border:1px solid #2e3744;border-radius:12px;max-width:1100px;width:100%;max-height:85vh;display:flex;flex-direction:column}
.mhd{display:flex;justify-content:space-between;align-items:center;padding:12px 16px;border-bottom:1px solid #2a3542;font-size:16px}
.mx{cursor:pointer;font-size:20px;color:#8b98a5;padding:0 6px}.mx:hover{color:#fff}.mbody{overflow:auto;padding:6px 12px 12px}
.mt{width:100%;border-collapse:collapse;font-size:14px}.mt th{font-size:12px;color:#8b98a5;text-align:left;padding:6px 8px;border-bottom:1px solid #2a3542}
.mt td{padding:7px 8px;border-bottom:1px solid #1e2732;vertical-align:top}.mt .th{color:#9be15d;font-weight:600}.mt .ta{color:#c69cff;font-weight:600}
.mt tr.mg td{background:#1b2430;padding:6px 8px;border-bottom:none}.lft{color:#ffd400;font-weight:700;font-size:13px}
.bt{font-weight:700}.mlink{text-decoration:underline;text-decoration-color:#ffffff40;text-underline-offset:3px}
.mt td.bcell{white-space:nowrap}.mform{margin-top:4px}.mform span{white-space:nowrap}.mform input{width:38px;padding:2px 4px;background:#0f141b;color:#e8eef5;border:1px solid #3a4656;border-radius:4px}.mform button{padding:2px 8px;cursor:pointer}.mform .voidb{margin-top:5px;font-size:12px}.mt td.rcell{width:120px;max-width:140px;font-size:13px}.mt .bkbtn{margin-left:0}
a.bkbtn,span.bkbtn{display:inline-block;margin-left:6px;font-size:11px;font-weight:800;color:#fff;background:var(--c);border-radius:5px;padding:1px 7px;text-decoration:none;vertical-align:1px}.bt.h{color:#9be15d}.bt.a{color:#c69cff}
/* -150 */.rprog{display:inline-block;min-width:260px;vertical-align:middle;margin-left:8px;font-size:13px}.rprog .bar{height:8px;background:#1b2533;border-radius:4px;overflow:hidden;margin-top:4px}.rprog .bar i{display:block;height:100%;background:#338ced;transition:width .3s}.rprog.ok{color:#5fd47a}.rprog.err{color:#ff7a7a}a.rbtn.busy{background:#3a4a5e;pointer-events:none}
a.rbtn{display:inline-block;background:#2b6cb0;color:#fff;font-weight:700;border-radius:8px;padding:8px 14px;text-decoration:none}a.rbtn:hover{background:#3182ce}
.info .hich{background:#ffd400;color:#111;border-radius:5px;padding:0 6px;font-weight:700}.info .hich b{color:#111}
.info .loch{background:#e5484d;color:#fff;border-radius:5px;padding:0 6px;font-weight:700}.info .loch b{color:#fff}
.info .midch{background:#2f3d4f;color:#c9d6e3;border-radius:5px;padding:0 6px}
.chp{border-radius:5px;padding:1px 7px;font-weight:700}.chp.hich{background:#ffd400;color:#111}.chp.loch{background:#e5484d;color:#fff}.chp.midch{background:#2f3d4f;color:#c9d6e3}.bad2{color:#ffb454;font-weight:700}
.newb{font-size:12px;font-weight:800;color:#111;background:#ffd400;border-radius:6px;padding:3px 9px;animation:blink 1.2s ease-in-out infinite}
@keyframes blink{50%{opacity:.45}}
.pp{background:#131a22;border-radius:10px;padding:12px 16px;margin-bottom:16px;overflow-x:auto}
.pp h2{font-size:16px;margin:0 0 6px}
.big{font-size:15px}
.pos{color:#5fd38d}.neg{color:#ff6b6b}.mu{color:#6b7785}
.ptab{width:100%;border-collapse:collapse;font-size:15px;margin-top:6px}
.pvsw{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:6px 0 2px}.pvb{background:#1d2433;color:#cfd6e4;border:1px solid #39465e;border-radius:8px;padding:6px 14px;font-size:14px;font-weight:600;cursor:pointer}.pvb.on{background:#2b5fd9;color:#fff;border-color:#2b5fd9}.pvh{color:#8a94a8;font-size:13px}
.gico{display:inline-block;margin-left:8px;padding:0 5px;border-radius:5px;background:#0f151c;border:1px solid #39465e;font-size:13px;line-height:20px;cursor:pointer}.gico:hover{border-color:#338ced;background:#162538}
.gcard{background:#0f151c;border:1px solid #273140;border-radius:10px;padding:10px 12px 6px;margin:0 0 12px;position:relative}
.gcard h3{margin:0;font-size:16px;color:#efefef}.gcard .gd{color:#9c9c9c;font-size:12px;margin:2px 0 6px}
.gcard .gs{font-size:13px;color:#cfd6e4;margin-bottom:4px}.gsec{color:#9c9c9c;font-size:13px;font-weight:700;margin:14px 0 8px;text-transform:uppercase;letter-spacing:.04em}
.gleg{display:flex;gap:16px;flex-wrap:wrap;font-size:13px;color:#cfd6e4;margin:2px 0 2px}.gleg i{display:inline-block;width:18px;height:3px;border-radius:2px;vertical-align:4px;margin-right:6px}
.gtip{position:absolute;pointer-events:none;background:#1d2433;border:1px solid #39465e;border-radius:6px;padding:5px 8px;font-size:12px;color:#e6e6e6;display:none;z-index:5;max-width:320px;white-space:normal}
.tdot{display:inline-block;width:9px;height:9px;border-radius:50%;background:#ffd400;margin-left:7px;vertical-align:2px;box-shadow:0 0 0 1px #000}
.mt.ext tr.exh td{background:#1b2533;border:1px solid #3a4a60;border-bottom:none;border-radius:8px 8px 0 0;font-size:13px;color:#cfd6e4;padding:7px 10px}
.mt.ext tr.exl td{border-left:0;border-right:0}.mt.ext tr.exl td:first-child{border-left:3px solid #ffd400}.mt.ext tr.exl td:last-child{border-right:1px solid #3a4a60}
.mt.ext tr.exlast td{border-bottom:1px solid #3a4a60}.mt.ext tr.exsp td{height:10px;background:transparent;border:none;padding:0}
.exb{display:inline-block;background:#ffd400;color:#111;font-weight:700;font-size:11px;border-radius:4px;padding:2px 7px;margin-right:6px}
.cpn{border:1px solid #2a3442;border-radius:8px;padding:6px 10px;margin:8px 0;background:#161d26}.cph{font-size:13px;color:#cfd6e4;margin-bottom:4px}.cpl{font-size:13px;color:#cfd6e4;padding:2px 0}.cpl a{color:#cfd6e4}.cpl .kind.ks{font-size:10px}
.pp .ptab th{font-size:12px;color:#8b98a5;font-weight:600;text-align:center;padding:6px 8px;border-bottom:1px solid #2a3542}
.pp .ptab td{font-size:15px;padding:8px 8px;text-align:center}
.ptab th:first-child,.ptab td:first-child{text-align:left}.ptab td:last-child{text-align:right;font-weight:700}.ptab th:last-child{text-align:right}
.ptab tr.grp td{background:#1e2834;font-weight:700;cursor:pointer;border-top:1px solid #2f3b49}.ptab tr.grp:hover td{background:#243040}
.ptab .chev{display:inline-block;width:18px;color:#8b98a5;font-size:13px}.ptab .gn{font-size:12px;color:#8b98a5;font-weight:400}
.pp .ptab tr.sub td{background:#141b23;font-size:14px}.ptab tr.sub td:first-child{padding-left:34px;color:#cdd5dd}
.ptab td.w{color:#5fd38d;font-weight:700}.ptab td.l{color:#ff6b6b;font-weight:700}.ptab td.p{color:#c9d1d9}
.ptab td:nth-child(3),.ptab td:nth-child(4),.ptab td:nth-child(5),.ptab th:nth-child(3),.ptab th:nth-child(4),.ptab th:nth-child(5){box-shadow:inset 0 0 0 999px rgba(90,176,255,.06)}
.ptab td:nth-child(2),.ptab th:nth-child(2),.ptab td:nth-child(3),.ptab th:nth-child(3),.ptab td:nth-child(6),.ptab th:nth-child(6),.ptab td:nth-child(9),.ptab th:nth-child(9),.ptab td:nth-child(11),.ptab th:nth-child(11){border-left:2px solid #34414f}
/* -87 (владелец 22.11: «эти поля сделать уже»): колонки исходов уже, вид ставки забирает остальное; «Расчёт» — жёлтым */
.ptab th:nth-child(2){width:110px}.ptab th:nth-child(3),.ptab th:nth-child(4),.ptab th:nth-child(5){width:105px}.ptab th:nth-child(6),.ptab th:nth-child(7),.ptab th:nth-child(8){width:80px}.ptab th:nth-child(9),.ptab th:nth-child(10){width:115px}.ptab th:nth-child(11){width:120px}.ptab td.mw,.ptab td.ml{font-weight:700;white-space:nowrap}
.ptab td.stl{color:#ffd400;font-weight:700}.ptab td.lvc{color:#ff6b6b;font-weight:700}
.ptab tr.taxr td:nth-child(2){border-left:2px solid #34414f}.ptab tr.taxr td:nth-child(3){border-left:2px solid #34414f;box-shadow:none}
.pp .ptab tr.tot td{border-top:2px solid #3a4756;font-weight:800;font-size:16px;background:#1b2430}
.pp .ptab tr.taxr td{background:#161d26;font-size:14px;color:#aab4be;border-top:1px dashed #34414f}.pp .ptab tr.taxr td.taxn{text-align:left;font-size:12px;color:#7d8b99}.pp .ptab tr.taxr td:last-child{font-size:15px}
.kind.ks{font-size:11px;padding:2px 7px;margin:0;vertical-align:1px;color:#111}
.ptab tr.grp .kind.ks{min-width:78px;text-align:center;box-sizing:border-box;display:inline-block}
.pp table td,.pp table th{font-size:12px;padding:3px 14px 3px 6px}
details{margin-top:26px;color:#9fb0c0}
summary{cursor:pointer;font-size:14px}
table{border-collapse:collapse;margin-top:8px}
td,th{padding:4px 16px 4px 8px;border-bottom:1px solid #222c38;font-size:13px;text-align:left}
</style></head><body>
<header><h1>Можно ставить сейчас</h1><span id="upd"></span>
<label>перевес от, % <input id="thr" type="number" step="0.5" value="5"></label>
<label>кф до <input id="mx" type="number" step="0.5" value="4"></label>
<span class="st" id="st">загрузка…</span></header>
<div id="pop"></div><main><div id="paper"></div><div id="cols"></div>
<details><summary>Настройки: Telegram, вход с телефона, автозапуск, отчёт для разработки</summary>
<p><a class="rbtn" id="rbtn" href="/api/report" download onclick="return dlReport(event)">Скачать отчёт для разработки</a> <span id="rprog" class="rprog"></span></p>
<p class="st">Telegram: <span id="tgst">—</span><span id="tgform"> · ключ бота из @BotFather: <input id="tgkey" style="width:340px">
<button class="lbtn" onclick="tgc()">Подключить Telegram</button></span></p>
<p class="st">Вход с телефона: <span id="phst">—</span><span id="phform"> · пароль (от 10 знаков): <input id="phpass" type="password" style="width:200px">
<button class="lbtn" onclick="phset()">Сохранить пароль</button> <span id="phmsg"></span></span></p>
<p class="st"><label><input type="checkbox" id="aust" onchange="fetch('/api/autostart',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({on:this.checked})})"> Запускать программу вместе с Windows</label> <span id="aumsg"></span></p><div id="more"></div></details></main>
<script>
const PAGE_VERSION='__VERSION__';
const COLORS={'Фонбет':'#e80024','PARI':'#00ad9b','Винлайн':'#fa6400','Олимп':'#be3026'};   // цвета с сайтов контор (снимки разведки 21.11; Олимп — шапка olimp.bet, снимок владельца 24.11)
function fmt(s){if(s==null)return '—';if(s<60)return s+' с';if(s<3600)return Math.floor(s/60)+' мин';return Math.floor(s/3600)+' ч '+Math.floor(s%3600/60)+' мин'}
function when(ts){const d=new Date(ts*1000),n=new Date();const hm=d.toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit',timeZone:'Europe/Moscow'});
 const dd=d.toLocaleDateString('ru-RU',{timeZone:'Europe/Moscow'}),nd=n.toLocaleDateString('ru-RU',{timeZone:'Europe/Moscow'});
 const left=Math.round((ts*1000-n)/60000);const l=left<60?('через '+left+' мин'):('через '+Math.floor(left/60)+' ч '+left%60+' мин');
 return (dd===nd?'сегодня ':dd.slice(0,5)+' ')+hm+' · '+l}
function betText(v){const t=(v.match||'').split(' — ');const mn=v.market_name||'';const i=mn.indexOf(': ');
 const pre=i>=0?mn.slice(0,i)+': ':'';const base=i>=0?mn.slice(i+2):mn;
 if(base==='1Х2'){if(v.outcome==='П1')return pre+'Победа: '+(t[0]||'хозяева');if(v.outcome==='П2')return pre+'Победа: '+(t[1]||'гости');return pre+'Ничья'}
 const f=v.outcome.match(/Ф([12]) \(([-+\d.]+)\)/);if(f)return pre+'Фора '+(f[1]==='1'?(t[0]||'хозяев'):(t[1]||'гостей'))+' '+f[2];
 const m=v.outcome.match(/(Больше|Меньше) \(([\d.]+)\)/);
 if(m){const bm=m[1]==='Больше'?'больше ':'меньше ';const what=pre==='Угловые: '?'Угловые ':'Голы ';const p2=pre==='Угловые: '?'':pre;
  if(base==='Инд. тотал хозяев')return p2+what+(t[0]||'хозяев')+' '+bm+m[2];
  if(base==='Инд. тотал гостей')return p2+what+(t[1]||'гостей')+' '+bm+m[2];return pre+'Тотал '+bm+m[2]}
 return mn+': '+v.outcome}
// у каждой ставки: ✓ — кф с сайта конторы и цена Pinnacle свежие; ⚠ — что именно не так
function okMark(v){const p=[];
 if(v.source!=='сайт')p.push('кф с odds.ru — сверить');else if(v.age>180)p.push('кф не обновлялся '+fmt(v.age));
 if(v.pin_age==null)p.push('нет цены Pinnacle');else if(v.pin_age>180)p.push('Pinnacle '+fmt(v.pin_age)+' назад');
 return p.length?'<span class="bad2">⚠ '+p.join(' · ')+'</span>':'<span class="okm" title="кф с сайта конторы и цена Pinnacle свежие">✓</span>'}
// -70 (владелец 22.11: «нажимаю на кнопку — не понимаю, запустилось обновление или нет»): сразу после нажатия — жёлтая
// мигающая надпись с секундомером; пока программа перезапускается, надпись остаётся; после — 20 с зелёное «✓ Обновлено».
let NOOK={};let UPDT=0;try{UPDT=+localStorage.getItem('updt')||0}catch(e){}
function startUpdate(v){UPDT=Date.now();try{localStorage.setItem('updt',UPDT);localStorage.setItem('updto',v)}catch(e){}
 showUpdating();post('/api/update')}
function showUpdating(){const u=document.getElementById('upd');const sec=Math.round((Date.now()-UPDT)/1000);
 u.innerHTML='<span class="updon" title="программа перезапускается, окно обновится само (обычно до минуты)">⏳ Обновляюсь… '+sec+' с</span>'}
async function tick(){
 const updating=UPDT&&Date.now()-UPDT<5*60000;
 if(updating)showUpdating();
 try{
  const r=await fetch('/api/state',{cache:'no-store'});const d=await r.json();const s=d.status;
  if(s.version!==PAGE_VERSION){try{if(UPDT)localStorage.setItem('updok',s.version);localStorage.removeItem('updt')}catch(e){}location.reload();return}
  syncStep(d);
  if(POPSEL==='G'&&Date.now()-GTS>30000)loadCharts();     // -145: открытое окно графиков обновляется само
  const u=document.getElementById('upd');
  let okv=null;try{okv=localStorage.getItem('updok')}catch(e){}
  if(okv&&okv===s.version){u.innerHTML='<span class="updok">✓ Обновлено</span>';
   setTimeout(()=>{try{localStorage.removeItem('updok')}catch(e){}},20000)}
  else if(s.restarting||updating)showUpdating();
  else if(s.update_available)u.innerHTML='<button class="ubtn" onclick="startUpdate(\''+s.update_available+'\')">Обновить до версии '+s.update_available+'</button>';
  else u.innerHTML='<span class="ver">версия '+s.version+'</span> <button class="lbtn" onclick="post(\'/api/check_update\');this.textContent=\'проверяю…\'">проверить обновления</button>';
  if(!s.restarting&&!updating&&UPDT){UPDT=0;try{localStorage.removeItem('updt')}catch(e){}}
  // -151 (владелец 01.12: «убери со страницы всю техническую информацию… она мне не интересна»): сверху — только то, из-за
  // чего ставок нет и что можно сделать; обычная работа — пустая строка
  let st='';const pf=s.feeds&&s.feeds['Pinnacle'],of=s.feeds&&s.feeds['Олимп'],nowS=Date.now()/1000;
  // -166 (владелец 06.12: «надпись сверху не появится уже»): источник, который с запуска ни разу не ответил и ошибки не написал,
  // раньше не давал надписи совсем — теперь надпись через те же 5/10 мин, считая с первого такого показа окна (NOOK)
  const silent=(f,k,lim)=>{if(f&&f.last_ok&&nowS-f.last_ok<lim){NOOK[k]=0;return false}
   if(f&&(f.error||f.last_ok))return true;if(!NOOK[k])NOOK[k]=nowS;return nowS-NOOK[k]>=lim};
  if(silent(pf,'p',300))st+='<span class="bad">⚠ Нет честной цены Pinnacle — проверьте, включён ли VPN</span> ';
  if(silent(of,'o',600))st+='<span class="bad">⚠ Олимп сейчас не даёт цены — новых ставок во вкладках пока не будет</span>';
  if((s.loop_stand||0)>=300)st='<span class="bad">⚠ Программа зависла '+Math.round(s.loop_stand/60)+' мин — через 12 мин перезапустится сама</span>';
  document.getElementById('st').innerHTML=st;
  const thr=parseFloat(document.getElementById('thr').value||0)/100, mx=parseFloat(document.getElementById('mx').value||99);
  // -135 (владелец 26.11: «в этих списках… только те ставки, которые способ может взять»): ставки способа открытой вкладки
  const rows=d.values.filter(v=>v.ev>=thr&&v.odds<=mx&&d.mine.includes(v.bookmaker)&&(!v.fits||v.fits.includes(PVIEW)));
  let h='';
  const ORD=['Олимп','PARI','Винлайн'],oi=b=>{const i=ORD.indexOf(b);return i<0?9:i};   // -115: Олимп вместо Фонбета (владелец 24.11)   // Фонбет и PARI — рядом (владелец 21.11)
  const bkCols=ORD.filter(b=>d.mine.includes(b));   // -117 (владелец 24.11: «фон надо убрать»): только Олимп, PARI, Винлайн
  const main=v=>/^(1x2|total|ah|tt1|tt2|match_winner|total_points)$/.test(v.market||'')?1:0;
  const vw=v=>v.view||['m','',v.market_name||'',9];
  // ★ лучший — как раньше: в матче у конторы лучшая по надёжности среди ставок бумаги
  const best=new Set();const byBM={};for(const v of rows)(byBM[v.bookmaker+'|'+v.match_id]=byBM[v.bookmaker+'|'+v.match_id]||[]).push(v);
  for(const vs of Object.values(byBM)){vs.sort((x,y)=>(main(y)-main(x))||(y.rel-x.rel));if(vs.length>1&&main(vs[0]))best.add(vs[0])}
  const esc=t=>String(t==null?'':t).replace(/&/g,'&amp;').replace(/</g,'&lt;');
  const SECS=[['m','МАТЧ'],['h1','1-Й ТАЙМ'],['c','УГЛОВЫЕ']];
  for(const [sk,sn] of SECS){
   const srows=rows.filter(v=>vw(v)[0]===sk);const closed=!!SCOL[sk];
   const keys=srows.map(v=>v.bookmaker+'|'+v.match_id+'|'+v.market_name+'|'+v.outcome);
   if(!closed){                                     // раздел открыт: чего не было среди увиденных — «НОВАЯ» на 10 мин
    const sv=skeys(SEEN[PVIEW+sk]);
    if(sv)for(const k of keys)if(!sv.includes(k)&&!NEWK[k])NEWK[k]=Date.now();
    if((!sv||sv.join('\u0001')!==keys.join('\u0001'))&&(!sv||document.visibilityState==='visible'))SEEN[PVIEW+sk]={k:keys,t:Date.now()}}   // -142: с временем — для сверки устройств
   const sv2=skeys(SEEN[PVIEW+sk]),fresh=closed&&!!sv2&&keys.some(k=>!sv2.includes(k));
   h+='<div class="sec" onclick="scol(\''+sk+'\')"><span class="ar">'+(closed?'▸':'▾')+'</span><span class="kind '+sk+'">'+sn+'</span><span class="sn">доступно ставок:</span>'+bkCols.map(b=>'<span class="bkn" style="--c:'+(COLORS[b]||'#7fb6ff')+'" title="'+b+'">'+srows.filter(v=>v.bookmaker===b).length+'</span>').join('')+(closed?'<span class="sn">свёрнуто</span>':'')+(fresh?'<span class="newb">НОВОЕ</span>':'')+'</div>';
   if(closed)continue;
   const PH=isPhone();
   h+=PH?'<div class="mcols">':'<div class="cols">';
   for(const b of bkCols){
    const c=COLORS[b]||'#7fb6ff';const rs=srows.filter(v=>v.bookmaker===b);
    const byM={};for(const v of rs)(byM[v.match_id]=byM[v.match_id]||[]).push(v);
    if(PH){h+=phoneCol(b,c,rs,byM,best,s.feeds[b]);continue}
    // -62 (владелец 22.11: «порядок по их появлению: появилась — осталась сверху»): свежие сверху — и карточки, и ставки в них
    // (held — сколько секунд ставка держится; после перезапуска программы у всех одинаково — тогда по надёжности)
    const hcmp=(a,b)=>Math.abs(a-b)<5?0:a-b;
    const cards=Object.values(byM).map(vs=>vs.sort((x,y)=>hcmp(x.held||0,y.held||0)||(vw(x)[3]-vw(y)[3])||(y.rel-x.rel))).sort((x,y)=>hcmp(Math.min(...x.map(v=>v.held||0)),Math.min(...y.map(v=>v.held||0)))||(Math.max(...y.map(v=>v.rel))-Math.max(...x.map(v=>v.rel))));
    const f=s.feeds[b];let feed;
    const pins=rs.map(v=>v.pin_age).filter(x=>x!=null),ages=rs.map(v=>v.age);
    const chk=(ages.length?' · проверены '+fmt(Math.max(...ages))+' назад':'')+(pins.length?' · Pinnacle до '+fmt(Math.max(...pins))+' назад':'');
    if(f&&f.last_ok&&(Date.now()/1000-f.last_ok)<90)feed='<div class="feed ok">✓ цены прямо с сайта конторы'+chk+'</div>';
    else feed='<div class="feed warn">цены с odds.ru, могут отставать — сверить на сайте конторы'+(f&&f.error?'<br>прямая линия не работает: '+esc(f.error):'')+'</div>';
    h+='<div class="col" style="--c:'+c+'"><div class="colh"><span class="bk">'+b+'</span><span class="cnt">'+(cards.length?cards.length+' матч.':'')+'</span></div>'+feed;
    if(!cards.length)h+='<div class="empty">Сейчас подходящих ставок нет</div>';
    for(const vs of cards){
     const v0=vs[0];const direct=v0.source==='сайт';
     const age=Math.max(...vs.map(v=>v.age));const pa=vs.map(v=>v.pin_age).filter(x=>x!=null);const pin=pa.length?Math.max(...pa):null;
     const old=age>180||(pin!=null&&pin>180);
     const tm=(v0.match||'').split(' — ');const url=v0.bk_url||(v0.url+'bet/');
     const lg=(v0.league||'').split(': ');
     const mo=v0.mo||[];const o=(k,lab,cl)=>mo[k]?'<span class="'+cl+'">'+lab+' <b>'+Number(mo[k]).toFixed(2)+'</b></span>':'<span class="'+cl+'">'+lab+' <b>—</b></span>';
     h+='<div class="card'+(old?' stale':'')+'"><div class="top"><div class="tl"><div class="mh"><a href="'+url+'" target="_blank"><span class="th">'+esc(tm[0])+'</span> <span class="td">—</span> <span class="ta">'+esc(tm[tm.length-1])+'</span></a></div>'
      +'<div class="lgl"><span class="cty">'+esc(lg.length>1?lg[0]:'')+'</span>'+(lg.length>1?'<span class="lgn">'+esc(lg.slice(1).join(': '))+'</span>':'<span class="lgn">'+esc(lg[0])+'</span>')+'</div>'
      +'<div class="sm">'+when(v0.start_ts)+'</div></div>'
      +(mo.some(x=>x)?'<div class="mo">'+o(0,'П1','h')+o(1,'Х','')+o(2,'П2','a')+(mo[3]||mo[4]||mo[5]?o(3,'1Х','h')+o(4,'12','')+o(5,'Х2','a'):'')+'</div>':'')+'</div>';
     for(const v of vs){
      const [,side,title]=vw(v);const star=best.has(v);
      const nw=isNew(v);
      h+='<div class="bet'+(nw?' nbet':'')+'"'+(nw?' data-nk="'+esc(nkey(v)).replace(/"/g,'&quot;')+'"':'')+'><div class="mkt">'+(nw?'<span class="newb2">НОВАЯ</span> ':'')+esc(title)+(star?' <span class="star">★ лучший</span>':'')+'</div>'
       +'<a class="btn '+side+(star?' best':'')+'" href="'+url+'" target="_blank" title="открыть матч на сайте конторы"><span class="nm">'+esc(v.bet||betText(v))+'</span><span class="od">'+Number(v.odds).toFixed(2)+'</span></a>'
       +'<div class="info"><span class="'+(v.chance>=0.55?'hich':(v.chance<0.40?'loch':'midch'))+'" title="шанс: до 40% — красная, 40–55% — спокойная, от 55% — жёлтая">шанс <b>'+Math.round(v.chance*100)+'%</b></span><span class="evx">+'+(v.ev*100).toFixed(1)+'%</span><span>брать от <b>'+(v.p_win?(1+thr-(v.p_push||0))/v.p_win:v.fair*(1+thr)).toFixed(2)+'</b></span><span>честная '+v.fair.toFixed(2)+'</span>'+okMark(v)+'</div></div>'}
     h+='</div>'}
    h+='</div>'}
   h+='</div>'}
  for(const k in NEWK)if(Date.now()-NEWK[k]>600000||(NEWV[k]&&Date.now()-NEWV[k]>3000))delete NEWK[k];
  for(const k in NEWV)if(!NEWK[k]&&Date.now()-NEWV[k]>600000)delete NEWV[k];
  lsSave('seen',SEEN);lsSave('newv',NEWV);try{localStorage.setItem('newk',JSON.stringify(NEWK))}catch(e){}
  document.getElementById('cols').innerHTML=h;watchNew();
  // ставка — одной строкой: длинная уменьшается, пока не поместится
  for(const b of document.querySelectorAll('.bl,.btn .nm,.mcol .mbt,.mcol .mtm span')){let f=parseFloat(getComputedStyle(b).fontSize);while(b.scrollWidth>b.clientWidth+1&&f>11){f-=0.5;b.style.fontSize=f+'px'}}
  renderPaper(d.paper);
  let m='';                                   // -151: технические строки и маржа контор в окне не показываются
  const au=s.autostart,ae=document.getElementById('aust'),am=document.getElementById('aumsg');
  if(au&&ae&&document.activeElement!==ae){ae.checked=!!au.want;am.innerHTML=au.why?'<span class="bad">'+au.why+'</span>':(au.on?'<span class="pos">✓ ярлык в автозагрузке Windows</span>':'<span class="mu">выключено</span>')}
  const ph=s.prohod||{},pe=document.getElementById('phst');
  pe.innerHTML=ph.sost==='работает'?'<span class="pos">работает</span> · ссылку пришлёт бот по команде /site'+' · <a href="#" onclick="document.getElementById(\'phform\').style.display=\'\';return false">сменить пароль</a>'
   :((ph.sost||'выключен')+(ph.why?' — '+ph.why:''));
  if(ph.sost==='работает'&&!PHEDIT)document.getElementById('phform').style.display='none';
  const tg=s.telegram||{};const te=document.getElementById('tgst');
  te.innerHTML=tg.ok===true?'<span class="pos">'+tg.text+'</span>':(tg.ok===false?'<span class="bad">'+tg.text+'</span>':(tg.text||'не подключён'));
  document.getElementById('tgform').style.display=(tg.ok===true||(tg.text||'').startsWith('проверяю')||(tg.text||'').startsWith('ключ подходит'))?'none':'';
  document.getElementById('more').innerHTML=m;
 }catch(e){document.getElementById('st').innerHTML=UPDT?'<span class="st">программа перезапускается после обновления — окно вернётся само</span>':'<span class="bad">нет связи с программой: она перезапускается или закрыта (чёрное окно Stavki)</span>'}
}
// -80 (владелец 22.11): на телефоне конторы — тремя колонками, карточки короче и ближе к квадрату:
// команды, начало, вид ставки, ставка, кф, перевес, шанс. Нажатие на ставку — матч на сайте конторы.
const isPhone=()=>window.matchMedia&&matchMedia('(max-width:700px)').matches;
function whenS(ts){const d=new Date(ts*1000),n=new Date();const left=Math.round((ts*1000-n)/60000);
 if(left<120)return 'через '+left+' мин';
 const hm=d.toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit',timeZone:'Europe/Moscow'});
 const dd=d.toLocaleDateString('ru-RU',{timeZone:'Europe/Moscow'}),nd=n.toLocaleDateString('ru-RU',{timeZone:'Europe/Moscow'});
 return (dd===nd?'':dd.slice(0,5)+' ')+hm}
const shortBet=o=>String(o||'').replace(/^Больше \(([-\d.]+)\)$/,'Б $1').replace(/^Меньше \(([-\d.]+)\)$/,'М $1');
function phoneCol(b,c,rs,byM,best,f){
 const esc=t=>String(t==null?'':t).replace(/&/g,'&amp;').replace(/</g,'&lt;');
 const vw=v=>v.view||['m','',v.market_name||'',9];
 const hcmp=(a,b)=>Math.abs(a-b)<5?0:a-b;
 const cards=Object.values(byM).map(vs=>vs.sort((x,y)=>hcmp(x.held||0,y.held||0)||(vw(x)[3]-vw(y)[3])||(y.rel-x.rel))).sort((x,y)=>hcmp(Math.min(...x.map(v=>v.held||0)),Math.min(...y.map(v=>v.held||0)))||(Math.max(...y.map(v=>v.rel))-Math.max(...x.map(v=>v.rel))));
 const live=f&&f.last_ok&&(Date.now()/1000-f.last_ok)<90;
 let h='<div class="mcol" style="--c:'+c+'"><div class="mch">'+b+(live?'':' <span class="bad2" title="цены с odds.ru, могут отставать — сверить на сайте конторы">⚠</span>')+'</div>';
 if(!cards.length)h+='<div class="mem">нет ставок</div>';
 const KN=['ИСХОД','ТОТАЛ','ФОРА','ИНД. ТОТАЛ','ИНД. ТОТАЛ'];
 for(const vs of cards){
  const v0=vs[0];const tm=(v0.match||'').split(' — ');const url=v0.bk_url||(v0.url+'bet/');
  const age=Math.max(...vs.map(v=>v.age));const pa=vs.map(v=>v.pin_age).filter(x=>x!=null);const pin=pa.length?Math.max(...pa):null;
  const old=age>180||(pin!=null&&pin>180);
  h+='<div class="mc'+(old?' stale':'')+'"><a class="mtm" href="'+url+'" target="_blank"><span class="th">'+esc(tm[0])+'</span><span class="ta">'+esc(tm[tm.length-1])+'</span></a><div class="mw">'+whenS(v0.start_ts)+'</div>';
  for(const v of vs){
   const [,side,,ord]=vw(v);const star=best.has(v);const nw=isNew(v);const ok=okMark(v);
   h+='<a class="bet mb '+side+(star?' best':'')+(nw?' nbet':'')+'" href="'+url+'" target="_blank"'+(nw?' data-nk="'+esc(nkey(v)).replace(/"/g,'&quot;')+'"':'')+' title="'+esc(v.bet||betText(v))+'">'
    +'<div class="mk">'+(KN[ord]||esc(vw(v)[2]))+(star?' <span class="star">★</span>':'')+'</div>'
    +'<div class="mr"><span class="mbt">'+esc(shortBet(v.outcome))+'</span><span class="mod">'+Number(v.odds).toFixed(2)+'</span></div>'
    +'<div class="mi"><span class="evx">+'+(v.ev*100).toFixed(1)+'%</span><span class="chp '+(v.chance>=0.55?'hich':(v.chance<0.40?'loch':'midch'))+'">'+Math.round(v.chance*100)+'%</span>'+(ok.indexOf('⚠')>=0?'<span class="bad2" title="'+esc(ok.replace(/<[^>]+>/g,''))+'">⚠</span>':'')+'</div></a>'}
  h+='</div>'}
 return h+'</div>'}
function sg(x,suf){if(x==null)return '—';return '<span class="'+(x>0?'pos':(x<0?'neg':''))+'">'+(x>0?'+':'')+x+(suf||'')+'</span>'}
// -142 (владелец 27.11: «если я событие на одном устройстве посмотрю, второе этого никак не понимает»): отметки «увидено»
// (pseen3_/eseen_/tabseen_<вид>, seen, newv) хранятся и в браузере, и в программе (/api/seen) — общие для ноутбука и телефона.
// Запись — {…, t: когда увидено} или время числом; при слиянии по каждому ключу берётся увиденное позже. Изменилось у себя —
// отправить (syncPush); программа сообщает номер версии отметок (seen_ver) — изменился с другого устройства — забрать (syncPull).
let SYNCV=-1,SYNCPULL=false,SYNCBUSY=false;const SYNCD=new Set();
const SYNCN=n=>/^(?:(?:pseen3|eseen|tabseen)_.{1,6}|seen|newv)$/.test(n);
const tOf=v=>typeof v==='number'?v:((v&&typeof v==='object'&&typeof v.t==='number')?v.t:0);
function mergeM(a,b){let ch=false;for(const k in b){if(!(k in a)||tOf(b[k])>tOf(a[k])){a[k]=b[k];ch=true}}return ch}
function lsGet(n){try{return JSON.parse(localStorage.getItem(n)||'null')}catch(e){return null}}
function lsSave(n,v){try{const s=JSON.stringify(v);if(localStorage.getItem(n)!==s){localStorage.setItem(n,s);SYNCD.add(n)}}catch(e){}}
function syncIn(maps){let ch=false;
 for(const n in maps||{}){if(!SYNCN(n))continue;const loc=lsGet(n)||{};if(mergeM(loc,maps[n])){try{localStorage.setItem(n,JSON.stringify(loc))}catch(e){}ch=true}}
 if(ch){loadSeen();SEEN=lsGet('seen')||{};NEWV=lsGet('newv')||{};if(LASTP)renderPaper(LASTP)}
 return ch}
async function syncPull(){SYNCPULL=true;try{const r=await fetch('/api/seen',{cache:'no-store'});const d=await r.json();syncIn(d.maps);SYNCV=d.ver}catch(e){}SYNCPULL=false}
async function syncPush(){if(SYNCBUSY||!SYNCD.size)return;SYNCBUSY=true;const maps={};for(const n of SYNCD){const v=lsGet(n);if(v)maps[n]=v}SYNCD.clear();
 try{const r=await fetch('/api/seen',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({maps})});const d=await r.json();
  if(d.error||d.ver==null)throw 0;if(d.prev===SYNCV)SYNCV=d.ver;syncIn(d.maps)}catch(e){for(const n in maps)SYNCD.add(n)}
 SYNCBUSY=false}
function syncStep(d){if(d&&d.seen_ver!=null&&d.seen_ver!==SYNCV&&!SYNCPULL&&!SYNCBUSY)syncPull();else syncPush()}
const skeys=v=>!v?null:(Array.isArray(v)?v:(v.k||null));
let SEEN={};try{SEEN=JSON.parse(localStorage.getItem('seen')||'{}')}catch(e){}
let NEWK={};try{NEWK=JSON.parse(localStorage.getItem('newk')||'{}')}catch(e){}
// -61 (владелец 22.11: «я её увидел — пусть через 3 секунды пропадает»): NEWV — когда «НОВАЯ» впервые была на экране
// (карточка видна хотя бы наполовину и вкладка открыта); через 3 с после этого подсветка снимается
let NEWV={};try{NEWV=JSON.parse(localStorage.getItem('newv')||'{}')}catch(e){}
const nkey=v=>v.bookmaker+'|'+v.match_id+'|'+v.market_name+'|'+v.outcome;
const isNew=v=>{const k=nkey(v);return !!NEWK[k]&&!(NEWV[k]&&Date.now()-NEWV[k]>3000)};
function dropNew(k){delete NEWK[k];try{localStorage.setItem('newk',JSON.stringify(NEWK))}catch(e){}
 for(const el of document.querySelectorAll('.bet.nbet')){if(el.dataset.nk!==k)continue;el.classList.remove('nbet');const t=el.querySelector('.newb2');if(t)t.remove()}}
let NOBS=null;
function watchNew(){
 if(NOBS)NOBS.disconnect();if(!('IntersectionObserver' in window))return;
 NOBS=new IntersectionObserver(es=>{for(const e of es){if(!e.isIntersecting||document.visibilityState!=='visible')continue;
  const k=e.target.dataset.nk;if(!k)continue;
  if(!NEWV[k]){NEWV[k]=Date.now();lsSave('newv',NEWV)}
  setTimeout(()=>dropNew(k),Math.max(0,3000-(Date.now()-NEWV[k])));NOBS.unobserve(e.target)}},{threshold:0.5});
 for(const el of document.querySelectorAll('.bet.nbet'))NOBS.observe(el)}
document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible')watchNew()});
// -80 (владелец 22.11: «когда с телефона открываю — всё в свёрнутом виде, что надо, разверну»): на телефоне при каждом
// открытии страницы разделы и группы таблицы свёрнуты; развёрнутое держится, пока страница открыта
const PHONE0=isPhone();
let SCOL={};try{SCOL=PHONE0?{m:true,h1:true,c:true}:JSON.parse(localStorage.getItem('scol')||'{}')}catch(e){}
function scol(k){SCOL[k]=!SCOL[k];if(!PHONE0)try{localStorage.setItem('scol',JSON.stringify(SCOL))}catch(e){}tick()}
let PCOL={};try{PCOL=PHONE0?{}:JSON.parse(localStorage.getItem('pcol')||'{}')}catch(e){}
const pclosed=g=>(g in PCOL)?!!PCOL[g]:PHONE0;
function pcol(g){PCOL[g]=!pclosed(g);if(!PHONE0)try{localStorage.setItem('pcol',JSON.stringify(PCOL))}catch(e){}renderPaper(LASTP)}
let LASTP=null;
const ST_NAME={'all':'все','выигрыш':'выиграно','проигрыш':'проиграно','возврат':'возврат','open':'ждут матча','live':'матчи идут сейчас','settle':'матч окончен, ждут расчёта'};
// -60 (владелец 22.11: «ставка проиграла уже, я так полагаю» — угловые 5:1 при М 4.5): тоталы и инд. тоталы
// только растут — если счёт уже больше линии, «Б» выиграна, «М» проиграна целиком (для любых линий, и с возвратом)
// -60/-63/-69: тоталы и инд. тоталы только растут. Для «Больше» нынешний счёт — худший исход, для «Меньше» — лучший.
// Линии с возвратом (целые, четвертные) считаются по половинкам. -69 (владелец 22.11: 1-й тайм Б 1 при 0:1 —
// «тут уже не проиграл»): «✓ уже не проиграна» / «выиграть уже нельзя»; в 1-м тайме, пока он идёт, счёт тайма = счёт матча.
function decided(b){
 if(b.status!=='open'||!b.live||!b.oc||b.start_ts>Date.now()/1000)return '';
 const lv=b.live,t=lv.timer,k=b.part==='УГЛОВЫЕ'?'c':(b.part==='1-Й ТАЙМ'?'h1':'ft');
 let sc=lv[k];
 if(!sc&&k==='h1'&&lv.ft&&t&&t.tsec!=null&&!t.ht&&t.tsec<3600)sc=lv.ft;      // идёт 1-й тайм (до перерыва)
 if(!sc)return '';
 const m=/\(([-\d.]+)\)/.exec(b.oc);if(!m)return '';const line=parseFloat(m[1]);
 const n=b.base==='total'?sc[0]+sc[1]:(b.base==='tt1'?sc[0]:(b.base==='tt2'?sc[1]:null));
 if(n==null)return '';
 const over=b.oc.startsWith('Больше');
 const parts=(Math.round(Math.abs(line)*4)%2===1)?[line-0.25,line+0.25]:[line];
 let r=parts.map(L=>n>L?1:(n===L?0:-1));if(!over)r=r.map(v=>-v);
 const all=v=>r.every(x=>x===v),has=v=>r.includes(v),sub=x=>'<div class="mu sm">'+x+'</div>',now='сейчас '+n+', линия '+line;
 const fin=lv.fin||(k==='h1'&&!!lv.h1);
 if(fin){const tail=', расчёт скоро';
  if(all(1))return '<span class="pos">✓ выиграна</span>'+sub(now+tail);
  if(all(-1))return '<span class="neg">✗ проиграна</span>'+sub(now+tail);
  if(all(0))return '<span>↩ возврат</span>'+sub(now+tail);
  return (has(1)?'<span class="pos">✓ полвыигрыша</span>':'<span class="neg">✗ полпроигрыша</span>')+sub('половина — возврат · '+now+tail)}
 if(over){
  if(all(1))return '<span class="pos">✓ уже выиграна</span>'+sub(n+' больше '+line);
  if(!has(-1))return '<span class="pos">✓ уже не проиграна</span>'+sub((has(1)?'минимум полвыигрыша':'минимум возврат')+' · '+now);
  return ''}
 if(all(-1))return '<span class="neg">✗ уже проиграна</span>'+sub(n+' больше '+line);
 if(!has(1))return '<span class="neg">выиграть уже нельзя</span>'+sub((has(-1)?'максимум полвозврата':'максимум возврат')+' · '+now);
 return '';
}
let POPSEL=null;const MANSENT={},MANVAL={};
// -92: счёт угловых/1-го тайма вручную → программа записывает и сразу рассчитывает ставки этого матча
// -144 (владелец 27.11: Усти-над-Лабем — Кромержиж отменён, Дордрехт — Витесс перенесён): матч не состоялся — возврат всех ставок
async function manVoid(mid){
 if(!confirm('Отметить матч как несостоявшийся (отменён или перенесён)?\nВсе ставки на него, и ноги экспрессов, станут «возврат 0 ₽».'))return;
 try{const r=await fetch('/api/manual_score',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({mid:mid,part:'x',h:0,a:0})});
  const j=await r.json();if(j.ok){for(const k of ['ft','h1','c'])MANSENT[mid+k]=1;if(POPSEL&&POPSEL.startsWith('E|'))popExpr(POPSEL.slice(2));else if(POPSEL)popBets(POPSEL)}}catch(e){}}
async function manSc(id,mid,part){const h=document.getElementById('mh'+id),a=document.getElementById('ma'+id);
 const hv=parseInt(h&&h.value,10),av=parseInt(a&&a.value,10);
 if(!(hv>=0&&hv<=40&&av>=0&&av<=40)){if(h)h.style.outline='2px solid #e55';if(a)a.style.outline='2px solid #e55';return}
 try{const r=await fetch('/api/manual_score',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({mid:mid,part:part,h:hv,a:av})});
  const j=await r.json();if(j.ok){MANSENT[mid+part]=1;if(POPSEL)popBets(POPSEL)}}catch(e){}}
// -71 (владелец 22.11: «над „Сделано“ — цифра, по ней окно только со ставками, где матчи идут сейчас»)
function isLiveBet(b){const now=Date.now()/1000;if(b.status!=='open'||b.start_ts>now)return false;
 const lv=b.live||{},t=lv.timer;if(lv.fin||lv.note)return false;
 if(t&&t.tsec!=null)return !(!t.tdir&&t.tsec>=5400);
 return now-b.start_ts<115*60}   // -102: как «≈ матч окончен» в matchClock (2-й тайм до 90+7 = 114 мин от начала)
// -87 (владелец 22.11: «после „Ждут“ — колонка „Расчёт“, туда все ставки, которые ждут расчёт»): матч уже окончен
// (не до матча и не идёт — как в isLiveBet), а итога ещё нет
function isSettleBet(b){return b.status==='open'&&b.start_ts<=Date.now()/1000&&!isLiveBet(b)}
function settleOf(p,part,name){return (p.bets||[]).filter(b=>isSettleBet(b)&&(part==='*'||b.part===part)&&(name==='*'||b.name===name)).length}
// -88 (владелец 22.11: «из „Ждут“ матчи, которые уже идут, убирать… „Идут“ поместить между „Ждут“ и „Расчёт“»)
// -93 (владелец 22.11: «между „Расчёт“ и „Итог“ — 2 колонки: выиграл и проиграл, чтобы не просто видеть сумму итога»):
// суммы по рассчитанным ставкам — выигравшие (чистый выигрыш) и проигравшие; «Итог» = их сумма (те же ставки, что в окне)
function moneyOf(p,part,name){let w=0,l=0,d=0;for(const b of p.bets||[]){if(b.status==='open'||!(part==='*'||b.part===part)||!(name==='*'||b.name===name))continue;
 const x=b.profit_rub||0;d++;if(x>0)w+=x;else l+=x}return {w:w,l:l,t:w+l,d:d}}
function liveOf(p,part,name){return (p.bets||[]).filter(b=>isLiveBet(b)&&(part==='*'||b.part===part)&&(name==='*'||b.name===name)).length}
// -133: строка ставки окна «что там было» — общая для ставок таблиц и ног купонов экспрессов (у ноги — итог ноги без ₽)
function betRow(b,now,cls){const tm=(b.title||'').split(' — ');
 const e=t=>String(t==null?'':t).replace(/&/g,'&amp;').replace(/</g,'&lt;');let h='';
  const dt=new Date(b.start_ts*1000).toLocaleString('ru-RU',{timeZone:'Europe/Moscow',day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'});
  let left;
  if(b.start_ts>now)left='<div class="lft">через '+fmtLeft(b.start_ts-now)+'</div>';
  else if(b.status==='open'){const mins=Math.floor((now-b.start_ts)/60);
   if(mins<135||(b.live&&b.live.timer)){const lv=b.live||{},k=b.part==='УГЛОВЫЕ'?'c':(b.part==='1-Й ТАЙМ'&&lv.h1?'h1':'ft'),sc=lv[k];
    left=lv.note?'<div class="neg">на FotMob: матч '+lv.note+'</div>':'<div class="livem">● '+(lv.fin?'матч окончен':matchClock(lv.timer,mins))+'</div>'+(sc?'<div class="fact">'+({'c':'угловые','h1':'1-й тайм','ft':'счёт'}[k])+' <span class="th">'+sc[0]+'</span> : <span class="ta">'+sc[1]+'</span> сейчас</div>':'')}
   else left=(b.live&&b.live.note)?'<div class="neg">на FotMob: матч '+b.live.note+'</div>':'<div class="mu sm">закончился, ждём результат</div>'}
  else left='<div class="mu sm">сыгран</div>';
  // -92 (владелец 22.11: угловые Чоннам — Ансан «всё ждёт и ждёт»): тайм/угловые через 2.5 ч после начала так и не пришли
  // ни из одного источника — можно ввести счёт с сайта (PARI, Flashscore) вручную, ставки матча рассчитаются сразу
  // -99: и счёт матча (основные рынки) — Монтана — Добруджа 0:0 не нашёлся нигде, кроме Алисы
  // -100 (владелец 22.11: «2,5 часа долго… что должно произойти, чтобы через 5–10 минут статистики не было, а через 2 часа
  // появилась?»): форма — сразу, как матч окончен (как колонка «Расчёт», isSettleBet); источники всё равно главнее ручного
  const needMan=isSettleBet(b)&&b.mid;
  const mk=b.part==='УГЛОВЫЕ'?'c':(b.part==='1-Й ТАЙМ'?'h1':'ft');
  let res=b.status==='open'?(needMan?(MANSENT[b.mid+mk]?'<span class="mu">✓ счёт принят, считаю…</span>':'<span class="mu">'+(mk==='c'?'угловых':(mk==='h1'?'счёта 1-го тайма':'счёта матча'))+' нет ни в одном источнике</span><div class="mform">введите с сайта:<br><span><input type="number" min="0" max="40" id="mh'+b.id+'" value="'+(MANVAL['mh'+b.id]||'')+'" oninput="MANVAL[this.id]=this.value"> : <input type="number" min="0" max="40" id="ma'+b.id+'" value="'+(MANVAL['ma'+b.id]||'')+'" oninput="MANVAL[this.id]=this.value"> <button onclick="manSc('+b.id+','+b.mid+',\''+mk+'\')">ОК</button></span><br><button class="voidb" onclick="manVoid('+b.mid+')" title="матч отменён или перенесён — ставки на него вернутся (возврат 0 ₽)">Матч не состоялся</button></div>'):(decided(b)||'<span class="mu">'+(b.start_ts>now?'ждём матч':'ждём результат')+'</span>')):(b.void?'<span>↩ матч не состоялся'+(b.leg?'':' — возврат 0 ₽')+'</span>':b.leg?(b.status==='выигрыш'?'<span class="pos">✓ сыграла</span>':(b.status==='проигрыш'?'<span class="neg">✗ не сыграла</span>':'<span>↩ возврат</span>')):(b.status==='выигрыш'?'<span class="pos">✓ выигрыш '+(b.profit_rub>0?'+':'')+b.profit_rub+' ₽</span>':(b.status==='проигрыш'?'<span class="neg">✗ проигрыш '+b.profit_rub+' ₽</span>':'<span>↩ возврат 0 ₽</span>')));
  if(b.res){const [rh,ra]=b.res,lab={'МАТЧ':'счёт','1-Й ТАЙМ':'1-й тайм','УГЛОВЫЕ':'угловые'}[b.part]||'счёт';
   const hh=b.base==='tt1'?'<b>'+rh+'</b>':rh,aa=b.base==='tt2'?'<b>'+ra+'</b>':ra;
   const tot=(b.base==='total')?' · всего <b>'+(rh+ra)+'</b>':'';
   // -139 (владелец 26.11: «у досрочно закрытых — на какой минуте закрылся и итоговый результат в конце матча»)
   let ex=b.early?'<div class="sm mu">досрочно — счёт на момент расчёта</div>':'';
   if(b.early_at){const w=b.early_at.replace(/^[12]-й тайм · /,'').replace('-я минута',"'"),es=b.early_sc?' при '+b.early_sc[0]+':'+b.early_sc[1]:'';
    const wt=/'$/.test(w)?'закрыта на '+w:'закрыта: '+w;
    ex=b.early?'<div class="sm ewhen" title="закрыта досрочно: '+e(b.early_at)+'">'+wt+'</div><div class="sm mu">итог — после матча</div>'
     :'<div class="sm ewhen" title="закрыта досрочно: '+e(b.early_at)+'">'+wt+es+'</div>'}
   res+='<div class="fact">'+(b.early_at&&!b.early?'итог: ':'')+lab+' <span class="th">'+hh+'</span> : <span class="ta">'+aa+'</span>'+tot+'</div>'+ex}
  const isLive=b.status==='open'&&b.start_ts<=now&&(now-b.start_ts)<3*3600;
  const nm='<span class="th">'+e(tm[0])+'</span> — <span class="ta">'+e(tm[tm.length-1])+'</span>';
  h+='<tr class="'+(CHGB[b.id]?'chg ':'')+(cls||'')+'"><td>'+(b.url?'<a class="mlink" href="'+e(b.url)+'" target="_blank" title="'+(b.sofa?'статистика матча на '+(b.url.indexOf('fotmob')>0?'FotMob':'Sofascore'):'страница матча на odds.ru (на FotMob и Sofascore матч ещё не найден)')+'">'+nm+'</a>':nm)
   +'<div class="sm">'+e(b.league)+'</div></td><td class="bcell"><span class="kind ks '+({'МАТЧ':'m','1-Й ТАЙМ':'h1','УГЛОВЫЕ':'c'}[b.part]||'m')+'">'+e(b.part)+'</span> <span class="bt '+b.side+'">'+e(b.bet)+'</span></td><td>'
   +(b.bk_url?'<a class="bkbtn" style="--c:'+(COLORS[b.bk]||'#7fb6ff')+'" href="'+e(b.bk_url)+'" target="_blank" title="открыть матч у конторы">'+e(b.bk)+' ↗</a>':'<span class="bkbtn" style="--c:'+(COLORS[b.bk]||'#7fb6ff')+'">'+e(b.bk)+'</span>')+'</td><td><b>'+Number(b.odds).toFixed(2)+'</b></td><td class="pos">+'+(b.ev*100).toFixed(1)+'%</td><td>'+(b.chance!=null?'<span class="chp '+(b.chance>=0.55?'hich':(b.chance<0.40?'loch':'midch'))+'">'+Math.round(b.chance*100)+'%</span>':'—')+'</td><td>'+dt+left+'</td><td class="rcell">'+res+'</td></tr>'
 return h}
function popBets(sel){
 POPSEL=sel;
 const [part,name,st]=sel.split('|');const p=LASTP;if(!p||!p.bets)return;
 const L=p.bets.filter(b=>(part==='*'||b.part===part)&&(name==='*'||b.name===name)&&(st==='all'||(st==='live'?isLiveBet(b):st==='settle'?isSettleBet(b):st==='open'?(b.status==='open'&&b.start_ts>Date.now()/1000):b.status===st)));
 const e=t=>String(t==null?'':t).replace(/&/g,'&amp;').replace(/</g,'&lt;');
 let h='<div class="mbox"><div class="mhd"><b>'+(part==='*'?'Все ставки':e(part)+(name==='*'?'':' · '+e(name)))+' — '+ST_NAME[st]+' ('+L.length+')</b><span class="mx" onclick="closePop()">✕</span></div><div class="mbody"><table class="mt"><tr><th>Матч</th><th>Ставка</th><th>Контора</th><th>Кф</th><th>Перевес</th><th>Шанс</th><th>Начало</th><th>Итог</th></tr>';
 // группы МАТЧ / 1-Й ТАЙМ / УГЛОВЫЕ; ждущие — ближайший матч сверху, сыгранные — последний сверху
 const now=Date.now()/1000,GR=['МАТЧ','1-Й ТАЙМ','УГЛОВЫЕ'];
 L.sort((x,y)=>(GR.indexOf(x.part)-GR.indexOf(y.part))||((x.status==='open')-(y.status==='open'))*-1||(x.status==='open'?x.start_ts-y.start_ts:y.start_ts-x.start_ts));
 let gp=null;
 for(const b of L){
  if(b.part!==gp){gp=b.part;const n=L.filter(x=>x.part===gp).length;h+='<tr class="mg"><td colspan="8"><span class="kind ks '+({'МАТЧ':'m','1-Й ТАЙМ':'h1','УГЛОВЫЕ':'c'}[gp]||'m')+'">'+e(gp)+'</span> <span class="mu">'+n+'</span></td></tr>'}
  h+=betRow(b,now)}
 if(!L.length)h+='<tr><td colspan="8" class="mu">нет ставок</td></tr>';
 setHTML(document.getElementById('pop'),h+'</table></div></div>','B|'+sel);document.getElementById('pop').style.display='flex';watchChg()}
// минута матча по таймеру Фонбета (проверено 21.11 по 6 матчам: идущий таймер — секунды с «нулевой» точки
// timerUpdateTimestamp; стоящий на 45:00 — перерыв); нет таймера — минуты от начала по расписанию
function matchClock(t,mins){
 // -98 (владелец 22.11, Монтана — Добруджа «102 мин от начала»: «о смотри, доп время»): таймера конторы нет — минута
 // примерно по времени начала: перерыв ~15 мин и добавленное к 1-му тайму ~2 мин, со значком «≈»
 if(!t||t.tsec==null){if(mins<=47)return '1-й тайм · ≈'+Math.max(1,mins)+'-я минута';if(mins<=62)return '≈ перерыв';
  const m2=mins-17;return m2<=97?'2-й тайм · ≈'+(m2>90?'90+'+(m2-90):m2)+'-я минута':'≈ матч окончен ('+mins+' мин от начала)'}
 if(!t.tdir){if(t.tsec>=5400)return 'матч окончен';if(t.tsec>=2700&&t.ht)return 'перерыв';return 'таймер стоит · '+Math.floor(t.tsec/60)+'-я минута'}
 const sec=t.tsec+(Date.now()-(t.tupd||Date.now()))/1000,m=Math.floor(sec/60);   // как часы на сайте конторы: 30:56 → 30
 // -76 (владелец 22.11: у PARI 1-й тайм 45:23, у нас «2-й тайм · 46-я минута»): 2-й тайм — только по отметке перерыва (ht);
 // без неё до 60-й минуты таймера — добавленное время 1-го тайма
 const half=(t.ht||m>=60)?'2-й тайм':'1-й тайм';
 return half+' · '+(half==='1-й тайм'&&m>45?'45+'+(m-45):(m>90?'90+'+(m-90):m))+'-я минута'}
function fmtLeft(x){x=Math.round(x/60);const d=Math.floor(x/1440),h=Math.floor(x%1440/60),m=x%60;
 return (d?d+' д ':'')+(d||h?h+' ч ':'')+m+' мин'}
// -145 (владелец 28.11: «графики добавить в программу… 2 графика по одному способу в 1, 2 полоски разными цветами»; «графики
// только для способов, которые я вижу в программе» — испытываемые присылаются в чат): окно «Графики» — по вкладке карточка: итог (синяя линия) и после налога
// 13% (оранжевая) после каждой ставки по порядку расчёта; номер ставки по оси — цветом её итога; наведение — подсказка о ставке.
let GDATA=null,GTS=0,GBUSY=false,GCODE=null;
const GC={tot:'#338ced',tax:'#e76624',w:'#0aac23',l:'#eb6263',p:'#9c9c9c',grid:'#2a323d',axis:'#474747',ink:'#efefef',ink2:'#9c9c9c'};
function gfmt(v){return (v>0?'+':(v<0?'−':''))+Math.abs(Math.round(v)).toLocaleString('ru-RU')+' ₽'}
function gticks(lo,hi){const span=Math.max(hi-lo,1),raw=span/5,mag=Math.pow(10,Math.floor(Math.log10(raw)));
 let st=mag*10;for(const m of [1,2,2.5,5,10])if(m*mag>=raw){st=m*mag;break}
 const a=Math.floor(lo/st)*st,b=Math.ceil(hi/st)*st,o=[];for(let v=a;v<=b+st/2;v+=st)o.push(Math.round(v));return o}
function gsvg(it,W){const s=it.s,n=s.length,tot=[0],tax=[0];let a=0,b=0;
 for(const x of s){a+=x[1];b+=x[1]>0?x[1]*0.87:x[1];tot.push(a);tax.push(b)}
 const H=W<600?210:250,pl=W<600?46:58,pr=W<600?12:20,pt=8,pb=34,pw=W-pl-pr,ph=H-pt-pb;
 const yt=gticks(Math.min(0,...tot,...tax),Math.max(0,...tot,...tax)),lo=yt[0],hi=yt[yt.length-1];
 const X=i=>pl+pw*i/Math.max(n,1),Y=v=>pt+ph*(1-(v-lo)/((hi-lo)||1));
 let h='<svg width="'+W+'" height="'+H+'" style="display:block" data-n="'+n+'">';
 for(const t of yt)h+='<line x1="'+pl+'" x2="'+(pl+pw)+'" y1="'+Y(t).toFixed(1)+'" y2="'+Y(t).toFixed(1)+'" stroke="'+(t===0?GC.axis:GC.grid)+'" stroke-width="1"/><text x="'+(pl-6)+'" y="'+(Y(t)+4).toFixed(1)+'" fill="'+GC.ink2+'" font-size="11" text-anchor="end">'+(t>0?'+':(t<0?'−':''))+Math.abs(t).toLocaleString('ru-RU')+'</text>';
 const pts=arr=>arr.map((v,i)=>X(i).toFixed(1)+','+Y(v).toFixed(1)).join(' ');
 h+='<polyline points="'+pts(tax)+'" fill="none" stroke="'+GC.tax+'" stroke-width="2" stroke-linejoin="round"/>';
 h+='<polyline points="'+pts(tot)+'" fill="none" stroke="'+GC.tot+'" stroke-width="2" stroke-linejoin="round"/>';
 // ось X: у каждой ставки цветная метка; номера — у всех, если влезают, иначе через шаг (номер — цветом своей ставки)
 const by=pt+ph+3,bw=Math.max(1.5,pw/Math.max(n,1)*0.8),every=Math.max(1,Math.ceil(n/Math.max(1,Math.floor(pw/26))));
 const step=every<=1?1:[2,5,10,20,25,50,100].find(v=>v>=every)||100;
 for(let i=1;i<=n;i++){const c=GC[s[i-1][0]];h+='<rect x="'+(X(i)-bw/2).toFixed(1)+'" y="'+by+'" width="'+bw.toFixed(1)+'" height="6" fill="'+c+'"/>';
  if(step===1||i%step===0||i===1)h+='<text x="'+X(i).toFixed(1)+'" y="'+(by+19)+'" fill="'+c+'" font-size="11" font-weight="700" text-anchor="middle">'+i+'</text>'}
 h+='<line class="gx" x1="0" x2="0" y1="'+pt+'" y2="'+(pt+ph)+'" stroke="#cfd6e4" stroke-width="1" stroke-dasharray="3 3" style="display:none"/>';
 h+='<rect x="'+pl+'" y="'+pt+'" width="'+pw+'" height="'+(ph+30)+'" fill="transparent" class="ghit" data-pl="'+pl+'" data-pw="'+pw+'"/></svg>';
 return h}
function gcard(it,W){const e=t=>String(t==null?'':t).replace(/&/g,'&amp;').replace(/</g,'&lt;');
 const st='Рассчитано <b>'+it.n+'</b>: <span style="color:'+GC.w+'">✓ '+it.w+'</span> · <span style="color:'+GC.l+'">✗ '+it.l+'</span> · ↩ '+it.p+(it.open?' · ещё ждут расчёта '+it.open:'')+(it.clv!=null?' · CLV '+(it.clv>0?'+':'')+it.clv+'% по '+it.clv_n:'');
 const leg='<div class="gleg"><span><i style="background:'+GC.tot+'"></i>Итог <b>'+gfmt(it.tot)+'</b></span><span><i style="background:'+GC.tax+'"></i>После налога 13% <b>'+gfmt(it.tax)+'</b></span></div>';
 return '<div class="gcard" data-code="'+e(it.code)+'"><h3>'+e(it.title)+'</h3><div class="gd">'+e(it.desc)+'</div><div class="gs">'+st+'</div>'+leg+(it.n?gsvg(it,W):'<div class="mu sm">пока нет рассчитанных ставок</div>')+'<div class="gtip"></div></div>'}
function renderCharts(){const pe=document.getElementById('pop');if(POPSEL!=='G')return;
 const mb=pe.querySelector('.mbody'),W=Math.max(300,Math.min(1060,((mb&&mb.clientWidth)||Math.min(window.innerWidth,1100))-30));
 const its=(GDATA&&GDATA.items||[]).filter(x=>x.code===GCODE);
 const nm=((VTABS.find(t=>t[0]===GCODE)||[])[1])||(its[0]&&its[0].title)||'';
 let h='<div class="mbox"><div class="mhd"><b>📈 '+nm+'</b><span class="mx" onclick="closePop()">✕</span></div><div class="mbody">';
 if(!GDATA)h+='<div class="mu">загружаю…</div>';
 else if(GDATA.error)h+='<div class="neg">графики не собрались: '+GDATA.error+'</div>';
 else{h+='<div class="mu sm">Ставки по порядку расчёта, по 100 ₽. Цвет номера ставки: <span style="color:'+GC.w+'">зелёный — выигрыш</span>, <span style="color:'+GC.l+'">красный — проигрыш</span>, серый — возврат. Наведите на график — подсказка о ставке. Обновлено '+(GDATA.made||'')+'.</div>';
  h+=its.length?its.map(x=>gcard(x,W)).join(''):'<div class="mu">пока нет ни одной ставки этого способа</div>'}
 setHTML(pe,h+'</div></div>','G|'+GCODE);pe.style.display='flex'}
async function loadCharts(){if(GBUSY)return;GBUSY=true;
 try{const r=await fetch('/api/charts',{cache:'no-store'});GDATA=await r.json();GTS=Date.now()}catch(e){if(!GDATA)GDATA={error:'нет связи с программой'}}
 GBUSY=false;renderCharts()}
function popCharts(code){GCODE=code||PVIEW;POPSEL='G';const pe=document.getElementById('pop');pe._k=null;renderCharts();if(!GDATA||Date.now()-GTS>30000)loadCharts()}
// подсказка: ближайшая ставка под курсором (или пальцем)
function gHover(ev){const r=ev.target.closest('.ghit');const card=ev.target.closest('.gcard');if(!card)return;
 const tip=card.querySelector('.gtip'),svg=card.querySelector('svg');
 if(!r||!GDATA){if(tip)tip.style.display='none';if(svg){const gx=svg.querySelector('.gx');if(gx)gx.style.display='none'}return}
 const it=(GDATA.items||[]).find(x=>x.code===card.dataset.code);if(!it)return;
 const bb=svg.getBoundingClientRect(),pl=+r.dataset.pl,pw=+r.dataset.pw,n=it.s.length;
 const i=Math.max(1,Math.min(n,Math.round((ev.clientX-bb.left-pl)/pw*n)));
 let a=0,b=0;for(let k=0;k<i;k++){const v=it.s[k][1];a+=v;b+=v>0?v*0.87:v}
 const x=it.s[i-1],nm={w:'✓ выигрыш',l:'✗ проигрыш',p:'↩ возврат'}[x[0]];
 const gx=svg.querySelector('.gx'),px=pl+pw*i/n;gx.setAttribute('x1',px);gx.setAttribute('x2',px);gx.style.display='';
 tip.innerHTML='<b>Ставка '+i+'</b> · <span style="color:'+GC[x[0]]+'">'+nm+' '+gfmt(x[1])+'</span><br>'+String(x[2]||'').replace(/</g,'&lt;')+'<br>итог '+gfmt(a)+' · после налога '+gfmt(b);
 const cb=card.getBoundingClientRect();tip.style.display='block';
 tip.style.left=Math.max(4,Math.min(cb.width-tip.offsetWidth-4,ev.clientX-cb.left+12))+'px';tip.style.top=(ev.clientY-cb.top+14)+'px'}
document.addEventListener('mousemove',ev=>{if(POPSEL==='G')gHover(ev)});
document.addEventListener('click',ev=>{if(POPSEL==='G'&&ev.target.closest('.ghit'))gHover(ev)});
window.addEventListener('resize',()=>{if(POPSEL==='G'){document.getElementById('pop')._h=null;renderCharts()}});
// -150 (владелец 01.12: «нажимаю „Скачать отчёт“ — не понимаю, нажал или нет, идёт загрузка или нет; добавь проценты»):
// кнопка — сразу «собираю», полоска и проценты сборки (программа сообщает их на /api/report_prog), потом — скачивание в %,
// в конце — «готово, файл в Загрузках»
let RDL=false;
function rshow(pct,txt,cls){const e=document.getElementById('rprog');if(!e)return;e.className='rprog'+(cls?' '+cls:'');
 e.innerHTML=String(txt).replace(/&/g,'&amp;').replace(/</g,'&lt;')+(pct==null?'':'<div class="bar"><i style="width:'+Math.max(2,Math.min(100,pct))+'%"></i></div>')}
async function dlReport(ev){if(ev)ev.preventDefault();if(RDL)return false;RDL=true;
 const b=document.getElementById('rbtn');if(b)b.classList.add('busy');const t0=Date.now();
 let phase='build',pp=0,stage='';
 const sec=()=>Math.round((Date.now()-t0)/1000);
 const poll=setInterval(async()=>{if(phase!=='build')return;try{const r=await fetch('/api/report_prog',{cache:'no-store'});
  const j=await r.json();if(j.ts*1000>=t0-2000){pp=j.pct||0;stage=j.stage||''}}catch(e){}
  if(phase==='build')rshow(Math.round(pp*0.8),'⏳ Программа собирает отчёт · '+Math.round(pp*0.8)+'%'+(stage?' · '+stage:'')+' · '+sec()+' с')},700);
 rshow(0,'⏳ Программа собирает отчёт · 0% · 0 с');
 try{const r=await fetch('/api/report',{cache:'no-store'});
  if(!r.ok)throw new Error((await r.text()).slice(0,200)||('ответ '+r.status));
  phase='load';const tot=+r.headers.get('Content-Length')||0;
  const cd=r.headers.get('Content-Disposition')||'';const m=cd.match(/filename="([^"]+)"/);const name=m?m[1]:'otchet.zip';
  const rd=r.body.getReader();const parts=[];let got=0;
  for(;;){const {done,value}=await rd.read();if(done)break;parts.push(value);got+=value.length;
   const p=tot?80+Math.round(20*got/tot):90;rshow(p,'⬇ Скачиваю отчёт · '+p+'% · '+(got/1048576).toFixed(1)+(tot?' из '+(tot/1048576).toFixed(1):'')+' МБ · '+sec()+' с')}
  const url=URL.createObjectURL(new Blob(parts,{type:'application/zip'}));
  const a=document.createElement('a');a.href=url;a.download=name;document.body.appendChild(a);a.click();a.remove();
  setTimeout(()=>URL.revokeObjectURL(url),60000);
  rshow(100,'✓ Готово за '+sec()+' с — файл '+name+' в «Загрузках»; пришлите его в чат','ok')}
 catch(e){rshow(null,'✗ Отчёт не скачался: '+String(e.message||e).slice(0,160)+' — нажмите ещё раз','err')}
 finally{phase='done';clearInterval(poll);RDL=false;if(b)b.classList.remove('busy')}
 return false}
function closePop(){const pe=document.getElementById('pop');const was=pe.style.display==='flex';pe.style.display='none';if(was){ackPop(POPSEL);POPSEL=null;if(LASTP)renderPaper(LASTP)}}
document.addEventListener('click',ev=>{const t=ev.target.closest('[data-pop]');if(t){document.getElementById('pop')._k=null;popBets(t.dataset.pop);return}
 const te=ev.target.closest('[data-epop]');if(te){document.getElementById('pop')._k=null;popExpr(te.dataset.epop);return}
 if(ev.target.id==='pop')closePop()});
document.addEventListener('keydown',ev=>{if(ev.key==='Escape')closePop()});
// -109 (владелец 22.11, после -107: «а зачем пропало, если я не нажал?» — подсветка сбрасывалась, когда окно программы
// закрывалось другим окном): учёт по каждой ставке. PSEEN[id] = {c: место, p: деньги} — где ставка была, когда владелец её
// последний раз «увидел». Ставка, чьё место изменилось (или новая), даёт «+1» в клетке, где она сейчас, и «−1» в клетке,
// где была (во всех строках: вид, группа, «Всего»); в деньгах — её ₽. Сбрасывается ТОЛЬКО нажатием: открыл цифру —
// в окне ставок изменившиеся выделены и не гаснут; закрыл окно — эти ставки (и ушедшие из этой клетки) считаются увиденными.
// -123 (владелец 24.11: «две таблицы… одна принимает ставки, как было, а вторая именно перед матчем… переключаться»):
// PVIEW — какой способ показан (П «как появилась» / Р «перед матчем»), у каждого свой учёт увиденного
// -129: видимые снова П/Р (с МАТЧЕМ на аутсайдера); новые ключи — свой отсчёт «увидено», старый учёт П от 24.11 не мешает
const VMAIN='У',VPRE='Р';   // -146: видимые — У, ЭБ, ЭА, Ф (П и Р скрыты как невыгодные после налога)
// -130 (владелец 26.11: «с этими вариантами добавь таблички, чтобы я за ними следил; после „Перед матчем“»):
// А — экспресс из 3 ног, Б — экспресс из 2 ног (ЭА/ЭБ, купоны), В — одиночные с налоговым порогом (способ У)
const VTABS=[['У','Одиночные · Олимп'],['ЭБ','Экспресс 2 ноги · Олимп'],['ЭА','Экспресс 3 ноги · Олимп']];
const isExpr=v=>v==='ЭА'||v==='ЭБ';
let PVIEW=VMAIN;try{PVIEW=localStorage.getItem('pview3')||VMAIN}catch(e){}
if(!VTABS.some(t=>t[0]===PVIEW))PVIEW=VMAIN;
let PSEEN=null,DELTA={},CHGB={};
// -124: новый отсчёт «+N/−N» (у таблицы П в первые минуты после обновления все ставки, записанные задним числом, считались новыми)
function loadSeen(){PSEEN=null;try{PSEEN=JSON.parse(localStorage.getItem('pseen3_'+PVIEW)||'null')}catch(e){}}
loadSeen();
function saveSeen(){lsSave('pseen3_'+PVIEW,PSEEN)}
function setView(v){if(v===PVIEW)return;closePop();PVIEW=v;try{localStorage.setItem('pview3',v)}catch(e){}loadSeen();if(LASTP)renderPaper(LASTP);tick()}
function catOf(b){if(b.status!=='open')return b.status;if(b.start_ts>Date.now()/1000)return 'open';return isLiveBet(b)?'live':'settle'}
const RES=['выигрыш','проигрыш','возврат'];
function moneyCols(c,pr){const o={};if(!RES.includes(c))return o;pr=pr||0;o['итог']=pr;if(c==='выигрыш')o['выиграл']=pr;if(c==='проигрыш')o['проиграл']=pr;return o}
function trackChg(p){
 const bets=p.bets||[],cur={};for(const b of bets)cur[b.id]={c:catOf(b),p:b.profit_rub||0};
 // -125: первые 10 мин после начала отсчёта «увидено» — всё, что меняется (ставки, записанные задним числом при обновлении,
 // рассчитываются в первые минуты), сразу считается увиденным, чтобы не было «+N» на всю таблицу
 let t0=0;try{t0=+localStorage.getItem('pseen3t_'+PVIEW)||0}catch(e){}
 if(PSEEN===null)PSEEN=Object.assign({},cur);
 if(!t0){t0=Date.now();try{localStorage.setItem('pseen3t_'+PVIEW,t0)}catch(e){}}
 // -142: «всё увидено» в первые 10 мин — только для ставок, которые ещё ни на одном устройстве не смотрели (t нет)
 if(Date.now()-t0<600000)for(const id in cur)if(!PSEEN[id]||!PSEEN[id].t)PSEEN[id]=cur[id];
 // (ушедшие ставки из учёта не удаляются: их вернула бы сверка с другим устройством; программа держит до 5000 записей)
 DELTA={};CHGB={};
 const add=(rows,col,v)=>{for(const r of rows){const k=r+'|'+col;DELTA[k]=(DELTA[k]||0)+v}};
 for(const b of bets){const s=PSEEN[b.id],c=cur[b.id];if(s&&s.c===c.c&&s.p===c.p)continue;
  CHGB[b.id]=1;const rows=[b.part+'|'+b.name,b.part+'|*','*|*'];
  if(!s)add(rows,'all',1);else add(rows,s.c,-1);
  add(rows,c.c,1);
  const mn=moneyCols(c.c,c.p),mo=s?moneyCols(s.c,s.p):{};
  for(const k in mn)add(rows,k,mn[k]);for(const k in mo)add(rows,k,-mo[k])}
 saveSeen();
}
const dlt=k=>DELTA[k]||0;
// закрыл окно ставок по цифре sel = «часть|вид|место»: показанные в нём ставки и ушедшие из этой клетки — увидены
function ackPop(sel){if(sel==='G')return;if(sel&&sel.startsWith('E|')){ackExpr(sel.slice(2));return}if(!sel||!LASTP||!PSEEN)return;const [part,name,st]=sel.split('|');
 for(const b of LASTP.bets||[]){if(!CHGB[b.id])continue;if(!((part==='*'||b.part===part)&&(name==='*'||b.name===name)))continue;
  const c=catOf(b),s=PSEEN[b.id];
  if(st==='all'||c===st||(s&&s.c===st))PSEEN[b.id]={c:c,p:b.profit_rub||0,t:Date.now()}}
 saveSeen()}
function watchChg(){}
// -140 (владелец 26.11: «у вкладок с экспрессами кружок появляется, я нажимаю на вкладку, а изменения не показываются»):
// у таблиц экспрессов — тот же учёт «+N/−N», что у ставок (-109): ESEEN[id купона] = {c: клетка, p: ₽}, когда купон «увидели»
// (localStorage eseen_<вид>); первый раз — всё, что есть, считается увиденным. Сбрасывается только закрытием окна по цифре.
let ESEEN={},EDELTA={},ECHG={};
function saveE(){lsSave('eseen_'+PVIEW,ESEEN)}
const emon=(c,p)=>{const o={};if(!RES.includes(c))return o;o.done=p;if(c==='выигрыш')o.mw=p;if(c==='проигрыш')o.ml=p;return o};
// -176 (этап 2 диагностики, владелец 10.12 «да»): ожидание по честной цене после налога и обычный разброс везения — в рублях,
// на тех же рассчитанных ставках (купонах), что и «вышло», чтобы их можно было сравнить
function expLine(e,what,onw){if(!e)return '';
 if(!e.n)return '<div class="st">ожидание по честной цене появится, когда рассчитаются '+what+' с ценой закрытия Pinnacle</div>';
 return '<div class="st">по честной цене ожидалось после налога: <b>'+sg(e.exp,' ₽')+'</b> · на тех же '+onw+' вышло после налога: <b>'+sg(e.fact,' ₽')+'</b> · обычный разброс везения: ±'+e.luck+' ₽'+
  '<br><span class="mu">по '+e.n+' из '+e.of+' рассчитанных'+(e.n<e.of?' (у остальных нет цены закрытия Pinnacle — поэтому «вышло» здесь немного не совпадает со строкой «после налога» в таблице)':'')+'; разница меньше разброса — обычное везение или невезение</span></div>'}
function trackExpr(v){let S=null;try{S=JSON.parse(localStorage.getItem('eseen_'+PVIEW)||'null')}catch(e){}
 const cur={};for(const c of v.coupons||[])cur[c.id]={c:c.cat,p:c.profit_rub||0};
 if(!S)S=JSON.parse(JSON.stringify(cur));
 ESEEN=S;EDELTA={};ECHG={};
 const add=(k,x)=>{EDELTA[k]=(EDELTA[k]||0)+x};
 for(const id in cur){const s=S[id],c=cur[id];if(s&&s.c===c.c&&s.p===c.p)continue;ECHG[id]=1;
  if(!s)add('all',1);else add(s.c,-1);add(c.c,1);
  const mn=emon(c.c,c.p),mo=s?emon(s.c,s.p):{};for(const k in mn)add(k,mn[k]);for(const k in mo)add(k,-mo[k])}
 saveE()}
// закрыл окно купонов по цифре cat: показанные в нём купоны и ушедшие из этой клетки — увидены
function ackExpr(cat){const v=LASTP&&(LASTP.expr_views||{})[PVIEW];if(!v)return;
 const inC=c=>cat==='all'||c===cat||(cat==='done'&&RES.includes(c));
 for(const c of v.coupons||[]){if(!ECHG[c.id])continue;const s=ESEEN[c.id];
  if(cat==='all'||inC(c.cat)||(s&&inC(s.c)))ESEEN[c.id]={c:c.cat,p:c.profit_rub||0,t:Date.now()}}
 saveE()}
// -81 (владелец 22.11, снимок с телефона: «не влезла таблица» — у него крупнее шрифт и двузначные числа): на телефоне
// таблица, если шире места, уменьшается целиком (zoom), пока не влезет — при любом размере шрифта в браузере
function fitTable(el){if(!isPhone())return;const t=el.querySelector('.ptab');if(!t)return;
 t.style.zoom='';const p=t.parentElement,cs=getComputedStyle(p);
 const w=p.clientWidth-parseFloat(cs.paddingLeft)-parseFloat(cs.paddingRight);
 if(t.scrollWidth>w+1)t.style.zoom=Math.max(0.5,(w-1)/t.scrollWidth).toFixed(3);
 // -129: с МАТЧЕМ суммы пятизначные (+16497) — таблица шире; если и при 0.5 не влезла — листается вбок, а не обрезается
 p.style.overflowX='auto'}
window.addEventListener('resize',()=>{const el=document.getElementById('paper');if(el)fitTable(el)});
// -80: короткие названия видов в таблице на телефоне — чтобы таблица влезала целиком
const SHN={'Тотал голов':'Тотал','Инд. тотал хозяев':'Инд. хоз.','Инд. тотал гостей':'Инд. гост.','1-Й ТАЙМ':'1 ТАЙМ'};
// -132 (владелец 26.11: «когда в таблице что-то меняется — у неактивных вкладок пометка… просто жёлтая точка»):
// у каждой вкладки — снимок «где была каждая ставка/купон», когда вкладку последний раз видели (localStorage tabseen_<вид>);
// новая ставка/купон или переход в другую клетку (Ждут → Идут → Расчёт → ✓/✗/↩) — жёлтая точка; открыли вкладку — снимок обновился
function tabSig(code,p){const o={};
 if(isExpr(code)){for(const c of (((p.expr_views||{})[code]||{}).coupons||[]))o['c'+c.created]=c.cat}
 else for(const b of (((p.views||{})[code]||{}).bets||[]))o[b.id]=catOf(b);
 return o}
// -142: запись — {c: клетка, t: когда увидели} (раньше — просто клетка), чтобы вкладку, открытую на телефоне, ноутбук считал увиденной
const tcOf=v=>(v&&typeof v==='object')?v.c:v;
function tabDot(code,p){const cur=tabSig(code,p),key='tabseen_'+code;const seen=lsGet(key);
 if(code===PVIEW&&seen&&document.visibilityState!=='visible')return false;   // окно не на экране — не «увидено»
 if(code===PVIEW||!seen){                                // открытая вкладка (или первый раз) — всё увидено
  const s=seen||{},now=Date.now();for(const k in cur)if(tcOf(s[k])!==cur[k])s[k]={c:cur[k],t:seen?now:0};
  lsSave(key,s);return false}
 for(const k in cur)if(tcOf(seen[k])!==cur[k])return true;
 return false}
// -136 (владелец 26.11: «во всплывающих окнах, где экспрессы, страница обновляется и поднимает окно вверх, когда я его
// прокручиваю»; «можно же сделать удобнее»): окно и таблица перерисовываются, ТОЛЬКО если содержимое изменилось; при перерисовке
// того же окна (тот же key) прокрутка списка сохраняется — ничего не прыгает и не мигает без причины
function setHTML(el,html,key){if(!el)return false;if(el._h===html&&el._k===key)return false;
 const mb=el.querySelector('.mbody'),sc=(mb&&el._k===key)?mb.scrollTop:0;
 el.innerHTML=html;el._h=html;el._k=key;
 const mb2=el.querySelector('.mbody');if(mb2&&sc)mb2.scrollTop=sc;return true}
function vtabs(p){let h='<div class="pvsw">';for(const [code,nm] of VTABS){const v=isExpr(code)?(p.expr_views||{})[code]:(p.views||{})[code];
  const n=isExpr(code)?(v?v.n:0):(v&&v.simple_total?v.simple_total.n:0);
  const dot=tabDot(code,p);
  // -146 (владелец 28.11: «для каждой вкладки правее цифры кнопку со значком графика; во всплывающем окне — график только этого способа»)
  h+='<button class="pvb'+(PVIEW===code?' on':'')+'" onclick="setView(\''+code+'\')">'+nm+' · '+n+(dot?'<span class="tdot" title="в этой таблице есть изменения"></span>':'')
   +'<span class="gico" onclick="event.stopPropagation();popCharts(\''+code+'\')" title="график: итог и после налога после каждой ставки">📈</span></button>'}
 return h+'</div>'}
// -130: таблица экспрессов Олимпа (А/Б): итог купонов по 100 ₽, держались ли цены, CLV ног, последние купоны
function renderExpr(p0,p){
 const el=document.getElementById('paper');const v=(p.expr_views||{})[PVIEW]||{n:0,coupons:[]};
 // -131 (владелец 26.11: «а что я кнопки с цифрами нажать не могу?»): цифра открывает окно с купонами этой клетки
 const z=(x,k)=>x?'<span class="num" data-epop="'+k+'">'+x+'</span>':'·',m=(x,k)=>x?'<span class="num" data-epop="'+k+'">'+sg(x,'<span class="lg"> ₽</span>')+'</span>':'<span class="mu">·</span>';
 // -140: «+N/−N» с прошлого раза, как у ставок: рамка — изменилось, пунктир — убыло
 trackExpr(v);
 const ed=k=>Math.round(EDELTA[k]||0),eck=k=>{const d=ed(k);return d?' dch'+(d<0?' dneg':''):''},
       edl=k=>{const d=ed(k);return d?'<span class="dl">'+(d>0?'+':'−')+Math.abs(d)+'</span>':''},
       td=(cl,inner,k)=>'<td class="'+cl+eck(k)+'">'+inner+edl(k)+'</td>';
 let h='<div class="pp"><h2>Ставки на бумаге · по '+p.stake_rub+' ₽, одна ставка на событие</h2>'+vtabs(p0);
 h+='<table class="ptab"><tr><th><span class="lg">Купоны</span><span class="sh">Купоны</span></th><th><span class="lg">Сделано</span><span class="sh">Всего</span></th><th><span class="lg">✓ Выиграно</span><span class="sh">✓</span></th><th><span class="lg">✗ Проиграно</span><span class="sh">✗</span></th><th><span class="lg">↩ Возврат</span><span class="sh">↩</span></th><th>Ждут</th><th>Идут</th><th><span class="lg">Выиграл</span><span class="sh">+₽</span></th><th><span class="lg">Проиграл</span><span class="sh">−₽</span></th><th><span class="lg">Итог</span><span class="sh">₽</span></th></tr>';
 h+='<tr class="tot"><td>Экспрессы</td>'+td('n',v.n?z(v.n,'all'):0,'all')+td('w',z(v.w,'выигрыш'),'выигрыш')+td('l',z(v.l,'проигрыш'),'проигрыш')+td('p',z(v.push,'возврат'),'возврат')+td('',z(v.wait,'wait'),'wait')+td('lvc',z(v.live,'live'),'live')+td('mw',m(v.won_rub,'выигрыш'),'mw')+td('ml',m(v.lost_rub,'проигрыш'),'ml')+td('',m(v.profit_rub,'done'),'done')+'</tr>';
 if(v.w||v.l||v.push)h+='<tr class="taxr"><td><span class="lg">после налога 13%</span><span class="sh">после налога</span></td><td colspan="8" class="taxn"><span class="lg">13% с выигрыша купона, проигрыши не вычитаются</span><span class="sh">13% с выигрыша</span></td><td>'+m(v.profit_tax_rub)+'</td></tr>';
 h+='</table>';
 const hd=v.hold||{},cl=v.clv||{};
 h+='<div class="st">цены всех ног держались через 90 с: '+(hd.n?hd.ok+' из '+hd.n+' купонов ('+Math.round(100*hd.ok/hd.n)+'%)':'пока не проверено')+
    ' · кф ног лучше закрытия Pinnacle: '+(cl.n?(cl.mean>0?'+':'')+cl.mean+'% по '+cl.n+' ног':'пока нет рассчитанных ног')+'</div>';
 if(v.n)h+=expLine(v.expect,'купоны','купонах');
 if(!v.n)h+='<div class="st">пока ни одного купона — купон собирается, когда у Олимпа одновременно есть '+(PVIEW==='ЭА'?'3 ставки из разных матчей с перевесом от 5%':'2 ставки из разных матчей с перевесом от 8%')+' и свежей ценой</div>';
 // -134 (владелец 26.11: «а это тогда не нужно ведь, я же открываю всё как раньше»): список купонов под таблицей убран —
 // купоны открываются по цифре таблицы (окно popExpr)
 if(setHTML(el,h+'</div>','paperE'))fitTable(el);
 const pe=document.getElementById('pop'),ae=document.activeElement;
 if(pe&&pe.style.display==='flex'&&POPSEL&&POPSEL.startsWith('E|')&&!(ae&&ae.tagName==='INPUT'&&pe.contains(ae)))popExpr(POPSEL.slice(2));
}
// -133 (владелец 26.11: «для экспрессов такой же формат записи, просто в экспресс объединить»; «итог по каждому событию
// отдельно»): купоны — таблица как в окне «что там было»: шапка купона (кф, шанс, итог купона в ₽, держались ли цены) и строки
// его событий с итогом каждого события; купон обведён рамкой
const BETHEAD='<tr><th>Матч</th><th>Ставка</th><th>Контора</th><th>Кф</th><th>Перевес</th><th>Шанс</th><th>Начало</th><th>Итог</th></tr>';
function cpnRows(c){const now=Date.now()/1000;
 const res=c.status==='open'?(c.cat==='live'?'<span class="lvc">идёт</span>':'<span class="mu">ждёт матчей</span>'):(c.profit_rub>0?'<span class="pos">✓ купон выиграл +'+c.profit_rub+' ₽</span>':(c.profit_rub<0?'<span class="neg">✗ купон проиграл '+c.profit_rub+' ₽</span>':'↩ возврат 0 ₽'));
 const ch=ECHG[c.id]?'chg ':'';   // -140: изменившийся с прошлого раза купон выделен, пока окно не закрыто
 let h='<tr class="'+ch+'exh"><td colspan="8"><span class="exb">ЭКСПРЕСС · '+c.legs.length+' '+(c.legs.length<5?'события':'событий')+'</span> собран '+when(c.created).split(' · ')[0]+' · кф купона <b>'+c.odds.toFixed(2)+'</b>'+(c.chance?' · шанс ~'+Math.round(100*c.chance)+'%':'')+' · '+res+(c.held===false?' · <span class="neg">цена ушла за 90 с</span>':(c.held?' · <span class="pos">цены держались</span>':''))+'</td></tr>';
 c.legs.forEach((l,i)=>{h+=betRow(l,now,ch+'exl'+(i===c.legs.length-1?' exlast':''))});
 return h+'<tr class="exsp"><td colspan="8"></td></tr>'}
function cpnTable(L){return '<table class="mt ext">'+BETHEAD+L.map(cpnRows).join('')+'</table>'}
// -131: один купон — время сборки, кф, шанс купона, итог, держались ли цены; ниже — его ставки (до -133)
function cpnHtml(c){
 const e=t=>String(t==null?'':t).replace(/&/g,'&amp;').replace(/</g,'&lt;');
 const res=c.status==='open'?(c.cat==='live'?'<span class="lvc">идёт</span>':'<span class="mu">ждёт</span>'):(c.profit_rub>0?'<span class="pos">✓ +'+c.profit_rub+' ₽</span>':(c.profit_rub<0?'<span class="neg">✗ '+c.profit_rub+' ₽</span>':'↩ возврат'));
 let h='<div class="cpn"><div class="cph">'+when(c.created).split(' · ')[0]+' · кф купона <b>'+c.odds.toFixed(2)+'</b>'+(c.chance?' · шанс ~'+Math.round(100*c.chance)+'%':'')+' · '+res+(c.held===false?' · <span class="neg">цена ушла за 90 с</span>':(c.held?' · <span class="pos">цены держались</span>':''))+'</div>';
 for(const l of c.legs){const r=l.res?' · <span class="mu">'+l.res[0]+':'+l.res[1]+'</span>':'';
  h+='<div class="cpl"><span class="kind ks '+(l.kind&&l.kind[1]||'m')+'">'+e(l.kind&&l.kind[0]||'')+'</span> '+(l.url?'<a href="'+e(l.url)+'" target="_blank">'+e(l.title)+'</a>':e(l.title))+' · <b>'+e(l.bet)+'</b> · кф '+l.odds.toFixed(2)+' · <span class="mu">'+when(l.start_ts).split(' · ')[0]+'</span>'+r+'</div>'}
 return h+'</div>'}
const ECAT={all:'все купоны',выигрыш:'выиграли',проигрыш:'проиграли',возврат:'возврат',wait:'ждут матчей',live:'идут',done:'рассчитанные'};
function popExpr(cat){
 const p=LASTP,v=p&&(p.expr_views||{})[PVIEW];if(!v)return;POPSEL='E|'+cat;
 const L=(v.coupons||[]).filter(c=>cat==='all'||c.cat===cat||(cat==='done'&&['выигрыш','проигрыш','возврат'].includes(c.cat)));
 const nm=(VTABS.find(t=>t[0]===PVIEW)||['',''])[1];
 let h='<div class="mbox"><div class="mhd"><b>'+nm+' — '+ECAT[cat]+' ('+L.length+')</b><span class="mx" onclick="closePop()">✕</span></div><div class="mbody">';
 h+=L.length?cpnTable(L):'<div class="mu">нет купонов</div>';
 setHTML(document.getElementById('pop'),h+'</div></div>','E|'+PVIEW+'|'+cat);document.getElementById('pop').style.display='flex'}
function renderPaper(p){
 const p0=p;
 // -130: вкладки экспрессов — своя таблица (купоны), без учёта «+N/−N»
 if(p&&!p.error&&isExpr(PVIEW)){LASTP=p;renderExpr(p,p);return}
 // -123: выбранный способ (П/Р) подставляется в общие поля — дальше всё как раньше
 if(p&&p.views){const v=p.views[PVIEW]||p.views[VMAIN];if(v)p=Object.assign({},p,{simple:v.simple,simple_total:v.simple_total,bets:v.bets})}
 // -119 (владелец 24.11: «пари и фон можно считать просто за пари — ставки в фоне могли быть сделаны и в пари»; кф совпали
 // в 518 из 521 одинаковых ставок журнала): старые ставки Фонбета показываются как PARI, ссылка — на тот же матч на pari.ru
 for(const b of (p&&p.bets)||[])if(b.bk==='Фонбет'){b.bk='PARI';if(b.bk_url)b.bk_url=b.bk_url.replace('https://fon.bet/','https://pari.ru/')}
 LASTP=p;
 const el=document.getElementById('paper');if(!p||p.error){setHTML(el,p&&p.error?'<div class="pp st">бумага: '+p.error+'</div>':'','err');return}
 trackChg(p);
 const z=x=>x?x:'·';
 const ck=(sel,k)=>{const d=dlt(sel+'|'+k);return d?' dch'+(d<0?' dneg':''):''};
 const dl=(sel,k)=>{const d=Math.round(dlt(sel+'|'+k));return d?'<span class="dl">'+(d>0?'+':'−')+Math.abs(d)+'</span>':''};
 const c=(v,cl,sel,k)=>'<td class="'+cl+(v?' clk':'')+ck(sel,k)+'">'+(v?'<span class="num" data-pop="'+sel+'|'+k+'">'+(cl==='n'?v:z(v))+'</span>':(cl==='n'?v:z(v)))+dl(sel,k)+'</td>';
 const cells=(g,sel)=>{const [pa,na]=sel.split('|'),se=settleOf(p,pa,na),lv=liveOf(p,pa,na),mo=moneyOf(p,pa,na);return c(g.n,'n',sel,'all')+c(g.w,'w',sel,'выигрыш')+c(g.l,'l',sel,'проигрыш')+c(g.push,'p',sel,'возврат')+c(g.n-g.done-se-lv,'',sel,'open')+c(lv,'lvc',sel,'live')+c(se,'stl',sel,'settle')+mcell(mo.w,'mw',sel,'выиграл','выигрыш')+mcell(mo.l,'ml',sel,'проиграл','проигрыш')+'<td class="'+ck(sel,'итог').replace(/^ /,'')+'">'+(g.done?sg(mo.t,'<span class="lg"> ₽</span>'):'<span class="mu">—</span>')+dl(sel,'итог')+'</td>'};
 const mcell=(v,cl,sel,k,st)=>'<td class="'+cl+(v?' clk':'')+ck(sel,k)+'">'+(v?'<span class="num" data-pop="'+sel+'|'+st+'">'+sg(v,'<span class="lg"> ₽</span>')+'</span>':'<span class="mu">·</span>')+dl(sel,k)+'</td>';
 let h='<div class="pp"><h2>Ставки на бумаге · по '+p.stake_rub+' ₽, одна ставка на событие</h2>';
 // -123: переключатель двух таблиц одного способа (угловые + аутсайдеры): ставка как появилась / за 5–15 мин до начала
 // -130 (владелец 26.11: «технический текст вообще можно убрать»): подпись под кнопками убрана
 if(p.views)h+=vtabs(p0);
 // -124 (владелец 24.11: «хотя бы пустая пока, но могла бы уже быть табличка»): пустая таблица — с теми же колонками и частями
 const EMPTY=!p.simple||!p.simple.length,Z={n:0,w:0,l:0,push:0,done:0,profit_rub:0};
 // -88 (владелец 22.11: «а сверху „идут“ убрать тогда»): плашка «● N» убрана — теперь это колонка «Идут»
 h+='<table class="ptab"><tr><th><span class="lg">Вид ставки</span><span class="sh">Вид</span></th><th><span class="lg">Сделано</span><span class="sh">Всего</span></th><th><span class="lg">✓ Выиграно</span><span class="sh">✓</span></th><th><span class="lg">✗ Проиграно</span><span class="sh">✗</span></th><th><span class="lg">↩ Возврат</span><span class="sh">↩</span></th><th>Ждут</th><th>Идут</th><th><span class="lg">Расчёт</span><span class="sh">Расч.</span></th><th><span class="lg">Выиграл</span><span class="sh">+₽</span></th><th><span class="lg">Проиграл</span><span class="sh">−₽</span></th><th><span class="lg">Итог</span><span class="sh">₽</span></th></tr>';
 const groups=[];for(const g of p.simple||[]){let G=groups.find(x=>x.part===g.part);if(!G){G={part:g.part,kc:g.kc,rows:[]};groups.push(G)}G.rows.push(g)}
 if(EMPTY)for(const [pt,kc] of [['МАТЧ','m'],['1-Й ТАЙМ','h1'],['УГЛОВЫЕ','c']])h+='<tr class="grp"><td><span class="chev"> </span><span class="kind ks '+kc+'">'+pt+'</span></td>'+cells(Z,pt+'|*')+'</tr>';
 for(const G of groups){
  const s={n:0,w:0,l:0,push:0,done:0,profit_rub:0};for(const r of G.rows)for(const k in s)s[k]+=r[k]||0;
  const closed=pclosed(G.part);
  h+='<tr class="grp" onclick="if(!event.target.closest(\'[data-pop]\'))pcol(\''+G.part+'\')"><td><span class="chev">'+(closed?'▸':'▾')+'</span><span class="kind ks '+G.kc+'">'+G.part+'</span> <span class="gn">'+G.rows.length+' вид'+(G.rows.length==1?'':(G.rows.length<5?'а':'ов'))+'</span></td>'+cells(s,G.part+'|*')+'</tr>';
  if(!closed)for(const r of G.rows){const nm=r.name||r.val;const sn=SHN[nm];h+='<tr class="sub"><td>'+(sn?'<span class="lg">'+nm+'</span><span class="sh">'+sn+'</span>':nm)+'</td>'+cells(r,G.part+'|'+r.name)+'</tr>'}
 }
 h+='<tr class="tot"><td>Всего</td>'+cells(p.simple_total||Z,'*|*')+'</tr>';
 const T=p.simple_total;if(T&&T.done)h+='<tr class="taxr"><td><span class="lg">после налога 13%</span><span class="sh">после налога</span></td><td colspan="9" class="taxn"><span class="lg">13% с каждого выигрыша, проигрыши не вычитаются</span><span class="sh">13% с выигрышей</span></td><td>'+sg(T.profit_tax_rub,'<span class="lg"> ₽</span>')+'</td></tr>';
 h+='</table>';
 if(EMPTY)h+='<div class="st">пока ни одной ставки'+(PVIEW==='У'?' — ставка записывается, когда у Олимпа свежая цена с перевесом выше налогового порога':(PVIEW==='Ф'?' — ставка записывается, когда у PARI или Винлайна цена с перевесом выше налогового порога':''))+'</div>';
 if(!EMPTY)h+=expLine(((p0.views||{})[PVIEW]||{}).expect,'ставки','ставках');
 if(PVIEW==='У'){const hv=((p0.views||{})['У']||{}).hold;if(hv&&hv.n)h+='<div class="st">цена держалась через 90 с: '+hv.ok+' из '+hv.n+' ('+Math.round(100*hv.ok/hv.n)+'%)</div>'}
 if(p.nodata&&PVIEW===VMAIN)h+='<div class="st">ещё '+p.nodata+' не рассчитать: нигде не нашёлся счёт — в итог не входят</div>';
 if(setHTML(el,h+'</div>','paper'))fitTable(el);
 const pe=document.getElementById('pop');
 const ae=document.activeElement;
 if(pe&&pe.style.display==='flex'&&POPSEL&&POPSEL!=='G'&&!POPSEL.startsWith('E|')&&!(ae&&ae.tagName==='INPUT'&&pe.contains(ae)))popBets(POPSEL)
 watchChg();
}



let PHEDIT=false;
async function phset(){const p=document.getElementById('phpass').value;const m=document.getElementById('phmsg');
 try{const r=await fetch('/api/phone_pass',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({p})});const d=await r.json();
  m.innerHTML=d.ok?'<span class="pos">сохранён — через минуту бот пришлёт ссылку по команде /site</span>':'<span class="bad">'+(d.why||'не сохранился')+'</span>';
  if(d.ok)document.getElementById('phpass').value=''}catch(e){m.textContent='не сохранился'}}
async function tgc(){const k=document.getElementById('tgkey').value.trim();if(!k)return;
 try{await fetch('/api/telegram',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token:k})})}catch(e){}}
async function post(u){try{await fetch(u,{method:'POST'})}catch(e){}}
tick();setInterval(tick,3000);
</script></body></html>"""


# ================================================================ Сайт с телефона (-79, владелец 22.11: «чтобы я с телефона
# мог открывать этот сайт, сделать под смартфон вёрстку»). Как в программе для роликов: бесплатный проход TryCloudflare —
# программа cloudflared (официальные выпуски Cloudflare на GitHub) стучится наружу, Cloudflare даёт ссылку
# https://…trycloudflare.com, бот присылает её на слово «сайт». По проходу страница видна интернету, поэтому пускает
# только пароль (не короче 10 знаков; на самом ноутбуке пароль не спрашивается). Пароль хранится только как отпечаток.
CF_URL = 'https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe'
CF_LINK = re.compile(r'https://[a-z0-9-]+\.trycloudflare\.com')
MIN_PASS = 10
CFG = {}


def pass_hash(pw, salt):
    import hashlib
    return hashlib.pbkdf2_hmac('sha256', pw.encode('utf-8'), salt.encode('utf-8'), 200000).hex()


def session_token():
    """жетон входа выводится из отпечатка пароля: сменили пароль — все старые входы недействительны"""
    import hmac
    import hashlib
    h = CFG.get('phone_pass_hash') or ''
    return hmac.new(h.encode(), b'stavki-session', hashlib.sha256).hexdigest() if h else ''


class Prohod:
    def __init__(self, cfg):
        self.cfg, self.proc, self.link, self.why = cfg, None, '', ''
        self.pid_file = HERE / 'prohod.pid'
        self.fails = 0
        threading.Thread(target=self.loop, daemon=True).start()

    def set(self, sost, why=''):
        self.why = why
        with STATE.lock:
            STATE.status['prohod'] = {'sost': sost, 'link': self.link, 'why': why,
                                      'pass_set': bool(self.cfg.get('phone_pass_hash'))}

    def exe(self):
        return HERE / 'vneshnie' / ('cloudflared.exe' if os.name == 'nt' else 'cloudflared')

    def ensure_exe(self):
        f = self.exe()
        if f.exists() and f.stat().st_size > 1_000_000:
            return f
        if os.name != 'nt':
            raise RuntimeError('проход сделан только для Windows')
        self.set('загрузка', 'скачиваю программу прохода с GitHub Cloudflare (~55 МБ, один раз)…')
        f.parent.mkdir(exist_ok=True)
        tmp = f.with_suffix('.part')
        with urllib.request.urlopen(urllib.request.Request(CF_URL, headers={'User-Agent': 'stavki'}), timeout=300) as r, \
                open(tmp, 'wb') as out:
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                out.write(b)
        tmp.replace(f)
        return f

    def kill_old(self):
        try:
            pid = int(self.pid_file.read_text())
            if os.name == 'nt':
                subprocess.run(['taskkill', '/PID', str(pid), '/F'], capture_output=True, timeout=10)
        except Exception:
            pass

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.kill()
            except Exception:
                pass
        self.proc, self.link = None, ''

    def start(self):
        f = self.ensure_exe()
        self.kill_old()
        flags = 0x08000000 if os.name == 'nt' else 0          # CREATE_NO_WINDOW — без чёрного окна
        self.proc = subprocess.Popen([str(f), 'tunnel', '--no-autoupdate', '--url', f"http://127.0.0.1:{self.cfg['port']}"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=flags)
        try:
            self.pid_file.write_text(str(self.proc.pid))
        except Exception:
            pass
        proc = self.proc

        def read():
            for raw in proc.stderr:
                m = CF_LINK.search(raw.decode('utf-8', 'replace'))
                if m and proc is self.proc:
                    self.link = m.group(0)
                    self.set('работает')
                    log('проход для телефона: ' + self.link)
        threading.Thread(target=read, daemon=True).start()
        self.set('запуск', 'жду ссылку от Cloudflare…')

    def alive(self):
        """ссылка отвечает из интернета (раз в 5 мин)"""
        try:
            with urllib.request.urlopen(self.link + '/api/ping', timeout=20) as r:
                return r.status == 200
        except Exception:
            return False

    def loop(self):
        import atexit
        atexit.register(self.stop)
        pauses, k, last_check, dead = [10, 30, 120, 600], 0, 0, 0
        while True:
            time.sleep(5)
            try:
                ok_pass = bool(self.cfg.get('phone_pass_hash'))
                if not ok_pass:
                    if self.proc:
                        self.stop()
                    self.set('выключен', f'задайте пароль для входа с телефона (не короче {MIN_PASS} знаков)')
                    continue
                if self.proc is None or self.proc.poll() is not None:
                    if self.proc is not None:
                        self.set('перезапуск', f'проход оборвался — поднимаю снова через {pauses[min(k, 3)]} с')
                        time.sleep(pauses[min(k, 3)])
                        k += 1
                    self.start()
                    last_check, dead = time.time(), 0
                    continue
                if self.link and time.time() - last_check > 300:
                    last_check = time.time()
                    if self.alive():
                        dead, k = 0, 0
                    else:
                        dead += 1
                        if dead >= 3:                      # ссылка умерла, а процесс жив — поднять новый
                            self.stop()
                            dead = 0
            except Exception as e:
                self.set('ошибка', str(e).splitlines()[0][:160])
                time.sleep(60)


PROHOD = None
LOGIN_FAILS = []

LOGIN_PAGE = """<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Ставки — вход</title><style>body{background:#0f1419;color:#e6edf3;font-family:system-ui,sans-serif;display:flex;
align-items:center;justify-content:center;min-height:100vh;margin:0}form{background:#151c24;padding:24px;border-radius:12px;
width:min(340px,90vw)}input{width:100%;box-sizing:border-box;font-size:18px;padding:10px;margin:12px 0;border-radius:8px;
border:1px solid #2e3744;background:#0f1419;color:#fff}button{width:100%;font-size:18px;padding:10px;border:0;border-radius:8px;
background:#2f7d4f;color:#fff}.e{color:#ff6b6b}</style></head><body><form method="post" action="/login">
<b>Ставки</b><div>Пароль для входа с телефона</div><input type="password" name="p" autofocus>__ERR__<button>Войти</button></form></body></html>"""


# -141 (владелец 27.11, снимок: «бумага: cannot unpack non-iterable NoneType object» на ноутбуке, а на телефоне в ту же минуту
# таблица в порядке): окно ноутбука и телефона спрашивают /api/state раз в 3 с каждое, сервер отвечает каждому в своём потоке,
# а связь с базой STATS_DB у всех потоков одна — два одновременных paper_stats мешают друг другу (запрос одного сбрасывает запрос
# другого, fetchone() отдаёт None). Теперь к STATS_DB — по очереди (STATS_LOCK), а таблица бумаги считается не чаще раза в 2 с
# и отдаётся всем окнам одна и та же (меньше работы, когда открыто несколько окон).
STATS_LOCK = threading.Lock()
PAPER_CACHE = {'ts': 0.0, 'v': None}
PAPER_TTL = 2.0


def paper_cached():
    with STATS_LOCK:
        if PAPER_CACHE['v'] is None or time.time() - PAPER_CACHE['ts'] >= PAPER_TTL:
            PAPER_CACHE['v'] = paper_stats(STATS_DB, STATS_STAKE)
            PAPER_CACHE['ts'] = time.time()
        return PAPER_CACHE['v']


# -142 (владелец 27.11: «если я событие на одном устройстве посмотрю, второе этого никак не понимает… утром посмотрел на ноуте,
# весь день — на телефоне, вечером открываю ноут, а там все + и −»): отметки «увидено» жили только в браузере каждого
# устройства. Теперь программа хранит их у себя (seen_sync.json) и раздаёт всем окнам: «+N/−N» таблиц (pseen3_<вид>, eseen_<вид>),
# жёлтые точки вкладок (tabseen_<вид>), «НОВОЕ»/«НОВАЯ» разделов (seen, newv). Запись — {ключ: {…, t: когда увидено}} или число-время;
# при слиянии по каждому ключу берётся более позднее увиденное (t), так что посмотренное на любом устройстве не теряется.
SEEN_SYNC = {'ver': 0, 'maps': {}, 'loaded': False}
SEEN_LOCK = threading.Lock()
SEEN_NAME = re.compile(r'^(?:(?:pseen3|eseen|tabseen)_[\wА-Яа-яЁё]{1,6}|seen|newv)$')
SEEN_MAX = 5000                     # записей в одной таблице отметок (старые — по времени — отбрасываются)


def seen_t(v):
    if isinstance(v, bool):
        return 0
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, dict):
        t = v.get('t')
        return t if isinstance(t, (int, float)) and not isinstance(t, bool) else 0
    return 0


def seen_merge(dst, src):
    """по каждому ключу — запись, увиденная позже; возвращает, изменилось ли что-то"""
    ch = False
    for k, v in src.items():
        if not isinstance(k, str) or len(k) > 300 or len(json.dumps(v, ensure_ascii=False)) > 20000:
            continue
        if k not in dst or seen_t(v) > seen_t(dst[k]):
            dst[k] = v
            ch = True
    if len(dst) > SEEN_MAX:
        for k in sorted(dst, key=lambda x: seen_t(dst[x]))[:len(dst) - SEEN_MAX]:
            del dst[k]
    return ch


def seen_load():
    if SEEN_SYNC['loaded']:
        return
    SEEN_SYNC['loaded'] = True
    try:
        d = json.loads((HERE / 'seen_sync.json').read_text(encoding='utf-8'))
        SEEN_SYNC['maps'] = {n: m for n, m in (d.get('maps') or {}).items() if SEEN_NAME.match(n) and isinstance(m, dict)}
        SEEN_SYNC['ver'] = int(d.get('ver') or 0)
    except Exception:
        pass


def seen_save():
    try:
        tmp = HERE / 'seen_sync.json.tmp'
        tmp.write_text(json.dumps({'ver': SEEN_SYNC['ver'], 'maps': SEEN_SYNC['maps']}, ensure_ascii=False), encoding='utf-8')
        os.replace(tmp, HERE / 'seen_sync.json')
    except Exception as e:
        log('отметки «увидено»: не сохранились — ' + str(e)[:100])


def seen_post(maps):
    """окно прислало свои отметки: слить с общими, вернуть общие по тем же таблицам"""
    with SEEN_LOCK:
        seen_load()
        prev = SEEN_SYNC['ver']
        ch = False
        for n, m in (maps or {}).items():
            if isinstance(n, str) and SEEN_NAME.match(n) and isinstance(m, dict):
                ch = seen_merge(SEEN_SYNC['maps'].setdefault(n, {}), m) or ch
        if ch:
            SEEN_SYNC['ver'] += 1
            seen_save()
        return {'ver': SEEN_SYNC['ver'], 'prev': prev,
                'maps': {n: SEEN_SYNC['maps'][n] for n in (maps or {}) if n in SEEN_SYNC['maps']}}


def seen_get():
    with SEEN_LOCK:
        seen_load()
        return {'ver': SEEN_SYNC['ver'], 'maps': SEEN_SYNC['maps']}


def seen_ver():
    with SEEN_LOCK:
        seen_load()
        return SEEN_SYNC['ver']


class QuietServer(ThreadingHTTPServer):
    """-141: окно закрыли или обновили, пока программа отвечала (ConnectionAbortedError 10053, BrokenPipe), — это не ошибка
    программы; раньше на каждый такой случай в чёрное окно печатался длинный текст ошибки"""
    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    def remote(self):
        """пришёл через проход Cloudflare (с телефона), а не с этого ноутбука"""
        return bool(self.headers.get('Cf-Connecting-Ip') or self.headers.get('Cf-Ray'))

    def authed(self):
        if not self.remote():
            return True
        tok = session_token()
        if not tok:
            return False
        import hmac
        for part in (self.headers.get('Cookie') or '').split(';'):
            k, _, v = part.strip().partition('=')
            if k == 'stk' and hmac.compare_digest(v, tok):
                return True
        return False

    def send_body(self, code, body, ctype, extra=()):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Cache-Control', 'no-store')
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def login_page(self, err=''):
        self.send_body(200, LOGIN_PAGE.replace('__ERR__', f'<div class="e">{err}</div>' if err else '').encode('utf-8'),
                       'text/html; charset=utf-8')

    def do_GET(self):
        if self.path.startswith('/api/ping'):
            return self.send_body(200, b'ok', 'text/plain')
        if not self.authed():
            if self.path.startswith('/api/'):
                return self.send_body(401, b'{"error": "login"}', 'application/json')
            return self.login_page()
        if self.path.startswith('/api/report_prog'):     # -150: ход сборки отчёта (без замка базы — отвечает сразу)
            return self.send_body(200, json.dumps(REPORT_PROG, ensure_ascii=False).encode('utf-8'),
                                  'application/json; charset=utf-8')
        if self.path.startswith('/api/report'):
            report_prog(1, 'ждёт очереди к базе')
            try:
                with STATS_LOCK:
                    body = build_report(STATS_DB)
            except Exception as e:
                body = ('отчёт не собрался: ' + str(e)[:300]).encode('utf-8')
                self.send_response(500)
                self.send_header('Content-Type', 'text/plain; charset=utf-8')
                self.end_headers()
                self.wfile.write(body)
                return
            name = 'otchet_' + datetime.datetime.now(MSK).strftime('%Y%m%d_%H%M') + '.zip'
            self.send_response(200)
            self.send_header('Content-Type', 'application/zip')
            self.send_header('Content-Length', str(len(body)))      # -150: окно показывает, сколько скачано
            self.send_header('Content-Disposition', f'attachment; filename="{name}"')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith('/api/seen'):
            return self.send_body(200, json.dumps(seen_get(), ensure_ascii=False).encode('utf-8'),
                                  'application/json; charset=utf-8')
        if self.path.startswith('/api/charts'):          # -145: графики способов (считаются не чаще раза в 30 с)
            try:
                with STATS_LOCK:
                    if CHARTS_CACHE['v'] is None or time.time() - CHARTS_CACHE['ts'] >= 30:
                        # владелец 28.11: в программе — только вкладки окна; испытываемые способы — графиками в чат
                        CHARTS_CACHE['v'] = {'items': [x for x in charts_data(STATS_DB, STATS_STAKE) if x['visible']],
                                             'made': now_str()}
                        CHARTS_CACHE['ts'] = time.time()
                    res = CHARTS_CACHE['v']
            except Exception as e:
                res = {'error': str(e)[:150]}
            return self.send_body(200, json.dumps(res, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')
        if self.path.startswith('/api/state'):
            snap = STATE.snapshot()
            now_ = time.time()
            for v in snap.get('values') or []:
                v['fits'] = view_fits(v, now_)
            try:
                snap['paper'] = paper_cached()
            except Exception as e:
                snap['paper'] = {'error': str(e)[:120]}
            snap['seen_ver'] = seen_ver()
            body = json.dumps(snap, ensure_ascii=False).encode('utf-8')
            ctype = 'application/json; charset=utf-8'
        else:
            body = PAGE.replace('__VERSION__', VERSION).encode('utf-8')
            ctype = 'text/html; charset=utf-8'
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path.startswith('/login'):
            now = time.time()
            LOGIN_FAILS[:] = [t for t in LOGIN_FAILS if now - t < 900]
            if len(LOGIN_FAILS) >= 8:
                return self.login_page('Слишком много неверных попыток — подождите 15 минут.')
            try:
                n = int(self.headers.get('Content-Length') or 0)
                pw = urllib.parse.parse_qs(self.rfile.read(min(n, 2000)).decode('utf-8')).get('p', [''])[0]
            except Exception:
                pw = ''
            h, salt = CFG.get('phone_pass_hash'), CFG.get('phone_pass_salt', '')
            import hmac
            if h and pw and hmac.compare_digest(pass_hash(pw, salt), h):
                return self.send_body(303, b'', 'text/plain', (
                    ('Location', '/'),
                    ('Set-Cookie', f'stk={session_token()}; Path=/; Max-Age=2592000; HttpOnly; Secure; SameSite=Lax')))
            LOGIN_FAILS.append(now)
            return self.login_page('Неверный пароль.')
        if not self.authed():
            return self.send_body(401, b'{"error": "login"}', 'application/json')
        if self.remote() and (self.path.startswith('/api/telegram') or self.path.startswith('/api/phone_pass')
                              or self.path.startswith('/api/autostart')):
            return self.send_body(403, b'{"error": "only from the laptop"}', 'application/json')
        if self.path.startswith('/api/phone_pass'):
            try:
                n = int(self.headers.get('Content-Length') or 0)
                pw = json.loads(self.rfile.read(n).decode('utf-8') or '{}').get('p', '')
            except Exception:
                pw = ''
            if len(pw) < MIN_PASS:
                return self.send_body(200, json.dumps({'ok': False, 'why': f'нужно не меньше {MIN_PASS} знаков'},
                                                      ensure_ascii=False).encode('utf-8'), 'application/json')
            salt = os.urandom(16).hex()
            CFG['phone_pass_salt'], CFG['phone_pass_hash'] = salt, pass_hash(pw, salt)
            save_config_keys({'phone_pass_salt': salt, 'phone_pass_hash': CFG['phone_pass_hash']})
            log('задан пароль для входа с телефона')
            return self.send_body(200, b'{"ok": true}', 'application/json')
        if self.path.startswith('/api/check_update'):
            with STATE.lock:
                STATE.status['check_now'] = True
            body = b'{"ok": true}'
        elif self.path.startswith('/api/telegram'):
            try:
                n = int(self.headers.get('Content-Length') or 0)
                token = json.loads(self.rfile.read(n).decode('utf-8') or '{}').get('token', '')
            except Exception:
                token = ''
            if token and TG:
                threading.Thread(target=TG.connect, args=(token,), daemon=True).start()
            body = b'{"ok": true}'
        elif self.path.startswith('/api/seen'):
            try:
                n = int(self.headers.get('Content-Length') or 0)
                q = json.loads(self.rfile.read(min(n, 3_000_000)).decode('utf-8') or '{}') if n <= 3_000_000 else {}
                res = seen_post(q.get('maps') if isinstance(q, dict) else {})
            except Exception as e:
                res = {'error': str(e)[:100]}
            body = json.dumps(res, ensure_ascii=False).encode('utf-8')
        elif self.path.startswith('/api/manual_score'):
            try:
                n = int(self.headers.get('Content-Length') or 0)
                q = json.loads(self.rfile.read(min(n, 2000)).decode('utf-8') or '{}')
                mid, part, h, a = int(q['mid']), str(q['part']), int(q['h']), int(q['a'])
                ok = part in ('c', 'h1', 'ft', 'x') and 0 <= h <= 40 and 0 <= a <= 40   # x — -144: матч не состоялся
            except Exception:
                ok = False
            if ok:
                with STATE.lock:
                    STATE.manual_q.append((mid, part, h, a))
            body = json.dumps({'ok': ok}).encode('utf-8')
        elif self.path.startswith('/api/autostart'):
            try:
                n = int(self.headers.get('Content-Length') or 0)
                on = bool(json.loads(self.rfile.read(min(n, 200)).decode('utf-8') or '{}').get('on'))
            except Exception:
                on = True
            CFG['autostart'] = on
            save_config_keys({'autostart': on})
            autostart_apply(on)
            body = b'{"ok": true}'
        elif self.path.startswith('/api/razvedka'):
            with STATE.lock:
                if not STATE.status['razvedka'] or STATE.status['razvedka'].startswith('готово'):
                    STATE.razvedka_requested = True
                    STATE.status['razvedka'] = 'в очереди…'
            log('нажата кнопка «Разведка контор»')
            body = b'{"ok": true}'
        elif self.path.startswith('/api/update'):
            with STATE.lock:
                STATE.restart_requested = True
                STATE.status['restarting'] = True
            log('нажата кнопка «Обновить»')
            body = b'{"ok": true}'
        else:
            body = b'{"ok": false}'
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass

# ---------------------------------------------------------------- сбор

MARKET_NAMES = {'match_winner': '1Х2', 'total_points': 'Тотал', 'asian_handicap': 'Фора',
                'both_teams_to_score': 'Обе забьют', 'double_chance': 'Двойной шанс'}

BUSY_STATUSES = (429, 502, 503, 504, -1)

FETCH_MANY_JS = """async (urls) => Promise.all(urls.map(async (url) => { const t0 = performance.now();
 const c = new AbortController(); const tm = setTimeout(() => c.abort(), %d);
 try { const r = await fetch(url, {credentials: 'include', cache: 'no-store', signal: c.signal});
 return {status: r.status, text: await r.text(), ms: performance.now() - t0}; }
 catch (e) { return {status: -1, text: c.signal.aborted ? 'нет ответа за %d с' : String(e), ms: performance.now() - t0}; }
 finally { clearTimeout(tm); } }))""" % (FETCH_TIMEOUT_MS, FETCH_TIMEOUT_MS // 1000)

RAZVEDKA_SITES = [('fonbet', 'Фонбет', 'https://fon.bet/'),
                  ('pari', 'PARI', 'https://pari.ru/'),
                  ('winline', 'Винлайн', 'https://winline.ru/')]

FETCH_JS = """async (url) => { const c = new AbortController(); const tm = setTimeout(() => c.abort(), %d);
 try { const r = await fetch(url, {credentials: 'include', cache: 'no-store', signal: c.signal});
 return {status: r.status, text: await r.text()}; } catch (e) { return {status: -1, text: c.signal.aborted ? 'нет ответа за %d с' : String(e)}; }
 finally { clearTimeout(tm); } }""" % (FETCH_TIMEOUT_MS, FETCH_TIMEOUT_MS // 1000)


def log(msg):
    line = f'{now_str()} {msg}'
    print(line, flush=True)
    try:
        with open(HERE / 'log.txt', 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:
        pass


ERRLOG = []        # (источник или None, когда, текст) — ошибка пропадает, когда её источник снова заработал


def _errors_publish():
    now = time.time()
    ERRLOG[:] = [e for e in ERRLOG if e[0] is not None or now - e[1] < 900][-20:]   # без источника — живёт 15 мин
    STATE.status['errors'] = [e[2] for e in ERRLOG][-5:]


def add_error(msg, key=None):
    log('ОШИБКА: ' + msg)
    with STATE.lock:
        ERRLOG[:] = [e for e in ERRLOG if not (key is not None and e[0] == key)]   # от одного источника — последняя
        ERRLOG.append((key, time.time(), f'{now_str()} {msg}'))
        _errors_publish()


def clear_error(key):
    """источник снова работает — его ошибка больше не актуальна (владелец 21.11)"""
    with STATE.lock:
        if any(e[0] == key for e in ERRLOG) or ERRLOG:
            ERRLOG[:] = [e for e in ERRLOG if e[0] != key]
            _errors_publish()


class Collector:
    def __init__(self, cfg, con):
        self.cfg = cfg
        self.con = con
        self.page = None
        self.browser = None
        self.pw = None
        self.last_events = 0
        self.ever_ok = False
        self.feeds = [DirectFeed(b) for b in DIRECT_BOOKS if b['name'] in MY_BOOKMAKERS and b['name'] not in DROP_FEEDS]
        if 'Винлайн' in MY_BOOKMAKERS:
            self.feeds.append(WinlineFeed())
        if self.cfg.get('olimp', True):            # -97: Олимп — только в журнал CLV (JOURNAL_ONLY)
            self.feeds.append(OlimpFeed())
        self.pin = PinnacleFeed()
        try:                                       # -91: цены Pinnacle с прошлого запуска (перезапуск при обновлении)
            n = load_pin_state(self.pin)
            if n:
                log(f'Pinnacle: взял с прошлого запуска цены {n} матчей (у каждой своё время — устаревшие не берутся)')
        except Exception as e:
            log('цены Pinnacle с прошлого запуска не взял: ' + str(e).splitlines()[0][:150])
        self.pin_start_try = 0
        self.stats_teams = (0, set())      # (когда собран, команды текущего сезона)
        self.bk_known = dict(con.execute('SELECT event_id, match_id FROM bk_events').fetchall())
        self.cdet, self.csrc = {}, {}      # -128: табло матчей (угловые) и откуда взяты угловые матчей с нашей ставкой
        self.ext = ExtStats()
        con.execute("DELETE FROM sofa_link WHERE url = ''")      # не нашлись при прошлом запуске — искать заново
        con.commit()
        self.ext_last = 0
        self.covered_cache = {}
        # odds.ru отвечает 502, когда запросов сразу слишком много: размер пакета подстраивается сам
        self.batch_cur = cfg['batch_matches']
        self.extra_pause = 0.0
        self.ok_streak = 0
        self.busy_log = []          # время каждого ответа «сервер занят» (502/503/504/429)
        self.rejected = {}          # -150: матчи, которые odds.ru отклоняет (400) — номер → ответ, в отчёт

    # --- браузер
    def start_browser(self):
        from playwright.sync_api import sync_playwright
        if self.pw is None:
            self.pw = sync_playwright().start()
        for channel in ('chrome', 'msedge', None):
            try:
                kw = {'headless': self.cfg['headless'], 'args': list(BROWSER_ARGS)}     # -153: без картинок
                if channel:
                    kw['channel'] = channel
                self.browser = self.pw.chromium.launch(**kw)
                break
            except Exception as e:
                log(f'браузер {channel or "chromium"} не запустился: {str(e).splitlines()[0]}')
        if self.browser is None:
            raise RuntimeError('не удалось запустить браузер')
        self.page = self.browser.new_page(locale='ru-RU')
        lighten_page(self.page, 'odds.ru')          # -159
        # -177 (отчёт 10.12 22:12): при перезапуске браузера после обрыва связи odds.ru не открылся (ERR_CONNECTION_TIMED_OUT),
        # ошибка вылетала отсюда — вкладки Олимпа, PARI, Винлайна заново не открывались и до конца опрашивались закрытые
        # («Target page, context or browser has been closed», Олимп без цен 50 мин). Теперь odds.ru не открылся — ошибка
        # в окно, а конторы и Pinnacle открываются всё равно; odds.ru программа спрашивает дальше, не ответит — новый перезапуск.
        try:
            self.page.goto('https://odds.ru/football/', wait_until='domcontentloaded', timeout=90000)
            self.page.wait_for_timeout(5000)
            log('браузер открыт, odds.ru загружен')
            clear_error('odds.ru открытие')
            park_feed(self, 'odds.ru')              # -153: облегчить вкладку odds.ru
        except Exception as e:
            if not getattr(self, 'ever_ok', False):
                raise                               # первый запуск — как раньше (main решает, что делать)
            add_error('odds.ru не открылся при перезапуске браузера: ' + str(e).splitlines()[0][:120], 'odds.ru открытие')
        if getattr(self, 'ever_ok', False):
            # -177: перезапуск — сайты контор открывает poll_feeds по одному за круг (сайт ждём 30 с, а не 90): все подряд в этом
            # же круге при плохой связи держали бы программу до 12 мин, и сторож зависания (-167) счёл бы её зависшей
            for f in self.feeds:
                f.page, f.need_start, f.start_try = None, not getattr(f, 'blocked', False), 0
                f.start_fails = max(1, getattr(f, 'start_fails', 0))
                f.parked = False
        else:
            for f in self.feeds:
                self.feed_start(f)
        STATE.loop_beat = time.time()
        self.start_pin()

    FEED_RETRY = 120        # -143: сайт конторы не открылся — следующая попытка через 2 мин

    def feed_start(self, f):
        """-143 (владелец 27.11, снимок: «Олимп: сайт не открылся: Page.goto: Timeout 90000ms exceeded»): раньше при неудаче
        на запуске программа больше не пробовала — контора оставалась без цен до перезапуска, а недогруженная страница
        опрашивалась впустую. Теперь страница закрывается, через 2 мин — новая попытка (пока не откроется). Капча — стоп."""
        f.start_try = time.time()
        try:
            # повторная попытка ждёт сайт 30 с, а не 90: пока открывается страница, остальная программа стоит
            f.start(self.browser, timeout=30000 if getattr(f, 'start_fails', 0) else 90000)
            f.need_start = False
            if not isinstance(f, WinlineFeed):      # -153: Винлайн читает поток самого сайта — его вкладку не трогаем
                park_feed(f, f.name)
            if getattr(f, 'start_fails', 0):
                log(f'{f.name}: сайт открылся с {f.start_fails + 1}-й попытки')
            f.start_fails = 0
            clear_error(f.name)
            return True
        except Exception as e:
            f.start_fails = getattr(f, 'start_fails', 0) + 1
            f.need_start = not getattr(f, 'blocked', False)
            try:
                if f.page is not None:
                    f.page.close()
            except Exception:
                pass
            f.page = None
            msg = str(e).splitlines()[0][:120]
            add_error(f'{f.name}: сайт не открылся ({msg})' + (f' — попытка {f.start_fails}, следующая через '
                                                              f'{min(2 * 2 ** (f.start_fails - 1), 10)} мин'
                                                              if f.need_start else ''), f.name)
            return False

    def start_pin(self):
        self.pin_start_try = time.time()
        try:
            if self.pin.page is not None:
                try:
                    self.pin.page.close()
                except Exception:
                    pass
                self.pin.page = None
            self.pin.fails = 0
            self.pin.start(self.browser)
            if self.pin.mode == 'thread':           # -153: цены идут напрямую, без браузера — вкладка Pinnacle не нужна
                try:                                # (перестанут — poll_pin откроет её заново через 5 мин)
                    self.pin.page.close()
                except Exception:
                    pass
                self.pin.page = None
                with STATE.lock:
                    STATE.status.setdefault('park', {})['Pinnacle'] = {'ok': True, 'ts': now_str(),
                                                                       'why': 'цены напрямую — вкладка закрыта'}
                log('Pinnacle: цены напрямую — вкладка сайта закрыта')
            else:
                park_feed(self.pin, 'Pinnacle')
            with STATE.lock:
                STATE.status['feeds']['Pinnacle'] = {'last_ok': None, 'events': 0, 'matched': 0, 'error': ''}
        except Exception as e:
            self.pin.page = None
            self.pin.mode = None
            self.pin.last_error = str(e).splitlines()[0][:160]
            with STATE.lock:
                STATE.status['feeds']['Pinnacle'] = {'last_ok': None, 'error': self.pin.last_error,
                                                     'diag': _pin_diag_short(self.pin.diag)}
            add_error('Pinnacle: ' + self.pin.last_error, 'Pinnacle')

    def poll_pin(self):
        if self.pin.mode is None:
            if time.time() - self.pin_start_try > 300:
                self.start_pin()
            return
        if self.pin.mode == 'thread':
            with STATE.lock:
                if not STATE.matches:              # -91: цены с прошлого запуска ждут, пока загрузится список матчей
                    return
            with self.pin.lock:
                changed, self.pin.pending = list(self.pin.pending), set()
            self.pin_apply(changed)
            return
        if self.pin.page is None:
            if time.time() - self.pin_start_try > 300:
                self.start_pin()
            return
        with STATE.lock:
            matches = dict(STATE.matches)
        try:
            changed = self.pin.poll(matches, k=1)
        except Exception as e:
            self.pin.fails += 1
            self.pin.last_error = str(e).splitlines()[0][:160]
            with STATE.lock:
                STATE.status['feeds'].setdefault('Pinnacle', {}).update(error=self.pin.last_error)
            if self.pin.fails in (1, 5) or self.pin.fails % 20 == 0:
                add_error('Pinnacle: ' + self.pin.last_error, 'Pinnacle')
            if getattr(self.pin, 'parked', False) and self.pin.fails >= 3:      # -153
                unpark(self.pin, 'Pinnacle', self.pin.last_error)
            if self.pin.fails % 10 == 0:
                self.start_pin()
            return
        self.pin_apply(changed)

    def pin_apply(self, changed):
        now = time.time()
        with self.pin.lock, STATE.lock:
            for mid in changed:
                if mid in self.pin.fair:
                    STATE.pin_fair[mid] = self.pin.fair[mid]
            for mid in self.pin.removed:
                STATE.pin_fair.pop(mid, None)
            self.pin.removed = []
            for mid in [mid for mid in STATE.pin_fair if mid not in STATE.matches
                        or not any(pin_fresh(STATE.matches[mid]['start'], v[2], now) for v in STATE.pin_fair[mid].values())]:
                STATE.pin_fair.pop(mid)
            near = [m for m in STATE.matches.values() if m['id'] in STATE.pin_fair]
            STATE.status['feeds']['Pinnacle'] = {
                'last_ok': self.pin.last_ok, 'events': len(self.pin.regular), 'matched': len(STATE.pin_fair),
                'leagues': len(self.pin.leagues), 'mode': self.pin.mode,
                'error': self.pin.last_error if self.pin.fails else ''}
            # -84 (пункт 3, проверка отчёта 22.11 10:00): цена закрытия пишется не чаще раза в минуту на матч, а изменение
            # внутри этой минуты раньше терялось совсем — если оно было последним до начала, CLV считался по старой цене.
            # Теперь изменение ждёт своей минуты и записывается, даже если новых изменений больше не было.
            unw = self.pin.__dict__.setdefault('pin_unwritten', {})
            for mid in changed:
                if mid in self.pin.fair:
                    unw[mid] = (unw.get(mid, (now, now))[0], now)        # (первое незаписанное изменение, последнее)
            rows = {}
            for mid, (t0, t1) in list(unw.items()):
                if now - self.pin.pin_written.get(mid, 0) < 60:
                    continue
                unw.pop(mid, None)
                if mid in self.pin.fair:
                    rows[mid] = (t1, self.pin.compact(mid, t0 - 120))
        for mid, (t1, comp) in rows.items():
            self.pin.pin_written[mid] = now
            for market, rr in comp.items():
                if rr:                             # время записи — когда цена такой стала (важно у самого начала матча)
                    self.con.execute('INSERT INTO pin VALUES (?,?,?,?)',
                                     (t1, mid, market, json.dumps(rr, ensure_ascii=False)))
        if changed:
            self.con.commit()

    def gc_step(self):
        """-160 (отчёт 04.12 01:56: скрытый Chrome растёт ~100–150 МБ/ч, хотя вкладки облегчены): страница, которая сама
        запрашивает большие ответы (линия Олимпа ~5 МБ, росписи матчей, пакеты odds.ru, матчи дня FotMob), копит в памяти
        отработанные ответы — браузер вкладки без окна убирает мусор лениво. Проверено в настоящем браузере: 450 ответов по 1 МБ —
        без уборки 162 → 850 МБ и растёт, с уборкой раз в пачку — 162 → ~410 МБ и стоит. Раз в 5 мин программа просит каждую
        свою вкладку убрать мусор (HeapProfiler.collectGarbage). Данные и работа страниц не меняются."""
        now = time.time()
        if now - getattr(self, 'gc_ts', 0) < GC_EVERY or self.browser is None:
            return
        self.gc_ts = now
        if not hasattr(self, 'cdp'):
            self.cdp = {}
        pages = [self.page, self.pin.page] + [f.page for f in self.feeds] + list(self.ext.pages.values())
        n = 0
        for pg in pages:
            if pg is None:
                continue
            try:
                cs = self.cdp.get(id(pg))
                if cs is None:
                    cs = self.cdp[id(pg)] = pg.context.new_cdp_session(pg)
                    cs.send('Performance.enable')
                cs.send('HeapProfiler.collectGarbage')
                n += 1
            except Exception:
                self.cdp.pop(id(pg), None)
        with STATE.lock:
            STATE.status['gc'] = {'ts': now_str(), 'pages': n}

    def renav_step(self):
        """-161 (отчёт 04.12 06:58: Chrome 2.2 → 3.0 ГБ за 4 ч, хотя память скриптов вкладок 1–25 МБ и уборка мусора идёт):
        Playwright включает в каждой вкладке слежение за сетью (Network.enable), и браузер держит копии ответов,
        которые получила страница, — до ~200 МБ на вкладку, уборка мусора их не трогает. Проверено в настоящем браузере
        (ответ 4.8 МБ, 60 раз): без слежения вкладка 42 МБ, со слежением 250 МБ; заход на ту же страницу заново — 160 → 20 МБ.
        Раз в 30 мин облегчённая вкладка (robots.txt) заходит на тот же адрес заново (куки и адрес те же); страница-сайт
        (FotMob, где облегчить нельзя) — раз в час, и снова не рисуется. Винлайн не трогаем — заход оборвал бы его поток
        (кадры websocket браузер не копит). Сколько памяти освободилось — status.renav (в отчёт)."""
        now = time.time()
        if self.browser is None or now - getattr(self, 'renav_ts', now - RENAV_EVERY + 600) < RENAV_EVERY:
            if not hasattr(self, 'renav_ts'):
                self.renav_ts = now - RENAV_EVERY + 600        # первый раз — через 10 мин после запуска
            return
        self.renav_ts = now
        site_due = now - getattr(self, 'renav_site_ts', now) >= RENAV_SITE_EVERY
        if not hasattr(self, 'renav_site_ts') or site_due:
            self.renav_site_ts = now
        pages = [('odds.ru', self.page)] + [(f.name, f.page) for f in self.feeds if not isinstance(f, WinlineFeed)]
        pages += [('стат. ' + k, p) for k, p in self.ext.pages.items()]
        try:
            before = prog_memory()['chrome']['private']
        except Exception:
            before = None
        res = {}
        for name, pg in pages:
            if pg is None:
                continue
            try:
                url = pg.url or ''
            except Exception:
                continue
            robots = url.endswith('/robots.txt')
            if not robots and (not site_due or not name.startswith('стат. ') or 'captcha' in url
                               or not url.startswith('http')):
                continue
            t0 = time.time()
            try:
                r = pg.goto(url, wait_until='domcontentloaded', timeout=30000)
                if r is None or r.status >= 400:
                    pg.goto(url, wait_until='domcontentloaded', timeout=30000)
                if not robots:
                    pg.wait_for_timeout(4000)
                    hide_page(pg, name[6:])
                res[name] = f'ок {time.time() - t0:.1f} с'
            except Exception as e:
                res[name] = 'ошибка: ' + str(e).splitlines()[0][:100]
        for name, pg in pages:              # убрать мусор сразу, чтобы замер «после» был честным
            cs = getattr(self, 'cdp', {}).get(id(pg))
            if cs is not None:
                try:
                    cs.send('HeapProfiler.collectGarbage')
                except Exception:
                    pass
        try:
            after = prog_memory()['chrome']['private']
        except Exception:
            after = None
        row = {'ts': now_str(), 'pages': res, 'chrome_before': before, 'chrome_after': after,
               'freed_mb': (before - after) if before is not None and after is not None else None}
        with STATE.lock:
            old = STATE.status.get('renav') or {}
            STATE.status['renav'] = dict(row, hist=((old.get('hist') or []) + [
                [row['ts'], before, after, ', '.join(f'{k}: {v}' for k, v in res.items())[:300]]])[-48:])
        if res:
            log(f"вкладки зашли заново ({len(res)}): Chrome {before} → {after} МБ")

    def universe_step(self):
        """-176: раз в 30 мин (`UNIVERSE_EVERY`) — замер `universe_iter` → STATE.universe (в отчёт) (последний и история 48 замеров)"""
        now = time.time()
        if getattr(self, 'uni_ts', None) is None:
            self.uni_ts = now - UNIVERSE_EVERY + 600      # первый замер — через 10 мин после запуска (потоки контор наполнятся)
        job = getattr(self, 'uni_job', None)
        if job is not None and now - self.uni_ts > 2 * UNIVERSE_EVERY:
            job = self.uni_job = None                    # не успел за час — бросить, следующий замер начнётся заново
            self.uni_drop = getattr(self, 'uni_drop', 0) + 1
            log('замер матчей суток не успел за час — брошен')
        if job is None:
            if now - self.uni_ts < UNIVERSE_EVERY:
                return
            self.uni_ts = now
            with STATE.lock:
                matches = dict(STATE.matches)
            job = self.uni_job = {'it': universe_iter(self.pin, self.feeds, matches, now), 'sec': 0.0, 'passes': 0}
        # главный поток не держим: не больше UNIVERSE_SLICE за круг, остальное — в следующих кругах
        t0 = time.time()
        job['passes'] += 1
        try:
            while True:                                    # хотя бы один шаг за круг
                next(job['it'])
                if time.time() - t0 >= UNIVERSE_SLICE:
                    break
            job['sec'] += time.time() - t0
            return
        except StopIteration as e:
            u = e.value
        except Exception as e:                   # ошибка посреди замера — замер бросить, причину — в отчёт
            self.uni_job = None
            with STATE.lock:
                STATE.universe = dict(getattr(STATE, 'universe', None) or {}, error=now_str() + ' ' + str(e)[:200])
            raise
        self.uni_job = None
        u['unmapped']['sec'] = round(job['sec'] + time.time() - t0, 2)
        u['unmapped']['passes'] = job['passes']
        hist = getattr(self, 'uni_hist', [])
        hist.append([u['ts'], u['oddsru'], u['pinnacle']['n'], u['pinnacle']['mapped'],
                     (u.get('Олимп') or {}).get('n'), (u.get('Олимп') or {}).get('mapped'),
                     (u.get('PARI') or {}).get('n'), (u.get('PARI') or {}).get('mapped'), u['unmapped']['like_any']])
        self.uni_hist = hist[-48:]
        u['hist_cols'] = ('время, odds.ru, Pinnacle всего, Pinnacle сопоставлено, Олимп всего, Олимп сопоставлено, PARI всего,'
                          ' PARI сопоставлено, Pinnacle без пары в odds.ru, но похоже есть у Олимпа/PARI')
        u['hist'] = self.uni_hist
        with STATE.lock:
            STATE.universe = u                        # только в отчёт: в /api/state (раз в 3 с каждому окну) не нужен

    def en_names_step(self):
        """-178: раз в час (`EN_RECON_EVERY`) PARI и Олимп отдают линию по-английски → feed.en_names (для замера матчей суток),
        что получилось — feed.en_stat (в отчёт, `universe.en_recon`). Сопоставление и ставки не меняет."""
        now = time.time()
        if getattr(self, 'en_ts', None) is None:
            self.en_ts = now - EN_RECON_EVERY + 480       # первый раз — через 8 мин после запуска: до первого замера суток (10 мин)
        if now - self.en_ts < EN_RECON_EVERY:
            return
        self.en_ts = now
        for f in self.feeds:
            if (f.name not in EN_RECON_BOOKS or not hasattr(f, 'en_names_fetch') or not getattr(f, 'page', None)
                    or getattr(f, 'blocked', False)):
                continue
            STATE.loop_beat = time.time()
            t0 = time.time()
            st = {'ts': now_str()}
            try:
                names = f.en_names_fetch()
                f.en_names = names
                fl = f.football()
                both = [e for e in fl if e['id'] in names]
                st.update(ok=True, n=len(names), football=len(fl), with_en=len(both),
                          same_as_ru=sum(1 for e in both if (e.get('team1'), e.get('team2')) == tuple(names[e['id']])),
                          sample=[[e.get('team1'), e.get('team2')] + list(names[e['id']]) for e in both[:12]])
            except Exception as e:
                st.update(ok=False, err=(str(e).splitlines() or [type(e).__name__])[0][:200])
            st['sec'] = round(time.time() - t0, 1)
            f.en_stat = st

    def synth_step(self):
        """-179: раз в минуту — матчи Pinnacle без пары в odds.ru, у которых по английским названиям есть ровно одно событие PARI
        (`synth_pairs`), заводятся как матчи программы (номер −pid, `synth_create`); к ним по тем же правилам привязывается Олимп.
        Счёт в окно и отчёт — self.synth_stat."""
        now = time.time()
        if not SYNTH_ON or now - getattr(self, 'synth_ts', 0) < SYNTH_EVERY:
            return
        self.synth_ts = now
        st = self.synth_stat = getattr(self, 'synth_stat', None) or {'created': 0, 'linked': {}, 'conflict': 0, 'samples': []}
        feeds = {f.name: f for f in self.feeds}
        hours = self.cfg['hours_ahead']
        anchor = feeds.get(SYNTH_ANCHOR)
        if anchor is not None and getattr(anchor, 'en_names', None):
            for eid, (pid, e) in synth_pairs(self.pin, anchor, now, hours).items():
                mid = -pid
                cur = anchor.match_map.get(eid)
                if cur == mid:
                    continue
                if cur:                                   # событие уже за другим матчем программы — не трогаем
                    st['conflict'] += 1
                    continue
                with STATE.lock:
                    have = mid in STATE.matches
                if not have and (self.synth_in_oddsru(anchor, e, pid) or not self.synth_create(pid, e, anchor)):
                    continue
                self.synth_link(anchor, eid, mid)
        for name in SYNTH_LINK:
            f = feeds.get(name)
            if f is None or not getattr(f, 'en_names', None):
                continue
            for eid, (pid, e) in synth_pairs(self.pin, f, now, hours).items():
                mid = -pid
                with STATE.lock:
                    have = mid in STATE.matches
                cur = f.match_map.get(eid)
                if not have or cur == mid:
                    continue
                if cur:
                    st['conflict'] += 1
                    continue
                if self.synth_in_oddsru(f, e):         # событие на деле сопоставилось с матчем odds.ru
                    continue
                self.synth_link(f, eid, mid)
        # начало матча у Pinnacle сдвинули — и у матча программы
        with self.pin.lock:
            starts = {-pid: r['start'] for pid, r in self.pin.regular.items()}
        moved = []
        with STATE.lock:
            for mid, m in STATE.matches.items():
                if mid < 0 and mid in starts and abs(starts[mid] - m['start']) >= 60:
                    m['start'] = starts[mid]
                    m['start_str'] = datetime.datetime.fromtimestamp(m['start'], MSK).strftime('%d.%m %H:%M')
                    moved.append((m['start'], mid))
            st['active'] = sum(1 for k in STATE.matches if k < 0)
        if moved:
            self.con.executemany('UPDATE matches SET start_ts=? WHERE match_id=?', moved)
            self.con.commit()
            st['moved'] = st.get('moved', 0) + len(moved)
        st['ts'] = now_str()

    def synth_in_oddsru(self, f, e, pid=None):
        """-179 (проверка Fable: «не нашёлся в odds.ru» у Pinnacle и конторы помнится до 10 мин, а Pinnacle перепроверяет лишь при
        опросе лиги — матч, только что вошедший в список odds.ru, заводился бы копией): перед тем как завести матч или привязать к
        нему событие — сверить заново, без запомненного «нет», с нынешним списком odds.ru. Нашёлся — привязка к матчу odds.ru
        (как обычно), и матч программы не заводится. Список odds.ru ещё не получен с тех пор, как матч вошёл в горизонт, — тоже нет."""
        with STATE.lock:
            pos = {k: v for k, v in STATE.matches.items() if k > 0}
        found = False
        if pid is not None:
            with self.pin.lock:
                r = self.pin.regular.get(pid)
                if not r:
                    return True
                if not pos or getattr(self, 'last_events', 0) < r['start'] - self.cfg['hours_ahead'] * 3600 + 60:
                    return True
                self.pin.match_tried[pid] = 0
                got = self.pin.map_match(pid, pos)
                found = bool(got) and got[0] > 0           # запомненный −pid — не матч odds.ru
        f.match_tried[e['id']] = 0                         # и событие конторы — сразу, чтобы обе стороны встали на матч odds.ru
        got = f.match_to_oddsru(e, pos)
        found = bool(got) and got > 0 or found
        if found:
            self.synth_stat['in_oddsru'] = self.synth_stat.get('in_oddsru', 0) + 1
        return found

    def synth_create(self, pid, e, f):
        """-179: матч программы по матчу Pinnacle pid и событию конторы e (русские названия — конторы, английские и начало — Pinnacle)"""
        pin = self.pin
        with pin.lock:
            r = pin.regular.get(pid)
            if not r or (pin.match_map.get(pid) and pin.match_map[pid][0] != -pid):
                return False
            r = dict(r)
            lg = (pin.leagues.get(r.get('league')) or {}).get('name', '')
        mid = -pid
        league = synth_league(lg)
        if not is_women(league) and (en_tokens(r['home'])[1] | en_tokens(r['away'])[1]) & {'w', 'women'}:
            league += ' (Women)'                          # женский матч и в названии лиги — для is_women (поиск итога, ссылок)
        st = datetime.datetime.fromtimestamp(r['start'], MSK)
        m = {'id': mid, 'url': '', 'home': e.get('team1') or r['home'], 'away': e.get('team2') or r['away'],
             'league': league, 'start': r['start'], 'start_str': st.strftime('%d.%m %H:%M'),
             'home_en': r['home'], 'away_en': r['away'], 'last_update': None, 'no_pin': 0, 'synth': pid}
        m['title'] = f"{m['home']} — {m['away']}"
        with pin.lock:                                    # Pinnacle: матч pid — этот матч программы; лигу опросить сразу
            if pin.match_map.get(pid) and pin.match_map[pid][0] != mid:
                return False                              # поток Pinnacle успел сопоставить его с odds.ru
            pin.match_map[pid] = (mid, False)             # сначала Pinnacle (taken), потом список матчей — чтобы поток
            pin.match_tried[pid] = time.time()            # Pinnacle не отдал −pid другому матчу Pinnacle
            pin.taken[mid] = pid
            pin.taken_sc[mid] = 1.0
            lgd = pin.leagues.get(r.get('league'))
            if lgd:
                lgd['last'] = 0
        with STATE.lock:
            STATE.matches[mid] = m
        self.con.execute('INSERT OR REPLACE INTO matches (match_id, title, league, start_ts, url, home_en, away_en)'
                         ' VALUES (?,?,?,?,?,?,?)', (mid, m['title'], league, r['start'], '', r['home'], r['away']))
        self.con.commit()
        st_ = self.synth_stat
        st_['created'] += 1
        st_['samples'] = (st_['samples'] + [[now_str(), league, m['title'], f"{r['home']} — {r['away']}",
                                             m['start_str'], f.name]])[-15:]
        log(f'матч не из списка odds.ru: {m["title"]} ({league}, {m["start_str"]}) — по Pinnacle и {f.name}')
        return True

    def synth_link(self, f, eid, mid):
        """-179: событие конторы — к матчу программы (сходство 1.0: другое событие по русским названиям его не отберёт)"""
        f.ev_seen = getattr(f, 'ev_seen', {})
        f.ev_seen[eid] = time.time()                      # событие есть у конторы (для claim_alive)
        if f.claim_match(eid, mid, 1.0) == mid:
            f.match_map[eid] = mid
            f.match_tried[eid] = time.time()
            lk = self.synth_stat['linked']
            lk[f.name] = lk.get(f.name, 0) + 1

    def load_step(self):
        """-153: сколько ест каждая вкладка программы (раз в 10 мин) → status.load (в отчёт): память скриптов страницы (МБ),
        число элементов страницы и доля одного ядра процессора за прошедшие 10 мин; всё вместе — по процессам браузера."""
        now = time.time()
        if now - getattr(self, 'load_ts', 0) < 600 or self.browser is None:
            return
        self.load_ts = now
        if not hasattr(self, 'load_prev'):
            self.load_prev, self.cdp = {}, {}
        pages = [('odds.ru', self.page), ('Pinnacle', self.pin.page)] + [(f.name, f.page) for f in self.feeds] + \
            [('стат. ' + k, p) for k, p in list(self.ext.pages.items())]
        out = {}
        for name, pg in pages:
            if pg is None:
                out[name] = {'closed': True}
                continue
            try:
                cs = self.cdp.get(id(pg))
                if cs is None:
                    cs = self.cdp[id(pg)] = pg.context.new_cdp_session(pg)
                    cs.send('Performance.enable')
                mt = {x['name']: x['value'] for x in cs.send('Performance.getMetrics')['metrics']}
                td = mt.get('TaskDuration', 0)
                prev = self.load_prev.get(name)
                cpu = round(100 * (td - prev[1]) / (now - prev[0]), 1) if prev and prev[2] == id(pg) else None
                self.load_prev[name] = (now, td, id(pg))
                out[name] = {'url': (pg.url or '')[:60], 'heap_mb': round(mt.get('JSHeapUsedSize', 0) / 2 ** 20, 1),
                             'nodes': int(mt.get('Nodes', 0)), 'cpu_pct': cpu,
                             'parked': bool(getattr({'odds.ru': self, 'Pinnacle': self.pin}.get(name) or
                                                    next((f for f in self.feeds if f.name == name), None), 'parked', False))}
            except Exception as e:
                self.cdp.pop(id(pg), None)
                out[name] = {'error': str(e).splitlines()[0][:100]}
        tot = {}
        try:
            if getattr(self, 'bcdp', None) is None:
                self.bcdp = self.browser.new_browser_cdp_session()
            info = self.bcdp.send('SystemInfo.getProcessInfo')
            by, procs = {}, []
            for pr in info.get('processInfo') or []:
                by.setdefault(pr.get('type'), [0, 0.0])
                by[pr.get('type')][0] += 1
                by[pr.get('type')][1] += pr.get('cpuTime', 0)
                try:                                # -162: память каждого процесса браузера — какой из них растёт
                    procs.append([pr.get('type'), pr.get('id'), (proc_mem_mb(int(pr.get('id'))) or {}).get('private')])
                except Exception:
                    pass
            procs.sort(key=lambda x: -(x[2] or 0))
            ph = getattr(self, 'proc_hist', [])
            ph.append([now_str(), procs])
            self.proc_hist = ph[-144:]
            prev = getattr(self, 'proc_prev', None)
            tot = {'processes': {k: v[0] for k, v in by.items()}, 'cpu_time_s': round(sum(v[1] for v in by.values()), 1)}
            if prev:
                tot['cpu_pct_10min'] = round(100 * (tot['cpu_time_s'] - prev[1]) / (now - prev[0]), 1)
            self.proc_prev = (now, tot['cpu_time_s'])
        except Exception as e:
            self.bcdp = None
            tot = {'error': str(e).splitlines()[0][:100]}
        allp = []                                   # -154: ВСЕ вкладки браузера программы (видно забытые)
        try:
            for ctx in self.browser.contexts:
                for p in ctx.pages:
                    allp.append((p.url or '')[:70])
        except Exception as e:
            allp.append('ошибка: ' + str(e).splitlines()[0][:80])
        tot['all_pages'] = allp
        tot['n_pages'] = len(allp)
        tot['proc_hist_cols'] = 'время, [тип процесса, номер, выделено МБ] по убыванию памяти'
        tot['proc_hist'] = getattr(self, 'proc_hist', [])
        try:                                        # -162: что живёт в браузере (вкладки, рамки сайтов, фоновые работники)
            tg = self.bcdp.send('Target.getTargets').get('targetInfos') or []
            tot['targets'] = [[t.get('type'), (t.get('url') or '')[:90]] for t in tg]
        except Exception as e:
            tot['targets'] = ['ошибка: ' + str(e).splitlines()[0][:80]]
        mem = prog_memory()                         # -157/-158: память Python, Node.js и скрытого браузера
        tot['mem_mb'] = mem
        # -158: история памяти — раз в 10 мин, последние 24 ч (рост от часа к часу виден по одному отчёту)
        hist = getattr(self, 'mem_hist', [])
        hist.append([now_str(), mem['python'].get('ws'), mem['node']['ws'], mem['chrome']['ws'], mem['chrome']['n'],
                     mem['python'].get('private'), mem['node']['private'], mem['chrome']['private']])
        self.mem_hist = hist[-144:]
        tot['mem_hist_cols'] = 'время, Python, Node, Chrome, процессов Chrome (рабочий набор МБ); Python, Node, Chrome (выделено МБ)'
        tot['mem_hist'] = self.mem_hist
        with STATE.lock:
            STATE.status['load'] = {'ts': now_str(), 'pages': out, 'browser': tot}

    def restart_browser(self):
        try:
            if self.browser:
                self.browser.close()
        except Exception:
            pass
        self.browser = None
        time.sleep(5)
        self.start_browser()

    def shutdown_for_update(self):
        log('закрываю браузер и перезапускаюсь для обновления')
        try:
            save_pin_state(self.pin)
        except Exception as e:
            log('не сохранил цены Pinnacle: ' + str(e).splitlines()[0][:150])
        try:
            (HERE / 'restart_update.flag').write_text(str(time.time()))     # -78: после обновления не слать «запущена»
        except Exception:
            pass
        try:
            if self.browser:
                self.browser.close()
            if self.pw:
                self.pw.stop()
        except Exception:
            pass
        try:
            self.con.close()
        except Exception:
            pass
        (HERE / 'restarting.flag').write_text(VERSION, encoding='utf-8')
        sys.exit(RESTART_EXIT_CODE)

    def parse_api(self, res, url):
        if res['status'] != 200:
            raise RuntimeError(f'ответ {res["status"]} на {url[:90]}')
        j = json.loads(res['text'])
        if not isinstance(j, dict) or j.get('status') != 'ok':
            raise RuntimeError(f'status={j.get("status") if isinstance(j, dict) else "?"} на {url[:90]}')
        data = j.get('data')
        return data if isinstance(data, dict) else {}

    def get_many(self, urls):
        res = self.page.evaluate(FETCH_MANY_JS, urls)
        ms = [r.get('ms', 0) for r in res]
        with STATE.lock:
            STATE.status['requests'] += len(urls)
            if ms:
                avg = sum(ms) / len(ms) / 1000
                old = STATE.status.get('avg_request')
                STATE.status['avg_request'] = round(avg if old is None else 0.8 * old + 0.2 * avg, 1)
        return res

    def get_json(self, url):
        res = self.page.evaluate(FETCH_JS, url)
        with STATE.lock:
            STATE.status['requests'] += 1
        if res['status'] != 200:
            raise RuntimeError(f'ответ {res["status"]} на {url[:90]}')
        j = json.loads(res['text'])
        if not isinstance(j, dict) or j.get('status') != 'ok':
            raise RuntimeError(f'status={j.get("status") if isinstance(j, dict) else "?"} на {url[:90]}')
        data = j.get('data')
        return data if isinstance(data, dict) else {}

    # --- список матчей
    def refresh_events(self):
        now = datetime.datetime.now(MSK)
        horizon = now + datetime.timedelta(hours=self.cfg['hours_ahead'])
        dates = sorted({now.date(), horizon.date()} | {(now + datetime.timedelta(days=1)).date()})
        if self.con.execute("SELECT 1 FROM paper2 WHERE status='open' AND start_ts < ? LIMIT 1",
                            (now.timestamp() - 3 * 3600,)).fetchone():
            dates = [(now - datetime.timedelta(days=1)).date()] + dates   # дорасчёт вчерашних матчей
        found = {}
        ok_dates = 0
        for d in dates:
            if d > horizon.date():
                continue
            if d < now.date():
                try:
                    data = self.get_json(f'/next-api/sports/events/ru/?sport=football&status=all&date={d.isoformat()}&source=default')
                    clear_error('odds.ru результаты')
                    for lg in data.get('leagues', []):
                        for ev in lg.get('events', []):
                            if (ev.get('status') or {}).get('name') == 'completed':
                                self.con.execute('INSERT OR REPLACE INTO results VALUES (?,?,?,?)',
                                                 (ev['id'], int(ev['home']['score']), int(ev['away']['score']), time.time()))
                except Exception as e:
                    add_error(f'результаты за {d.isoformat()}: {str(e).splitlines()[0][:100]}', 'odds.ru результаты')
                continue
            try:
                data = self.get_json(f'/next-api/sports/events/ru/?sport=football&status=all&date={d.isoformat()}&source=default')
            except Exception as e:
                add_error(f'список матчей на {d.isoformat()}: {str(e).splitlines()[0][:120]}', 'odds.ru список ' + d.isoformat())
                continue
            ok_dates += 1
            clear_error('odds.ru список ' + d.isoformat())
            for lg in data.get('leagues', []):
                if self.cfg['leagues_only'] and lg.get('id') not in self.cfg['leagues_only']:
                    continue
                for ev in lg.get('events', []):
                    if (ev.get('status') or {}).get('name') == 'completed':
                        try:
                            self.con.execute('INSERT OR REPLACE INTO results VALUES (?,?,?,?)',
                                             (ev['id'], int(ev['home']['score']), int(ev['away']['score']), time.time()))
                        except Exception:
                            pass
                        continue
                    if (ev.get('status') or {}).get('name') != 'upcoming':
                        continue
                    try:
                        start = datetime.datetime.strptime(f"{ev['date']} {ev['time']}", '%Y-%m-%d %H:%M').replace(tzinfo=MSK)
                    except Exception:
                        continue
                    if not (now < start <= horizon):
                        continue
                    found[ev['id']] = {
                        'id': ev['id'], 'url': ev.get('url', ''),
                        'home': ev['home']['title'], 'away': ev['away']['title'],
                        'title': f"{ev['home']['title']} — {ev['away']['title']}",
                        'league': f"{lg.get('region', '')}: {lg.get('title', '')}",
                        'start': start.timestamp(), 'start_str': start.strftime('%d.%m %H:%M'),
                    }
                    found[ev['id']]['home_en'], found[ev['id']]['away_en'] = en_names_of(ev)
            time.sleep(self.cfg['pause_between_requests'])
        if ok_dates == 0:
            raise RuntimeError('список матчей не получен ни за один день')
        self.con.commit()
        self.settle_paper()
        ts_now = now.timestamp()
        keep = {}
        if not getattr(self, 'synth_loaded', False):     # -179: матчи не из списка odds.ru, заведённые до перезапуска
            self.synth_loaded = True
            for mid, title, league, st, he, ae in self.con.execute(
                    'SELECT match_id, title, league, start_ts, home_en, away_en FROM matches WHERE match_id < 0'
                    ' AND start_ts > ? AND start_ts <= ?', (ts_now, horizon.timestamp())).fetchall():
                h, _, a = (title or '').partition(' — ')
                keep[mid] = {'id': mid, 'url': '', 'home': h, 'away': a, 'title': title, 'league': league, 'start': st,
                             'start_str': datetime.datetime.fromtimestamp(st, MSK).strftime('%d.%m %H:%M'),
                             'home_en': he, 'away_en': ae, 'last_update': None, 'no_pin': 0, 'synth': -mid}
        with STATE.lock:
            for mid, m in list(STATE.matches.items()):   # -179: свои матчи программы живут до начала (как матчи odds.ru)
                if mid < 0 and m['start'] > ts_now:
                    keep[mid] = m
        dup = synth_dups(found, keep)                     # -179: матч появился в odds.ru позже — копию odds.ru не берём
        for mid in dup:
            found.pop(mid, None)
        if dup:
            self.synth_dups = (getattr(self, 'synth_dups', []) + [[now_str(), d, dup[d]] for d in dup])[-30:]
        with STATE.lock:
            for mid in list(STATE.matches):
                if mid not in found:
                    STATE.matches.pop(mid)
            STATE.matches.update(keep)
            for mid, m in found.items():
                old = STATE.matches.get(mid, {})
                m['last_update'] = old.get('last_update')
                m['no_pin'] = old.get('no_pin', 0)
                STATE.matches[mid] = m
            for k in [k for k, v in STATE.values.items() if v['match_id'] not in found]:
                STATE.values.pop(k)
            for mid in [mid for mid in STATE.odds_data if mid not in found]:
                STATE.odds_data.pop(mid)
            STATE.status['events_updated'] = now_str()
        cur = self.con.cursor()
        for m in found.values():
            cur.execute('INSERT OR REPLACE INTO matches (match_id, title, league, start_ts, url, home_en, away_en)'
                        ' VALUES (?,?,?,?,?,?,?)',
                        (m['id'], m['title'], m['league'], m['start'], m['url'], m.get('home_en'), m.get('away_en')))
        self.con.commit()
        self.last_events = time.time()
        log(f'матчей в ближайшие {self.cfg["hours_ahead"]} ч: {len(found)}')

    # --- какой матч обновлять следующим
    def interval_for(self, m, now):
        left = m['start'] - now
        base = 45 if left < 3 * 3600 else 120 if left < 12 * 3600 else 400
        if m.get('no_pin', 0) >= 2 and m['id'] not in STATE.pin_fair:   # нет честной цены — заглядываем редко
            base = 1800
        return base

    def pick_next(self):
        now = time.time()
        best, best_over = None, -1e9
        with STATE.lock:
            for m in STATE.matches.values():
                if m.get('id', 0) < 0:                      # -179
                    continue
                last = m.get('last_update') or 0
                over = (now - last) / self.interval_for(m, now)
                if over > best_over:
                    best, best_over = m, over
        return best, best_over

    def stats_covered(self, m):
        """обе команды матча есть в статистике сезона → тайм и угловые можно рассчитать"""
        if not m or not m.get('home_en'):
            return False
        mid = m['id']
        if mid in self.covered_cache:
            return self.covered_cache[mid]
        ts, teams = self.stats_teams
        if time.time() - ts > 3600:
            since = (datetime.datetime.now(MSK) - datetime.timedelta(days=200)).strftime('%Y-%m-%d')
            teams = {r[0] for r in self.con.execute('SELECT home FROM stats WHERE date >= ? UNION SELECT away FROM stats'
                                                    ' WHERE date >= ?', (since, since))}
            self.stats_teams = (time.time(), teams)
            self.covered_cache = {}
        ok = any(en_sim(m['home_en'], t) >= 0.8 for t in teams) and any(en_sim(m['away_en'], t) >= 0.8 for t in teams)
        self.covered_cache[mid] = ok
        return ok

    def stats_result(self, mid, start_ts):
        """сыгранный матч в статистике → словарь с полями таблицы stats или None"""
        row = self.con.execute('SELECT home_en, away_en FROM matches WHERE match_id=?', (mid,)).fetchone()
        if not row or not row[0]:
            return None
        day = datetime.datetime.fromtimestamp(start_ts, MSK).date()
        days = [(day + datetime.timedelta(days=k)).isoformat() for k in (-1, 0, 1)]
        cols = ['home', 'away', 'fthg', 'ftag', 'hthg', 'htag', 'hc', 'ac']
        best, best_s = None, 0
        for r in self.con.execute(f"SELECT {', '.join(cols)} FROM stats WHERE date IN (?,?,?)", days):
            d = dict(zip(cols, r))
            sc = (en_sim(row[0], d['home']) + en_sim(row[1], d['away'])) / 2
            if min(en_sim(row[0], d['home']), en_sim(row[1], d['away'])) >= 0.6 and sc > best_s:
                best, best_s = d, sc
        return best if best_s >= 0.75 else None

    def record_paper(self):
        now = time.time()
        rows = []
        for v in STATE.snapshot(journal=True)['values']:
            if (v['bookmaker'] not in MY_BOOKMAKERS and v['bookmaker'] not in JOURNAL_ONLY) or v['ev'] <= 0:
                continue
            if not v.get('start_ts') or v['start_ts'] < now + 60:
                continue
            v = dict(v, src='сайт' if v.get('source') == 'сайт' else 'odds.ru')
            fam = event_of(v)
            if v.get('line') is None:
                v['line'] = line_of(v['outcome']) if not fam.endswith('1x2') else None
            if not fam.endswith('1x2') and v['line'] is None:
                continue
            v['odds_age'] = round(now - v['odds_ts'], 1) if v.get('odds_ts') else None
            # -172: >0 — контора сменила цену после последнего опроса Pinnacle (у Олимпа odds_ts — время снятия цены)
            v['pin_lag'] = (round(v['odds_ts'] - v['pin_ts'], 1) if v.get('odds_ts') and v.get('pin_ts')
                            and v['bookmaker'] != 'Винлайн' else None)
            # -108 (отчёт 22.11 19:26: Олимп CLV +6.7%, но строки за ~17 мин до начала, а цена Олимпа обновляется раз в
            # несколько минут — такую цену на сайте могло уже не быть): Олимп в журнал — только с ценой не старше 2 мин
            if v['bookmaker'] == 'Олимп' and (v['odds_age'] is None or v['odds_age'] > OLIMP_MAX_AGE):
                continue
            if split_fam(fam)[0]:
                with STATE.lock:
                    mm = STATE.matches.get(v['match_id'])
                v['stats_ok'] = self.stats_covered(mm)
            rows.append(v)
        cur = self.con.cursor()
        added = 0
        try:
            for code, v in pick_for_strategies([v for v in rows if v['bookmaker'] not in JOURNAL_ONLY and not v.get('jo')]):
                if code in ONE_PER_MATCH and cur.execute('SELECT 1 FROM paper2 WHERE strategy=? AND match_id=? AND src=?',
                                                         (code, v['match_id'], v['src'])).fetchone():
                    continue
                cur.execute('INSERT OR IGNORE INTO paper2 (created, match_id, title, league, start_ts, strategy, event,'
                            ' src, bookmaker, market_name, outcome, line, odds, fair, ev, rel, pin_age, fam, bk_url, pin_lag)'
                            ' VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                            (now, v['match_id'], v['match'], v['league'], v['start_ts'], code,
                             event_group(event_of(v)), v['src'],
                             v['bookmaker'], v['market_name'], v['outcome'], v['line'], v['odds'], v['fair'],
                             v['ev'], v['rel'], v.get('pin_age'), event_of(v), v.get('bk_url'), v.get('pin_lag')))
                added += cur.rowcount
                if cur.rowcount and code == 'У':      # -130: держится ли цена через 60/90/120 с
                    cur.execute('INSERT INTO leg_check (kind, ref, match_id, fam, outcome, line, odds0, t0) VALUES'
                                ' (?,?,?,?,?,?,?,?)', ('У', cur.lastrowid, v['match_id'], event_of(v), v['outcome'],
                                                       v['line'], v['odds'], now))
                if cur.rowcount and code in TG_CODES and v['src'] == 'сайт' and TG:
                    TG.send(tg_text(v, code))
            for v in rows:
                if v['ev'] >= CAND_MIN_EV and v['odds'] <= 4.0:
                    cur.execute('INSERT OR IGNORE INTO cand (match_id, bookmaker, src, market_name, outcome, line,'
                                ' start_ts, first_seen, odds, fair, ev, pin_age, fam, odds_age, pin_lag)'
                                ' VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                                (v['match_id'], v['bookmaker'], v['src'], v['market_name'], v['outcome'], v['line'],
                                 v['start_ts'], now, v['odds'], v['fair'], v['ev'], v.get('pin_age'), event_of(v),
                                 v.get('odds_age'), v.get('pin_lag')))
        except Exception as e:
            add_error('бумажная ставка: ' + str(e)[:100])
        self.con.commit()
        if added:
            log(f'бумажных ставок записано: {added}')

    def closing_fair(self, match_id, market, outcome, line, start_ts, odds=None):
        """последняя цена Pinnacle до начала → (честная цена, CLV = перевес нашей цены против неё)"""
        self.close_ts = None
        row = self.con.execute('SELECT raw, ts FROM pin WHERE match_id=? AND market=? AND ts<=? ORDER BY ts DESC LIMIT 1',
                               (match_id, db_market(market), start_ts)).fetchone()
        if not row:
            return None, None
        self.close_ts = row[1]
        try:
            fair, side, ln = {}, None, line
            for names, po in json.loads(row[0]):
                try:
                    po = [float(x) for x in po]
                    if any(x <= 1 for x in po):
                        continue
                except (TypeError, ValueError):
                    continue
                l = None if split_fam(market)[1] == '1x2' else line_of(names[0])
                fair[(market, l)] = (fair_power(po), po, 0)
                if outcome in names:
                    side = names.index(outcome)
                    ln = l
            if side is None:
                return None, None
            r = true_ev(fair, market, ln, side, odds or 2.0)
            if r is None:
                return None, None
            ev, pw, pu = r
            cf = round((1 - pu) / pw, 3) if pw > 0 else None
            return cf, (ev if odds else None)
        except Exception:
            return None, None

    def score_for(self, fam, mid, start_ts):
        """(хозяева, гости) для расчёта: основное время, 1-й тайм или угловые; None — пока неизвестно"""
        pre = split_fam(fam)[0]
        if not pre:
            r = self.con.execute('SELECT COALESCE(x.ft1, ms.h, r.home), COALESCE(x.ft2, ms.a, r.away) FROM (SELECT ? AS m) q'
                                 ' LEFT JOIN results r ON r.match_id = q.m'
                                 " LEFT JOIN manual_scores ms ON ms.match_id = q.m AND ms.part = 'ft'"
                                 ' LEFT JOIN ext_scores x ON x.match_id = q.m AND x.done = 1', (mid,)).fetchone()
            return tuple(r) if r and r[0] is not None and r[1] is not None else None
        for d in (self.stats_result(mid, start_ts), self.bk_result(mid, start_ts), self.ext_result(mid),
                  self.manual_result(mid)):
            if d:
                h, a = (d['hthg'], d['htag']) if pre == 'h1_' else (d['hc'], d['ac'])
                if h is not None and a is not None:
                    return h, a
        return None

    EXPR_SIZES = (4, 5, 6)

    def expr_legs(self, now):
        """ноги экспресса: «Меньше» инд. тотала угловых, половинная линия, перевес ≥3%, кф ≤4, до матча ≥10 мин;
        по одной (лучшей) на матч для каждой конторы"""
        by = {}
        for v in STATE.snapshot()['values']:
            if v.get('source') != 'сайт' or v['bookmaker'] not in ('PARI', 'Олимп'):
                continue
            fam = event_of(v)
            if fam not in ('c_tt1', 'c_tt2') or not str(v.get('outcome', '')).startswith('Меньше'):
                continue
            ln = v.get('line') if v.get('line') is not None else line_of(v['outcome'])
            if ln is None or abs(ln % 1 - 0.5) > 1e-9 or v['ev'] < 0.03 or v['odds'] > 4.0:
                continue
            if not v.get('start_ts') or v['start_ts'] < now + 600:
                continue
            leg = {'mid': v['match_id'], 'fam': fam, 'outcome': v['outcome'], 'line': ln, 'odds': v['odds'],
                   'fair': v.get('fair'), 'ev': round(v['ev'], 4), 'start_ts': v['start_ts'], 'title': v.get('match', '')}
            d = by.setdefault(v['bookmaker'], {})
            if v['match_id'] not in d or leg['ev'] > d[v['match_id']]['ev']:
                d[v['match_id']] = leg
        return by

    def expr_step(self):
        """-114: раз в час собрать бумажные экспрессы из 4, 5 и 6 ног (матчи не повторяются внутри размера);
        и рассчитать открытые — проигрыш, как только известна проигравшая нога, иначе когда известны все"""
        now = time.time()
        if now - getattr(self, 'expr_ts', 0) >= 3600:
            self.expr_ts = now
            by = self.expr_legs(now)
            if by:
                bk = max(by, key=lambda b: (len(by[b]), b == 'PARI'))
                legs_all = sorted(by[bk].values(), key=lambda l: -l['ev'])
                for size in self.EXPR_SIZES:
                    used = set()
                    for (lg,) in self.con.execute("SELECT legs FROM expr WHERE size=? AND created>?", (size, now - 3 * 86400)):
                        used |= {l['mid'] for l in json.loads(lg)}
                    pick = [l for l in legs_all if l['mid'] not in used][:size]
                    if len(pick) < size:
                        continue
                    odds = 1.0
                    evp = 1.0
                    for l in pick:
                        odds *= l['odds']
                        evp *= 1 + l['ev']
                    self.con.execute('INSERT INTO expr (created, size, bookmaker, legs, odds, ev_prod, legs_now) VALUES'
                                     ' (?,?,?,?,?,?,?)', (now, size, bk, json.dumps(pick, ensure_ascii=False),
                                                         round(odds, 3), round(evp - 1, 4), len(legs_all)))
            n_legs = max((len(d) for d in by.values()), default=0)
            self.con.execute('INSERT INTO expr (created, size, bookmaker, legs, status, legs_now) VALUES'
                             " (?, 0, '', '[]', 'замер', ?)", (now, n_legs))      # поток ног по часам, даже если экспресса нет
            self.con.commit()
        if now - getattr(self, 'expr_set_ts', 0) < 30:        # -138: было 120 с — досрочный расчёт по лайву
            return
        self.expr_set_ts = now
        void = {m for (m,) in self.con.execute("SELECT match_id FROM manual_scores WHERE part='x'")}
        for eid, legs_s, created in self.con.execute(
                "SELECT id, legs, created FROM expr WHERE status='open' AND size>0").fetchall():
            legs = json.loads(legs_s)
            mult, known, lost = 1.0, 0, False
            for l in legs:
                if l['mid'] in void:             # -144: матч не состоялся — нога с кф 1 (возврат), купон по остальным
                    l['void'] = True
                    l.pop('res', None)
                    l.pop('early', None)
                    known += 1
                    continue
                if l['start_ts'] > now:
                    continue
                sc = self.score_for(l['fam'], l['mid'], l['start_ts'])
                early = False
                if not sc:
                    # -138 (владелец 26.11: «если заранее проиграл, можно рассчитывать»): исход ноги уже не изменится
                    # по счёту лайва (как -101 у одиночных) — нога считается сразу, проигравшая сразу проигрывает купон
                    d = self.live_decided(l['fam'], l['outcome'], l['line'], l['odds'], l['mid'], now)
                    if not d:
                        continue
                    sc, early = d[:2], True
                f = 1 + settle_one(split_fam(l['fam'])[1], l['outcome'], l['line'], l['odds'], sc[0], sc[1])
                l['res'] = [sc[0], sc[1]]
                if early:
                    l['early'] = True
                    if not l.get('early_at'):            # -139: на какой минуте и при каком счёте нога решилась
                        l['early_at'] = self.clock_at(l['mid'], l['start_ts'], now)
                        l['early_sc'] = [sc[0], sc[1]]
                else:
                    l.pop('early', None)
                if 'clv' not in l:                      # -130: CLV ноги против последней цены Pinnacle до начала
                    try:
                        l['clv'] = self.closing_fair(l['mid'], l['fam'], l['outcome'], l['line'], l['start_ts'], l['odds'])[1]
                    except Exception:
                        l['clv'] = None
                known += 1
                mult *= f
                if f <= 0:
                    lost = True
            if lost or known == len(legs):
                st = 'проигрыш' if mult <= 0 else ('выигрыш' if mult > 1 else 'возврат')
                self.con.execute('UPDATE expr SET status=?, mult=?, settled=?, legs=? WHERE id=?',
                                 (st, round(max(mult, 0), 4), now, json.dumps(legs, ensure_ascii=False), eid))
            elif now - max(l['start_ts'] for l in legs) > 2 * 86400:
                self.con.execute("UPDATE expr SET status='нет данных', settled=? WHERE id=?", (now, eid))
            elif known:
                # -133 (владелец 26.11: «итог по каждому событию отдельно пиши»): счёт сыгранных ног — сразу, не дожидаясь купона
                self.con.execute('UPDATE expr SET legs=? WHERE id=?', (json.dumps(legs, ensure_ascii=False), eid))
        # -133: у купона, проигранного досрочно (одна нога проиграла), остальные ноги ещё играются — их счёт дописывается
        # до 2 дней после последнего матча (только для показа и CLV ног; деньги купона уже посчитаны)
        # -138: у ноги, посчитанной досрочно по лайву, счёт заменяется итогом; если итог другой — купон снова открыт и
        # пересчитывается по итогам (лайв мог ошибиться)
        for eid, legs_s in self.con.execute(
                "SELECT id, legs FROM expr WHERE (kind IS NOT NULL OR legs LIKE '%\"early\"%')"
                " AND status IN ('выигрыш','проигрыш','возврат')"
                " AND settled > ? AND legs LIKE '%start_ts%'",
                (now - 3 * 86400 if getattr(self, 'early_fixed', False) else 0,)).fetchall():   # -174: первый раз — все
            legs = json.loads(legs_s)
            ch = reopen = False
            for l in legs:
                if (l.get('res') and not l.get('early')) or l.get('void') or l['start_ts'] > now:
                    continue
                sc = self.score_for(l['fam'], l['mid'], l['start_ts'])
                if not sc:
                    continue
                if l.get('early'):
                    b = split_fam(l['fam'])[1]
                    if (settle_one(b, l['outcome'], l['line'], l['odds'], *l['res'])
                            != settle_one(b, l['outcome'], l['line'], l['odds'], sc[0], sc[1])):
                        reopen = True
                        log(f"экспресс {eid}: досрочный расчёт ноги {l.get('title', '')} исправлен по итогу {l['res']} → {list(sc)}")
                    l.pop('early', None)
                l['res'] = [sc[0], sc[1]]
                if 'clv' not in l:
                    try:
                        l['clv'] = self.closing_fair(l['mid'], l['fam'], l['outcome'], l['line'], l['start_ts'], l['odds'])[1]
                    except Exception:
                        l['clv'] = None
                ch = True
            # -173: купон решили только досрочные ноги, а итога по ним за 2 дня так и нет — «нет данных», как у одиночных
            # (проигрыш, подтверждённый итогом другой ноги, остаётся проигрышем)
            unconf = [l for l in legs if l.get('early') and not l.get('void')]
            if not reopen and unconf and now - max(l['start_ts'] for l in unconf) > 2 * 86400:
                b = lambda l: split_fam(l['fam'])[1]
                final_lost = any(l.get('res') and not l.get('early') and not l.get('void')
                                 and settle_one(b(l), l['outcome'], l['line'], l['odds'], *l['res']) <= -1
                                 for l in legs)
                if not final_lost:
                    self.con.execute("UPDATE expr SET status='нет данных', mult=NULL, settled=?, legs=? WHERE id=?",
                                     (now, json.dumps(legs, ensure_ascii=False), eid))
                    log(f'экспресс {eid}: решён досрочными ногами без итога за 2 дня → «нет данных»')
                    continue
            if reopen:
                self.con.execute("UPDATE expr SET status='open', mult=NULL, settled=NULL, legs=? WHERE id=?",
                                 (json.dumps(legs, ensure_ascii=False), eid))
            elif ch:
                self.con.execute('UPDATE expr SET legs=? WHERE id=?', (json.dumps(legs, ensure_ascii=False), eid))
        self.early_fixed = True
        self.con.commit()

    def olimp_legs(self, now, bk='Олимп', no_low=False, fresh_pin=False):
        """-130: ноги экспрессов Олимпа — цена с сайта не старше 15 с, кф до 4, линия без возврата, рынок рассчитывается
        по счёту (матч, 1-й тайм, угловые), до матча ≥10 мин; по одной лучшей (по перевесу) на матч.
        -147: то же для PARI и Винлайна (bk) — вместо возраста цены поток конторы опрошен ≤60 с назад.
        -163: no_low — без ног «мало голов» (low_goal_leg) ДО выбора лучшей на матч (вместо ничьей берётся другая нога матча)"""
        by = {}
        if bk != 'Олимп':
            lo = (STATE.status.get('feeds', {}).get(bk) or {}).get('last_ok')
            if not lo or now - lo > 60:
                return by
        for v in STATE.snapshot(journal=True)['values']:
            if v['bookmaker'] != bk or v.get('source') != 'сайт' or v.get('jo'):
                continue
            if bk == 'Олимп' and (not v.get('odds_ts') or now - v['odds_ts'] > OLIMP_EXPR_AGE):
                continue
            if v['odds'] > 4.0 or v['ev'] < 0.03:
                continue
            fam = event_of(v)
            pre, base = split_fam(fam)
            if base not in SETTLEABLE or pre in JOURNAL_FAMS or not half_line(v):
                continue
            if not v.get('start_ts') or v['start_ts'] < now + 600:
                continue
            if no_low and low_goal_leg(fam, v['outcome']):
                continue
            if fresh_pin:                                       # -172: ЭА1/ЭБ1 — цена Pinnacle ноги свежая
                pl = round(v['odds_ts'] - v['pin_ts'], 1) if v.get('odds_ts') and v.get('pin_ts') else None
                if not pin_fresh_ok(dict(v, pin_lag=pl)):
                    continue
            ln = v.get('line') if v.get('line') is not None else (None if base == '1x2' else line_of(v['outcome']))
            leg = {'mid': v['match_id'], 'fam': fam, 'outcome': v['outcome'], 'line': ln, 'odds': v['odds'],
                   'fair': v.get('fair'), 'ev': round(v['ev'], 4), 'start_ts': v['start_ts'], 'title': v.get('match', ''),
                   'mname': v.get('market_name', ''), 'url': v.get('bk_url') or '', 'pin_age': v.get('pin_age')}
            if v['match_id'] not in by or leg['ev'] > by[v['match_id']]['ev']:
                by[v['match_id']] = leg
        return by

    def olimp_expr_step(self):
        """-130: раз в 20 с — бумажные экспрессы Олимпа «А» (3 ноги, перевес ноги ≥5%) и «Б» (2 ноги, ≥8%) из ног, свежих
        ОДНОВРЕМЕННО; матч — не больше одного раза на вид (одна ставка на матч). Раз в 5 с — проверка цен (leg_check).
        Расчёт — общий с экспрессами -114 (expr_step)."""
        now = time.time()
        if now - getattr(self, 'oexpr_ts', 0) >= 20:
            self.oexpr_ts = now
            lby = {}
            for kind, n, thr, bk in [(k, n, t, 'Олимп') for k, n, t in OLIMP_EXPR] + list(TEST_EXPR):
                lk = (bk, kind in NO_LOW_EXPR, kind in FRESH_PIN_EXPR)
                if lk not in lby:
                    lby[lk] = self.olimp_legs(now, bk, kind in NO_LOW_EXPR, kind in FRESH_PIN_EXPR)
                legs = lby[lk]
                used = {m for (lg,) in self.con.execute('SELECT legs FROM expr WHERE kind=?', (kind,))
                        for m in (l['mid'] for l in json.loads(lg))}
                pool = sorted([l for l in legs.values() if l['ev'] >= thr and l['mid'] not in used], key=lambda l: -l['ev'])
                while len(pool) >= n:
                    pick, pool = pool[:n], pool[n:]
                    odds, evp = 1.0, 1.0
                    for l in pick:
                        odds *= l['odds']
                        evp *= 1 + l['ev']
                    cur = self.con.execute('INSERT INTO expr (created, size, bookmaker, legs, odds, ev_prod, legs_now, kind)'
                                           ' VALUES (?,?,?,?,?,?,?,?)', (now, n, bk, json.dumps(pick, ensure_ascii=False),
                                                                        round(odds, 3), round(evp - 1, 4), len(legs), kind))
                    for l in (pick if bk == 'Олимп' and kind not in NO_LOW_EXPR + FRESH_PIN_EXPR else ()):   # проверка цены — только Олимп (не копии)
                        self.con.execute('INSERT INTO leg_check (kind, ref, match_id, fam, outcome, line, odds0, t0) VALUES'
                                         ' (?,?,?,?,?,?,?,?)', (kind, cur.lastrowid, l['mid'], l['fam'], l['outcome'],
                                                                l['line'], l['odds'], now))
            self.con.commit()
        if now - getattr(self, 'lchk_ts', 0) < 5:
            return
        self.lchk_ts = now
        todo = self.con.execute('SELECT id, match_id, fam, outcome, line, t0, o60, o90, o120 FROM leg_check'
                                ' WHERE t0 > ? AND (o60 IS NULL OR o90 IS NULL OR o120 IS NULL)', (now - 400,)).fetchall()
        if not todo:
            return
        cur_px = {}
        for v in STATE.snapshot(journal=True)['values']:
            if v['bookmaker'] == 'Олимп' and v.get('source') == 'сайт':
                cur_px[(v['match_id'], event_of(v), v['outcome'])] = (v['odds'], v.get('odds_ts') or 0)
        olimp = next((f for f in self.feeds if getattr(f, 'name', '') == 'Олимп'), None)
        for cid, mid, fam, oc, ln, t0, o60, o90, o120 in todo:
            upd = {}
            for col, sec, val in (('o60', 60, o60), ('o90', 90, o90), ('o120', 120, o120)):
                if val is not None or now < t0 + sec:
                    continue
                px = cur_px.get((mid, fam, oc))
                if px and px[1] > t0:
                    upd[col] = px[0]                      # цена, которую Олимп показывает сейчас
                elif px:
                    if now > t0 + sec + 120:
                        upd[col] = -1                     # Олимп не обновлял цену — неизвестно
                elif olimp is not None and now - (getattr(olimp, 'last_ok', None) or 0) < 60 and now > t0 + sec + 30:
                    upd[col] = 0                          # исхода больше нет в линии (снят или ушёл за порог перевеса)
                elif now > t0 + sec + 180:
                    upd[col] = -1
            if upd:
                self.con.execute('UPDATE leg_check SET ' + ', '.join(f'{k}=?' for k in upd) + ' WHERE id=?',
                                 tuple(upd.values()) + (cid,))
        self.con.commit()

    def fill_bk_final(self):
        """-164 (владелец 06.12: «у большого количества матчей нет данных»; отчёт 05.12 23:31: 46 матчей с итогом odds.ru
        ждали 6 ч, у 36 из них в лайве PARI уже «ИТОГ»): итог odds.ru может включать доп. время, поэтому без FotMob/Sofascore
        основные рынки ждали 6 ч. Матч, где лайв конторы написал «(a-b c-d) ИТОГ» — ровно два тайма (без доп. времени) — и
        этот счёт = итогу odds.ru, — итог основного времени известен: в bk_final (временная таблица этого прохода)."""
        self.con.execute('CREATE TEMP TABLE IF NOT EXISTS bk_final (match_id INTEGER PRIMARY KEY)')
        self.con.execute('DELETE FROM bk_final')
        # -179: у матча не из списка odds.ru (номер < 0) итога odds.ru нет — итог основного времени = «(a-b c-d) ИТОГ» лайва PARI
        # (ровно два тайма, их сумма = счёт лайва); дальше — как у всех: bk_final, угловые, экспрессы
        for mid, s1, s2, cm in self.con.execute(
                "SELECT match_id, s1, s2, comment FROM bk_scores WHERE part='ft' AND match_id < 0 AND comment LIKE '%ИТОГ%'"
                ' AND match_id NOT IN (SELECT match_id FROM results)').fetchall():
            if bk_final_ok(s1, s2, cm, s1, s2):
                self.con.execute('INSERT OR IGNORE INTO results VALUES (?,?,?,?)', (mid, s1, s2, time.time()))
        for mid, s1, s2, cm, rh, ra in self.con.execute(
                "SELECT b.match_id, b.s1, b.s2, b.comment, r.home, r.away FROM bk_scores b JOIN results r ON r.match_id ="
                " b.match_id WHERE b.part='ft' AND b.comment LIKE '%ИТОГ%' AND b.match_id IN"
                " (SELECT match_id FROM paper2 WHERE status='open')").fetchall():
            if bk_final_ok(s1, s2, cm, rh, ra):
                self.con.execute('INSERT OR IGNORE INTO bk_final VALUES (?)', (mid,))

    def settle_paper(self):
        if not getattr(self, 'corner_fixed', False):     # -173: один раз после запуска
            self.corner_fixed = True
            try:
                self.corner_refix()
            except Exception as e:
                log('пересчёт угловых по застывшему лайву: ' + str(e).splitlines()[0][:150])
        # -144 (владелец 27.11: Усти-над-Лабем — Кромержиж «отменён», Дордрехт — Витесс «перенесён» — а программа ждала счёт):
        # матч, отмеченный владельцем как несостоявшийся (кнопка в окне ставок, manual_scores part 'x'), — все его ставки
        # «возврат» (0 ₽), как у конторы при несостоявшемся матче
        nv = self.con.execute("UPDATE paper2 SET status='возврат', profit=0, settled=?, void=1, clv=NULL"
                              " WHERE void IS NULL AND (status IN ('open','нет данных') OR COALESCE(early, 0) = 1) AND match_id IN"
                              " (SELECT match_id FROM manual_scores WHERE part='x')", (time.time(),)).rowcount
        if nv:
            log(f'возврат по несостоявшимся матчам: {nv} ставок')
        # у уже рассчитанных ставок без записанного счёта — дописать (для окна «что там было»)
        for pid, fam, mid, st in self.con.execute(
                "SELECT id, COALESCE(fam, event), match_id, start_ts FROM paper2 WHERE status IN"
                " ('выигрыш','проигрыш','возврат') AND res_h IS NULL AND void IS NULL LIMIT 200").fetchall():
            sc = self.score_for(fam, mid, st)
            if sc:
                self.con.execute('UPDATE paper2 SET res_h=?, res_a=? WHERE id=?', (sc[0], sc[1], pid))
        self.fill_bk_final()
        rows = self.con.execute("SELECT p.id, COALESCE(p.fam, p.event), p.outcome, p.line, p.odds, p.match_id, p.start_ts,"
                                " COALESCE(x.ft1, ms.h, r.home), COALESCE(x.ft2, ms.a, r.away) FROM paper2 p"
                                " LEFT JOIN results r ON r.match_id = p.match_id"
                                " LEFT JOIN ext_scores x ON x.match_id = p.match_id AND x.done = 1"
                                # -99 (владелец 22.11: Монтана — Добруджа 0:0 «ни на одном сайте, кроме Алисы»): счёт матча вручную
                                " LEFT JOIN manual_scores ms ON ms.match_id = p.match_id AND ms.part = 'ft'"
                                " WHERE p.status='open' AND COALESCE(p.fam, p.event) NOT LIKE 'h1!_%' ESCAPE '!'"
                                " AND COALESCE(p.fam, p.event) NOT LIKE 'c!_%' ESCAPE '!'"
                                " AND (x.ft1 IS NOT NULL OR ms.h IS NOT NULL OR (r.home IS NOT NULL AND p.start_ts < ?)"
                                # -164: итог odds.ru подтверждён лайвом конторы (bk_final) — не ждать 6 ч
                                " OR (r.home IS NOT NULL AND p.match_id IN (SELECT match_id FROM bk_final)))",
                                (time.time() - 6 * 3600,)).fetchall()
        for pid, fam, outcome, line, odds, mid, start_ts in self.con.execute(
                "SELECT id, fam, outcome, line, odds, match_id, start_ts FROM paper2 WHERE status='open'"
                " AND (fam LIKE 'h1!_%' ESCAPE '!' OR fam LIKE 'c!_%' ESCAPE '!') AND start_ts < ?",
                (time.time() - 50 * 60,)).fetchall():      # с -49: не ждать 3 ч — каждый источник сам знает, окончателен ли счёт
            pre, base = split_fam(fam)
            h = a = None
            for d in (self.stats_result(mid, start_ts), self.bk_result(mid, start_ts), self.ext_result(mid),
                      self.manual_result(mid)):
                if d:
                    h, a = (d['hthg'], d['htag']) if pre == 'h1_' else (d['hc'], d['ac'])
                    if h is not None and a is not None:
                        break
            if h is None or a is None:
                continue
            rows.append((pid, base, outcome, line, odds, mid, start_ts, h, a))
        n = 0
        fam_of = dict(self.con.execute("SELECT id, COALESCE(fam, event) FROM paper2 WHERE status='open'").fetchall())
        for pid, event, outcome, line, odds, mid, start_ts, home, away in rows:
            pr = settle_one(event, outcome, line, odds, home, away)
            st = 'выигрыш' if pr > 0 else ('проигрыш' if pr < 0 else 'возврат')
            cf, clv = self.closing_fair(mid, fam_of.get(pid, event), outcome, line, start_ts, odds)
            # -175: при пересчёте (reopen) цен Pinnacle старше 4 дней уже нет — прежние CLV и время расчёта не стираются
            self.con.execute('UPDATE paper2 SET status=?, profit=?, closing_fair=COALESCE(?, closing_fair), clv=COALESCE(?, clv),'
                             ' settled=COALESCE(settled, ?), res_h=?, res_a=?, close_ts=COALESCE(?, close_ts) WHERE id=?',
                             (st, pr, cf, clv, time.time(), home, away, self.close_ts if cf else None, pid))
            n += 1
        self.con.execute("UPDATE paper2 SET status='нет данных', settled=? WHERE status='open' AND start_ts < ?",
                         (time.time(), time.time() - 2 * 86400))
        # -173 (диагностика 08.12, ошибка 5): досрочный расчёт однобокий — по лайву решаются только проигрыш «Меньше» и выигрыш
        # «Больше»; выигравшие «Меньше» того же матча без итога уходят в «нет данных», а досрочные оставались в итогах (отчёт
        # 08.12: 106 ставок, 95 проигрышей «Меньше»). Досрочная ставка без подтверждения итогом за 2 дня — тоже «нет данных»
        # (минута и счёт досрочного расчёта остаются для показа).
        ne = self.con.execute("UPDATE paper2 SET status='нет данных', profit=NULL, settled=? WHERE COALESCE(early, 0) = 1"
                              " AND void IS NULL AND status IN ('выигрыш','проигрыш','возврат') AND start_ts < ?",
                              (time.time(), time.time() - 2 * 86400)).rowcount
        if ne:
            log(f'досрочные ставки без итога за 2 дня → «нет данных»: {ne}')
        # журнал CLV: после начала матча последняя цена Pinnacle до старта уже известна
        for mid, bk, mname, outcome, line, start_ts, odds, fam in self.con.execute(
                'SELECT match_id, bookmaker, market_name, outcome, line, start_ts, odds, fam FROM cand'
                ' WHERE done=0 AND start_ts < ?', (time.time() - 120,)).fetchall():
            fam = fam or ('1x2' if mname == '1Х2' else 'total')
            cf, clv = self.closing_fair(mid, fam, outcome, line, start_ts, odds)
            self.con.execute('UPDATE cand SET closing_fair=?, clv=?, done=1, close_ts=? WHERE match_id=? AND bookmaker=?'
                             ' AND market_name=? AND outcome=?',
                             (cf, clv, self.close_ts if cf else None, mid, bk, mname, outcome))
        self.con.commit()
        if n:
            log(f'рассчитано бумажных ставок: {n}')

    def poll_feeds(self):
        self.poll_pin()
        now = time.time()
        opened = False
        for f in self.feeds:
            if getattr(f, 'need_start', False):
                if (not opened and self.browser is not None
                        and now - getattr(f, 'start_try', 0) >= min(self.FEED_RETRY * 2 ** max(0, f.start_fails - 1), 600)):
                    opened = True                   # -177: не больше одного сайта за круг (открытие — до 30–90 с)
                    STATE.loop_beat = time.time()
                    self.feed_start(f)
                continue
            if f.page is None or now - f.last_poll < self.cfg.get('direct_poll_sec', 5):
                continue
            try:
                f.poll()
            except Exception as e:
                f.fails += 1
                f.last_poll = time.time()
                f.last_error = str(e).splitlines()[0][:160]
                if 'has been closed' in f.last_error and self.browser is not None:
                    # -177: вкладка конторы закрыта (браузер перезапущен, а её не открыли заново) — открыть заново сразу
                    try:
                        f.page.close()
                    except Exception:
                        pass
                    # сразу — не чаще раза в FEED_RETRY (сайт открылся и снова закрылся — дальше обычная отсрочка)
                    quick = now - getattr(f, 'closed_reopen', 0) >= self.FEED_RETRY
                    f.closed_reopen = now if quick else getattr(f, 'closed_reopen', 0)
                    f.page, f.need_start, f.start_try = None, not getattr(f, 'blocked', False), 0 if quick else now
                    f.start_fails = getattr(f, 'start_fails', 0)
                    f.parked = False                # не «возвращать сайт» (unpark) на закрытой вкладке
                    log(f'{f.name}: вкладка закрыта — открываю сайт заново')
                with STATE.lock:
                    STATE.status['feeds'].setdefault(f.name, {}).update(error=f.last_error, fails=f.fails,
                                                                        page_url=f.page_url, host=f.host)
                if getattr(f, 'parked', False) and f.fails >= 3:    # -153: с облегчённой вкладки не идёт — вернуть сайт
                    unpark(f, f.name, f.last_error)
                if f.fails in (3, 10) or f.fails % 20 == 0:     # единичный обрыв связи — не ошибка, следующий опрос через 5 с
                    add_error(f'{f.name} (прямая линия): {str(e).splitlines()[0][:150]}', f.name)
                if f.fails % 10 == 0:
                    f.version = None          # начать заново с полного снимка
                continue
            clear_error(f.name)
            try:
                self.save_scores(f)
            except Exception as e:
                add_error(f'{f.name}: счёт из лайва — {str(e)[:100]}', f.name + ' счёт')
            else:
                clear_error(f.name + ' счёт')
            try:
                self.fill_links(f)
            except Exception as e:
                log(f'{f.name}: ссылки на матч — {str(e)[:100]}')
            self.direct_values_for(f)

    def fill_links(self, f):
        """-95 (владелец 22.11: «почему тут нет ссылки? и это не один такой матч»): у ставок, записанных до -47 (до 22.11 02:55),
        ссылки на матч у конторы нет — дописать, пока матч есть в линии/лайве конторы (раз в минуту)"""
        now = time.time()
        if now - getattr(f, 'links_ts', 0) < 60:
            return
        f.links_ts = now
        need = {mid for (mid,) in self.con.execute(
            "SELECT DISTINCT match_id FROM paper2 WHERE bookmaker=? AND status='open' AND COALESCE(bk_url,'')=''", (f.name,))}
        if not need:
            return
        n = 0
        for eid, mid in list(f.match_map.items()):
            ev = f.events.get(eid)
            if mid not in need or not ev or ev.get('parentId'):
                continue
            try:
                url = f.event_url(ev)
            except Exception:
                url = None
            if url:
                n += self.con.execute("UPDATE paper2 SET bk_url=? WHERE bookmaker=? AND match_id=? AND status='open'"
                                      " AND COALESCE(bk_url,'')=''", (url, f.name, mid)).rowcount
                need.discard(mid)
        if n:
            self.con.commit()
            log(f'{f.name}: дописаны ссылки на матч у {n} ставок')

    def save_scores(self, f):
        """счёт идущих матчей с сайта конторы → bk_scores (раз в 15 с, до -128 — 30 с); ts — когда матч последний раз
        был в лайве. -128 (владелец 24.11: «чтобы данные обновлялись почти онлайн»; угловых нет в потоке у Национальной
        лиги Англии, Уэльса, J-лиги 2…): угловые — из подсобытия «угловые», иначе из табло потока (liveEventInfos),
        иначе запросом табло самого матча (`event_detail`, как страница матча на сайте) — для матчей с нашей ставкой на угловые."""
        now = time.time()
        if now - getattr(f, 'scores_ts', 0) < 15:
            return
        f.scores_ts = now
        for eid, mid in list(f.match_map.items()):
            if mid and self.bk_known.get(eid) != mid:
                self.con.execute('INSERT OR REPLACE INTO bk_events VALUES (?,?)', (eid, mid))
                self.bk_known[eid] = mid
            elif not mid and eid in self.bk_known:
                # -170: событие отвязано (матч достался другому событию конторы) — его счёт больше не пишется в чужой матч
                self.con.execute('DELETE FROM bk_events WHERE event_id=?', (eid,))
                del self.bk_known[eid]
        corners = {e['parentId']: e['id'] for e in f.events.values()
                   if e.get('parentId') and e.get('name') == 'угловые'}
        # -128: матчи с открытой ставкой на угловые (любой способ и контора) — для них угловые ищутся и запросом табло матча
        if not hasattr(self, 'cdet'):
            self.cdet, self.csrc = {}, {}
        cmids = {r[0] for r in self.con.execute(
            "SELECT DISTINCT match_id FROM paper2 WHERE status='open' AND COALESCE(fam, event) LIKE 'c!_%' ESCAPE '!'"
            " AND start_ts < ?", (now + 60,))} if isinstance(f, DirectFeed) else set()
        need = []

        def two(m):
            return m and isinstance(m.get('score1'), int) and isinstance(m.get('score2'), int)
        for e in list(f.events.values()):
            if e.get('level') != 1 or e.get('place') != 'live':
                continue
            mid = self.bk_known.get(e['id'])
            m = f.miscs.get(e['id'])
            if not mid or not two(m):
                continue
            rows = [('ft', m['score1'], m['score2'], m.get('comment'))]
            hm = re.match(r'\s*\((\d+)-(\d+)\)', m.get('comment') or '')
            if hm:                             # «(1-0)» появляется после перерыва — счёт первого тайма
                rows.append(('h1', int(hm.group(1)), int(hm.group(2)), None))
            c = f.miscs.get(corners.get(e['id']))
            cl = lei_corners(getattr(f, 'lei', {}).get(e['id']))
            dt = self.cdet.get(mid) or {}
            if two(c):
                rows.append(('c', c['score1'], c['score2'], c.get('comment')))
                src = 'подсобытие'
            elif cl is not None:
                rows.append(('c', cl[0], cl[1], None))
                src = 'табло потока'
            elif dt.get('c') is not None and now - dt.get('ok_ts', 0) <= 90 and dt.get('eid') == e['id']:
                rows.append(('c', dt['c'][0], dt['c'][1], None))
                src = 'табло матча'
            else:
                src = None
            if mid in cmids:
                self.csrc[mid] = dict(self.csrc.get(mid, {}), title=f"{e.get('team1')} — {e.get('team2')}", bk=f.name,
                                      src=src, c=[r for r in rows if r[0] == 'c'][-1][1:3] if src else None, ts=now,
                                      first=self.csrc.get(mid, {}).get('first', now))
                if src in (None, 'табло матча'):  # табло матча — спрашивать снова (раз в 15 с), иначе угловые застынут
                    need.append((e['id'], mid))
            for part, s1, s2, cm in rows:
                self.con.execute('INSERT INTO bk_scores (match_id, part, s1, s2, comment, ts, fin_ts) VALUES (?,?,?,?,?,?,?)'
                                 ' ON CONFLICT (match_id, part) DO UPDATE SET s1=excluded.s1, s2=excluded.s2,'
                                 ' comment=excluded.comment, ts=excluded.ts, fin_ts=COALESCE(bk_scores.fin_ts, excluded.fin_ts)',
                                 (mid, part, s1, s2, cm, now, now if 'ИТОГ' in (cm or '') else None))
            if isinstance(m.get('timerSeconds'), (int, float)):
                self.con.execute('UPDATE bk_scores SET tsec=?, tdir=?, tupd=? WHERE match_id=? AND part=?',
                                 (m['timerSeconds'], m.get('timerDirection'), m.get('timerUpdateTimestampMsec'), mid, 'ft'))
        self.con.commit()
        try:
            self.corner_detail(f, need)
        except Exception as e:
            log(f'{f.name}: табло матча — {str(e)[:120]}')
        try:
            self.settle_early()
        except Exception as e:
            log('досрочный расчёт: ' + str(e)[:150])

    def corner_recon_target(self):
        """-128: идущий матч с нашей ставкой на угловые, у которого угловых нет нигде: ни в потоке, ни на табло матча
        (запрос был и ответил). Для разведки страницы — (адрес на pari.ru, название, матч) или None; ещё не
        разведанные — первыми."""
        try:
            return self._corner_recon_target()
        except Exception as e:
            log('разведка страницы матча: выбор матча — ' + str(e)[:120])
            return None

    def _corner_recon_target(self):
        now = time.time()
        done = {(x or {}).get('match_id') for x in getattr(self, 'bk_stats_hist', [])}
        feed = next((f for f in self.feeds if isinstance(f, DirectFeed) and f.name == 'PARI'), None) or \
            next((f for f in self.feeds if isinstance(f, DirectFeed)), None)
        if feed is None:
            return None
        cands = []
        for mid, v in list(self.csrc.items()):
            d = self.cdet.get(mid) or {}
            if v.get('src') or now - (v.get('ts') or 0) > 60 or not d.get('n') or d.get('c') is not None or d.get('err'):
                continue
            ev = feed.events.get(d.get('eid'))
            url = feed.event_url(ev) if ev else None
            if url:
                cands.append((mid in done, (url, v.get('title') or '', mid)))
        cands.sort(key=lambda x: x[0])
        return cands[0][1] if cands else None

    def corner_detail(self, f, need):
        """-128: угловые матча, которых нет в потоке, — запросом табло этого матча (events/event, как страница матча
        на сайте). Нашлись — следующий запрос через 15 с (раз в 15–30 с, «почти онлайн»); у матча на табло угловых нет —
        повтор через 5 мин (вдруг появятся). Не больше 6 запросов за проход (проход — раз в 15 с). Результат пишется в
        bk_scores при следующем проходе save_scores (через 15 с), здесь — сразу, чтобы окно не ждало."""
        now = time.time()
        due = [(eid, mid) for eid, mid in need
               if now - (self.cdet.get(mid) or {}).get('ts', 0) >= (15 if (self.cdet.get(mid) or {}).get('c') else 300)]
        due.sort(key=lambda x: (self.cdet.get(x[1]) or {}).get('ts', 0))
        wrote = False
        for eid, mid in due[:6]:
            d = self.cdet.setdefault(mid, {'n': 0, 'found': 0})
            d['ts'], d['eid'], d['n'] = now, eid, d['n'] + 1
            try:
                cor, kinds, has_info = f.event_detail(eid)
            except Exception as e:
                d['err'] = str(e).splitlines()[0][:120]
                continue
            d['c'], d['kinds'], d['info'] = cor, kinds[:12], has_info
            d.pop('err', None)                 # прошлая ошибка запроса — больше не мешает выбору матча для разведки
            if cor is not None:
                d['ok_ts'], d['found'] = now, d['found'] + 1
                self.con.execute('INSERT INTO bk_scores (match_id, part, s1, s2, comment, ts) VALUES (?,?,?,?,?,?)'
                                 ' ON CONFLICT (match_id, part) DO UPDATE SET s1=excluded.s1, s2=excluded.s2,'
                                 ' comment=excluded.comment, ts=excluded.ts', (mid, 'c', cor[0], cor[1], None, now))
                if mid in self.csrc:
                    self.csrc[mid].update(src='табло матча', c=cor)
                wrote = True
        if wrote:
            self.con.commit()

    def live_decided(self, fam, outcome, line, odds, mid, now):
        """-101/-138: (хозяева, гости, доход) по свежему счёту лайва (конторы ≤3 мин, иначе FotMob ≤5 мин), если исход тотала /
        инд. тотала матча или угловых уже не изменится (итог при нынешнем счёте = итогу при счёте +50); иначе None.
        1-й тайм не трогаем (рассчитывается в перерыв), угловых 1-го тайма в лайве нет."""
        pre, base = split_fam(fam)
        if pre not in ('', 'c_') or base not in ('total', 'tt1', 'tt2') or line is None:
            return None
        part = 'c' if pre == 'c_' else 'ft'
        r = self.con.execute('SELECT s1, s2 FROM bk_scores WHERE match_id=? AND part=? AND ts>?',
                             (mid, part, now - 180)).fetchone()
        if not r:
            r = self.con.execute(f"SELECT {'c1, c2' if part == 'c' else 'ft1, ft2'} FROM ext_live"
                                 ' WHERE match_id=? AND ts>?', (mid, now - 300)).fetchone()
        if not r or r[0] is None or r[1] is None:
            return None
        h, a = r
        pr = settle_one(base, outcome, line, odds, h, a)
        if pr != settle_one(base, outcome, line, odds, h + 50, a + 50):
            return None
        return h, a, pr

    def clock_at(self, mid, start_ts, now):
        """-139: минута матча сейчас — как часы в окне (`matchClock`): по таймеру конторы (свежее 3 мин), иначе примерно
        по времени начала со «≈» (перерыв ~15 мин и добавленное к 1-му тайму ~2 мин)"""
        r = self.con.execute("SELECT tsec, tdir, tupd, comment FROM bk_scores WHERE match_id=? AND part='ft' AND ts>?",
                             (mid, now - 180)).fetchone()
        mins = int((now - (start_ts or now)) // 60)
        if not r or r[0] is None:
            if mins <= 47:
                return f'1-й тайм · ≈{max(1, mins)}-я минута'
            if mins <= 62:
                return '≈ перерыв'
            m2 = mins - 17
            return f"2-й тайм · ≈{('90+' + str(m2 - 90)) if m2 > 90 else m2}-я минута" if m2 <= 97 else f'≈ {mins} мин от начала'
        tsec, tdir, tupd, cm = r
        ht = bool(re.match(r'\s*\(\d+-\d+\)', cm or ''))
        if not tdir:
            if tsec >= 5400:
                return 'матч окончен'
            if tsec >= 2700 and ht:
                return 'перерыв'
            return f'{int(tsec // 60)}-я минута'
        m = int((tsec + ((now * 1000 - tupd) / 1000 if tupd else 0)) // 60)
        half = '2-й тайм' if (ht or m >= 60) else '1-й тайм'
        mm = f'45+{m - 45}' if (half == '1-й тайм' and m > 45) else (f'90+{m - 90}' if m > 90 else str(m))
        return f'{half} · {mm}-я минута'

    def settle_early(self):
        """-101 (владелец 22.11: «проигранная ставка рассчитывается сразу, не дожидаясь конца матча, так же как и точно
        выигранная»): тотал / инд. тотал матча и угловых, исход которого уже не изменится (счёт только растёт: итог при
        нынешнем счёте = итогу при счёте +50) — рассчитать по свежему счёту лайва (конторы ≤3 мин, иначе FotMob ≤5 мин).
        1-й тайм не трогаем (рассчитывается в перерыв). Когда придёт итог матча — счёт и расчёт сверяются заново."""
        now = time.time()
        rows = self.con.execute(
            "SELECT id, COALESCE(fam, event), outcome, line, odds, match_id, start_ts FROM paper2 WHERE status='open'"
            " AND start_ts < ? AND COALESCE(fam, event) NOT LIKE 'h1!_%' ESCAPE '!'", (now,)).fetchall()
        n = 0
        for pid, fam, outcome, line, odds, mid, st in rows:
            d = self.live_decided(fam, outcome, line, odds, mid, now)
            if not d:
                continue
            h, a, pr = d
            stt = 'выигрыш' if pr > 0 else ('проигрыш' if pr < 0 else 'возврат')
            cf, clv = self.closing_fair(mid, fam, outcome, line, st, odds)
            self.con.execute('UPDATE paper2 SET status=?, profit=?, closing_fair=?, clv=?, settled=?, res_h=?, res_a=?,'
                             ' close_ts=?, early=1, early_at=?, early_h=?, early_a=? WHERE id=?',
                             (stt, pr, cf, clv, now, h, a, self.close_ts if cf else None, self.clock_at(mid, st, now), h, a, pid))
            n += 1
        # итог пришёл — записать окончательный счёт; если вдруг расходится с досрочным расчётом — пересчитать
        for pid, fam, outcome, line, odds, mid, st, prof in self.con.execute(
                "SELECT id, COALESCE(fam, event), outcome, line, odds, match_id, start_ts, profit FROM paper2"
                " WHERE early=1").fetchall():
            sc = self.score_for(fam, mid, st)
            if not sc:
                continue
            pr = settle_one(split_fam(fam)[1], outcome, line, odds, sc[0], sc[1])
            if abs(pr - (prof or 0)) > 1e-9:
                log(f'досрочный расчёт исправлен по итогу: ставка {pid}, {prof} → {pr}')
            stt = 'выигрыш' if pr > 0 else ('проигрыш' if pr < 0 else 'возврат')
            self.con.execute('UPDATE paper2 SET status=?, profit=?, res_h=?, res_a=?, early=0 WHERE id=?',
                             (stt, pr, sc[0], sc[1], pid))
        self.con.commit()
        if n:
            log(f'рассчитано досрочно (исход уже не изменится): {n}')

    def fotmob_live_step(self):
        """идущие матчи с открытыми бумажными ставками: счёт и угловые с FotMob (matchDetails), раз в 8 с один матч,
        каждый матч не чаще раза в 90 с"""
        now = time.time()
        if now - getattr(self, 'fml_last', 0) < 8 or self.browser is None:
            return
        self.fml_last = now
        st = self.fml_stat = getattr(self, 'fml_stat', None) or {}       # -127: счётчики для отчёта
        row = self.con.execute(
            "SELECT p.match_id, l.url, m.home_en, m.away_en FROM paper2 p JOIN sofa_link l ON l.match_id = p.match_id"
            " JOIN matches m ON m.match_id = p.match_id LEFT JOIN ext_live x ON x.match_id = p.match_id"
            " WHERE p.status='open' AND p.start_ts < ? AND p.start_ts > ? AND l.url LIKE '%fotmob.com/match/%'"
            " AND (x.ts IS NULL OR x.ts < ?) GROUP BY p.match_id ORDER BY COALESCE(x.ts, 0) LIMIT 1",
            (now, now - 150 * 60, now - 90)).fetchone()
        if not row:
            st['no_match'] = st.get('no_match', 0) + 1
            return
        if self.ext.page(self.browser, 'fotmob', 'https://www.fotmob.com/') is None:
            st['no_page'] = st.get('no_page', 0) + 1
            return
        mid, url, he, ae = row
        fid = url.rstrip('/').split('/')[-1]
        j = self.ext.get('fotmob', f'https://www.fotmob.com/api/data/matchDetails?matchId={fid}') or {}
        teams = (j.get('header') or {}).get('teams') or []
        if len(teams) != 2:
            st['no_teams'] = st.get('no_teams', 0) + 1
            st['last_bad'] = {'match_id': mid, 'fid': fid, 'keys': list(j.keys())[:10], 'ts': now}
            return
        # -63 (владелец 22.11: FotMob «Завершен», а у нас «идёт · 124 мин»): матч окончен — так и писать, а итог
        # с FotMob запросить сразу, не дожидаясь очередной 5-минутной попытки
        fin = 1 if (((j.get('header') or {}).get('status') or {}).get('finished')) else 0
        note = fm_void_note((j.get('header') or {}).get('status') or {})
        started = ((j.get('header') or {}).get('status') or {}).get('started')
        if note or started is False:                # -144: образцы для сверки формата (в отчёте fml_stat.not_started)
            ns = st.setdefault('not_started', [])
            ns.append({'match_id': mid, 'fid': fid, 'note': note, 'ts': now,
                       'status': {k: v for k, v in ((j.get('header') or {}).get('status') or {}).items()
                                  if k in ('started', 'finished', 'cancelled', 'awarded', 'reason', 'utcTime')}})
            del ns[:-10]
        if fin:
            self.con.execute('UPDATE ext_scores SET last_try=0 WHERE match_id=? AND done=0', (mid,))
            self.ext_last = 0
        same = self.ext.pair(teams[0].get('name', ''), teams[1].get('name', ''), he or '', ae or '')
        if same is None:
            st['pair_none'] = st.get('pair_none', 0) + 1
            # хозяева неизвестны (нет английских названий) — не пишем: перевёрнутые угловые испортят инд. тотал
            self.con.execute('INSERT OR REPLACE INTO ext_live (match_id, ft1, ft2, c1, c2, ts, fin, note)'
                             ' VALUES (?,NULL,NULL,NULL,NULL,?,?,?)', (mid, now, fin, note))
            self.con.commit()
            return
        ft = [teams[0].get('score'), teams[1].get('score')]
        if started is False or note:
            ft = [None, None]            # -144: матч не начался (перенесён) — у FotMob в шапке 0:0, это не счёт
        c = None
        for g in ((((j.get('content') or {}).get('stats') or {}).get('Periods') or {}).get('All') or {}).get('stats') or []:
            for it in g.get('stats') or []:
                if it.get('key') == 'corners' and isinstance(it.get('stats'), list) and len(it['stats']) == 2:
                    c = list(it['stats'])
        if same is False:
            ft, c = ft[::-1], (c[::-1] if c else None)
        st['ok_corners' if c else 'ok_no_corners'] = st.get('ok_corners' if c else 'ok_no_corners', 0) + 1
        self.con.execute('INSERT OR REPLACE INTO ext_live (match_id, ft1, ft2, c1, c2, ts, fin, note) VALUES (?,?,?,?,?,?,?,?)',
                         (mid, ft[0], ft[1], c[0] if c else None, c[1] if c else None, now, fin, note))
        self.con.commit()

    def sofa_link_step(self):
        """страницы матчей со статистикой для окна «что там было». С -56 (владелец 22.11: «долго ищет»): раз в 15 с ВСЕ
        ненайденные матчи сразу сверяются со списками дней FotMob (один запрос на день, кэш 30 мин); Sofascore — запасной,
        по одному матчу за раз и только если FotMob матч не нашёл."""
        now = time.time()
        if now - getattr(self, 'sofa_last', 0) < 15 or self.browser is None:
            return
        self.sofa_last = now
        rows = []
        for mid, st, he, ae, url, lg in self.con.execute(
                "SELECT p.match_id, MIN(p.start_ts), m.home_en, m.away_en, m.url, MAX(p.league) FROM paper2 p"
                " LEFT JOIN matches m ON m.match_id = p.match_id"
                " LEFT JOIN sofa_link l ON l.match_id = p.match_id WHERE p.strategy IN ('Б','П','Р','С','Т')"
                " AND (l.match_id IS NULL OR (l.url = '' AND l.tries < 3 AND l.last_try < ?))"
                " GROUP BY p.match_id ORDER BY ABS(MIN(p.start_ts) - ?) LIMIT 300", (now - 3600, now)):
            he, ae = en_names_any(he, ae, url)
            if he and is_women(lg) and not (en_tokens(he)[1] & {'w', 'women'}):
                # 22.11: «Мельбурн Виктори — Перт Глори», лига «Женская W-лига» — в адресе odds.ru пометки нет,
                # на FotMob «Melbourne Victory (W)»; без пометки en_sim даёт 0
                he, ae = he + '-w', ae + '-w'
            if he:
                rows.append((mid, st, he, ae))
        if not rows:
            return
        ext = self.ext
        fm_ok = ext.page(self.browser, 'fotmob', 'https://www.fotmob.com/') is not None
        miss = []
        for mid, st, he, ae in rows:
            if time.time() - now > SOFA_LINK_BUDGET:      # -169: остальные — в следующий проход
                break
            m = ext.find_fotmob(he, ae, st)[0] if fm_ok else None
            if m and m.get('id'):
                self.save_link(mid, f"https://www.fotmob.com/match/{m['id']}", now)
            else:
                miss.append((mid, st, he, ae))
        sofa_ok = miss and ext.page(self.browser, 'sofascore', 'https://www.sofascore.com/ru/football') is not None
        if sofa_ok:
            mid, st, he, ae = miss.pop(0)
            e, _ = ext.find_sofa(he, ae, st)
            if e and e.get('slug') and e.get('customId'):
                self.save_link(mid, f"https://www.sofascore.com/ru/football/match/{e['slug']}/{e['customId']}", now)
            else:
                self.save_link(mid, '', now)
        if fm_ok:
            # Sofascore не пускает (или не открылся) — промах FotMob считается попыткой
            for mid, *_ in (miss if not sofa_ok or getattr(ext, 'blocked', {}).get('sofascore', 0) > now else []):
                self.save_link(mid, '', now)
        self.con.commit()

    def save_link(self, mid, url, now):
        self.con.execute('INSERT INTO sofa_link VALUES (?,?,1,?) ON CONFLICT (match_id) DO UPDATE SET url=excluded.url,'
                         ' tries=tries+1, last_try=excluded.last_try', (mid, url, now))

    def ext_step(self):
        """один сыгранный матч с открытой бумажной ставкой → Sofascore/FotMob (раз в 10 с). С -61 (владелец 22.11: «опять
        долго ждёт результат»): с 105-й минуты от начала, пока матч не окончен — каждые 5 мин (до 40 попыток), а не раз в 30 мин"""
        now = time.time()
        if now - self.ext_last < 10 or self.browser is None:
            return
        self.ext_last = now
        row = self.con.execute(
            "SELECT p.match_id, p.start_ts, m.home_en, m.away_en, p.league FROM paper2 p JOIN matches m ON m.match_id = p.match_id"
            " LEFT JOIN ext_scores x ON x.match_id = p.match_id WHERE p.status='open' AND p.start_ts < ?"
            " AND m.home_en IS NOT NULL AND (x.match_id IS NULL OR (x.done=0 AND x.tries < 40 AND x.last_try < ?))"
            # -164 (отчёт 05.12 23:31: из 121 матча без итога у ~75, начавшихся с 18:00, не было НИ ОДНОЙ попытки): брались
            # самые старые матчи, а ненайденные повторяются до 40 раз — новые не доходили до очереди. Теперь сначала
            # непроверенные, потом с меньшим числом попыток (по кругу)
            " ORDER BY COALESCE(x.tries, 0), p.start_ts LIMIT 1", (now - 105 * 60, now - 300)).fetchone()
        if not row:
            return
        mid, start_ts, home_en, away_en, lg = row
        if is_women(lg) and not (en_tokens(home_en)[1] & {'w', 'women'}):
            # -78 (владелец 22.11: Мельбурн Виктори (ж) — FotMob «окончен», а расчёта нет): как в поиске ссылок (-59),
            # в адресе odds.ru пометки «женщины» нет, а на FotMob «(W)» — без неё матч не находился и итог не приходил
            home_en, away_en = home_en + '-w', away_en + '-w'
        d = self.ext.lookup(self.browser, home_en, away_en, start_ts, self.link_fid(mid))
        bad = self.ext_conflict(mid, d)
        if bad:                                  # -121: итог чужого матча не принимаем
            self.ext_log(mid, d, 'отклонён: ' + bad)
            d = {'src': d.get('src'), 'ext_id': d.get('ext_id')}
        ft, ht, c = d.get('ft'), d.get('ht'), d.get('c')
        self.con.execute('INSERT INTO ext_scores (match_id, src, ext_id, ft1, ft2, ht1, ht2, c1, c2, done, tries, last_try)'
                         ' VALUES (?,?,?,?,?,?,?,?,?,?,1,?) ON CONFLICT (match_id) DO UPDATE SET src=excluded.src,'
                         ' ext_id=excluded.ext_id, ft1=excluded.ft1, ft2=excluded.ft2, ht1=excluded.ht1, ht2=excluded.ht2,'
                         ' c1=excluded.c1, c2=excluded.c2, done=excluded.done, tries=tries+1, last_try=excluded.last_try',
                         (mid, d.get('src'), d.get('ext_id'), *(ft or (None, None)), *(ht or (None, None)),
                          *(c or (None, None)), 1 if ft else 0, now))
        if ft:
            self.con.execute('UPDATE ext_scores SET ver=? WHERE match_id=?', (EXT_VER, mid))
        self.con.commit()
        if ft:
            self.settle_paper()                  # -61: итог пришёл — рассчитать сразу, не ждать обновления списка

    def link_fid(self, mid):
        """-121: номер матча FotMob из уже найденной ссылки (поиск ссылки выбирает лучший по сходству матч)"""
        r = self.con.execute('SELECT url FROM sofa_link WHERE match_id=?', (mid,)).fetchone()
        m = re.search(r'fotmob\.com/match/(\d+)', (r or [''])[0] or '')
        return m.group(1) if m else None

    def ext_conflict(self, mid, d):
        """-121 (24.11 Аль-Сиб — Аль-Шорта: FotMob-итог чужого матча 1:5 при настоящем 2:0): итог внешнего сайта не
        должен спорить с тем, что видел лайв конторы — счёт по ходу матча не больше итогового, счёт 1-го тайма тот же.
        Возвращает причину или None."""
        ft, ht = d.get('ft'), d.get('ht')
        if not ft:
            return None
        for part, s1, s2 in self.con.execute("SELECT part, s1, s2 FROM bk_scores WHERE match_id=? AND part IN ('ft','h1')",
                                             (mid,)):
            if part == 'ft' and (s1 > ft[0] or s2 > ft[1]):
                return f'в лайве конторы было {s1}:{s2}, а итог {ft[0]}:{ft[1]}'
            if part == 'h1' and ht and (s1, s2) != tuple(ht):
                return f'1-й тайм в лайве конторы {s1}:{s2}, а у сайта {ht[0]}:{ht[1]}'
            if part == 'h1' and (s1 > ft[0] or s2 > ft[1]):
                return f'1-й тайм в лайве конторы {s1}:{s2} больше итога {ft[0]}:{ft[1]}'
        return None

    def ext_log(self, mid, d, what):
        if not hasattr(self, 'ext_checks'):
            self.ext_checks = []
        self.ext_checks = (self.ext_checks + [{'match_id': mid, 'src': d.get('src'), 'ext_id': d.get('ext_id'),
                                               'ft': d.get('ft'), 'ht': d.get('ht'), 'c': d.get('c'),
                                               'what': what, 'at': now_str()}])[-200:]
        log(f'итог матча {mid}: {what}')

    def reopen_corners(self, mid):
        """-175: ставки матча на угловые (и купоны с ногой на угловые этого матча) — снова открыть для пересчёта. CLV и время
        расчёта не стираются (у старых матчей цен Pinnacle уже нет — settle_paper их не перезаписывает пустыми)."""
        n = self.con.execute("UPDATE paper2 SET status='open', profit=NULL, res_h=NULL, res_a=NULL WHERE match_id=?"
                             " AND COALESCE(fam, event) LIKE 'c!_%' ESCAPE '!' AND status IN ('выигрыш','проигрыш','возврат')",
                             (mid,)).rowcount
        for eid, legs in self.con.execute("SELECT id, legs FROM expr WHERE status != 'open' AND size > 0").fetchall():
            if any(l.get('mid') == mid and str(l.get('fam', '')).startswith('c_') for l in json.loads(legs or '[]')):
                self.con.execute("UPDATE expr SET status='open', mult=NULL WHERE id=?", (eid,))
        return n

    def reopen_match(self, mid):
        """-121: рассчитанные по неверному итогу ставки матча — снова открыть, их пересчитает settle_paper"""
        n = self.con.execute("UPDATE paper2 SET status='open', profit=NULL, settled=NULL, res_h=NULL, res_a=NULL"
                             " WHERE match_id=? AND status IN ('выигрыш','проигрыш','возврат','нет данных')",
                             (mid,)).rowcount
        for eid, legs in self.con.execute("SELECT id, legs FROM expr WHERE status != 'open' AND size > 0").fetchall():
            if any(l.get('mid') == mid for l in json.loads(legs or '[]')):
                self.con.execute("UPDATE expr SET status='open', mult=NULL, settled=NULL WHERE id=?", (eid,))
        return n

    def ext_recheck(self):
        """-121: один раз перепроверить уже принятые итоги внешних сайтов новым сопоставлением (раз в 12 с один матч,
        матчи за 4 дня): другой итог — записать и пересчитать ставки матча; итог спорит с лайвом конторы — снять."""
        now = time.time()
        if now - getattr(self, 'ext_rc_last', 0) < 12 or self.browser is None:
            return
        self.ext_rc_last = now
        row = self.con.execute(
            "SELECT x.match_id, x.src, x.ext_id, x.ft1, x.ft2, x.ht1, x.ht2, x.c1, x.c2, m.home_en, m.away_en, m.start_ts, p.league"
            " FROM ext_scores x JOIN matches m ON m.match_id = x.match_id"
            " LEFT JOIN (SELECT match_id, MAX(league) AS league FROM paper2 GROUP BY match_id) p ON p.match_id = x.match_id"
            " WHERE x.done=1 AND COALESCE(x.ver, 0) < ? AND m.start_ts > ? AND m.home_en IS NOT NULL ORDER BY m.start_ts DESC LIMIT 200",
            (EXT_VER, now - 4 * 86400)).fetchall()
        nxt = self.__dict__.setdefault('ext_rc_next', {})
        row = next((r for r in row if nxt.get(r[0], 0) <= now), None)
        if not row:
            return
        mid, src, eid, f1, f2, h1, h2, c1, c2, he, ae, st, lg = row
        if is_women(lg) and not (en_tokens(he)[1] & {'w', 'women'}):
            he, ae = he + '-w', ae + '-w'
        old = {'src': src, 'ext_id': eid, 'ft': (f1, f2), 'ht': (h1, h2) if h1 is not None else None,
               'c': (c1, c2) if c1 is not None else None}
        d = self.ext.lookup(self.browser, he, ae, st, self.link_fid(mid))
        if d.get('ft') and not self.ext_conflict(mid, d):
            new = (tuple(d['ft']), tuple(d['ht']) if d.get('ht') else None, tuple(d['c']) if d.get('c') else None)
            if new != (old['ft'], old['ht'], old['c']):
                self.con.execute('UPDATE ext_scores SET src=?, ext_id=?, ft1=?, ft2=?, ht1=?, ht2=?, c1=?, c2=? WHERE match_id=?',
                                 (d.get('src'), d.get('ext_id'), *new[0], *(new[1] or (None, None)),
                                  *(new[2] or (None, None)), mid))
                n = self.reopen_match(mid)
                self.ext_log(mid, d, f'исправлен: был {old["src"]} {old["ext_id"]} {f1}:{f2}, ставок пересчитано {n}')
            self.con.execute('UPDATE ext_scores SET ver=? WHERE match_id=?', (EXT_VER, mid))
        elif self.ext_conflict(mid, old):
            self.con.execute('UPDATE ext_scores SET done=0, ft1=NULL, ft2=NULL, ht1=NULL, ht2=NULL, c1=NULL, c2=NULL,'
                             ' ver=?, tries=40 WHERE match_id=?', (EXT_VER, mid))
            n = self.reopen_match(mid)
            self.ext_log(mid, old, f'снят ({self.ext_conflict(mid, old) or "спорит с лайвом"}), ставок открыто {n}')
        elif not d.get('ft') and self.__dict__.setdefault('ext_rc_try', {}).get(mid, 0) < 2:
            self.ext_rc_try[mid] = self.ext_rc_try.get(mid, 0) + 1     # сайт не ответил / не нашёл — ещё раз через 10 мин
            nxt[mid] = now + 600
            return
        else:
            self.con.execute('UPDATE ext_scores SET ver=? WHERE match_id=?', (EXT_VER, mid))
            if not d.get('ft'):
                self.ext_log(mid, old, 'не подтверждён новым поиском (оставлен — с лайвом конторы не спорит)')
        self.con.commit()
        self.settle_paper()

    def manual_result(self, mid):
        """-92: счёт тайма/угловых, введённый владельцем в окне ставок (последний источник — автоматические главнее)"""
        d = {'hthg': None, 'htag': None, 'hc': None, 'ac': None}
        for part, h, a in self.con.execute('SELECT part, h, a FROM manual_scores WHERE match_id=?', (mid,)):
            if part == 'h1':
                d['hthg'], d['htag'] = h, a
            elif part == 'c':
                d['hc'], d['ac'] = h, a
        return d

    def ext_result(self, mid):
        r = self.con.execute('SELECT ft1, ft2, ht1, ht2, c1, c2 FROM ext_scores WHERE match_id=? AND done=1',
                             (mid,)).fetchone()
        if not r:
            return None
        return {'fthg': r[0], 'ftag': r[1], 'hthg': r[2], 'htag': r[3], 'hc': r[4], 'ac': r[5]}

    def bk_result(self, mid, start_ts):
        """тайм и угловые из лайва конторы; угловые — только если матч видели в лайве до ~90-й минуты
        и голы там совпали с итоговым счётом odds.ru"""
        sc = {p: (a, b, ts) for p, a, b, ts in
              self.con.execute('SELECT part, s1, s2, ts FROM bk_scores WHERE match_id=?', (mid,))}
        res = self.con.execute('SELECT home, away FROM results WHERE match_id=?', (mid,)).fetchone()
        if not res:
            # -82 (владелец 22.11: угловые Чоннам — Ансан «ждём результат», а ставки на голы того же времени уже рассчитаны):
            # итог матча для сверки голов — не только с odds.ru (он бывает с опозданием или не бывает), но и с FotMob/Sofascore
            res = self.con.execute('SELECT ft1, ft2 FROM ext_scores WHERE match_id=? AND done=1 AND ft1 IS NOT NULL',
                                   (mid,)).fetchone()
        d = {'hthg': None, 'htag': None, 'hc': None, 'ac': None}
        if 'h1' in sc and (not res or (sc['h1'][0] <= res[0] and sc['h1'][1] <= res[1])):
            d['hthg'], d['htag'] = sc['h1'][:2]
        # -173 (диагностика 08.12): угловые лайва застывали раньше конца матча — подсобытие «угловые» пропадало из потока
        # около 88-й минуты, а счёт матча шёл дальше (42 матча расходятся с FotMob, у 39 у конторы меньше; «Меньше» выигрывали
        # чаще, чем на деле). Угловые засчитываются, только если их видели не раньше чем за BK_CORNER_TOL до последнего
        # показа счёта матча.
        if res and 'c' in sc and 'ft' in sc and tuple(sc['ft'][:2]) == tuple(res) \
                and sc['c'][2] >= start_ts + 105 * 60 and not self.corners_frozen(mid):
            d['hc'], d['ac'] = sc['c'][:2]
        return d

    def corners_frozen(self, mid):
        """-173/-175: угловые лайва пропали из потока раньше конца матча. Конец матча — когда в счёте впервые появилось
        «ИТОГ» (fin_ts; матч после свистка ещё висит в лайве с «ИТОГ», а подсобытие «угловые» могут закрыть на свистке),
        иначе — последний показ счёта матча. Угловые видели раньше этого более чем на BK_CORNER_TOL — застыли."""
        r = {p: (ts, fin) for p, ts, fin in self.con.execute(
            "SELECT part, ts, fin_ts FROM bk_scores WHERE match_id=? AND part IN ('c', 'ft')", (mid,))}
        if 'c' not in r or 'ft' not in r:
            return False
        end = r['ft'][1] or r['ft'][0]
        return r['c'][0] < end - BK_CORNER_TOL

    def corner_refix(self):
        """-173: один раз — ставки на угловые, рассчитанные по застывшему счёту лайва: если теперь другой источник
        (football-data, FotMob/Sofascore, ручной ввод) даёт другой счёт угловых — матч открыть заново (reopen_match),
        его пересчитают settle_paper и expr_step. Без другого источника — как было (в журнал — сколько таких)."""
        self.con.execute('CREATE TABLE IF NOT EXISTS fixes (name TEXT PRIMARY KEY, ts REAL)')
        if self.con.execute("SELECT 1 FROM fixes WHERE name='corner173'").fetchone():
            return 0
        n = left = 0
        for mid, st, h, a in self.con.execute(
                "SELECT match_id, MIN(start_ts), MAX(res_h), MAX(res_a) FROM paper2 WHERE COALESCE(fam, event) LIKE 'c!_%'"
                " ESCAPE '!' AND status IN ('выигрыш','проигрыш','возврат') AND COALESCE(early, 0) = 0 AND void IS NULL"
                " AND res_h IS NOT NULL GROUP BY match_id").fetchall():
            if not self.corners_frozen(mid):
                continue                                  # счёт угловых лайва не застывал
            new = self.score_for('c_total', mid, st)
            if new and tuple(new) != (h, a):
                self.reopen_corners(mid)                  # -175: только угловые — остальные ставки матча верны
                n += 1
            elif not new:
                left += 1
        self.con.execute("INSERT OR REPLACE INTO fixes VALUES ('corner173', ?)", (time.time(),))
        self.con.commit()
        if n or left:
            log(f'угловые по застывшему лайву: пересчитываются {n} матчей, без другого источника {left}')
        return n

    def direct_values_for(self, f):
        now = time.time()
        with STATE.lock:
            matches = dict(STATE.matches)
            odds_data = {k: dict(v) for k, v in STATE.odds_data.items()}
        new, matched, urgent, cover = {}, 0, [], set()
        # -160 (владелец 03.12: «за всё это время ни одной ставки не нашлось, нормально?»; у Олимпа после смены сайта кандидатов
        # в журнал в 4–6 раз меньше): что контора даёт по сопоставленным матчам — линий тотала/форы на матч, сколько цен есть
        # у Pinnacle на той же линии, сколько с перевесом ≥3% и сколько из них свежие (≤2 мин) → status.cover (в отчёт)
        cv = collections.Counter()
        lines_per = collections.defaultdict(list)
        evs = f.football()
        for ev in evs:
            mid = f.match_to_oddsru(ev, matches)
            if not mid:
                continue
            matched += 1
            cover.add(mid)
            fair = fair_for(mid, odds_data.get(mid, {}))
            if not fair:
                cv['матчей без цены Pinnacle'] += 1
                continue
            jk = f.journal_keys(ev['id']) if hasattr(f, 'journal_keys') else set()
            # -175: цена угловых и 1-го тайма PARI меняется в подсобытии — время изменения берётся и по нему
            ots = max([f.touched.get(ev['id'], f.last_full) or 0] +
                      [f.touched.get(cid, 0) or 0 for cid, _p in (getattr(f, 'kids', {}) or {}).get(ev['id'], [])]) or None
            oo = f.odds_of(ev['id'])
            cv['матчей с ценой Pinnacle'] += 1
            for fam in ('total', 'ah', 'c_total', 'c_tt1', 'c_tt2'):
                lines_per[fam].append(sum(1 for kk in oo if kk[0] == fam))
            age = now - (f.touched.get(ev['id'], f.last_full) or now)
            for key, bo in oo.items():
                part = 'угловые' if key[0].startswith('c') else '1-й тайм' if key[0].startswith('h1') else 'матч'
                cv[part + ': рынков у конторы'] += 1
                if key not in fair:
                    continue
                cv[part + ': есть у Pinnacle'] += 1
                for i, odd in enumerate(bo):
                    r0 = true_ev(fair, key[0], key[1], i, odd) if len(bo) == len(fair[key][0]) else None
                    if r0 and r0[0] >= 0.03:
                        cv[part + ': перевес ≥3%'] += 1
                        if age <= OLIMP_MAX_AGE:
                            cv[part + ': перевес ≥3%, цена ≤2 мин'] += 1
                p, po, pts = fair[key]
                if len(bo) != len(p):
                    continue
                names = outcome_names(key[0], key[1])
                market_name = market_label(key[0])
                for i, odd in enumerate(bo):
                    r = true_ev(fair, key[0], key[1], i, odd)
                    if r is None:                  # у Pinnacle нет соседних линий — возврат не оценить, пропуск
                        continue
                    ev_, p_win, p_push = r
                    if ev_ <= 0 or p_win <= 0:
                        continue
                    outcome = names[i]
                    k = ('direct', f.name, mid, market_name, outcome)
                    new[k] = {'bookmaker': f.name, 'match_id': mid, 'market': key[0], 'line': key[1],
                              'market_name': market_name,
                              'outcome': outcome, 'odds': odd, 'fair': round((1 - p_push) / p_win, 3),
                              'p_win': p_win, 'p_push': p_push, 'pin_odds': po[i],
                              'ev': ev_, 'source': 'сайт', 'pin_ts': pts, 'odds_ts': ots,
                              'bk_url': f.event_url(ev),
                              'bk_title': f"{ev.get('team1', '')} — {ev.get('team2', '')}" if ev.get('team1') else None,
                              'mo': (f.match_odds(ev) if hasattr(f, 'match_odds') else
                                     [(f.factors.get(ev['id'], {}).get(c) or {}).get('v') for c in F_MATCH_ODDS])}
                    if key[0] in jk:
                        new[k]['jo'] = True        # -152: только журнал CLV (чьи это команды — не проверено)
                    if ev_ >= 0.03 and hasattr(f, 'hurry'):
                        f.hurry(ev['id'], corners=key[0].startswith('c'))
                    if ev_ >= 0.03 and (now - pts > 60 or new[k]['odds_ts'] > pts + 5):
                        urgent.append(mid)         # -172: и когда контора сменила цену после опроса Pinnacle
        with STATE.lock:
            for k in [k for k in STATE.direct_values if k[1] == f.name and k not in new]:
                STATE.direct_values.pop(k)
            for k, v in new.items():
                old = STATE.direct_values.get(k)
                v['first_seen'] = old['first_seen'] if old else now
                v['updated'] = f.last_ok or now        # цена подтверждена последним опросом сайта
                STATE.direct_values[k] = v
            for mid in urgent:                     # цену Pinnacle по таким матчам обновить первой очередью
                if mid in self.pin.fair_league:
                    continue
                mm = STATE.matches.get(mid)
                if mm:
                    mm['last_update'] = 0
            STATE.direct_cover[f.name] = cover
            cvd = dict(cv)
            cvd['линий на матч (среднее)'] = {fam: round(sum(v) / len(v), 2) for fam, v in lines_per.items() if v}
            cvd['ts'] = now_str()
            STATE.status.setdefault('cover', {})[f.name] = cvd
            STATE.status['feeds'][f.name] = {'last_ok': f.last_ok, 'events': len(evs), 'matched': matched,
                                             'host': f.host, 'error': '', 'fails': 0}
        for mid in set(urgent):
            self.pin.hurry(mid)

    def match_url(self, mid, market):
        return (f'/next-api/coefficients/rates/ru/?sport=football&matchId={mid}'
                f'&metricId=full_time&periodId=full_time&marketId={market}&source=default')

    def pick_batch(self, k):
        now = time.time()
        with STATE.lock:
            scored = []
            for m in STATE.matches.values():
                if m.get('id', 0) < 0:                      # -179: матча нет на odds.ru — его цены там не спрашиваем
                    continue
                last = m.get('last_update') or 0
                scored.append(((now - last) / self.interval_for(m, now), m))
        scored.sort(key=lambda x: -x[0])
        return [m for over, m in scored[:k] if over >= 1]

    def update_batch(self, ms):
        urls = [self.match_url(m['id'], mk) for m in ms for mk in self.cfg['markets']]
        res = self.get_many(urls)
        by_url = dict(zip(urls, res))
        busy = [u for u in urls if by_url[u].get('status') in BUSY_STATUSES]
        if busy:                                    # один повтор через пару секунд, уже без толпы запросов
            self.busy_log += [time.time()] * len(busy)
            time.sleep(2)
            for u, r in zip(busy, self.get_many(busy)):
                by_url[u] = r
        errors = 0
        last_err = ''
        now = time.time()
        for m in ms:
            datas = {}
            rejected = False
            for mk in self.cfg['markets']:
                u = self.match_url(m['id'], mk)
                if by_url[u].get('status') == 404:       # матча на odds.ru уже нет (перенесён, начался) — не ошибка
                    continue
                if by_url[u].get('status') == 400 and '"error"' in str(by_url[u].get('text'))[:200]:
                    # -150 (отчёт 01.12 19:55: 10 раз «все запросы пакета не удались» — odds.ru отвечает 400 «TEAM_TO_SCORE
                    # требует известную команду» на один и тот же матч 3515272): odds.ru не отдаёт этот матч — не ошибка
                    # пакета; матч — в обычную очередь, а не повтор через 15 с
                    rejected = True
                    self.rejected[m['id']] = str(by_url[u].get('text'))[:200]
                    continue
                try:
                    datas[mk] = self.parse_api(by_url[u], u)
                except Exception as e:
                    errors += 1
                    last_err = str(e).splitlines()[0][:200]
            self.apply_match(m, datas)
            if not datas and not rejected:          # ничего не получили — вернуть матч в очередь через ~15 с
                with STATE.lock:
                    mm = STATE.matches.get(m['id'])
                    if mm:
                        mm['last_update'] = now - self.interval_for(mm, now) + 15
        self.con.commit()
        still_busy = sum(1 for u in busy if by_url[u].get('status') in BUSY_STATUSES)
        if still_busy:
            self.batch_cur = max(2, self.batch_cur // 2)
            self.extra_pause = min(5.0, self.extra_pause + 1.0)
            self.ok_streak = 0
        elif not errors:
            self.ok_streak += 1
            if self.ok_streak >= 10:
                self.ok_streak = 0
                self.batch_cur = min(self.cfg['batch_matches'], self.batch_cur + 1)
                self.extra_pause = max(0.0, self.extra_pause - 0.5)
        self.busy_log = [t for t in self.busy_log if now - t < 600]
        if errors:
            # -149: образец неудачных ответов — в отчёт (01.12 «все запросы пакета не удались» без причины)
            bad = [(u, by_url[u]) for u in urls if by_url[u].get('status') != 200][:3]
            STATE.status['batch_diag'] = {'ts': now_str(), 'errors': errors, 'total': len(urls), 'last_err': last_err,
                                          'samples': [{'url': u[:160], 'status': r.get('status'),
                                                       'head': str(r.get('text'))[:200]} for u, r in bad]}
            self.batch_last_err = last_err
            add_error(f'{errors} из {len(urls)} запросов не удались (после повтора): {last_err}', 'odds.ru пакет')
        else:
            clear_error('odds.ru пакет')
        return errors, len(urls)

    def apply_match(self, m, datas):
        mid = m['id']
        new_vals = {}
        any_pin = False
        marg = []
        fair_ext = fair_for(mid, {}) or None
        for market, data in datas.items():
            vals, pin_rows = values_from_rates(data, fair_ext=fair_ext, market=market)
            pin_rows = pin_rows or (1 if fair_ext else 0)
            marg += [(bk, market, mg) for bk, mg in margins_from_rates(data)]
            if pin_rows:
                any_pin = True
                compact = []
                for r in (data.get('rates') or []):
                    if not isinstance(r, dict):
                        continue
                    pin = next((b for b in (r.get('bookmakers') or []) if isinstance(b, dict) and b.get('id') == PINNACLE_ID), None)
                    if pin:
                        compact.append([[(o or {}).get('name') for o in (r.get('outcomes') or [])],
                                        [o.get('value') for o in sorted(pin.get('odds') or [], key=lambda x: x.get('outcome', 0))]])
                if compact:
                    self.con.execute('INSERT INTO pin VALUES (?,?,?,?)',
                                     (time.time(), mid, market, json.dumps(compact, ensure_ascii=False)))
            for v in vals:
                if v['ev'] <= 0:
                    continue
                key = (mid, market, v['outcome'], v['bookmaker'])
                v.update(match_id=mid, market=market, market_name=MARKET_NAMES.get(market, market),
                         mine=v['bookmaker'] in MY_BOOKMAKERS)
                new_vals[key] = v
        now = time.time()
        with STATE.lock:
            for k in [k for k in STATE.values if k[0] == mid and k[1] in datas and k not in new_vals]:
                STATE.values.pop(k)
            for k, v in new_vals.items():
                old = STATE.values.get(k)
                v['first_seen'] = old['first_seen'] if old else now
                v['updated'] = now
                STATE.values[k] = v
            od = STATE.odds_data.setdefault(mid, {})
            for market, data in datas.items():
                od[market] = (data, now)
            for bk, market, mg in marg:
                acc = STATE.margins.setdefault((bk, market), [0.0, 0])
                acc[0] += mg
                acc[1] += 1
            mm = STATE.matches.get(mid)
            if mm:
                mm['last_update'] = now
                mm['no_pin'] = 0 if any_pin else mm.get('no_pin', 0) + 1
        cur = self.con.cursor()
        for k, v in new_vals.items():
            cur.execute('INSERT INTO value_seen VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(match_id,market,outcome,bookmaker)'
                        ' DO UPDATE SET last_seen=excluded.last_seen,'
                        ' odds_at_best=CASE WHEN excluded.best_ev>best_ev THEN excluded.odds_at_best ELSE odds_at_best END,'
                        ' fair_at_best=CASE WHEN excluded.best_ev>best_ev THEN excluded.fair_at_best ELSE fair_at_best END,'
                        ' best_ev=MAX(best_ev, excluded.best_ev)',
                        (k[0], k[1], k[2], k[3], now, now, v['ev'], v['odds'], v['fair']))

    # --- разведка сайтов контор (по кнопке)
    def run_razvedka(self):
        stamp = datetime.datetime.now().strftime('%Y%m%d_%H%M')
        out = HERE / f'razvedka_kontor_{stamp}'
        out.mkdir(exist_ok=True)
        lines, reqs, saved, wss = [], [], [], []

        def note(msg):
            lines.append(f'{now_str()} {msg}')
            log('разведка: ' + msg)

        def set_status(t):
            with STATE.lock:
                STATE.status['razvedka'] = t

        browser = None
        try:
            for channel in ('chrome', 'msedge', None):
                try:
                    kw = {'headless': False}
                    if channel:
                        kw['channel'] = channel
                    browser = self.pw.chromium.launch(**kw)
                    break
                except Exception as e:
                    note(f'браузер {channel} не запустился: {str(e).splitlines()[0]}')
            for tag, name, url in RAZVEDKA_SITES:
                set_status(f'смотрю {name}… (окно браузера откроется само, не трогайте)')
                page = browser.new_page(viewport={'width': 1400, 'height': 900}, locale='ru-RU')

                def on_resp(r, tag=tag):
                    try:
                        rt = r.request.resource_type
                        ct = r.headers.get('content-type', '')
                        reqs.append({'site': tag, 'url': r.url, 'status': r.status, 'type': rt, 'ct': ct,
                                     'time': datetime.datetime.now().strftime('%H:%M:%S')})
                        if (rt in ('xhr', 'fetch') or 'json' in ct) and len(saved) < 900:
                            body = r.body()
                            if len(body) <= 8_000_000:
                                fn = f'{tag}_net_{len(saved) + 1:03d}.txt'
                                (out / fn).write_bytes(r.url.encode('utf-8') + b'\n\n' + body)
                                saved.append(fn)
                    except Exception:
                        pass

                def on_ws(ws, tag=tag):
                    entry = {'site': tag, 'url': ws.url, 'frames': []}
                    wss.append(entry)

                    def fr(payload, d):
                        if len(entry['frames']) < 400:
                            t = payload if isinstance(payload, str) else payload[:3000].hex()
                            entry['frames'].append({'dir': d, 'time': datetime.datetime.now().strftime('%H:%M:%S'),
                                                    'data': t[:30000]})
                    ws.on('framereceived', lambda p: fr(p, 'in'))
                    ws.on('framesent', lambda p: fr(p, 'out'))

                page.on('response', on_resp)
                page.on('websocket', on_ws)
                try:
                    page.goto(url, wait_until='domcontentloaded', timeout=90000)
                    page.wait_for_timeout(8000)
                    try:
                        page.get_by_text('Футбол', exact=False).first.click(timeout=6000)
                        note(f'{name}: нажал «Футбол», адрес {page.url}')
                    except Exception:
                        note(f'{name}: кнопку «Футбол» не нашёл, адрес {page.url}')
                    page.wait_for_timeout(10000)
                    for _ in range(6):
                        page.mouse.wheel(0, 1500)
                        page.wait_for_timeout(700)
                    (out / f'{tag}.html').write_text(page.content(), encoding='utf-8')
                    page.screenshot(path=str(out / f'{tag}.png'))
                    set_status(f'{name}: слушаю обновления коэффициентов 40 с…')
                    page.wait_for_timeout(40000)
                    page.screenshot(path=str(out / f'{tag}_after40s.png'))
                    note(f'{name}: готово, адрес {page.url}')
                except Exception as e:
                    note(f'{name}: ошибка {str(e).splitlines()[0][:200]}')
                page.close()
        finally:
            try:
                if browser:
                    browser.close()
            except Exception:
                pass
            (out / 'log.txt').write_text('\n'.join(lines), encoding='utf-8')
            (out / 'requests.json').write_text(json.dumps(reqs, ensure_ascii=False, indent=1), encoding='utf-8')
            (out / 'websockets.json').write_text(json.dumps(wss, ensure_ascii=False, indent=1), encoding='utf-8')
            z = HERE / f'razvedka_kontor_{stamp}.zip'
            with zipfile.ZipFile(z, 'w', zipfile.ZIP_DEFLATED) as zf:
                for f in out.iterdir():
                    zf.write(f, f.name)
            set_status(f'готово — пришлите в чат файл {z.name} (папка Stavki)')
            try:
                subprocess.Popen(['explorer', '/select,', str(z)])
            except Exception:
                pass

    def run(self):
        self.start_browser()
        fails = 0
        t_cycle, n_cycle = time.time(), 0
        while True:
            STATE.loop_beat = time.time()                    # -167: сторож зависания (HangGuard) смотрит на это время
            if STATE.restart_requested:
                # -91 (владелец 22.11: «после обновления то, что уже было найдено, не обнулялось… если обновляю визуал»):
                # поменялось только окно — подменяем без перезапуска, цены и контора остаются как были
                hot = False
                try:
                    hot = hot_update()
                except Exception as e:
                    log('обновление без перезапуска не вышло: ' + str(e).splitlines()[0][:150])
                if hot:
                    with STATE.lock:
                        STATE.restart_requested = False
                        STATE.status['restarting'] = False
                else:
                    self.shutdown_for_update()
            with STATE.lock:
                mq, STATE.manual_q = STATE.manual_q, []
            for mid_, part_, h_, a_ in mq:
                self.con.execute('INSERT OR REPLACE INTO manual_scores (match_id, part, h, a, ts) VALUES (?,?,?,?,?)',
                                 (mid_, part_, h_, a_, time.time()))
                self.con.commit()
                log(f'матч {mid_} отмечен как несостоявшийся — ставки на него возвращаются' if part_ == 'x'
                    else f'введён вручную счёт ({part_}) матча {mid_}: {h_}:{a_}')
                self.settle_paper()
                self.con.commit()
            if STATE.razvedka_requested:
                STATE.razvedka_requested = False
                try:
                    STATE.loop_beat = time.time() + 3600      # -167: разведка контор долгая — сторож её не считает зависанием
                    self.run_razvedka()
                except Exception as e:
                    add_error('разведка: ' + str(e).splitlines()[0][:150])
                    with STATE.lock:
                        STATE.status['razvedka'] = 'готово с ошибкой — пришлите снимок окна'
            try:
                if time.time() - self.last_events > self.cfg['refresh_events_sec']:
                    self.refresh_events()
                    self.ever_ok = True
                self.poll_feeds()
                self.record_paper()
                try:
                    self.expr_step()
                except Exception as e:
                    add_error('бумажные экспрессы: ' + str(e).splitlines()[0][:120], 'expr')
                try:
                    self.olimp_expr_step()
                except Exception as e:
                    add_error('экспрессы Олимпа: ' + str(e).splitlines()[0][:120], 'oexpr')
                try:
                    self.ext_step()
                    self.ext_recheck()
                    self.sofa_link_step()
                    self.fotmob_live_step()
                    try:
                        if getattr(self, 'bb', None) is None:
                            self.bb = BasketMeasure(self.con)
                            self.hk = HockeyMeasure(self.con)
                        fb = next((x for x in self.feeds if x.name == 'Фонбет'), None) or \
                            next((x for x in self.feeds if x.name == 'PARI'), None)     # -153: Фонбета нет — та же линия PARI
                        pn = self.pin if getattr(self.pin, 'headers', None) else None
                        for sm in (self.bb, self.hk):
                            try:
                                sm.step(fb, pn)
                            except Exception as e:
                                sm.err = 'шаг: ' + str(e).splitlines()[0][:150]
                    except Exception as e:
                        add_error('замер баскетбола/хоккея: ' + str(e).splitlines()[0][:120], 'замер')
                    try:
                        if getattr(self, 'watch', None) is None:
                            self.watch = Watchdog(TG, self.con)
                        self.watch.step()
                    except Exception as e:
                        add_error('сообщения о работе (Telegram): ' + str(e).splitlines()[0][:120], 'watch')
                    # -83: разведка контор — по одной за раз (иначе цикл стоит минутами): первая через 5 мин после запуска,
                    # дальше раз в 3 мин; весь круг — раз в 12 ч; не пустившие больше не пробуются
                    if getattr(self, 'nbk_queue', None) is None:
                        self.nbk_queue, self.nbk_ts, self.nbk_round = list(NEW_BK_SITES), time.time() - 180 + 300, time.time()
                        self.new_bk = {'made': None, 'sites': []}
                    if not self.nbk_queue and time.time() - self.nbk_round > 12 * 3600:
                        shut = {x['bk'] for x in self.new_bk['sites'] if 'не пускает' in x.get('verdict', '')}
                        self.nbk_queue, self.nbk_round = [x for x in NEW_BK_SITES if x[0] not in shut], time.time()
                    if self.nbk_queue and time.time() - self.nbk_ts > 180 and self.browser is not None:
                        self.nbk_ts = time.time()
                        site = self.nbk_queue.pop(0)
                        try:
                            r = new_bk_recon(self.browser, wait_ms=25000, sites=[site])['sites']
                        except Exception as e:
                            r = [{'bk': site[0], 'home': site[1], 'error': str(e).splitlines()[0][:200], 'verdict': 'ошибка разведки'}]
                        self.new_bk['sites'] = [x for x in self.new_bk['sites'] if x['bk'] != site[0]] + r
                        self.new_bk['made'] = now_str()
                        with STATE.lock:
                            STATE.status['nbk'] = [[x['bk'], x.get('verdict', '')] for x in self.new_bk['sites']]
                    # -85 (пункт 3, Совет: «правила угловых не сверены»): правила контор прочитать один раз — через 15 мин
                    # после запуска, по одной странице раз в 3 мин (сайты Фонбета/PARI/Винлайна программу пускают)
                    if getattr(self, 'rules_q', None) is None:
                        self.rules_q, self.rules_ts, self.rules = list(RULES_PAGES), time.time() + 720, []
                    if self.rules_q and time.time() - self.rules_ts > 180 and self.browser is not None:
                        self.rules_ts = time.time()
                        self.rules.append(rules_recon(self.browser, *self.rules_q.pop(0)))
                    # -86: страницы матчей у открывшихся контор — через 6 мин после запуска, по одной раз в 3 мин
                    if getattr(self, 'evr_q', None) is None:
                        self.evr_q, self.evr_ts, self.evr = list(EVENT_RECON_SITES), time.time() + 180 - 90, []
                    if self.evr_q and time.time() - self.evr_ts > 180 and self.browser is not None:
                        self.evr_ts = time.time()
                        self.evr.append(bk_event_recon(self.browser, *self.evr_q.pop(0)))
                    # -89: разведка запросов Олимпа — через 4 мин после запуска, раз в 6 ч
                    if not hasattr(self, 'olr_ts'):           # -90: первый раз — через 4 мин после запуска (в -89 условие
                        self.olr_ts = time.time() - 6 * 3600 + 240   # пересчитывалось каждый круг и не срабатывало никогда)
                    if OLIMP_RECON and time.time() - self.olr_ts > 6 * 3600 and self.browser is not None:
                        self.olr_ts = time.time()
                        try:
                            self.olimp = olimp_recon(self.browser)
                        except Exception as e:
                            self.olimp = {'error': str(e).splitlines()[0][:200]}
                    # -127: разведка источника виджета «Статистика» PARI. Владелец 24.11: «пусть раз в минуту… чтобы
                    # обновлялась чуть ли не онлайн». Разведка открывает целую страницу и держит цикл программы ~20 с, поэтому
                    # раз в минуту она остановила бы цены на треть времени. Пока источник не найден — раз в 5 мин, каждый раз
                    # другой матч; нашёлся (угловые в тексте виджета) — раз в 3 ч. «Онлайн» будет чтение найденного
                    # источника по всем матчам сразу, как поток PARI (следующая версия).
                    # -128: отчёт 25.11 22:03 — 5 заходов на страницы матчей PARI: вкладки «Статистика» на странице нет
                    # (есть «Популярное / Матч / Показатели команд»), угловые — в табло матча (events/event → liveEventInfos),
                    # их теперь читает save_scores/corner_detail раз в 15 с. Разведка страницы держит цикл ~20 с, поэтому —
                    # только для идущего матча с нашей ставкой на угловые, у которого угловых нет нигде (ни в потоке, ни на
                    # табло матча), не чаще раза в 30 мин: что сайт показывает на странице такого матча.
                    # -129: отчёт 26.11 00:58 — Харрогейт — Киддерминстер (Национальная лига): табло матча спрошено 23 раза за
                    # матч — пустое (ни угловых, ни таймов), на странице матча угловых нет совсем; у Сток — Миллуолл на табло
                    # только «желтые карты». Страница ничего не добавляет к табло — разведка выключена (BK_PAGE_RECON).
                    tgt = self.corner_recon_target() if BK_PAGE_RECON else None
                    if tgt and time.time() - getattr(self, 'bksr_ts', 0) > 1800 and self.browser is not None:
                        try:
                            r = bk_stats_recon(self.browser, self.con, wait_ms=8000, target=tgt)
                            if r is not None:                 # нашёлся идущий матч
                                self.bk_stats = r
                                self.bk_stats_hist = (getattr(self, 'bk_stats_hist', []) + [r])[-5:]
                                # сайт показал проверку «вы не робот» — больше не ходим (обход защиты не делаем)
                                self.bksr_ts = time.time() + (10 ** 9 if r.get('blocked') else 0)
                            else:
                                self.bksr_ts = time.time() - 1800 + 120      # матч не нашёлся — проверить через 2 мин
                        except Exception as e:
                            self.bk_stats = {'error': str(e).splitlines()[0][:200]}
                            self.bksr_ts = time.time()
                    wl = next((x for x in self.feeds if x.name == 'Винлайн'), None)
                    if WL_EVENT_RECON and wl is not None and wl.page is not None and wl.line.pm_events:
                        if getattr(self, 'wlr_ts', None) is None:
                            self.wlr_ts = time.time() - 6 * 3600 + 600     # первая разведка — через 10 мин, потом раз в 6 ч
                        if time.time() - self.wlr_ts > 6 * 3600:
                            self.wlr_ts = time.time()
                            try:
                                self.wl_recon = winline_event_recon(self.browser, wl)
                            except Exception as e:
                                self.wl_recon = {'error': str(e).splitlines()[0][:200]}
                    try:
                        self.gc_step()                      # -160
                    except Exception as e:
                        log('уборка памяти вкладок: ' + str(e).splitlines()[0][:120])
                    try:
                        self.renav_step()                   # -161
                    except Exception as e:
                        log('заход вкладок заново: ' + str(e).splitlines()[0][:120])
                    try:
                        self.load_step()
                    except Exception as e:
                        log('нагрузка вкладок: ' + str(e).splitlines()[0][:120])
                    try:
                        self.universe_step()                # -176
                    except Exception as e:
                        log('замер матчей суток: ' + str(e).splitlines()[0][:120])
                    try:
                        self.en_names_step()                # -178
                    except Exception as e:
                        log('английские названия контор: ' + str(e).splitlines()[0][:120])
                    try:
                        self.synth_step()                   # -179
                    except Exception as e:
                        log('матчи не из списка odds.ru: ' + str(e).splitlines()[0][:120])
                    if getattr(self, 'recon_ts', None) is None:
                        self.recon_ts = time.time() - 1500          # первая разведка видов спорта — через 5 мин после запуска
                    if time.time() - self.recon_ts > 1800:
                        self.recon_ts = time.time()
                        self.recon_data = dict(sports_recon(self), made=now_str())
                except Exception as e:
                    add_error('статистика матчей (Sofascore/FotMob): ' + str(e).splitlines()[0][:120], 'ext')
                else:
                    clear_error('ext')
                ms = self.pick_batch(self.batch_cur)
                if not ms:
                    time.sleep(1)
                    continue
                try:
                    errs, total = self.update_batch(ms)
                except Exception:
                    with STATE.lock:
                        for m in ms:
                            mm = STATE.matches.get(m['id'])
                            if mm:
                                mm['last_update'] = time.time()   # не застревать на одних и тех же матчах
                    raise
                if errs == total:
                    raise RuntimeError('odds.ru: все запросы пакета не удались — ' + getattr(self, 'batch_last_err', ''))
                self.ever_ok = True
                n_cycle += len(ms)
                time.sleep(self.cfg['pause_between_requests'] + self.extra_pause)
                if time.time() - t_cycle > 60:
                    with STATE.lock:
                        STATE.status['cycle_info'] = (f'обновлено матчей за минуту: {n_cycle} · пакет {self.batch_cur}'
                                                      f' · «сервер занят» за 10 мин: {len(self.busy_log)}')
                        STATE.status['last_ok'] = now_str()
                    t_cycle, n_cycle = time.time(), 0
                fails = 0
                clear_error('цикл')
            except Exception as e:
                fails += 1
                add_error(str(e).splitlines()[0][:200], 'цикл')
                with STATE.lock:                    # -137: где именно упал цикл — в отчёт (последние 10)
                    le = STATE.status.setdefault('loop_errs', [])
                    le.append({'ts': now_str(), 'err': str(e)[:200], 'where': traceback.format_exc()[-1500:]})
                    del le[:-10]
                if getattr(self, 'parked', False) and fails >= 2:     # -153: odds.ru с облегчённой вкладки не отвечает
                    unpark(self, 'odds.ru', str(e).splitlines()[0][:100])
                if fails >= 3:                      # подряд — значит, беда не в одном матче
                    time.sleep(min(60, 5 * (fails - 2)))
                if fails >= 3 and not self.ever_ok and self.cfg['headless']:
                    log('в фоновом режиме сайт не отвечает — открываю браузер в обычном окне')
                    self.cfg['headless'] = False
                    fails = 5
                if fails % 5 == 0:
                    log('перезапускаю браузер')
                    try:
                        self.restart_browser()
                    except Exception as e2:
                        add_error('перезапуск браузера: ' + str(e2).splitlines()[0][:150])


def paper_kind_name(fam):
    pre, base = split_fam(fam or '')
    return {'1x2': 'Исход', 'ah': 'Фора', 'total': 'Тотал' if pre == 'c_' else 'Тотал голов',
            'tt1': 'Инд. тотал хозяев', 'tt2': 'Инд. тотал гостей'}.get(base, market_label(fam or '—'))


def hold_stats(con, kind):
    """-130: сколько цен Олимпа продержались (не хуже исходной) через 60/90/120 с; -1 (не обновлялась) не считается"""
    out = {}
    for col in ('o60', 'o90', 'o120'):
        r = con.execute(f'SELECT SUM({col} >= odds0 - 1e-9), SUM({col} >= 0) FROM leg_check WHERE kind=? AND {col} IS NOT NULL'
                        f' AND {col} >= 0', (kind,)).fetchone()
        out[col] = {'ok': r[0] or 0, 'n': r[1] or 0}
    return out


# -145 (владелец 28.11: «графики добавить в программу… 2 графика по одному способу в 1, 2 полоски разными цветами»; «графики
# только для способов, которые я вижу в программе», испытываемые — в чат, razrabotka/grafiki.py): по каждому способу — рассчитанные ставки по порядку
# расчёта (по 100 ₽, как таблица окна): итог и после налога 13% с каждого выигрыша. Сначала видимые вкладки, потом проверочные.
# -146 (владелец 28.11: «все способы в одном понятном стиле назвать»): «вид · где (конторы/рынки) · условие отбора».
# Это же — названия вкладок окна (JS VTABS) и графиков в чате (razrabotka/grafiki.py).
CHART_TITLES = {
    'У': 'Одиночные · Олимп · налоговый порог', 'Ф': 'Одиночные · PARI и Винлайн · налоговый порог',
    'ЭБ': 'Экспресс 2 ноги · Олимп · перевес от 8%', 'ЭА': 'Экспресс 3 ноги · Олимп · перевес от 5%',
    'П': 'Одиночные · угловые + аутсайдер · сразу', 'Р': 'Одиночные · угловые + аутсайдер · за 5–15 мин',
    'С': 'Одиночные · угловые + аутсайдер 1-го тайма · сразу', 'Т': 'Одиночные · угловые + аутсайдер 1-го тайма · за 5–15 мин',
    'Б': 'Одиночные · все рынки · перевес от 5%', 'А': 'Одиночные · все рынки · перевес от 5%, выбор по перевесу',
    'В': 'Одиночные · все рынки · перевес от 3% и шанс от 55%', 'Г': 'Одиночные · все рынки · перевес от 8%',
    'Д': 'Одиночные · угловые · перевес от 3%', 'Е': 'Одиночные · все рынки · перевес от 5% и шанс от 45%',
    'Ж': 'Одиночные · все рынки · надёжность от 0.05', 'З': 'Одиночные · все рынки · надёжность от 0.08',
    'И': 'Одиночные · Олимп · перевес от 8%', 'К': 'Одиночные · все рынки · только аутсайдеры',
    'Л': 'Одиночные · все рынки · за 5–15 мин', 'Н': 'Одиночные · все рынки · одна ставка на матч',
    'X4': 'Экспресс 4 ноги · PARI и Олимп · «меньше» угловых команд',
    'X5': 'Экспресс 5 ног · PARI и Олимп · «меньше» угловых команд',
    'ЭП': 'Экспресс 2 ноги · PARI · перевес от 8%', 'ЭВ': 'Экспресс 2 ноги · Винлайн · перевес от 8%',
    'ЭА0': 'Экспресс 3 ноги · Олимп · перевес от 5%, без ничьих и «меньше» голов',
    'ЭБ0': 'Экспресс 2 ноги · Олимп · перевес от 8%, без ничьих и «меньше» голов',
    'Б1': 'Одиночные · все рынки · перевес от 5%, свежая цена Pinnacle', 'У1': 'Одиночные · Олимп · налоговый порог, свежая цена Pinnacle',
    'Ф1': 'Одиночные · PARI и Винлайн · налоговый порог, свежая цена Pinnacle',
    'ЭА1': 'Экспресс 3 ноги · Олимп · перевес от 5%, свежая цена Pinnacle',
    'ЭБ1': 'Экспресс 2 ноги · Олимп · перевес от 8%, свежая цена Pinnacle',
    'X6': 'Экспресс 6 ног · PARI и Олимп · «меньше» угловых команд',
    'Ц': 'Одиночные · угловые PARI и Олимп · налоговый порог',
}
CHART_VISIBLE = ('У', 'ЭБ', 'ЭА')


def charts_data(con, stake_rub):
    """-145: ряды для графиков окна: [{code, title, desc, visible, n, w, l, p, open, tot, tax, clv, clv_n, s: [[итог w/l/p, ₽, подпись]]}]"""
    descs = {c: d for c, d, _f, _k in STRATEGIES}
    descs.update({k: f'экспресс Олимпа из {n} ног, каждая с перевесом от {round(t * 100)}%, цена не старше 15 с'
                  for k, n, t in OLIMP_EXPR})
    descs.update({k: f'экспресс {bk} из {n} ног, каждая с перевесом от {round(t * 100)}% (испытание с 28.11)' for k, n, t, bk in TEST_EXPR})
    descs.update({k: f'как «{k[:2]}» (Олимп, {n} ноги, перевес ноги от {round(t * 100)}%), но без ног «ничья» и «Меньше» тотала голов'
                  f' (испытание с 06.12)' for k, n, t, _b in TEST_EXPR if k in NO_LOW_EXPR})
    descs.update({f'X{n}': f'экспресс из {n} ног «Меньше» инд. тоталов угловых, перевес ноги от 3% (замер с 22.11)' for n in (4, 5, 6)})
    descs.update({   # для окна — понятным языком, без служебных пометок
        'П': 'угловые при любом шансе + МАТЧ и 1-й тайм только на аутсайдера (шанс до 50%); перевес от 5%, кф до 4; ставка — как только появилась',
        'Р': 'то же, что «Как появилась», но ставка за 5–15 мин до начала матча',
        'У': 'только Олимп: перевес не меньше 15%·(1 − шанс) + 4 п.п. и не меньше 5%; цена не старше 15 с; кф до 4',
        'Ф': 'PARI и Винлайн: тот же налоговый порог (перевес не меньше 15%·(1 − шанс) + 4 п.п. и не меньше 5%); кф до 4'})
    out = []

    def item(code, rows, opened, clv):
        tot = tax = 0
        ser = []
        for st, rub, lab in rows:
            tot += rub
            tax += rub * (1 - NDFL_RATE) if rub > 0 else rub
            ser.append([{'выигрыш': 'w', 'проигрыш': 'l'}.get(st, 'p'), rub, lab])
        return {'code': code, 'title': CHART_TITLES.get(code, code), 'desc': descs.get(code, ''), 'visible': code in CHART_VISIBLE,
                'n': len(ser), 'w': sum(1 for x in ser if x[0] == 'w'), 'l': sum(1 for x in ser if x[0] == 'l'),
                'p': sum(1 for x in ser if x[0] == 'p'), 'open': opened, 'tot': round(tot), 'tax': round(tax),
                'clv': round(100 * sum(clv) / len(clv), 1) if clv else None, 'clv_n': len(clv), 's': ser}

    codes = [c for c, _d, _f, _k in STRATEGIES]
    for code in codes:
        rows, clv, opened = [], [], 0
        for st, prof, title, oc, c in con.execute(
                "SELECT status, profit, title, outcome, clv FROM paper2 WHERE strategy=? AND src='сайт' AND status != 'нет данных'"
                " ORDER BY CASE WHEN status='open' THEN 1 ELSE 0 END, settled, id", (code,)):
            if c is not None:
                clv.append(c)
            if st == 'open':
                opened += 1
                continue
            rows.append((st, round((prof or 0) * stake_rub), f'{title or ""} · {oc or ""}'))
        out.append(item(code, rows, opened, clv))
    for key, size in [(k, None) for k, _n, _t in OLIMP_EXPR] + [(k, None) for k, _n, _t, _b in TEST_EXPR] + [(f'X{n}', n) for n in (4, 5, 6)]:
        q = ("SELECT status, mult, odds, legs FROM expr WHERE kind=? ORDER BY settled, id", (key,)) if size is None else \
            ("SELECT status, mult, odds, legs FROM expr WHERE kind IS NULL AND size=? ORDER BY settled, id", (size,))
        rows, clv, opened = [], [], 0
        for st, mult, odds, legs_s in con.execute(*q):
            try:
                legs = json.loads(legs_s or '[]')
            except Exception:
                legs = []
            clv += [l['clv'] for l in legs if l.get('clv') is not None]
            if st == 'open':
                opened += 1
                continue
            if st not in ('выигрыш', 'проигрыш', 'возврат') or mult is None:
                continue
            rows.append((st, round((mult - 1) * stake_rub),
                         f"экспресс кф {odds}: " + '; '.join(str(l.get('title', '')) for l in legs)[:160]))
        out.append(item(key, rows, opened, clv))
    order = {c: i for i, c in enumerate(CHART_VISIBLE)}
    out.sort(key=lambda x: (0, order[x['code']]) if x['visible'] else (1, -x['n']))
    return out


CHARTS_CACHE = {'ts': 0.0, 'v': None}


def fm_void_note(st):
    """-144: FotMob пишет, что матч не играется по расписанию: 'перенесён' / 'отменён' / 'прерван' или ''. Формат статуса
    FotMob для таких матчей НЕ сверен по записям (есть только 'fulltime_short' -111) — смотрим и признак cancelled, и слова
    в reason (shortKey/longKey/long); образцы пишутся в отчёт (fml_stat.not_started). Только подсказка в окне — сами ставки
    возвращает владелец кнопкой «Матч не состоялся»."""
    r = st.get('reason') or {}
    words = ' '.join(str(r.get(k) or '') for k in ('shortKey', 'longKey', 'long', 'short')).lower()
    if 'postpon' in words:
        return 'перенесён'
    if 'abandon' in words or 'interrupt' in words:
        return 'прерван'
    if 'cancel' in words or st.get('cancelled') is True:
        return 'отменён'
    return ''


def leg_row(eid, i, l, live=None, links=None, lg_of=None):
    """-133 (владелец 26.11: «для экспрессов такой же формат записи, просто в экспресс объединить»): нога купона в том же виде,
    что ставка в окне «что там было» (матч, лига, ставка, контора, кф, перевес, шанс, начало, итог ноги, счёт, лайв)"""
    pre, base = split_fam(l['fam'])
    st = 'open'
    if l.get('void'):
        st = 'возврат'
    elif l.get('res'):
        pr = settle_one(base, l['outcome'], l['line'], l['odds'], l['res'][0], l['res'][1])
        st = 'выигрыш' if pr > 0 else ('проигрыш' if pr < 0 else 'возврат')
    surl, murl = links or ({}, {})
    return {'id': 900000000 + eid * 10 + i, 'mid': l['mid'], 'title': l.get('title', ''),
            'league': (lg_of or {}).get(l['mid'], ''), 'start_ts': l['start_ts'], 'bk': 'Олимп', 'bk_url': l.get('url', ''),
            'part': {'': 'МАТЧ', 'h1_': '1-Й ТАЙМ', 'c_': 'УГЛОВЫЕ'}.get(pre, ''), 'name': paper_kind_name(l['fam']),
            'side': bet_view(l['fam'], l['outcome'])[1], 'oc': l['outcome'],
            'bet': bet_info({'match': l.get('title', ''), 'market': l['fam'], 'outcome': l['outcome'], 'market_name': ''})[0],
            'odds': l['odds'], 'ev': l.get('ev'), 'chance': (1.0 / l['fair']) if l.get('fair') else None,
            'status': st, 'res': l.get('res'), 'base': base, 'leg': True,
            'live': (live or {}).get(l['mid']) if st == 'open' else None,
            'url': surl.get(l['mid']) or murl.get(l['mid']) or '', 'sofa': l['mid'] in surl, 'profit_rub': None, 'early': bool(l.get('early')),
            'early_at': l.get('early_at', ''), 'early_sc': l.get('early_sc'), 'void': bool(l.get('void'))}


def expect_add(acc, stake, odds, p, clv_mult, fact):
    """-176: одна рассчитанная ставка/купон в «ожидание по честной цене»: ожидание после налога = ставка·((1−налог)·CLV-множитель
    − 1 + налог·шанс) (налог 13% с чистого выигрыша: выигрыш после налога = ставка·(1 + 0.87·(кф − 1))); везение — дисперсия
    выплаты после налога (ставка·(1 + 0.87·(кф − 1)))²·p·(1 − p); fact — итог этой ставки в ₽ после налога"""
    t = NDFL_RATE
    acc['n'] += 1
    acc['exp'] += stake * ((1 - t) * clv_mult - 1 + t * p)
    acc['var'] += (stake * (1 + (1 - t) * (odds - 1))) ** 2 * p * (1 - p)
    acc['fact'] += fact * (1 - t) if fact > 0 else fact


def expect_out(acc, total):
    return {'n': acc['n'], 'of': total, 'exp': round(acc['exp']), 'luck': round(math.sqrt(acc['var'])),
            'fact': round(acc['fact'])}


def expect_single(con, code, stake_rub):
    """-176 (этап 2 диагностики 08.12, владелец 10.12 «да»): под таблицей видимого способа — «ожидалось по честной цене после
    налога ± везение» на тех же рассчитанных ставках, у которых есть цена закрытия Pinnacle (CLV); шанс — на входе
    (перевес / (кф − честная)), иначе 1/честная"""
    acc = {'n': 0, 'exp': 0.0, 'var': 0.0, 'fact': 0.0}
    total = 0
    for odds, fair, ev, clv, profit in con.execute(
            "SELECT odds, fair, ev, clv, profit FROM paper2 WHERE strategy=? AND src='сайт'"
            " AND status IN ('выигрыш','проигрыш','возврат') AND COALESCE(void,0)=0", (code,)):
        total += 1
        if clv is None or not odds or not fair:
            continue
        p = ev / (odds - fair) if (ev and odds > fair) else 1.0 / fair
        p = min(max(p, 0.0), 1.0)
        expect_add(acc, stake_rub, odds, p, 1 + clv, (profit or 0) * stake_rub)
    return expect_out(acc, total)


def expect_coupon(acc, stake_rub, legs, mult):
    """-176: купон — CLV-множитель и шанс перемножаются по ногам (нога «матч не состоялся» — кф 1, не считается); нет CLV
    у какой-то ноги — купон не берётся (False)"""
    pr = p = odds = 1.0
    real = [l for l in legs if not l.get('void')]
    if not real or any(l.get('clv') is None or not l.get('fair') or not l.get('odds') for l in real):
        return False
    for l in real:
        pr *= 1 + l['clv']
        p *= 1.0 / l['fair']
        odds *= l['odds']
    expect_add(acc, stake_rub, odds, min(p, 1.0), pr, (mult - 1) * stake_rub)
    return True


def expr_view(con, kind, stake_rub, live=None, links=None):
    """-130: таблица бумажных экспрессов Олимпа для окна (вид ЭА/ЭБ): итог купонов по 100 ₽, после налога 13% с выигрыша
    купона, держались ли цены всех ног через 90 с, CLV рассчитанных ног, последние купоны с ногами"""
    now = time.time()
    v = {'n': 0, 'w': 0, 'l': 0, 'push': 0, 'wait': 0, 'live': 0, 'won_rub': 0, 'lost_rub': 0, 'profit_rub': 0,
         'profit_tax_rub': 0.0, 'nodata': 0, 'coupons': []}
    chk = {}
    for ref, o90, odds0 in con.execute('SELECT ref, o90, odds0 FROM leg_check WHERE kind=?', (kind,)):
        c = chk.setdefault(ref, [0, 0, 0])
        if o90 is None or o90 < 0:
            c[2] += 1                                   # ещё не проверена / Олимп не обновлял
        elif o90 >= odds0 - 1e-9:
            c[0] += 1
        else:
            c[1] += 1
    hold_ok = hold_n = 0
    clv = []
    exp_acc, exp_tot = {'n': 0, 'exp': 0.0, 'var': 0.0, 'fact': 0.0}, 0
    lg_of = dict(con.execute('SELECT match_id, league FROM matches'))
    for eid, created, legs_s, odds, ev_prod, status, mult in con.execute(
            'SELECT id, created, legs, odds, ev_prod, status, mult FROM expr WHERE kind=? ORDER BY created DESC', (kind,)):
        legs = json.loads(legs_s)
        if status == 'нет данных':
            v['nodata'] += 1
            continue
        v['n'] += 1
        prof = None
        if status in ('выигрыш', 'проигрыш', 'возврат') and mult is not None:
            prof = (mult - 1) * stake_rub
            v['profit_rub'] += prof
            v['profit_tax_rub'] += prof * (1 - NDFL_RATE) if prof > 0 else prof
            if prof > 0:
                v['w'] += 1
                v['won_rub'] += prof
            elif prof < 0:
                v['l'] += 1
                v['lost_rub'] += prof
            else:
                v['push'] += 1
            exp_tot += 1
            expect_coupon(exp_acc, stake_rub, legs, mult)              # -176
        elif min(l['start_ts'] for l in legs) > now:
            v['wait'] += 1
        else:
            v['live'] += 1
        # -131 (владелец 26.11: «а что я кнопки с цифрами нажать не могу?»): клетка таблицы, куда попал купон, — для окна по цифре
        cat = (('выигрыш' if prof > 0 else ('проигрыш' if prof < 0 else 'возврат')) if prof is not None
               else ('wait' if min(l['start_ts'] for l in legs) > now else 'live'))
        chance = 1.0                            # шанс купона — произведение шансов ног по честной цене на входе
        for l in legs:
            if not l.get('fair'):
                chance = None
                break
            chance *= 1.0 / l['fair']
        for l in legs:
            if l.get('clv') is not None:
                clv.append(l['clv'])
        c = chk.get(eid)
        held = None
        if c and c[2] == 0:
            hold_n += 1
            held = c[1] == 0
            hold_ok += 1 if held else 0
        if len(v['coupons']) < 200:
            v['coupons'].append({'created': created, 'odds': odds, 'ev': ev_prod, 'status': status, 'held': held,
                                 'cat': cat, 'chance': round(chance, 4) if chance else None,
                                 'profit_rub': None if prof is None else round(prof),
                                 'id': eid, 'legs': [leg_row(eid, i, l, live, links, lg_of) for i, l in enumerate(legs)]})
    for k in ('won_rub', 'lost_rub', 'profit_rub'):
        v[k] = round(v[k])
    v['profit_tax_rub'] = round(v['profit_tax_rub'])
    v['hold'] = {'ok': hold_ok, 'n': hold_n}
    v['clv'] = {'mean': round(100 * sum(clv) / len(clv), 1) if clv else None, 'n': len(clv)}
    v['expect'] = expect_out(exp_acc, exp_tot)
    return v


def paper_stats(con, stake_rub):
    def agg(where, args=()):
        r = con.execute('SELECT COUNT(*), SUM(status!="open"), SUM(status="выигрыш"), SUM(status="проигрыш"),'
                        ' SUM(status="возврат"), SUM(COALESCE(profit,0)), AVG(ev), AVG(clv), COUNT(clv), AVG(odds),'
                        ' SUM(CASE WHEN profit > 0 THEN profit * ? ELSE COALESCE(profit, 0) END)'
                        ' FROM paper2 WHERE status != "нет данных" AND ' + where, (1 - NDFL_RATE,) + tuple(args)).fetchone()
        n, done, w, l, push, prof, ev, clv, nclv, odds, prof_tax = r
        done, w, l = done or 0, w or 0, l or 0
        return {'n': n or 0, 'done': done, 'w': w, 'l': l, 'push': push or 0,
                'winpct': round(100 * w / (w + l)) if w + l else None,
                'profit_rub': round((prof or 0) * stake_rub),
                # -85 (владелец 22.11 «а как визуально это будет выглядеть?» — строка «после налога» под «Всего»):
                # 13% с чистого выигрыша каждой выигравшей ставки, проигрыши налог не уменьшают; льготу 4000 ₽ в год не учитываем
                'profit_tax_rub': round((prof_tax or 0) * stake_rub),
                'roi': round(100 * (prof or 0) / done, 1) if done else None,
                'ev': round(100 * ev, 1) if ev is not None else None,
                'odds': round(odds, 2) if odds else None,
                'clv': round(100 * clv, 1) if clv is not None else None, 'nclv': nclv or 0}
    out = {'stake_rub': stake_rub, 'strategies': [], 'cand': [], 'last': [], 'cuts': [], 'simple': []}
    live = {}                                  # счёт идущих матчей из лайва Фонбета/PARI (свежее 3 мин)
    for lmid, part, a1, a2, cm, tsec, tdir, tupd in con.execute(
            'SELECT match_id, part, s1, s2, comment, tsec, tdir, tupd FROM bk_scores WHERE ts > ?', (time.time() - 180,)):
        live.setdefault(lmid, {})[part] = [a1, a2]
        if part == 'ft':
            live[lmid]['timer'] = {'tsec': tsec, 'tdir': tdir, 'tupd': tupd, 'ht': bool(re.match(r'\s*\(\d+-\d+\)', cm or ''))}
    for lmid, f1, f2, c1, c2, fin, note in con.execute('SELECT match_id, ft1, ft2, c1, c2, fin, note FROM ext_live'
                                                        ' WHERE ts > ?', (time.time() - 300,)):
        if f1 is None and c1 is None and not fin and not note:
            continue
        d = live.setdefault(lmid, {})
        if note:
            d['note'] = note                   # -144: FotMob: «перенесён / отменён / прерван»
        if fin:
            d['fin'] = 1
        if 'c' not in d and c1 is not None and c2 is not None:
            d['c'] = [c1, c2]                  # угловых нет в лайве конторы — берём FotMob
        if 'ft' not in d and f1 is not None and f2 is not None:
            d['ft'] = [f1, f2]
    # пометку «перенесён/отменён» держать и после окна опроса лайва (FotMob спрашивается только 150 мин от начала)
    for lmid, note in con.execute("SELECT match_id, note FROM ext_live WHERE note IS NOT NULL AND note != ''"
                                  " AND ts > ?", (time.time() - 3 * 86400,)):
        live.setdefault(lmid, {})['note'] = note
    murl = dict(con.execute('SELECT match_id, url FROM matches'))
    surl = dict(con.execute("SELECT match_id, url FROM sofa_link WHERE url != ''"))
    # -123: то, что видит владелец — способы VIEW_CODES (П «как появилась», Р «перед матчем»), цены с сайта конторы;
    # сверху (simple/simple_total/bets) — основной MAIN_CODE (сводка Telegram), все — в out['views'] для переключателя окна
    out['views'] = {}
    main_out = out
    for code, vname in VIEW_CODES:
        out = {'simple': [], 'bets': [], 'name': vname}
        for (fam,) in con.execute("SELECT DISTINCT COALESCE(fam, event) FROM paper2 WHERE strategy=? AND src='сайт'", (code,)):
            a = agg("strategy=? AND src='сайт' AND COALESCE(fam, event) = ?", (code, fam))
            if a['n']:
                pre, base = split_fam(fam or '')
                name = paper_kind_name(fam)
                out['simple'].append(dict(a, val=market_label(fam) if fam else '—', name=name,
                                          part={'': 'МАТЧ', 'h1_': '1-Й ТАЙМ', 'c_': 'УГЛОВЫЕ'}.get(pre, ''),
                                          kc={'': 'm', 'h1_': 'h1', 'c_': 'c'}.get(pre, 'm'),
                                          order=({'': 0, 'h1_': 1, 'c_': 2}.get(pre, 3),
                                                 ['1x2', 'total', 'ah', 'tt1', 'tt2'].index(base)
                                                 if base in ('1x2', 'total', 'ah', 'tt1', 'tt2') else 9)))
        # группы как на сайте Фонбета: МАТЧ, 1-Й ТАЙМ, УГЛОВЫЕ; внутри — Исход, Тотал, Фора, Инд. тоталы
        out['simple'].sort(key=lambda r: r['order'])
        out['simple_total'] = agg("strategy=? AND src='сайт'", (code,))
        out['bets'] = []
        for (pid, mid, title, lg, st, bk, fam, oc, odds, ev, status, profit, rh, ra, bku, fair, early, e_at, e_h,
             e_a, vd) in con.execute(
                "SELECT id, match_id, title, league, start_ts, bookmaker, COALESCE(fam, event), outcome, odds, ev, status,"
                " profit, res_h, res_a, bk_url, fair, early, early_at, early_h, early_a, void"
                " FROM paper2 WHERE strategy=? AND src='сайт' AND status != 'нет данных' ORDER BY start_ts DESC", (code,)):
            pre = split_fam(fam or '')[0]
            out['bets'].append({'id': pid, 'mid': mid, 'title': title, 'league': lg, 'start_ts': st, 'bk': bk,
                                'part': {'': 'МАТЧ', 'h1_': '1-Й ТАЙМ', 'c_': 'УГЛОВЫЕ'}.get(pre, ''),
                                'name': paper_kind_name(fam), 'side': bet_view(fam or 'total', oc)[1],
                                'bet': bet_info({'match': title or '', 'market': fam, 'outcome': oc, 'market_name': ''})[0],
                                'odds': odds, 'ev': ev, 'status': status, 'oc': oc, 'res': [rh, ra] if rh is not None else None,
                                'base': split_fam(fam or '')[1], 'live': live.get(mid) if status == 'open' else None,
                                'chance': (ev / (odds - fair)) if (ev and odds and fair and odds > fair) else None,
                                'url': surl.get(mid) or murl.get(mid) or '', 'sofa': mid in surl, 'bk_url': bku or '',
                                'profit_rub': None if status == 'open' else round((profit or 0) * stake_rub),
                                'early': bool(early), 'early_at': e_at or '',
                                'early_sc': [e_h, e_a] if e_h is not None else None, 'void': bool(vd)})
        out['expect'] = expect_single(con, code, stake_rub)       # -176
        main_out['views'][code] = out
    out = main_out
    for k in ('simple', 'simple_total', 'bets'):
        out[k] = out['views'][MAIN_CODE][k]
    # -130: экспрессы Олимпа «А» и «Б» и удержание цены у одиночных «В» (способ У)
    out['expr_views'] = {kind: expr_view(con, kind, stake_rub, live, (surl, murl)) for kind, _n, _t in OLIMP_EXPR}
    h = hold_stats(con, 'У')['o90']
    if 'У' in out['views']:
        out['views']['У']['hold'] = h
    sl = con.execute("SELECT SUM(url != ''), SUM(url = ''), COUNT(*) FROM sofa_link").fetchone()
    need = con.execute("SELECT COUNT(DISTINCT match_id) FROM paper2 WHERE strategy='Б'").fetchone()[0]
    noname = sum(1 for he, ae, u in con.execute(
        "SELECT m.home_en, m.away_en, m.url FROM (SELECT DISTINCT match_id FROM paper2 WHERE strategy='Б') p"
        " LEFT JOIN matches m ON m.match_id = p.match_id") if not en_names_any(he, ae, u)[0])
    out['sofa'] = {'found': sl[0] or 0, 'notfound': sl[1] or 0, 'need': need, 'noname': noname,
                   'error': (getattr(COLLECTOR, 'ext', None) and (COLLECTOR.ext.last_error
                                                                   or getattr(COLLECTOR.ext, 'last_http', ''))) or ''}
    out['nodata'] = con.execute("SELECT COUNT(*) FROM paper2 WHERE strategy=? AND src='сайт'"
                                " AND status='нет данных'", (MAIN_CODE,)).fetchone()[0]
    # для расчётов программы (владельцу не показываются): разрезы способа Б
    # разрезы основного способа Б (цены с сайта конторы): вид ставки, кф, перевес, за сколько до матча найдена
    cuts = [('Вид ставки', "COALESCE(fam, event)"),
            ('Контора', "bookmaker"),
            ('Лига', "league"),
            ('Свежесть цены Pinnacle', "CASE WHEN pin_age IS NULL THEN '—' WHEN pin_age < 120 THEN 'до 2 мин'"
                                       " WHEN pin_age < 600 THEN '2–10 мин' ELSE 'старше 10 мин' END"),
            ('День недели', "strftime('%w', start_ts + 3 * 3600, 'unixepoch')"),
            ('Коэффициент', "CASE WHEN odds < 1.5 THEN 'до 1.5' WHEN odds < 2 THEN '1.5–2' WHEN odds < 3 THEN '2–3'"
                            " ELSE '3–4' END"),
            ('Перевес', "CASE WHEN ev < 0.07 THEN '5–7%' WHEN ev < 0.10 THEN '7–10%' ELSE 'от 10%' END"),
            ('Найдена до матча', "CASE WHEN start_ts - created < 3600 THEN 'меньше часа'"
                                 " WHEN start_ts - created < 6 * 3600 THEN '1–6 ч' ELSE 'больше 6 ч' END")]
    for title, expr in cuts:
        rows = []
        for (val,) in con.execute(f"SELECT DISTINCT {expr} FROM paper2 WHERE strategy='Б' AND src='сайт'"):
            a = agg(f"strategy='Б' AND src='сайт' AND {expr} = ?", (val,))
            rows.append(dict(a, val=market_label(val) if title == 'Вид ставки' and val else val))
        rows.sort(key=lambda r: -r['n'])
        out['cuts'].append({'title': title, 'rows': rows})
    # журнал CLV по видам ставок (все подходящие ставки с сайта конторы)
    out['cand_fam'] = []
    for fam, n, nd, clv, pos in con.execute("SELECT COALESCE(fam, CASE WHEN market_name='1Х2' THEN '1x2' ELSE 'total' END),"
                                            " COUNT(*), COUNT(clv), AVG(clv), AVG(clv>0) FROM cand WHERE src='сайт'"
                                            " GROUP BY 1 ORDER BY 2 DESC"):
        out['cand_fam'].append({'val': market_label(fam), 'n': n, 'done': nd,
                                'clv': round(100 * clv, 1) if clv is not None else None,
                                'pos': round(100 * pos) if pos is not None else None})
    try:
        out['clv_dedup'] = clv_dedup(con)
    except Exception as e:
        out['clv_dedup'] = {'error': str(e)[:200]}
    for code, desc, _c, _k in STRATEGIES:
        for src in ('сайт', 'odds.ru'):
            out['strategies'].append(dict(agg('strategy=? AND src=?', (code, src)), code=code, desc=desc, src=src))
    for src in ('сайт', 'odds.ru'):
        n, nd, clv, pos, nm = con.execute('SELECT SUM(done=0), COUNT(clv), AVG(clv), AVG(clv>0),'
                                          ' COUNT(DISTINCT CASE WHEN clv IS NOT NULL THEN match_id END)'
                                          ' FROM cand WHERE src=?', (src,)).fetchone()
        out['cand'].append({'src': src, 'wait': n or 0, 'done': nd or 0, 'matches': nm or 0,
                            'clv': round(100 * clv, 1) if clv is not None else None,
                            'pos': round(100 * pos) if pos is not None else None})
    for r in con.execute('SELECT MAX(created), title, start_ts, bookmaker, src, market_name, outcome, odds, ev,'
                         ' status, profit, clv, GROUP_CONCAT(strategy, ", ") FROM paper2'
                         ' GROUP BY match_id, bookmaker, src, market_name, outcome, odds'
                         ' ORDER BY MAX(created) DESC LIMIT 30').fetchall():
        out['last'].append(dict(zip(['created', 'title', 'start_ts', 'bookmaker', 'src', 'market_name', 'outcome',
                                     'odds', 'ev', 'status', 'profit', 'clv', 'strategies'], r)))
    return out


NDFL_RATE = 0.13          # НДФЛ с выигрыша (до 2.4 млн ₽ в год); первые 4000 ₽ выигрыша в год не облагаются — не учитываем


def clv_dedup(con):
    """-85, пункт 4 после Совета (владелец 22.11): проверка по цене Pinnacle перед матчем (CLV) без повторов.
    Только цены с сайта контор. Одна и та же ставка (матч + рынок + исход + линия) у Фонбета и PARI (одна линия)
    и у Винлайна — одна строка, с лучшим кф (владелец ставит одну ставку там, где кф выше). Ставки одного матча
    связаны, поэтому рядом — «по матчам»: сначала среднее внутри матча, потом среднее по матчам.
    «надёжная» — цена закрытия снята не раньше чем за 15 мин до начала (close_ts, с -84); у старых строк — неизвестно.
    Половины A/B (чётный/нечётный номер матча) — чтобы правило подбирать на одной, а проверять на другой."""
    import statistics
    best = {}
    for mid, fam, mname, oc, line, odds, clv, ev, bk, st, first, cts in con.execute(
            "SELECT match_id, fam, market_name, outcome, line, odds, clv, ev, bookmaker, start_ts, first_seen, close_ts"
            " FROM cand WHERE src='сайт' AND clv IS NOT NULL"):
        fam = fam or ('1x2' if mname == '1Х2' else 'total')
        k = (mid, fam, oc, line)
        if k not in best or odds > best[k]['odds']:
            best[k] = {'mid': mid, 'fam': fam, 'odds': odds, 'clv': clv, 'ev': ev, 'bk': bk,
                       # после налога: 13% с чистого выигрыша каждой выигравшей ставки, проигрыши не вычитаются (НК РФ
                       # ст. 214.7 на осень 2026; законопроект 617-9 о зачёте проигрышей ещё не принят). Шанс выигрыша
                       # по цене закрытия ≈ (1 + clv) / кф (возврат не учитывается)
                       'clv_tax': clv - NDFL_RATE * (1 + clv) * (odds - 1) / odds if odds and odds > 1 else clv,
                       'lead': (st - first) / 60 if st and first else None,
                       'close_age': (st - cts) / 60 if st and cts else None}
    rows = list(best.values())

    def summ(xs):
        if not xs:
            return {'n': 0}
        c = [x['clv'] for x in xs]
        bym = {}
        for x in xs:
            bym.setdefault(x['mid'], []).append(x['clv'])
        mm = [sum(v) / len(v) for v in bym.values()]
        return {'n': len(xs), 'matches': len(bym), 'clv': round(100 * sum(c) / len(c), 2),
                'clv_tax': round(100 * sum(x['clv_tax'] for x in xs) / len(xs), 2),
                'median': round(100 * statistics.median(c), 2), 'pos': round(100 * sum(v > 0 for v in c) / len(c)),
                'clv_by_match': round(100 * sum(mm) / len(mm), 2), 'pos_by_match': round(100 * sum(v > 0 for v in mm) / len(mm))}

    def part(x):
        pre = split_fam(x['fam'])[0]
        return {'': 'МАТЧ', 'h1_': '1-Й ТАЙМ', 'c_': 'УГЛОВЫЕ'}.get(pre, pre)

    def group(fn):
        g = {}
        for x in rows:
            g.setdefault(fn(x), []).append(x)
        return {k: summ(v) for k, v in sorted(g.items(), key=lambda kv: str(kv[0]))}
    return {
        'all': summ(rows),
        'reliable_close': summ([x for x in rows if x['close_age'] is not None and x['close_age'] <= 15]),
        'by_part': group(part),
        'by_part_reliable': {k: summ([x for x in rows if part(x) == k and x['close_age'] is not None and x['close_age'] <= 15])
                             for k in ('МАТЧ', '1-Й ТАЙМ', 'УГЛОВЫЕ')},
        'by_kind': group(lambda x: paper_kind_name(x['fam']) and (part(x) + ' · ' + paper_kind_name(x['fam']))),
        'by_bk': group(lambda x: x['bk']),
        'by_lead': group(lambda x: '?' if x['lead'] is None else '<1 ч' if x['lead'] < 60 else '1–3 ч' if x['lead'] < 180
                         else '3–12 ч' if x['lead'] < 720 else '>12 ч'),
        'by_ev': group(lambda x: '3–5%' if x['ev'] < 0.05 else '5–8%' if x['ev'] < 0.08 else '8%+'),
        'halves': {h: {p: summ([x for x in rows if x['mid'] % 2 == i and part(x) == p]) for p in ('МАТЧ', 'УГЛОВЫЕ')}
                   for i, h in ((0, 'A'), (1, 'B'))},
    }


def _no_secrets(x):
    """в отчёт не попадают ключи, токены, номера чатов"""
    if isinstance(x, dict):
        return {k: _no_secrets(v) for k, v in x.items()
                if not any(w in str(k).lower() for w in ('key', 'token', 'chat', 'secret', 'password', 'cookie'))}
    if isinstance(x, list):
        return [_no_secrets(v) for v in x]
    return x


def ExtStatsLastError():
    return getattr(COLLECTOR, 'ext', None) and COLLECTOR.ext.last_error or ''


# ================================================================ Баскетбол: замер вживую, только внутри программы (-66)
# Владелец 22.11: «пусть будет баскетбол, только внутри программы, в интерфейс не добавлять». Журнал bb_cand: каждая
# ставка Фонбета на баскетбол с перевесом ≥3% и кф ≤4 против Pinnacle; цена Pinnacle перед началом → CLV. Только в отчёт.
# Правила: Pinnacle — «Bets on the Game … include all overtimes» (pinnacle.com/en/future/betting-rules). Фонбет: в каталоге
# у баскетбола нет рынков «основное время», исход без ничьей; что тоталы с ОТ — по каталогу и общему правилу, не по
# странице правил конторы (её не нашли) — в отчёте видно, если линии систематически расходятся.
BB_FON_SPORT = 3          # «Баскетбол» в каталоге видов спорта Фонбета (разведка 22.11)
BB_PIN_SPORT = 4          # «Basketball» у Pinnacle (/sports, разведка 22.11)
RU_LAT = dict(zip('абвгдеёжзийклмнопрстуфхцчшщъыьэюя',
                  ['a', 'b', 'v', 'g', 'd', 'e', 'e', 'zh', 'z', 'i', 'i', 'k', 'l', 'm', 'n', 'o', 'p', 'r', 's', 't', 'u',
                   'f', 'h', 'ts', 'ch', 'sh', 'sch', '', 'i', '', 'e', 'iu', 'ia']))


def universe_measure(pin, feeds, matches, now=None, hours=24):
    """-176: замер целиком (для проверок); в программе — кусками по кругам (`universe_iter`, `Collector.universe_step`)"""
    it = universe_iter(pin, feeds, matches, now, hours)
    try:
        while True:
            next(it)
    except StopIteration as e:
        return e.value


def universe_iter(pin, feeds, matches, now=None, hours=24):
    """-176 (владелец 10.12: «упало количество ставок»; только запись): сколько матчей ближайших суток есть у Pinnacle и контор
    и сколько из них сопоставлено со списком odds.ru (в работу программы идут только матчи из этого списка). Для матчей
    Pinnacle без пары в odds.ru — есть ли похожий матч у Олимпа/PARI (русские названия против английских по грубому звучанию
    `lat_sim`, обе команды ≥0.6, начало ±20 мин) — оценка, не сопоставление."""
    now = now or time.time()
    end = now + hours * 3600
    out = {'ts': now_str(), 'hours': hours,
           'oddsru': sum(1 for k, m in matches.items() if k > 0 and now < (m.get('start') or 0) <= end),
           'synth': sum(1 for k, m in matches.items() if k < 0 and now < (m.get('start') or 0) <= end)}
    reg = [(pid, r) for pid, r in list(pin.regular.items()) if now < r.get('start', 0) <= end]
    mapped = [pid for pid, _ in reg if pin.match_map.get(pid)]
    out['pinnacle'] = {'n': len(reg), 'mapped': len(mapped), 'not_tried': sum(1 for pid, _ in reg if pid not in pin.match_map)}
    evs = []
    fls = {}
    for f in feeds:
        try:
            fl = [e for e in f.football() if now < (e.get('startTime') or 0) <= end]
        except Exception:
            continue
        fls[f.name] = fl
        mm = getattr(f, 'match_map', {})
        out[f.name] = {'n': len(fl), 'mapped': sum(1 for e in fl if mm.get(e['id']))}
        if f.name in ('Олимп', 'PARI'):
            evs += [(e['startTime'], f.name, lat_key(e.get('team1')), lat_key(e.get('team2'))) for e in fl]
    evs.sort()
    starts = [e[0] for e in evs]
    lg_cnt, lg_bk, near = collections.Counter(), collections.Counter(), collections.Counter()
    samples = []
    for pid, r in reg:
        if pin.match_map.get(pid):
            continue
        yield                                # здесь круг программы может прерваться и продолжить замер в следующий раз
        lname = (pin.leagues.get(r.get('league')) or {}).get('name', '') or str(r.get('league'))
        lg_cnt[lname] += 1
        kh, ka = lat_key(r['home']), lat_key(r['away'])
        i = bisect.bisect_left(starts, r['start'] - 1200)
        hit = set()
        while i < len(evs) and evs[i][0] <= r['start'] + 1200:
            _, bk, h, a = evs[i]
            i += 1
            if bk in hit:
                continue
            # хозяева у Pinnacle и у конторы бывают наоборот — обе ориентации; вторую команду сравниваем, только если сошлась первая
            if (lat_ksim(h, kh) >= 0.6 and lat_ksim(a, ka) >= 0.6) or (lat_ksim(h, ka) >= 0.6 and lat_ksim(a, kh) >= 0.6):
                hit.add(bk)
        for bk in hit:
            near[bk] += 1
        if hit:
            lg_bk[lname] += 1
            if len(samples) < 15:
                samples.append([lname, r['home'], r['away'], datetime.datetime.fromtimestamp(r['start'], MSK).strftime('%d.%m %H:%M'),
                                sorted(hit)])
    try:
        yield from en_match_measure(pin, feeds, fls, reg, out)
    except Exception as e:                  # -178: только запись — ошибка этого замера не губит замер матчей суток
        out['en_recon'] = {'error': (str(e).splitlines() or [type(e).__name__])[0][:200]}
    out['unmapped'] = {'n': len(reg) - len(mapped), 'like_bk': dict(near),
                       'like_any': sum(lg_bk.values()),
                       'leagues': [[k, n, lg_bk.get(k, 0)] for k, n in lg_cnt.most_common(25)], 'samples': samples}
    out['cols'] = ('leagues: лига Pinnacle, матчей без пары в odds.ru, из них похоже есть у Олимпа/PARI (оценка сверху: одно общее'
                   ' слово названия, например город, даёт сходство 0.9); sec — сколько секунд круга программы занял замер, passes — за сколько кругов')
    return out


def en_pair_sim(nm, r, orient=False):
    """-178: сходство английских названий события конторы (хозяева, гости) с матчем Pinnacle: (меньшая из двух команд, средняя)
    в лучшей ориентации (хозяева у конторы и у Pinnacle бывают наоборот); orient — третьим: True, если лучшая — наоборот"""
    best = (0.0, 0.0, False)
    for rev, (h, a) in ((False, (r['home'], r['away'])), (True, (r['away'], r['home']))):
        s1, s2 = en_sim(nm[0], h), en_sim(nm[1], a)
        best = max(best, (min(s1, s2), (s1 + s2) / 2, rev), key=lambda x: x[:2])
    return best if orient else best[:2]


def synth_sim(nm, r, lgname=''):
    """-179: сходство английских названий события конторы (хозяева, гости) с матчем Pinnacle В ТОЙ ЖЕ ориентации — меньшая из
    двух команд. Женский матч — только с женским (пометки W/Women в названиях, у Pinnacle — и название лиги), названия женских
    сравниваются без пометки (у конторы «Uniao (W)», у Pinnacle «Uniao» в лиге «… Women»)."""
    p_w = is_women(lgname) or bool((en_tokens(r['home'])[1] | en_tokens(r['away'])[1]) & {'w', 'women'})
    b_w = bool((en_tokens(nm[0])[1] | en_tokens(nm[1])[1]) & {'w', 'women'})
    if p_w != b_w:
        return 0.0
    if p_w:
        return min(en_sim(no_w(nm[0]), no_w(r['home'])), en_sim(no_w(nm[1]), no_w(r['away'])))
    return min(en_sim(nm[0], r['home']), en_sim(nm[1], r['away']))


def synth_pairs(pin, f, now, hours):
    """-179: события конторы f без матча odds.ru ↔ матчи Pinnacle без матча odds.ru (или уже заведённые программой, −pid) по
    английским названиям (`f.en_names`): обе команды ≥ SYNTH_SIM в той же ориентации, начало ±SYNTH_DT, пара единственная
    с обеих сторон (у события — один такой матч Pinnacle, у матча — одно такое событие) → {id события: (pid, событие)}"""
    names = getattr(f, 'en_names', None) or {}
    if not names:
        return {}
    end = now + hours * 3600
    with pin.lock:
        regs = sorted((r['start'], pid, r, (pin.leagues.get(r.get('league')) or {}).get('name', ''))
                      for pid, r in pin.regular.items()
                      if now < r.get('start', 0) <= end and pid in pin.match_map
                      and (pin.match_map[pid] is None or pin.match_map[pid][0] == -pid))
    starts = [x[0] for x in regs]
    mm = getattr(f, 'match_map', {})
    by_ev, by_pid = {}, collections.defaultdict(list)
    for e in f.football():
        st = e.get('startTime') or 0
        nm = names.get(e['id'])
        if not (now < st <= end) or not nm or not nm[0] or not nm[1]:
            continue
        cur = mm.get(e['id'])
        if cur and cur > 0:                      # у события уже есть матч odds.ru
            continue
        i = bisect.bisect_left(starts, st - SYNTH_DT)
        good = []
        while i < len(regs) and regs[i][0] <= st + SYNTH_DT:
            _, pid, r, lg = regs[i]
            i += 1
            if synth_sim(nm, r, lg) >= SYNTH_SIM:
                good.append(pid)
        if len(good) == 1:
            by_ev[e['id']] = (good[0], e)
            by_pid[good[0]].append(e['id'])
    return {eid: v for eid, v in by_ev.items() if len(by_pid[v[0]]) == 1}


def synth_dups(found, synth):
    """-179: матчи списка odds.ru, совпадающие с матчем программы (начало ±SYNTH_DT, обе команды по-английски ≥ SYNTH_SIM, в любой
    ориентации — у адреса odds.ru порядок команд бывает свой): {номер odds.ru: номер матча программы}"""
    out = {}
    for oid, m in found.items():
        if not m.get('home_en') or not m.get('away_en'):
            continue
        for sid, sm in synth.items():
            if abs(sm['start'] - m['start']) > SYNTH_DT or not sm.get('home_en'):
                continue
            if is_women(m.get('league')) != is_women(sm.get('league')):     # женский — только с женским
                continue
            a, b = no_w(m['home_en']), no_w(m['away_en'])
            h, w = no_w(sm['home_en']), no_w(sm['away_en'])
            if max(min(en_sim(a, h), en_sim(b, w)), min(en_sim(a, w), en_sim(b, h))) >= SYNTH_SIM:
                out[oid] = sid
                break
    return out


def synth_league(lgname):
    """-179: «Egypt - Division 2» (Pinnacle) → «Egypt: Division 2» (как у матчей odds.ru: страна плашкой, чемпионат жирным)"""
    return re.sub(r'\s+-\s+', ': ', lgname or 'Pinnacle', count=1)


def en_match_measure(pin, feeds, fls, reg, out):
    """-178 (только запись, в замер матчей суток): у контор, отдавших линию по-английски (`en_names_step`), — свои пары (событие
    конторы и матч Pinnacle сопоставлены с одним матчем odds.ru) против чужих (другие матчи Pinnacle ±20 мин): при каком пороге
    сходства `en_sim` свои находятся, а чужие нет; разница времени начала; и сколько матчей Pinnacle без пары в odds.ru
    нашлось бы у конторы по английским названиям (обе команды ≥0.7, единственный такой матч ±20 мин)."""
    pin_of = {}
    for pid, mm in list(pin.match_map.items()):
        if mm:
            pin_of[mm[0]] = pid
    regs = sorted((r['start'], pid, r) for pid, r in reg)
    starts = [x[0] for x in regs]
    res = {}
    for f in feeds:
        names = getattr(f, 'en_names', None) or {}
        st = getattr(f, 'en_stat', None)
        if st is None:
            continue
        d = {'recon': st}
        res[f.name] = d
        if not names:
            continue
        mm = getattr(f, 'match_map', {})
        tr, fa = [0] * len(EN_TH), [0] * len(EN_TH)
        n, dts, lows, tops, uniq, ori = 0, collections.Counter(), [], [], 0, collections.Counter()
        new_hits, new_samples = 0, []
        for e in fls.get(f.name, []):
            nm = names.get(e['id'])
            if not nm:
                continue
            yield
            if (mm.get(e['id']) or 0) < 0:                     # -179: матч программы не из odds.ru — ни своя пара, ни новый
                continue
            pid = pin_of.get(mm.get(e['id'])) if mm.get(e['id']) else None
            i = bisect.bisect_left(starts, e['startTime'] - 1200)
            others = []
            while i < len(regs) and regs[i][0] <= e['startTime'] + 1200:
                others.append(regs[i])
                i += 1
            if pid is not None and pid in pin.regular:          # своя пара (через матч odds.ru)
                r = pin.regular[pid]
                n += 1
                s_true = en_pair_sim(nm, r, orient=True)
                # ориентация: team1 конторы — хозяева odds.ru; у Pinnacle swapped — его хозяева = гости odds.ru
                if s_true[0] >= 0.5:
                    ori['ok' if s_true[2] == bool(pin.match_map[pid][1]) else 'bad'] += 1
                dt = abs(e['startTime'] - r['start'])
                dts['0' if dt < 60 else '≤5 мин' if dt <= 300 else '≤20 мин' if dt <= 1200 else '>20 мин'] += 1
                s_false = max([en_pair_sim(nm, r2) for _, p2, r2 in others if p2 != pid] or [(0.0, 0.0)])
                for k, th in enumerate(EN_TH):
                    tr[k] += s_true[0] >= th
                    fa[k] += s_false[0] >= th
                uniq += s_true[0] >= 0.7 and s_false[0] < 0.7
                lows.append([round(s_true[0], 2), nm[0], nm[1], r['home'], r['away']])
                if s_false[0] >= 0.5:
                    p2 = max(((en_pair_sim(nm, r2), r2) for _, q, r2 in others if q != pid), key=lambda x: x[0])[1]
                    tops.append([round(s_false[0], 2), nm[0], nm[1], p2['home'], p2['away']])
            elif not mm.get(e['id']):                          # событие без матча odds.ru — нашёлся бы матч Pinnacle без пары?
                hits = [(en_pair_sim(nm, r2), r2) for _, p2, r2 in others if not pin.match_map.get(p2)]
                good = [x for x in hits if x[0][0] >= 0.7]
                if len(good) == 1:
                    new_hits += 1
                    if len(new_samples) < 10:
                        r2 = good[0][1]
                        new_samples.append([round(good[0][0][0], 2), e.get('team1'), e.get('team2'), nm[0], nm[1],
                                            r2['home'], r2['away']])
        d.update(pairs=n, th=list(EN_TH), true_ok=tr, false_any=fa, unique_07=uniq, start_diff=dict(dts), orient=dict(ori),
                 true_low=sorted(lows)[:10], false_top=sorted(tops, reverse=True)[:10],
                 new_unique_07=new_hits, new_samples=new_samples)
    out['en_recon'] = res
    out['en_cols'] = ('pairs — свои пары (событие конторы и матч Pinnacle сопоставлены с одним матчем odds.ru); при пороге th: true_ok —'
                      ' сколько своих пар сходятся (обе команды ≥ th), false_any — у скольких есть чужой матч Pinnacle ±20 мин с таким же'
                      ' сходством; unique_07 — своя ≥0.7 и ни одной чужой ≥0.7; start_diff — разница начала у своих пар; new_unique_07 —'
                      ' событий конторы без матча odds.ru, у которых ровно один матч Pinnacle без пары с обеими командами ≥0.7 (не проверено, что на'
                      ' тот же матч не претендует другое событие); orient — хозяева по названиям совпали с известными (ok) или нет (bad).'
                      ' Оговорки: свои пары — лёгкие (их уже сопоставили обе стороны), в мелких лигах сходство ниже; чужие меряются от'
                      ' события конторы к матчам Pinnacle — в обратную сторону (матч Pinnacle → 250–400 событий PARI) ложных больше;'
                      ' recon.same_as_ru > 0 и русские имена в sample — контора не отдала английский, цифры замера тогда ни о чём')


def lat_key(name):
    """название команды → грубое латинское звучание (для сверки «Енисей» и «Enisey», «ЦСКА» и «CSKA»)"""
    t = (name or '').lower().replace('ё', 'е')
    t = ''.join(RU_LAT.get(ch, ch) for ch in t)
    t = re.sub(r'\([^)]*\)', ' ', t)
    for a, b in (('ts', 'c'), ('ck', 'k'), ('x', 'ks'), ('c', 'k'), ('w', 'v'), ('ph', 'f'), ('y', 'i'), ('kh', 'h'),
                 ('j', 'dzh'), ('ou', 'u'), ('ee', 'i'), ('oo', 'u')):
        t = t.replace(a, b)
    t = re.sub(r'[^a-z0-9 ]+', ' ', t)
    drop = {'bk', 'bc', 'kk', 'kb', 'fk', 'pbk', 'basket', 'basketbol', 'basketball', 'klub', 'club', 'the'}
    return ' '.join(w for w in t.split() if w not in drop)


def lat_sim(a, b):
    return lat_ksim(lat_key(a), lat_key(b))


def lat_ksim(a, b):
    """-176: lat_sim по уже готовым ключам lat_key (замер матчей суток не пересчитывает ключ на каждую пару)"""
    if not a or not b:
        return 0.0
    r = difflib.SequenceMatcher(None, a, b).ratio()
    wa, wb = a.split(), b.split()
    best = max((difflib.SequenceMatcher(None, x, y).ratio() for x in wa for y in wb if len(x) >= 3 and len(y) >= 3),
               default=0.0)
    return max(r, 0.9 * best)


class BasketMeasure:
    """Pinnacle по лигам по очереди + Фонбет из уже идущей прямой линии → журнал <table>. С -67 — для любого вида спорта:
    баскетбол (bb_cand) и хоккей (hk_cand). journal — какие рынки идут в журнал (правила совпадают), остальные — только
    в сверку линий check: средняя разница шансов Фонбета (без маржи) и Pinnacle на одной линии."""
    SPORT, FON_SPORT, PIN_SPORT, TABLE = 'баскетбол', BB_FON_SPORT, BB_PIN_SPORT, 'bb_cand'
    ML_CODES, NO_DRAW = (921, 923), True
    JOURNAL = {'1x2', 'total', 'ah', 'tt1', 'tt2'}
    pin_req = 0

    def __init__(self, con):
        self.con = con
        con.execute(f'CREATE TABLE IF NOT EXISTS {self.TABLE} (fon_id INT, fam TEXT, line REAL, side INT, outcome TEXT,'
                    ' teams TEXT, pin_teams TEXT, league TEXT, start_ts REAL, first_seen REAL, odds REAL, p_win REAL,'
                    ' p_push REAL, ev REAL, close_p REAL, close_push REAL, close_ts REAL, clv REAL,'
                    ' PRIMARY KEY (fon_id, fam, line, side))')
        con.commit()
        self.check = {}          # (id Фонбета, fam, line) -> (шанс Фонбета без маржи, шанс Pinnacle) — последние
        self.periods = collections.Counter()   # какие рынки Pinnacle вообще есть: (type, period, с ничьей?)
        self.leagues, self.leagues_ts, self.last = {}, 0, 0
        self.pin = {}            # id матча Pinnacle -> {home, away, start, league, fair, ts}
        self.map = {}            # id события Фонбета -> (id Pinnacle, перевёрнуты ли хозяева) или None
        self.map_try = {}
        self.log = []            # сопоставления для проверки в отчёте
        self.err = ''

    def poll_pin(self, pin):
        now = time.time()
        if now - BasketMeasure.pin_req < 3:      # не чаще раза в 3 с на все виды спорта вместе — футбольный Pinnacle главнее
            return False
        BasketMeasure.pin_req = now
        if now - self.leagues_ts > 600:
            self.leagues_ts = now
            for lg in pin.get(f'/sports/{self.PIN_SPORT}/leagues?all=false'):
                if lg.get('matchupCount', 0) > 0 and not lg.get('isHidden'):
                    self.leagues.setdefault(lg['id'], {'last': 0, 'next': None})['name'] = lg.get('name', '')

        def due(lg):
            ns = lg.get('next')
            iv = 900 if ns is None or ns - now > 12 * 3600 else (300 if ns - now > 3 * 3600 else 120)
            return now - lg['last'] >= iv
        for lid, lg in sorted(self.leagues.items(), key=lambda kv: kv[1]['last']):
            if not due(lg):
                continue
            lg['last'] = now
            mu = pin.get(f'/leagues/{lid}/matchups')
            mk = pin.get(f'/leagues/{lid}/markets/straight')
            self.ingest(lid, lg, mu, mk)
            return True                     # одна лига за вызов
        return False

    def ingest(self, lid, lg, matchups, markets):
        now, starts = time.time(), []
        for x in matchups or []:
            if x.get('type') != 'matchup' or x.get('isLive') or x.get('parentId'):
                continue
            ps = {q.get('alignment'): q.get('name') for q in x.get('participants') or []}
            try:
                st = datetime.datetime.fromisoformat(x['startTime'].replace('Z', '+00:00')).timestamp()
            except Exception:
                continue
            if not ps.get('home') or not ps.get('away'):
                continue
            self.pin.setdefault(x['id'], {})
            self.pin[x['id']].update(home=ps['home'], away=ps['away'], start=st, league=lg.get('name', ''))
            if st > now:
                starts.append(st)
        lg['next'] = min(starts) if starts else None
        fairs = {}
        for k in markets or []:
            if k.get('matchupId') in self.pin:
                self.periods[(k.get('type'), k.get('period'), any(q.get('designation') == 'draw' for q in k.get('prices') or []))] += 1
            if k.get('status', 'open') != 'open' or k.get('period') != 0 or k.get('matchupId') not in self.pin:
                continue
            pr = {q.get('designation'): q for q in k.get('prices') or []}
            f = fairs.setdefault(k['matchupId'], {})
            try:
                if k['type'] == 'moneyline' and {'home', 'away'} <= set(pr) and 'draw' not in pr:
                    po = [am_to_dec(pr['home']['price']), am_to_dec(pr['away']['price'])]
                    f[('1x2', None)] = (fair_power(po), po, now)        # «1x2» без ничьей: [хозяева, гости]
                elif k['type'] == 'total' and {'over', 'under'} <= set(pr):
                    po = [am_to_dec(pr['over']['price']), am_to_dec(pr['under']['price'])]
                    f[('total', round(float(pr['over']['points']), 2))] = (fair_power(po), po, now)
                elif k['type'] == 'team_total' and {'over', 'under'} <= set(pr) and k.get('side') in ('home', 'away'):
                    po = [am_to_dec(pr['over']['price']), am_to_dec(pr['under']['price'])]
                    f[('tt1' if k['side'] == 'home' else 'tt2', round(float(pr['over']['points']), 2))] = \
                        (fair_power(po), po, now)
                elif k['type'] == 'spread' and {'home', 'away'} <= set(pr):
                    po = [am_to_dec(pr['home']['price']), am_to_dec(pr['away']['price'])]
                    f[('ah', round(float(pr['home']['points']), 2))] = (fair_power(po), po, now)
            except (KeyError, TypeError, ValueError, ZeroDivisionError):
                continue
        for pid, f in fairs.items():
            if f:
                self.pin[pid]['fair'], self.pin[pid]['ts'] = f, now
        for pid in [p for p, m in self.pin.items() if m.get('start', now) < now - 6 * 3600]:
            self.pin.pop(pid, None)

    def match(self, ev):
        eid = ev['id']
        if eid in self.map and (self.map[eid] or time.time() - self.map_try.get(eid, 0) < 600):
            return self.map[eid]
        best, best_s = None, 0.0
        for pid, m in self.pin.items():
            if 'start' not in m or abs(m['start'] - ev.get('startTime', 0)) > 15 * 60:
                continue
            for swapped, (h, a) in ((False, (m['home'], m['away'])), (True, (m['away'], m['home']))):
                # -112 (штурм 22.11: «Калгари Хитмен — Свифт Каррент» ↔ «Laval — Calgary Wranglers», «Брно U23 — Свитави» ↔
                # «Ostrava — KP Brno» — пара проходила по одному совпавшему городу): каждая команда ≥0.6, пометки (U23, 2, B…) равны
                if team_marks(lat_key(ev.get('team1'))) != team_marks(lat_key(h)) or \
                        team_marks(lat_key(ev.get('team2'))) != team_marks(lat_key(a)):
                    continue
                s1, s2 = lat_sim(ev.get('team1'), h), lat_sim(ev.get('team2'), a)
                sc = (s1 + s2) / 2
                if min(s1, s2) >= 0.6 and sc > best_s:
                    best, best_s = (pid, swapped), sc
        res = best if best_s >= 0.6 else None
        self.map[eid], self.map_try[eid] = res, time.time()
        if res:
            m = self.pin[res[0]]
            self.log = (self.log + [{'fon': f"{ev.get('team1')} — {ev.get('team2')}", 'pin': f"{m['home']} — {m['away']}",
                                     'swapped': res[1], 'score': round(best_s, 2)}])[-200:]
        return res

    def fon_odds(self, fs):
        out = {}
        a, b = fs.get(self.ML_CODES[0], {}).get('v'), fs.get(self.ML_CODES[1], {}).get('v')
        if isinstance(a, (int, float)) and isinstance(b, (int, float)) and a > 1 and b > 1 and not (self.NO_DRAW and 922 in fs):
            out[('1x2', None)] = [a, b]
        for fam, plist in (('total', F_TOTALS), ('ah', F_AH), ('tt1', F_TT1), ('tt2', F_TT2)):
            for x, y in plist:
                fx, fy = fs.get(x), fs.get(y)
                if not (fx and fy and isinstance(fx.get('v'), (int, float)) and isinstance(fy.get('v'), (int, float))):
                    continue
                if fx['v'] <= 1 or fy['v'] <= 1 or not isinstance(fx.get('p'), (int, float)):
                    continue
                out[(fam, round(fx['p'] / 100, 2))] = [fx['v'], fy['v']]
        return out

    def step(self, feed, pin):
        """раз в несколько секунд: одна лига Pinnacle; раз в 30 с — сверка всех баскетбольных событий Фонбета"""
        now = time.time()
        if pin is None or feed is None:
            return
        try:
            self.poll_pin(pin)
        except Exception as e:
            self.err = 'Pinnacle: ' + str(e).splitlines()[0][:120]
            return
        if now - self.last < 30:
            return
        self.last = now

        def is_bb(sid):
            sp, hops = feed.sports.get(sid), 0
            while sp and hops < 8:
                if sp.get('id') == self.FON_SPORT:
                    return True
                sp, hops = feed.sports.get(sp.get('parentId')), hops + 1
            return False
        n_ev = n_map = 0
        for ev in list(feed.events.values()):
            if ev.get('level') != 1 or ev.get('place') != 'line' or ev.get('_blocked') or ev.get('startTime', 0) < now + 60 \
                    or not is_bb(ev.get('sportId')):
                continue
            n_ev += 1
            got = self.match(ev)
            if not got:
                continue
            n_map += 1
            pid, swapped = got
            m = self.pin.get(pid) or {}
            fair = m.get('fair')
            if not fair or now - m.get('ts', 0) > 900:
                continue
            if swapped:                      # хозяева Фонбета = гости Pinnacle: развернуть цены
                fl = {}
                for (fam, ln), (p, po, ts) in fair.items():
                    if fam == '1x2':
                        fl[(fam, None)] = ([p[1], p[0]], [po[1], po[0]], ts)
                    elif fam == 'ah':
                        fl[(fam, round(-ln, 2))] = ([p[1], p[0]], [po[1], po[0]], ts)
                    elif fam in ('tt1', 'tt2'):
                        fl[('tt2' if fam == 'tt1' else 'tt1', ln)] = (p, po, ts)
                    else:
                        fl[(fam, ln)] = (p, po, ts)
                fair = fl
            for (fam, ln), odds in self.fon_odds(feed.factors.get(ev['id'], {})).items():
                fp = fair.get((fam, ln))
                if fp and ln is not None or (fp and fam == '1x2'):
                    try:
                        self.check[(ev['id'], fam, ln)] = (fair_power(odds)[0], fp[0][0], ev.get('startTime', 0))
                    except Exception:
                        pass
                if fam not in self.JOURNAL:
                    continue
                for side in (0, 1):
                    r = true_ev(fair, fam, ln, side, odds[side])
                    if r is None:
                        continue
                    ev_, pw, pp = r
                    key = (ev['id'], fam, ln if ln is not None else -999, side)
                    row = self.con.execute(f'SELECT 1 FROM {self.TABLE} WHERE fon_id=? AND fam=? AND line=? AND side=?',
                                           key).fetchone()
                    if row:
                        self.con.execute(f'UPDATE {self.TABLE} SET close_p=?, close_push=?, close_ts=? WHERE fon_id=? AND fam=?'
                                         ' AND line=? AND side=?', (pw, pp, m.get('ts'), *key))
                    elif ev_ >= 0.03 and odds[side] <= 4:
                        oc = (['П1', 'П2'][side] if fam == '1x2' else outcome_names(fam, ln)[side])
                        self.con.execute(f'INSERT INTO {self.TABLE} (fon_id, fam, line, side, outcome, teams, pin_teams, league,'
                                         ' start_ts, first_seen, odds, p_win, p_push, ev, close_p, close_push, close_ts)'
                                         ' VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                                         (*key, oc, f"{ev.get('team1')} — {ev.get('team2')}",
                                          f"{m['home']} — {m['away']}", m.get('league'), ev.get('startTime'), now,
                                          odds[side], pw, pp, ev_, pw, pp, m.get('ts')))
        for k in [k for k, v in self.check.items() if v[2] < now - 86400]:
            self.check.pop(k, None)
        self.con.execute(f'UPDATE {self.TABLE} SET clv = odds * close_p + close_push - 1 WHERE clv IS NULL AND start_ts < ?'
                         ' AND close_p IS NOT NULL', (now,))
        self.con.commit()
        self.stat = {'fon_events': n_ev, 'matched': n_map, 'pin_matchups': len(self.pin), 'pin_leagues': len(self.leagues),
                     'made': now_str()}

    def report(self):
        rows = self.con.execute(f'SELECT * FROM {self.TABLE} ORDER BY first_seen').fetchall()
        cols = [c[1] for c in self.con.execute(f'PRAGMA table_info({self.TABLE})')]
        chk = {}
        for (eid, fam, ln), (pf, pp, _st) in self.check.items():
            chk.setdefault(fam, []).append(pf - pp)
        check = {fam: {'n': len(v), 'mean_gap': sum(v) / len(v), 'abs_gap': sum(abs(x) for x in v) / len(v)}
                 for fam, v in chk.items()}
        done = [r for r in rows if r[cols.index('clv')] is not None]
        clv = [r[cols.index('clv')] for r in done]
        return {'sport': self.SPORT, 'stat': getattr(self, 'stat', None), 'error': self.err, 'match_log': self.log[-60:],
                'line_check': check, 'pin_markets': [[*k, v] for k, v in self.periods.most_common(40)],
                'n': len(rows), 'n_closed': len(done), 'clv_mean': (sum(clv) / len(clv)) if clv else None,
                'clv_pos_share': (sum(c > 0 for c in clv) / len(clv)) if clv else None,
                'rows': [dict(zip(cols, r)) for r in rows]}



class HockeyMeasure(BasketMeasure):
    """-67, хоккей. Pinnacle: «Game-period bets include overtime and penalty shootouts», победителю буллитов — один гол
    (pinnacle.com/en/future/betting-rules). Фонбет: «Исходы» 921/922/923 — с ничьей (основное время), «Итоговая победа»
    7035/7036 — без ничьей. В журнал — только итоговая победа против moneyline Pinnacle (правила совпадают по названию).
    Тоталы/форы/инд. тоталы Фонбета — только в сверку линий: если Фонбет считает их по основному времени, его шанс «больше»
    будет заметно ниже, чем у Pinnacle (тот с ОТ и буллитом)."""
    SPORT, FON_SPORT, PIN_SPORT, TABLE = 'хоккей', 2, 19, 'hk_cand'
    ML_CODES, NO_DRAW = (7035, 7036), False
    JOURNAL = {'1x2'}


def winline_event_recon(browser, wl, n=2, wait_ms=15000):
    """-68 (владелец 22.11 «да»: угловые и инд. тоталы Винлайна). Шаг 1 — разведка: открыть в отдельной вкладке страницу
    1–2 популярных футбольных матчей Винлайна, 15 с слушать websocket (сайт сам просит роспись события), записать все
    рынки этого матча (код, название из справочника, линия, кф, как бы их понял WL_MARKETS) и текст страницы — для
    сверки по отчёту. Ничего не нажимает и не отправляет. В окно и бумагу не идёт."""
    now = time.time()
    evs = [e for e in wl.line.football(live=False) if e.get('start_ts') and now + 2 * 3600 < e['start_ts'] < now + 30 * 3600]
    evs.sort(key=lambda e: -(e.get('count_add_line') or 0))
    out = []
    for e in evs[:n]:
        line, q = WinlineLine(), []
        pg = browser.new_page(locale='ru-RU')
        try:
            def on_ws(ws):
                if 'data_ng' in ws.url:
                    ws.on('framereceived', lambda pl: q.append(bytes(pl)) if isinstance(pl, (bytes, bytearray)) else None)
            pg.on('websocket', on_ws)
            pg.goto(e['url'], wait_until='domcontentloaded', timeout=60000)
            pg.wait_for_timeout(wait_ms)
            bad, kinds = 0, collections.Counter()
            for fr in q:
                try:
                    for r in line.feed(fr) or []:
                        kinds[r.get('kind')] += 1
                except Exception:
                    bad += 1
            lines = [L for L in list(line.pm_lines.values()) + list(line.live_lines.values()) if L.get('event_id') == e['id']]
            rows = []
            for L in sorted(lines, key=lambda L: (L['tip'], L['id'])):
                tl = line.tiplines.get(L['tip']) or {}
                m = WL_MARKETS.get(L['tip'])
                key = None
                try:
                    key = market_key(L['tip'], L['koef'], L['favorite'], tl) if m else None
                except Exception:
                    pass
                rows.append({'tip': L['tip'], 'name': tl.get('name') or tl.get('title'), 'koef': L.get('koef'),
                             'fav': L.get('favorite'), 'V': L.get('V'), 'as': [key[0], key[1]] if key else None})
            try:
                text = pg.inner_text('body')[:12000]
            except Exception as x:
                text = 'текст не получен: ' + str(x)[:80]
            out.append({'event': e['id'], 'url': e['url'], 'teams': f"{e['home']} — {e['away']}", 'league': e.get('league'),
                        'frames': len(q), 'bad': bad, 'kinds': dict(kinds), 'n_lines': len(rows), 'lines': rows[:400],
                        'page_text': text})
        except Exception as x:
            out.append({'event': e['id'], 'error': str(x).splitlines()[0][:200]})
        finally:
            try:
                pg.close()
            except Exception:
                pass
    return {'made': now_str(), 'events': out}


# адреса страниц правил — по памяти, не проверены: что открылось — видно в отчёте (final_url, длина текста)
# Фонбет убран (-86): его страница матча показала программе капчу; Фонбет и так заменяем
# отчёт 15:03: правила PARI прочитаны (угловые — как у Pinnacle); winline.ru/rules — только меню. С -89 не читаем
RULES_PAGES = ()
RULES_WORDS = r'углов|corner|основное время|дополнительн|овертайм|не пробит|перепод|переигр|трансляци|прерван|источник'


def rules_recon(browser, name, url, wait_ms=8000):
    """-85: текст страницы правил конторы → куски вокруг слов про угловые и время матча (сверка с правилами Pinnacle:
    угловые назначенные, но не поданные — не считаются, перебитый — один, время для угловых не указано).
    Только читает страницу, ничего не нажимает. Только в отчёт."""
    pg = browser.new_page(locale='ru-RU')
    try:
        pg.goto(url, wait_until='domcontentloaded', timeout=60000)
        pg.wait_for_timeout(wait_ms)
        txt = pg.inner_text('body')
        links = pg.eval_on_selector_all('a[href]', 'as => as.map(a => [a.href, (a.innerText || "").trim()])'
                                        '.filter(x => /правил|rules|\\.pdf/i.test(x[0] + x[1])).slice(0, 60)')
        bits = []
        for m in re.finditer(RULES_WORDS, txt, re.I):
            a = max(0, m.start() - 300)
            if bits and a < bits[-1][1]:
                continue
            bits.append((a, m.end() + 500))
        return {'bk': name, 'url': url, 'final_url': pg.url, 'len': len(txt), 'head': txt[:1500],
                'bits': [txt[a:b] for a, b in bits[:40]], 'links': links}
    except Exception as e:
        return {'bk': name, 'url': url, 'error': str(e).splitlines()[0][:200]}
    finally:
        try:
            pg.close()
        except Exception:
            pass


def bk_stats_recon(browser, con, wait_ms=12000, skip=(), target=None):
    """-76 (владелец 22.11: «у PARI есть статистика на этот матч — угловые, карточки, офсайды, — а тут она не появляется»).
    Разведка: открыть отдельной вкладкой страницу ИДУЩЕГО матча у PARI, где у нас открыта ставка, и записать, откуда
    сайт берёт статистику. Только в отчёт.
    -127 (владелец 24.11: «как много матчей без данных, хотя с сайта БК их можно взять, они там есть» — 9 матчей
    Национальной лиги Англии и Уэльса: угловых нет ни в потоке PARI, который читает программа, ни на FotMob). Разведка 25.11
    00:03 (Вулверхэмптон — Дерби) показала запрос ssis/api/v1/eventPreview — вероятный источник виджета «Статистика», но
    его ответ не записался (в нём не было искомых слов), а виджет в тексте страницы не появился. Теперь: матч, где у нас
    ставка на угловые, а угловых в потоке нет; окно шире; записываются ответы ВСЕХ запросов к серверам сайта (не только со
    словами), кадры websocket, вложенные окна (iframe); нажимается вкладка «Статистика», если она есть (только открыть
    вкладку — ни ставок, ни входа), и записывается текст после этого."""
    now = time.time()
    if target:                         # -128: (адрес, название, матч) — матч без угловых нигде, выбран corner_recon_target
        (url, title, mid), cor, hasc = target, True, False
    else:
        rows_ = con.execute(
            "SELECT p.bk_url, p.title, p.match_id, (COALESCE(p.fam, p.event) LIKE 'c!_%' ESCAPE '!') AS cor,"
            " EXISTS(SELECT 1 FROM bk_scores s WHERE s.match_id = p.match_id AND s.part = 'c') AS hasc"
            " FROM paper2 p WHERE p.status='open' AND p.bk_url LIKE 'http%' AND p.bookmaker IN ('Фонбет','PARI')"
            " AND p.start_ts < ? AND p.start_ts > ? GROUP BY p.match_id"
            " ORDER BY (cor AND NOT hasc) DESC, cor DESC, p.start_ts DESC LIMIT 6",
            (now - 10 * 60, now - 100 * 60)).fetchall()
        if not rows_:
            return None
        # -127: каждый раз другой матч (последние разведанные — в конец очереди)
        rows_ = [x for x in rows_ if x[2] not in set(skip or ())] or rows_
        url, title, mid, cor, hasc = rows_[0]
    # -86: страница матча на fon.bet показала программе капчу «вы не робот» (отчёт 22.11 10:56). Обходить не делаем;
    # виджет статистики владелец видел на PARI — номера событий у Фонбета и PARI общие, адрес тот же, меняется только сайт.
    # Если и PARI покажет проверку — разведка останавливается.
    url = re.sub(r'^https?://(www\.)?fon\.bet/', 'https://pari.ru/', url)
    seen, hits, bodies, wsf = [], [], [], []
    words = ('corner', 'угл', 'statist', 'yellow', 'offside')
    pg = browser.new_page(locale='ru-RU', viewport={'width': 1600, 'height': 1000})
    try:
        def on_resp(r):
            try:
                u = r.url
                if len(seen) < 400:
                    seen.append(u[:200])
                host = u.split('/')[2] if '//' in u else ''
                static = bool(re.search(r'\.(js|css|woff2?|svg|png|jpe?g|gif|webp|ico)(\?|$)', u.split('#')[0]))
                ct = (r.headers or {}).get('content-type', '')
                if 'json' not in ct and 'text' not in ct and 'javascript' not in ct:
                    return
                if static or 'factorsCatalog' in u or (host.startswith('cdn-') and 'locale' in u):
                    return                     # скрипты, стили, справочники рынков — не источник статистики
                body = r.text()
                if len(bodies) < 80:
                    bodies.append({'url': u[:400], 'status': getattr(r, 'status', None), 'ct': ct[:60], 'len': len(body),
                                   'body': body[:20000] if len(body) <= 300000 else body[:3000]})
                low = body[:300000].lower()
                if any(w in low for w in words) and len(hits) < 40:
                    k = max(0, min(low.find(w) for w in words if w in low) - 300)
                    hits.append({'url': u[:300], 'len': len(body), 'part': body[k:k + 2500]})
            except Exception:
                pass
        pg.on('response', on_resp)
        ws_urls = []

        def on_ws(ws):
            ws_urls.append(ws.url[:200])
            def fr(p):
                if len(wsf) < 40:
                    wsf.append({'ws': ws.url[:120], 'data': (p if isinstance(p, str) else repr(p))[:1500]})
            ws.on('framereceived', fr)
        pg.on('websocket', on_ws)
        pg.goto(url, wait_until='domcontentloaded', timeout=60000)
        pg.wait_for_timeout(wait_ms)
        try:
            text = pg.inner_text('body')[:8000]
        except Exception as x:
            text = 'текст не получен: ' + str(x)[:80]
        blocked = bool(re.search(r'не с роботом|не робот|пройдите капчу|captcha', text, re.I))
        clicked, text2 = [], ''
        if not blocked:
            try:
                loc = pg.get_by_text(re.compile('Статистик', re.I))
                for i in range(min(loc.count(), 3)):
                    el = loc.nth(i)
                    try:
                        if el.is_visible():
                            el.click(timeout=3000)
                            clicked.append((el.inner_text(timeout=2000) or '')[:60])
                            pg.wait_for_timeout(wait_ms)
                            break
                    except Exception as x:
                        clicked.append('не нажалось: ' + str(x).splitlines()[0][:80])
                text2 = pg.inner_text('body')[:12000] if clicked else ''
            except Exception as x:
                clicked.append('ошибка: ' + str(x).splitlines()[0][:100])
        try:
            frames = [f.url[:300] for f in pg.frames][:20]
        except Exception:
            frames = []
        corner_txt = [text2[max(0, m.start() - 200):m.start() + 300] for m in re.finditer('Углов', text2)][:5]
        return {'made': now_str(), 'match': title, 'match_id': mid, 'corner_bet': bool(cor), 'corners_in_stream': bool(hasc),
                'url': url, 'responses': seen, 'bodies': bodies, 'websockets': ws_urls, 'ws_frames': wsf, 'frames': frames,
                'hits': hits, 'page_text': text, 'clicked': clicked, 'page_text_after': text2, 'corner_text': corner_txt,
                'blocked': blocked}
    except Exception as x:
        return {'made': now_str(), 'match': title, 'url': url, 'error': str(x).splitlines()[0][:200]}
    finally:
        try:
            pg.close()
        except Exception:
            pass


# -81: команды бота через «/» (имена — только латиница, так требует Telegram); слова «статус»/«сайт» работают как раньше
BOT_COMMANDS = [{'command': 'status', 'description': 'как работает программа: цены, бумага'},
                {'command': 'site', 'description': 'ссылка на сайт программы для телефона'}]


class Watchdog:
    """-78, пункт 1 после Совета (владелец 22.11 «согласен»): программа сама сообщает в Telegram, что жива и что сломалось.
    - при запуске: «🔄 Программа запущена» (так видно и перезапуск после обновления/падения/сна);
    - сводка в 07:30 и 19:30 МСК: работает ли, свежесть Pinnacle и контор, бумага;
    - тревога, если Pinnacle молчит 15 мин («проверьте VPN») или контора — 10 мин; повтор не чаще раза в час;
      «✅ Починилось», когда вернулось;
    - цикл программы стоял > 5 мин (ноутбук спал) — «💤 Программа стояла с … до …»;
    - на /status (или «статус») боту — та же сводка в ответ; /site — ссылка на сайт для телефона.
    Окно не трогает. Не даёт Windows уснуть от бездействия (SetThreadExecutionState), пока программа работает;
    закрытую крышку это не отменяет — это настройка Windows."""
    SUMMARY_AT = ('07:30', '19:30')

    def __init__(self, tg, con):
        self.tg, self.con = tg, con
        self.alarms = {}            # ключ -> время последней тревоги
        self.last_tick = time.time()
        self.last_check = 0
        self.sent_summary = set()
        self.upd_offset = None
        self.last_poll = 0
        self.cmds_set = False
        self.started = time.time()
        flag, by_update = HERE / 'restart_update.flag', False
        try:
            by_update = flag.exists() and time.time() - float(flag.read_text() or 0) < 900
            flag.unlink(missing_ok=True)
        except Exception:
            pass
        if not by_update:                  # перезапуск по кнопке «Обновить» — не сообщение, это владелец сделал сам
            self.tg.send(f'🔄 Программа «Ставки» запущена в {datetime.datetime.now(MSK):%H:%M} (версия {VERSION}).')
        if os.name == 'nt':
            try:
                import ctypes
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)    # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
            except Exception:
                pass

    def problems(self, now):
        out = {}
        with STATE.lock:
            feeds = {k: dict(v) for k, v in (STATE.status.get('feeds') or {}).items()}
        pin = feeds.get('Pinnacle') or {}
        if now - self.started > 900 and (not pin.get('last_ok') or now - pin['last_ok'] > 900):
            out['pin'] = 'Нет свежих цен Pinnacle больше 15 минут — проверьте VPN на ноутбуке.'
        for name in ('PARI', 'Олимп', 'Винлайн'):
            f = feeds.get(name)
            if f is None:
                continue
            if now - self.started > 600 and (not f.get('last_ok') or now - f['last_ok'] > 600):
                out['feed:' + name] = f'Нет цен {name} больше 10 минут — сайт конторы не отвечает или сменился.'
        return out

    def summary(self, now):
        with STATE.lock:
            feeds = {k: dict(v) for k, v in (STATE.status.get('feeds') or {}).items()}
            tracked = STATE.status.get('tracked')
        lines = [f'✅ Работаю · {datetime.datetime.now(MSK):%d.%m %H:%M}' + (f' · матчей в работе {tracked}' if tracked else '')]
        for name in ('Pinnacle', 'PARI', 'Олимп', 'Винлайн'):
            f = feeds.get(name)
            if f is None:
                continue
            age = now - f['last_ok'] if f.get('last_ok') else None
            lines.append(f"{'✓' if age is not None and age < 600 else '⚠'} {name}: " +
                         ('нет данных' if age is None else f'обновлён {int(age // 60)} мин назад'))
        try:
            ps = paper_stats(self.con, 100)
            t = ps.get('simple_total') or {}
            live = sum(1 for b in ps.get('bets') or [] if b.get('status') == 'open' and b.get('start_ts', 0) <= now)
            lines.append(f"Бумага: ставок {t.get('n', 0)}, рассчитано {t.get('done', 0)}, итог {t.get('profit_rub', 0):+} ₽"
                         + (f', сейчас идут матчей с нашими ставками: {live}' if live else ''))
        except Exception:
            pass
        return '\n'.join(lines)

    def poll_commands(self, now):
        """сообщение боту «статус» → сводка в ответ (раз в 20 с смотрим новые сообщения)"""
        if not self.tg.ready() or self.tg.connecting or now - self.last_poll < 20:
            return
        self.last_poll = now
        try:
            if not self.cmds_set:      # -81 (владелец 22.11: «сделай через / команды в боте») — меню команд у поля ввода
                r = self.tg.api('setMyCommands', {'commands': BOT_COMMANDS}, timeout=15)
                self.cmds_set = bool(r.get('ok'))
            if self.upd_offset is None:                       # старые сообщения пропускаем
                r = self.tg.api('getUpdates', {'offset': -1, 'timeout': 0}, timeout=15)
                res = r.get('result') or []
                self.upd_offset = (res[-1]['update_id'] + 1) if res else 0
                return
            r = self.tg.api('getUpdates', {'offset': self.upd_offset, 'timeout': 0}, timeout=15)
            for u in r.get('result') or []:
                self.upd_offset = u['update_id'] + 1
                txt = ((u.get('message') or {}).get('text') or '').lower()
                if txt.startswith('/start') or txt.startswith('/help'):
                    self.tg.send('Команды (кнопка «Меню» слева от поля ввода):\n'
                                 + '\n'.join(f"/{c['command']} — {c['description']}" for c in BOT_COMMANDS))
                elif 'статус' in txt or 'status' in txt:
                    self.tg.send(self.summary(now))
                elif 'сайт' in txt or 'ссылк' in txt or 'site' in txt:
                    pr = PROHOD
                    if pr and pr.link:
                        self.tg.send(f'Сайт программы с телефона: {pr.link}\nПароль — тот, что вы задали в «Подробнее». '
                                     'Ссылка меняется после перезапуска программы — тогда снова /site.')
                    else:
                        self.tg.send('Сайт с телефона пока не работает: ' + ((pr and pr.why) or 'проход ещё не поднят') +
                                     '. Пароль задаётся на ноутбуке: «Подробнее» → «Вход с телефона».')
        except Exception:
            pass

    def step(self):
        now = time.time()
        gap = now - self.last_tick
        self.last_tick = now
        if gap > 300:
            a = datetime.datetime.fromtimestamp(now - gap, MSK)
            self.tg.send(f'💤 Программа стояла с {a:%H:%M} до {datetime.datetime.now(MSK):%H:%M} (ноутбук спал или завис) — '
                         'ставки за это время не отслеживались. Сейчас снова работаю.')
        self.poll_commands(now)
        if now - self.last_check < 60:
            return
        self.last_check = now
        hm = datetime.datetime.now(MSK).strftime('%H:%M')
        day = datetime.datetime.now(MSK).strftime('%d.%m')
        for at in self.SUMMARY_AT:
            if at <= hm < at[:3] + '%02d' % (int(at[3:]) + 10) and (day, at) not in self.sent_summary:
                self.sent_summary.add((day, at))
                self.tg.send(self.summary(now))
        cur = self.problems(now)
        for k, msg in cur.items():
            if now - self.alarms.get(k, 0) > 3600:
                self.alarms[k] = now
                self.tg.send('⚠ ' + msg)
        for k in [k for k in self.alarms if k not in cur]:
            self.alarms.pop(k)
            self.tg.send('✅ Починилось: ' + ('цены Pinnacle снова идут.' if k == 'pin' else f'цены {k[5:]} снова идут.'))


# -83 (владелец 22.11: BetBoom и Лига Ставок не пускают программу — защита Qrator; обходить её не делаем; «проверь вообще
# все доступные бк, посмотрим, что открывается»): легальные конторы из списка ФНС (bookmaker-ratings.ru, 22.11) кроме
# уже подключённых (Фонбет, PARI, Винлайн), не пустивших (BetBoom, Лига Ставок), не принимающих ставки (Тенниси с 01.09.2026,
# Спортбет — не онлайн). Адреса сайтов — по памяти, НЕ проверены: что открылось — видно в отчёте (final_url, текст).
# Программа заходит как есть: если сайт закрыт защитой — записываем «не пускает» и дальше не пробуем.
# Итог 22.11 (отчёт 10:56): открылись Мелбет, Олимп, Марафон, Зенит, BETTERY (платформа Фонбета — та же линия, не
# независимая); не пускает Леон; Бет-М — соединение отклонено; Бетсити — пустая страница. С -86 проверяются только
# не проверенные до конца: Балтбет и Бетсити (дольше ждём)
# отчёт 15:03: Балтбет открылся (16 ответов с данными), Бетсити — данных нет. С -89 разведка контор закончена
NEW_BK_SITES = ()
# -86, пункт 2: открывшиеся независимые конторы — страница одного матча: есть ли угловые, что за цены, откуда данные
# Итог 22.11 (отчёт 15:03): Олимп — json /api/v4/0/line/events?vids[]=<id>:&main=false (все рынки матча, ~390 КБ), угловые —
# отдельные «статистические» матчи «УГЛ А - УГЛ Б»; Марафон — 86 угловых на матч, цены только в тексте страницы; Зенит —
# угловые есть, правила угловых как у Pinnacle; Мелбет — страница матча не нашлась. Выбран Олимп (владелец «давай подключим»).
# С -89 страницы матчей больше не открываем.
EVENT_RECON_SITES = ()


def olimp_summ(body, max_groups=80):
    """-92: краткая выжимка ответа Олимпа: события (имя, чемпионат, parentId, время) и группы рынков
    (groupName, tableType, marketId, число исходов, примеры shortName/param/unprocessedName/кф)."""
    try:
        data = json.loads(body)
    except Exception:
        return None
    if not isinstance(data, list):
        data = [data]
    evs, groups = [], {}
    for it in data:
        p = it.get('payload') if isinstance(it, dict) else None
        if not isinstance(p, dict):
            continue
        lst = p.get('events') if isinstance(p.get('events'), list) else [p]
        for comp in (p.get('competitionsWithEvents') or []):
            lst = lst + list(comp.get('events') or [])
        for e in lst:
            if not isinstance(e, dict) or 'outcomes' not in e and 'team1Name' not in e:
                continue
            evs.append({k: e.get(k) for k in ('id', 'name', 'competitionId', 'competitionName', 'parentId',
                                                'startDateTime', 'outcomeCount', 'state', 'names')})
            for o in e.get('outcomes') or []:
                k = (o.get('groupName'), o.get('tableType'), o.get('marketId'))
                g = groups.setdefault(k, {'n': 0, 'ex': []})
                g['n'] += 1
                if len(g['ex']) < 4:
                    g['ex'].append([o.get('shortName'), o.get('param'), o.get('unprocessedName'), o.get('probability'),
                                    o.get('basketId')])
    out_g = sorted(groups.items(), key=lambda kv: -kv[1]['n'])[:max_groups]
    first = next((it.get('payload') for it in data if isinstance(it, dict) and isinstance(it.get('payload'), dict)), {})
    return {'ops': sorted({str(it.get('operationId')) for it in data if isinstance(it, dict)}),
            'payload_keys': sorted(first.keys())[:60] if isinstance(first, dict) else None,
            'n_events': len(evs), 'events': evs[:25],
            'groups': [{'group': k[0], 'table': k[1], 'market': k[2], **v} for k, v in out_g]}


def olimp_recon(browser, wait_ms=12000):
    """-89/-92, пункт 2 (владелец 22.11: «давай подключим» Олимп вместо Фонбета): какими запросами сайт Олимпа сам
    получает список матчей чемпионата с кф и угловые («Статистика» — отдельные матчи «УГЛ А - УГЛ Б», parentId).
    -92: в -90 страница чемпионата не открылась — на линии нет ссылок на чемпионаты, только на матчи
    (/line/futbol-1/<чемпионат-id>/<матч-id>). Теперь адрес чемпионата = адрес матча без последней части.
    Дальше — изнутри страницы сайта (как браузер сам): список чемпионатов (сколько «Статистика»), запрос списка матчей
    чемпионата с подставленным номером «статистического» чемпионата, полная роспись одного матча и одного
    «УГЛ»-матча — выжимкой (группы рынков). Только читает, ничего не нажимает. Только в отчёт."""
    from urllib.parse import urlparse
    out = {'made': now_str(), 'pages': [], 'fetches': []}
    pg = browser.new_page(locale='ru-RU', viewport={'width': 1400, 'height': 900})
    cur = {'resp': []}
    full = {}                                         # адрес → тело (для выжимки и поиска запроса чемпионата)

    def on_resp(r):
        try:
            if '/api/' in r.url and len(cur['resp']) < 40:
                b = r.text()
                full[r.url] = b
                cur['resp'].append({'url': r.url[:400], 'status': r.status, 'len': len(b), 'head': b[:3000]})
        except Exception:
            pass
    pg.on('response', on_resp)

    def fetch(url, why):
        r = pg.evaluate(PAGE_FETCH_JS, url) or {}
        t = r.get('t') or ''
        rec = {'why': why, 'url': url[:400], 'status': r.get('s'), 'len': len(t), 'head': t[:1500],
               'summ': olimp_summ(t)}
        out['fetches'].append(rec)
        return t

    def blocked(txt):
        return bool(re.search(r'не робот|капч|captcha', txt or '', re.I))
    try:
        def visit(url):
            cur['resp'] = []
            pg.goto(url, wait_until='domcontentloaded', timeout=60000)
            pg.wait_for_timeout(wait_ms)
            txt = pg.inner_text('body')
            out['pages'].append({'url': url, 'final_url': pg.url, 'responses': cur['resp'], 'text': txt[:2500],
                                 'blocked': blocked(txt)})
            return [h for h in pg.eval_on_selector_all('a[href]', 'as => as.map(a => [a.href, (a.innerText||"").trim()])')]
        links = visit('https://www.olimp.bet/line/futbol-1')
        if out['pages'][-1]['blocked']:
            return out
        comps = {}
        for h, t in links:
            parts = [x for x in (urlparse(h).path or '').split('/') if x]
            if len(parts) >= 3 and parts[0] == 'line' and parts[1] == 'futbol-1':
                comps.setdefault('https://www.olimp.bet/line/futbol-1/' + parts[2], h)
        out['comp_links'] = list(comps)[:80]
        top = next((c for c in comps if re.search(r'angli|premer', c)), next(iter(comps), None))
        out['comp_url'] = top
        if top:
            visit(top)
        if out['pages'][-1]['blocked']:
            return out
        # список чемпионатов (уже пришёл странице) → «статистические» чемпионаты
        lst = next((b for u, b in full.items() if 'line/sports-with-categories-with-competitions' in u), '')
        stat = []
        try:
            for it in json.loads(lst):
                p = it.get('payload') or {}
                if str(p.get('id')) != '1':
                    continue
                for cat in p.get('categoriesWithCompetitions') or []:
                    for c in cat.get('competitions') or []:
                        if re.search(r'статист', c.get('name') or '', re.I):
                            stat.append((c.get('eventCount') or 0, str(c.get('id')), c.get('name')))
        except Exception as e:
            out['comp_list_error'] = str(e)[:200]
        stat = sorted(set(stat), reverse=True)
        out['stat_comps'] = {'n': len(stat), 'events': sum(x[0] for x in stat), 'top': stat[:25]}
        # запрос, которым страница чемпионата получила свои матчи: адрес /api/ с номером чемпионата
        cid = re.search(r'-(\d+)$', top or '')
        cid = cid.group(1) if cid else None
        out['comp_id'] = cid
        q = [u for u in full if cid and cid in u and '/api/' in u]
        out['comp_queries'] = q[:10]
        for u in q[:3]:
            out['fetches'].append({'why': 'ответ страницы чемпионата', 'url': u[:400], 'len': len(full[u]),
                                   'summ': olimp_summ(full[u])})
        if q and stat:
            fetch(q[0].replace(cid, stat[0][1]), 'тот же запрос с номером «статистического» чемпионата')
        elif stat:                                    # страница не спросила /api/ с номером — пробуем догадки
            for g in ('competitions-with-events?vids%5B%5D={}%3A', 'sports-with-competitions-with-events?vids%5B%5D=1%3A{}'):
                fetch('https://www.olimp.bet/api/v4/0/line/' + g.format(stat[0][1]), 'догадка: матчи чемпионата')
        # полная роспись: один обычный матч и один «УГЛ»-матч
        ev = next(iter(comps.values()), None)
        m = re.search(r'-(\d+)$', urlparse(ev).path) if ev else None
        if m:
            fetch(f'https://www.olimp.bet/api/v4/0/line/events?vids%5B%5D={m.group(1)}%3A&main=false', 'роспись матча')
        ugl = None
        for f in out['fetches']:
            for e in ((f.get('summ') or {}).get('events') or []):
                if re.match(r'УГЛ ', e.get('name') or ''):
                    ugl = ugl or e.get('id')
        # -94: «Статистика тура» — не угловые матчей. «УГЛ»-матчи (угловые матча) лежат в чемпионатах «<лига>. Статистика»,
        # которых нет в списке чемпионатов; их номера — из любых ответов сайта (multigenerator), где встретился «УГЛ …»
        seen = {}
        for u, b in list(full.items()):
            for m in re.finditer(r'"competitionId":"(\d+)"[^{}]{0,200}?"competitionName":"([^"]*Статистика[^"]*)"'
                                 r'[^{}]{0,80}?(?:"parentId":"(\d+)")?[^{}]{0,120}?"name(?:s)?"', b):
                seen.setdefault(m.group(1), m.group(2))
            for m in re.finditer(r'"id":"(\d+)","eventSbId"[^\[\]]{0,600}?"name":"УГЛ [^"]*"', b):
                ugl = ugl or m.group(1)
        out['ugl_comps'] = list(seen.items())[:20]
        for scid, nm in [x for x in seen.items() if 'тура' not in x[1] and 'раунда' not in x[1]][:2]:
            t = fetch(f'https://www.olimp.bet/api/v4/0/line/competitions-with-events?vids%5B%5D={scid}%3A',
                      'угловые матчей: чемпионат ' + nm)
            if 'sample_ugl_comp' not in out and t:
                out['sample_ugl_comp'] = t[:150000]
            for f in out['fetches'][-1:]:
                for e in ((f.get('summ') or {}).get('events') or []):
                    if re.match(r'УГЛ ', e.get('name') or ''):
                        ugl = ugl or e.get('id')
        if ugl:
            fetch(f'https://www.olimp.bet/api/v4/0/line/events?vids%5B%5D={ugl}%3A&main=false', 'роспись «УГЛ»-матча')
        # -96: где взять ВСЕ чемпионаты «<лига>. Статистика» (их нет в списке чемпионатов) — пробуем запросы, считаем,
        # сколько «УГЛ»-матчей и «статистических» чемпионатов в каждом ответе (сами ответы не сохраняем — большие)
        disc = []
        for u in ('https://www.olimp.bet/api/v4/0/line/multigenerator/interval?quantity=500&minCoefficient=1.01',
                  'https://www.olimp.bet/api/v4/0/line/sports-with-competitions-with-events?vids%5B%5D=1%3A',
                  'https://www.olimp.bet/api/v4/0/line/top/sports-with-competitions-with-events?vids%5B%5D=',
                  'https://www.olimp.bet/api/v4/0/line/sports-with-categories-with-competitions?vids%5B%5D=1%3A',
                  'https://www.olimp.bet/api/v4/0/line/categories-with-competitions?vids%5B%5D=1%3A'):
            try:
                r = pg.evaluate(PAGE_FETCH_JS, u) or {}
            except Exception as e:
                disc.append({'url': u, 'error': str(e)[:150]})
                continue
            t = r.get('t') or ''
            comps = {}
            for m in re.finditer(r'"competitionId":"(\d+)"[^{}]{0,200}?"competitionName":"([^"]*Статистика[^"]*)"', t):
                comps[m.group(1)] = m.group(2)
            for m in re.finditer(r'"id":"(\d+)"[^{}]{0,120}?"names":\{"0":"([^"]*Статистика[^"]*)"', t):
                comps.setdefault(m.group(1), m.group(2))
            disc.append({'url': u, 'status': r.get('s'), 'len': len(t), 'ugl_events': len(re.findall(r'"name":"УГЛ ', t)),
                         'events': len(re.findall(r'"team1Name"', t)), 'stat_comps': len(comps),
                         'stat_sample': list(comps.items())[:15], 'head': t[:300]})
        out['discover'] = disc
        # -94: полный ответ страницы чемпионата — образец для чтения цен Олимпа (проверка разбора на настоящих данных)
        if q:
            out['sample_comp'] = full[q[0]][:450000]
    except Exception as e:
        out['error'] = str(e).splitlines()[0][:200]
    finally:
        try:
            pg.close()
        except Exception:
            pass
    return out


def bk_event_recon(browser, name, line_url, prefix, wait_ms=15000):
    """-86: страница линии футбола → самая «глубокая» ссылка с тем же началом адреса (страница матча) → 15 с записи:
    ответы json (начало и куски вокруг «углов»), кадры websocket, текст страницы (в нём видно рынки и кф).
    Только читает страницы, ничего не нажимает и не ставит. Только в отчёт."""
    from urllib.parse import urlparse
    pg = browser.new_page(locale='ru-RU', viewport={'width': 1400, 'height': 900})
    resp, wss = [], []
    rec = {'bk': name, 'line_url': line_url}
    try:
        pg.goto(line_url, wait_until='domcontentloaded', timeout=60000)
        pg.wait_for_timeout(8000)
        links = pg.eval_on_selector_all('a[href]', 'as => as.map(a => a.href)')
        cand = [h for h in links if urlparse(h).path.startswith(prefix) and '/live' not in h]
        cand.sort(key=lambda h: -len([x for x in urlparse(h).path.split('/') if x]))
        rec['links_found'] = len(cand)
        rec['event_url'] = ev = cand[0] if cand else None
        if not ev:
            rec['line_text'] = pg.inner_text('body')[:3000]
            return rec

        def on_resp(r):
            try:
                ct = (r.headers or {}).get('content-type', '')
                if ('json' in ct or 'text/plain' in ct) and len(resp) < 60:
                    b = r.text()
                    item = {'url': r.url[:300], 'status': r.status, 'len': len(b), 'head': b[:4000]}
                    sn = [b[max(0, m.start() - 150): m.end() + 250] for m in re.finditer(r'углов|corner', b, re.I)][:8]
                    if sn:
                        item['corner_snips'] = sn
                    resp.append(item)
            except Exception:
                pass

        def on_ws(ws):
            w = {'url': ws.url[:300], 'frames': []}
            wss.append(w)

            def fr(pl):
                if len(w['frames']) < 6:
                    w['frames'].append({'bin': len(pl)} if isinstance(pl, (bytes, bytearray)) else {'text': str(pl)[:3000]})
            ws.on('framereceived', fr)
        pg.on('response', on_resp)
        pg.on('websocket', on_ws)
        pg.goto(ev, wait_until='domcontentloaded', timeout=60000)
        pg.wait_for_timeout(wait_ms)
        txt = pg.inner_text('body')
        rec.update(final_url=pg.url, page_text=txt[:8000], corner_mentions=len(re.findall(r'углов', txt, re.I)),
                   responses=resp, websockets=wss)
        return rec
    except Exception as e:
        rec['error'] = str(e).splitlines()[0][:200]
        return rec
    finally:
        try:
            pg.close()
        except Exception:
            pass
BLOCK_MARKS = ('qrator', 'доступ запрещён', 'доступ запрещен', 'заблокирован системой защиты', 'just a moment',
               'checking your browser', 'ddos-guard', 'attention required', 'access denied', 'вы не робот')


def bk_verdict(site):
    """что вышло: не пускает / открылся, есть ли данные о коэффициентах (json или websocket)"""
    if site.get('error'):
        return 'не открылся: ' + site['error'][:80]
    txt = (site.get('page_text') or '').lower()
    urls = ' '.join(r.get('url', '') for r in site.get('responses') or []).lower()
    if any(m in txt for m in BLOCK_MARKS) or '__qrator' in urls or any(str(r.get('status')) in ('401', '403')
                                                                       and r.get('url', '').rstrip('/') == site.get('home', '').rstrip('/')
                                                                       for r in site.get('responses') or []):
        return 'не пускает программу (защита)'
    js = sum(1 for r in site.get('responses') or [] if r.get('len'))
    return f"открылся: ответов с данными {js}, websocket {len(site.get('websockets') or [])}"


def new_bk_recon(browser, wait_ms=25000, sites=None):
    """-78, пункт 2 после Совета (владелец 22.11: оставить PARI, вместо Фонбета — новая независимая контора;
    проверить BetBoom и Лигу Ставок). Разведка: открыть сайт, перейти на футбол, 25 с записывать, откуда страница берёт
    коэффициенты: адреса ответов (json), куски больших ответов, websocket и первые кадры, текст страницы. Ничего не
    нажимает, кроме перехода по ссылке «Футбол». Только в отчёт."""
    out = []
    for name, home in (sites if sites is not None else NEW_BK_SITES):
        resp, wss = [], []
        pg = browser.new_page(locale='ru-RU')
        try:
            def on_resp(r):
                try:
                    ct = (r.headers or {}).get('content-type', '')
                    item = {'url': r.url[:300], 'status': getattr(r, 'status', None), 'ct': ct[:60]}
                    if ('json' in ct or 'text/plain' in ct) and len(resp) < 150:
                        b = r.text()
                        item['len'] = len(b)
                        if len(b) > 1500:
                            item['head'] = b[:1500]
                    if len(resp) < 300:
                        resp.append(item)
                except Exception:
                    pass

            def on_ws(ws):
                rec = {'url': ws.url[:300], 'frames': []}
                wss.append(rec)

                def fr(pl):
                    if len(rec['frames']) < 8:
                        if isinstance(pl, (bytes, bytearray)):
                            rec['frames'].append({'bin': len(pl), 'b64': base64.b64encode(bytes(pl[:600])).decode()})
                        else:
                            rec['frames'].append({'text': str(pl)[:600]})
                ws.on('framereceived', fr)
            pg.on('response', on_resp)
            pg.on('websocket', on_ws)
            pg.goto(home, wait_until='domcontentloaded', timeout=60000)
            pg.wait_for_timeout(6000)
            links = pg.eval_on_selector_all('a[href]', 'as => as.map(a => [a.href, (a.innerText || "").trim()]).slice(0, 2000)')
            foot = next((h for h, t in links if re.search(r'football|futbol|soccer', h, re.I)), None) or \
                next((h for h, t in links if t.lower() == 'футбол'), None)
            if foot:
                pg.goto(foot, wait_until='domcontentloaded', timeout=60000)
            pg.wait_for_timeout(wait_ms)
            try:
                text = pg.inner_text('body')[:6000]
            except Exception as x:
                text = 'текст не получен: ' + str(x)[:80]
            out.append({'bk': name, 'home': home, 'football_url': foot, 'final_url': pg.url, 'responses': resp,
                        'websockets': wss, 'page_text': text})
            out[-1]['verdict'] = bk_verdict(out[-1])
        except Exception as x:
            out.append({'bk': name, 'home': home, 'error': str(x).splitlines()[0][:200], 'responses': resp[:50]})
            out[-1]['verdict'] = bk_verdict(out[-1])
        finally:
            try:
                pg.close()
            except Exception:
                pass
    return {'made': now_str(), 'sites': out}


def sports_recon(col):
    """-62, пункт «замер других видов спорта» (владелец 22.11 «давай дальше»), шаг 1 — разведка: какие виды спорта и
    рынки есть в линии Фонбета (коды ставок, примеры событий) и у Pinnacle (виды спорта и число матчей). Только в отчёт."""
    out = {}
    try:
        f = next((x for x in col.feeds if x.name == 'Фонбет'), None) or (col.feeds[0] if col.feeds else None)
        if f is not None:
            def top(sid):
                sp, hops = f.sports.get(sid), 0
                while sp and sp.get('parentId') and hops < 8:
                    nxt = f.sports.get(sp['parentId'])
                    if not nxt:
                        break
                    sp, hops = nxt, hops + 1
                return sp or {}
            now, by = time.time(), {}
            for e in list(f.events.values()):
                if e.get('level') != 1 or e.get('place') != 'line' or e.get('_blocked') or e.get('startTime', 0) < now:
                    continue
                t = top(e.get('sportId'))
                by.setdefault((t.get('id'), t.get('name')), []).append(e)
            fon = []
            for (tid, tname), evs in sorted(by.items(), key=lambda kv: -len(kv[1])):
                cnt = collections.Counter()
                for e in evs:
                    cnt.update((f.factors.get(e['id']) or {}).keys())
                smp = []
                for e in evs[:3]:
                    fs = f.factors.get(e['id']) or {}
                    smp.append({'id': e['id'], 'teams': f"{e.get('team1', '')} — {e.get('team2', '')}",
                                'segment': (f.sports.get(e.get('sportId')) or {}).get('name'),
                                'factors': {str(k): [v.get('v'), v.get('p'), v.get('pt')] for k, v in list(fs.items())[:80]},
                                'kids': [k.get('name') for k in f.events.values() if k.get('parentId') == e['id']][:12]})
                fon.append({'sport_id': tid, 'sport': tname, 'events': len(evs), 'top_codes': cnt.most_common(60),
                            'samples': smp})
            out['fonbet'] = fon[:15]
    except Exception as e:
        out['fonbet_error'] = str(e)[:200]
    try:
        out['pinnacle_sports'] = [{'id': x.get('id'), 'name': x.get('name'), 'matchups': x.get('matchupCount')}
                                  for x in col.pin.get('/sports') if x.get('matchupCount')]
    except Exception as e:
        out['pinnacle_error'] = str(e)[:200]
    return out


def corner_calib(con, days=5):
    """-113 (штурм 22.11: «прав ли Pinnacle на угловых» — главный пробел): по ВСЕМ матчам с угловыми у Pinnacle (не только
    нашим ставкам) — последняя цена Pinnacle до начала на половинных линиях (тотал, инд. тоталы, тотал 1-го тайма угловых)
    и фактические угловые (FotMob/Sofascore, иначе лайв Фонбета/PARI — как bk_result). Сводка «ожидалось / вышло» по корзинам."""
    now = time.time()
    out, summ = [], {}
    q = con.execute("SELECT DISTINCT p.match_id, m.start_ts, m.league FROM pin p JOIN matches m ON m.match_id = p.match_id"
                    " WHERE p.market IN ('c_total', 'c_tt1', 'c_tt2', 'ch_total') AND m.start_ts BETWEEN ? AND ?",
                    (now - days * 86400, now - 3 * 3600)).fetchall()
    for mid, st, league in q:
        hc = ac = src = None
        r = con.execute('SELECT c1, c2 FROM ext_scores WHERE match_id=? AND done=1 AND c1 IS NOT NULL', (mid,)).fetchone()
        if r:
            hc, ac, src = r[0], r[1], 'ext'
        else:
            sc = {p: (a, b, ts, cm) for p, a, b, ts, cm in
                  con.execute('SELECT part, s1, s2, ts, comment FROM bk_scores WHERE match_id=?', (mid,))}
            res = con.execute('SELECT home, away FROM results WHERE match_id=?', (mid,)).fetchone() or \
                con.execute('SELECT ft1, ft2 FROM ext_scores WHERE match_id=? AND done=1 AND ft1 IS NOT NULL', (mid,)).fetchone()
            if res and 'c' in sc and 'ft' in sc and tuple(sc['ft'][:2]) == tuple(res) and sc['c'][2] >= st + 105 * 60:
                hc, ac, src = sc['c'][0], sc['c'][1], 'bk'
        ccom = None
        cm = con.execute("SELECT comment FROM bk_scores WHERE match_id=? AND part='c' ORDER BY ts DESC LIMIT 1", (mid,)).fetchone()
        if cm:
            ccom = (cm[0] or '')[:80]
        lines = []
        for market in ('c_total', 'c_tt1', 'c_tt2', 'ch_total'):
            row = con.execute('SELECT raw FROM pin WHERE match_id=? AND market=? AND ts<=? ORDER BY ts DESC LIMIT 1',
                              (mid, market, st)).fetchone()
            if not row:
                continue
            try:
                for names, po in json.loads(row[0]):
                    l = line_of(names[0])
                    po = [float(x) for x in po]
                    if l is None or abs(l % 1 - 0.5) > 1e-9 or len(po) != 2 or min(po) <= 1:
                        continue
                    p = fair_power(po)[0]           # шанс «Больше»
                    lines.append([market, l, round(p, 4)])
                    if hc is not None and market != 'ch_total':
                        x = {'c_total': hc + ac, 'c_tt1': hc, 'c_tt2': ac}[market]
                        b = summ.setdefault(market, {}).setdefault(str(min(9, int(p * 10)) / 10), [0, 0.0, 0])
                        b[0] += 1
                        b[1] += p
                        b[2] += 1 if x > l else 0
            except Exception:
                continue
        if lines:
            out.append({'match_id': mid, 'start_ts': st, 'league': league, 'hc': hc, 'ac': ac, 'src': src,
                        'c_comment': ccom, 'lines': lines})
    for market, bins in summ.items():
        for k, (n, pe, w) in bins.items():
            bins[k] = {'n': n, 'ожидалось': round(pe / n, 3), 'вышло': round(w / n, 3)}
    return {'matches': len(out), 'with_result': sum(1 for o in out if o['hc'] is not None), 'summary': summ, 'rows': out}


REPORT_PROG = {'pct': 0, 'stage': '', 'ts': 0}     # -150: ход сборки отчёта — для полоски в окне


def report_prog(pct, stage):
    REPORT_PROG.update(pct=pct, stage=stage, ts=time.time())


def file_tail(name, n=40000):
    try:
        b = (HERE / name).read_bytes()
        return b[-n:].decode('utf-8', 'replace')
    except Exception:
        return ''


def build_report(con):
    """«Отчёт для разработки» (владелец 21.11): всё, что программа считает для себя, — одним файлом .zip с report.json.
    Владелец присылает его в чат, разработка смотрит, держится ли перевес вживую."""
    report_prog(2, 'таблица ставок')

    def rows(sql, args=()):
        cur = con.execute(sql, args)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    snap = STATE.snapshot()
    ps = paper_stats(con, STATS_STAKE)
    report_prog(25, 'все ставки и журнал цен')
    rep = {'version': VERSION, 'made': now_str(), 'made_ts': time.time(),
           'status': _no_secrets(snap.get('status')),
           'universe': getattr(STATE, 'universe', None),           # -176: замер матчей суток (в окно не отдаётся)
           'values_now': _no_secrets(snap.get('values')),
           'paper_stats': ps,
           'paper2': rows('SELECT * FROM paper2 ORDER BY id'),
           'cand': rows('SELECT * FROM cand ORDER BY first_seen'),
           'ext_scores': rows('SELECT * FROM ext_scores'),
           'bk_scores_parts': rows('SELECT part, COUNT(*) AS n FROM bk_scores GROUP BY part'),
           # -82: по матчам с открытыми ставками — что видел лайв конторы и что дал odds.ru (22.11 угловые Чоннам — Ансан
           # «ждём результат», а по отчёту не понять, был ли счёт угловых в лайве PARI)
           'open_bk_scores': rows("SELECT * FROM bk_scores WHERE match_id IN (SELECT match_id FROM paper2 WHERE status='open')"),
           'manual_scores': rows('SELECT * FROM manual_scores'),
           'open_results': rows("SELECT * FROM results WHERE match_id IN (SELECT match_id FROM paper2 WHERE status='open')"),
           'counts': {t: con.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]
                      for t in ('matches', 'results', 'stats', 'pin', 'bk_events', 'bk_scores')},
           'sofa_link': rows('SELECT * FROM sofa_link'), 'ext_error': ExtStatsLastError(),
           'bet_matches': rows('SELECT * FROM matches WHERE match_id IN (SELECT match_id FROM paper2)'),
           'sofa_log': getattr(getattr(COLLECTOR, 'ext', None), 'sofa_log', []),
           'ext_checks': getattr(COLLECTOR, 'ext_checks', []),
           'synth': dict(getattr(COLLECTOR, 'synth_stat', None) or {},     # -179: матчи не из списка odds.ru
                         matches=rows('SELECT * FROM matches WHERE match_id < 0 ORDER BY start_ts DESC LIMIT 300'),
                         results=rows('SELECT * FROM results WHERE match_id < 0 ORDER BY ts DESC LIMIT 300'),
                         live=rows("SELECT * FROM bk_scores WHERE match_id < 0 AND part='ft' ORDER BY ts DESC LIMIT 300"),
                         dups=getattr(COLLECTOR, 'synth_dups', [])),
           'fm_miss': getattr(getattr(COLLECTOR, 'ext', None), 'fm_miss', []),
           # -164: ответы FotMob/Sofascore по видам запроса, свои запросы сайта, переоткрытия страницы FotMob
           'ext_http': getattr(getattr(COLLECTOR, 'ext', None), 'http', {}),
           'site_api': getattr(getattr(COLLECTOR, 'ext', None), 'site_api', {}),
           'fm_reopens': getattr(getattr(COLLECTOR, 'ext', None), 'fm_reopens', []),
           'hang_log': file_tail('hang.txt'), 'crash_log': file_tail('crash.txt'), 'log_tail': file_tail('log.txt', 30000)}
    report_prog(45, 'разведка и источники счёта')
    rep['oddsru_rejected'] = dict(list(getattr(COLLECTOR, 'rejected', {}).items())[-30:])
    rep['sports_recon'] = getattr(COLLECTOR, 'recon_data', None)
    rep['winline_event_recon'] = getattr(COLLECTOR, 'wl_recon', None)
    rep['bk_stats_recon'] = getattr(COLLECTOR, 'bk_stats', None)
    rep['bk_stats_hist'] = getattr(COLLECTOR, 'bk_stats_hist', [])
    # -128: откуда брались угловые идущих матчей с нашей ставкой на угловые (подсобытие / табло потока / табло матча / нигде)
    # и что было на табло матча, где угловых нет (cdet.kinds) — ответ, есть ли угловые у Национальной лиги и т.п. вообще
    try:
        cs = dict(getattr(COLLECTOR, 'csrc', {}) or {})
        cd = dict(getattr(COLLECTOR, 'cdet', {}) or {})
        rep['corner_live'] = {
            'by_src': dict(collections.Counter(str(v.get('src')) for v in cs.values())),
            'matches': [dict(v, match_id=k, detail=cd.get(k)) for k, v in
                        sorted(cs.items(), key=lambda kv: -(kv[1].get('ts') or 0))][:80]}
    except Exception as e:
        rep['corner_live'] = {'error': str(e)[:200]}
    # -127: что дал FotMob в лайве по открытым ставкам и как прошли его опросы (угловые в окне у идущих матчей)
    rep['open_ext_live'] = rows("SELECT * FROM ext_live WHERE match_id IN (SELECT match_id FROM paper2 WHERE status='open'"
                                " OR settled > ?)", (time.time() - 6 * 3600,))
    rep['fml_stat'] = getattr(COLLECTOR, 'fml_stat', None)
    rep['rules_recon'] = getattr(COLLECTOR, 'rules', None)
    rep['bk_event_recon'] = getattr(COLLECTOR, 'evr', None)
    rep['olimp_recon'] = getattr(COLLECTOR, 'olimp', None)
    of = next((x for x in getattr(COLLECTOR, 'feeds', []) if x.name == 'Олимп'), None)
    if of is not None:                                  # -97: Олимп в журнале CLV — сколько видит и сопоставил
        rep['olimp_feed'] = dict(of.stat, events=len(of.ev), corners=len(of.cev), blocked=of.blocked,
                                 matched=sum(1 for v in of.match_map.values() if v), last_error=of.last_error,
                                 fails=of.fails, comps=len(of.comp_start))
    rep['new_bk_recon'] = getattr(COLLECTOR, 'new_bk', None)
    # -84, пункт 3: где цена Pinnacle к началу сдвинулась больше чем на 15% — история её цены и с каким матчем Pinnacle
    # он сопоставлен (22.11: Мельбурн Виктори 1.40 → 2.13 — проверить, не чужой ли матч)
    try:
        jumps = rows('SELECT DISTINCT match_id, COALESCE(fam, CASE WHEN market_name = \'1Х2\' THEN \'1x2\' ELSE \'total\' END)'
                     ' AS fam FROM cand WHERE closing_fair > 0 AND fair > 0 AND ABS(fair / closing_fair - 1) > 0.15 LIMIT 40')
        pm = {}
        pin = getattr(COLLECTOR, 'pin', None)
        if pin is not None:
            for pid, mm in list(pin.match_map.items()):
                if mm:
                    r = pin.regular.get(pid) or {}
                    pm[mm[0]] = {'pin_id': pid, 'home': r.get('home'), 'away': r.get('away'), 'swapped': mm[1],
                                 'league': (pin.leagues.get(r.get('league')) or {}).get('name')}
        for j in jumps:
            j['pin_match'] = pm.get(j['match_id'])
            j['history'] = [[t, raw[:600]] for t, raw in con.execute(
                'SELECT ts, raw FROM pin WHERE match_id=? AND market=? ORDER BY ts DESC LIMIT 25',
                (j['match_id'], db_market(j['fam'])))]
        rep['pin_jumps'] = jumps
    except Exception as e:
        rep['pin_jumps'] = {'error': str(e)[:200]}
    try:
        ex = rows('SELECT * FROM expr ORDER BY id')
        summ = {}
        for e in ex:
            if not e['size']:
                continue
            s = summ.setdefault((e.get('kind') or '') + str(e['size']), {'n': 0, 'done': 0, 'wins': 0, 'stake': 0, 'ret': 0.0, 'ret_tax': 0.0,
                                                 'ev_prod_mean': 0.0})
            s['n'] += 1
            s['ev_prod_mean'] += e['ev_prod'] or 0
            if e['status'] in ('выигрыш', 'проигрыш', 'возврат') and e['mult'] is not None:
                m = e['mult']
                s['done'] += 1
                s['stake'] += 1
                s['wins'] += 1 if m > 1 else 0
                s['ret'] += m
                s['ret_tax'] += m - NDFL_RATE * max(0.0, m - 1)
        for s in summ.values():
            s['ev_prod_mean'] = round(s['ev_prod_mean'] / max(1, s['n']), 4)
            s['roi'] = round(s['ret'] / s['stake'] - 1, 4) if s['stake'] else None
            s['roi_tax'] = round(s['ret_tax'] / s['stake'] - 1, 4) if s['stake'] else None
        rep['expr'] = {'summary': summ, 'rows': ex}
    except Exception as e:
        rep['expr'] = {'error': str(e)[:200]}
    try:                                       # -130: держится ли цена Олимпа через 60/90/120 с (ноги А/Б, ставки «У»)
        rep['leg_check'] = {'summary': {k: hold_stats(con, k) for k in ('ЭА', 'ЭБ', 'У')},
                            'rows': rows('SELECT * FROM leg_check ORDER BY id DESC LIMIT 400')}
    except Exception as e:
        rep['leg_check'] = {'error': str(e)[:200]}
    report_prog(70, 'проверка угловых Pinnacle')
    try:
        rep['corner_calib'] = corner_calib(con)
    except Exception as e:
        rep['corner_calib'] = {'error': str(e)[:200]}
    for key, attr in (('basketball', 'bb'), ('hockey', 'hk')):
        sm = getattr(COLLECTOR, attr, None)
        if sm is not None:
            try:
                rep[key] = sm.report()
            except Exception as e:
                rep[key] = {'error': str(e)[:200]}    # собирается в потоке программы (браузер — не из окна)
    report_prog(85, 'упаковка в файл')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('report.json', json.dumps(rep, ensure_ascii=False, default=str))
    report_prog(100, 'готово')
    return buf.getvalue()


PIN_STATE = HERE / 'pin_state.pkl'


def save_pin_state(pin):
    """-91: перед перезапуском для обновления — цены Pinnacle и сопоставление матчей на диск (каждая цена — со своим
    временем, после запуска свежесть проверяется как обычно; файл старше 15 мин не берётся)"""
    import pickle
    with pin.lock:
        data = {'saved': time.time(), 'leagues': pin.leagues, 'regular': pin.regular, 'special': pin.special,
                'match_map': pin.match_map, 'fair': pin.fair, 'fair_parts': pin.fair_parts, 'fair_league': pin.fair_league,
                'taken': pin.taken, 'taken_sc': pin.taken_sc, 'pin_written': pin.pin_written}
        blob = pickle.dumps(data)
    tmp = PIN_STATE.with_suffix('.tmp')
    tmp.write_bytes(blob)
    os.replace(tmp, PIN_STATE)


def load_pin_state(pin, max_age=900):
    import pickle
    if not PIN_STATE.exists():
        return 0
    try:
        data = pickle.loads(PIN_STATE.read_bytes())
    finally:
        try:
            PIN_STATE.unlink()                 # только один раз — при следующем обычном запуске не подхватится
        except Exception:
            pass
    if time.time() - data.get('saved', 0) > max_age:
        return 0
    with pin.lock:
        for k in ('leagues', 'regular', 'special', 'match_map', 'fair', 'fair_parts', 'fair_league', 'taken', 'taken_sc',
                  'pin_written'):
            getattr(pin, k).update(data.get(k) or {})
        pin.pending |= set(pin.fair)           # основной цикл перенесёт их в окно, как только появится список матчей
    return len(pin.fair)


def strip_page(text):
    """текст программы без окна (PAGE) и номера версии — по нему видно, менялось ли что-то кроме окна"""
    text = re.sub(r'^PAGE = r""".*?"""', 'PAGE = …', text, count=1, flags=re.S | re.M)
    return re.sub(r'^VERSION = "[^"]*"', 'VERSION = …', text, count=1, flags=re.M)


def hot_update():
    """-91: скачать новую версию; если поменялись только окно (PAGE) и номер версии — записать файл и подменить окно
    на ходу, без перезапуска. Иначе — False (обычный перезапуск через Stavki.bat)."""
    import ast
    url = REPO_RAW + 'stavki.py?t=' + str(int(time.time()))
    req = urllib.request.Request(url, headers={'Cache-Control': 'no-cache'})
    with urllib.request.urlopen(req, timeout=30) as r:
        new = r.read().decode('utf-8')
    compile(new, 'stavki.py', 'exec')
    cur = (HERE / 'stavki.py').read_text(encoding='utf-8')
    if strip_page(new) != strip_page(cur):
        return False
    vals = {}
    for node in ast.parse(new).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id in ('PAGE', 'VERSION'):
            vals[node.targets[0].id] = ast.literal_eval(node.value)
    if set(vals) != {'PAGE', 'VERSION'} or vkey(vals['VERSION']) <= vkey(VERSION):
        return False
    tmp = HERE / 'stavki_hot.tmp'
    tmp.write_text(new, encoding='utf-8')
    os.replace(tmp, HERE / 'stavki.py')
    globals()['PAGE'], globals()['VERSION'] = vals['PAGE'], vals['VERSION']
    with STATE.lock:
        STATE.status['version'] = vals['VERSION']
        STATE.status['update_available'] = None
    log(f'обновлено без перезапуска до {vals["VERSION"]}: поменялось только окно')
    return True


def remote_version():
    url = REPO_RAW + 'stavki.py?t=' + str(int(time.time()))
    req = urllib.request.Request(url, headers={'Cache-Control': 'no-cache'})
    with urllib.request.urlopen(req, timeout=20) as r:
        text = r.read().decode('utf-8', 'replace')
    m = re.search(r'^VERSION = "([^"]+)"', text, re.M)
    return m.group(1) if m else None


def vkey(v):
    return tuple(int(x) for x in re.findall(r'\d+', v))


def update_checker():
    """Раз в минуту смотрит, есть ли на GitHub версия новее. Если есть — в окне появляется кнопка «Обновить»."""
    while True:
        try:
            rv = remote_version()
            if rv and vkey(rv) > vkey(VERSION):
                with STATE.lock:
                    if STATE.status['update_available'] != rv:
                        log(f'есть новая версия: {rv}')
                    STATE.status['update_available'] = rv
        except Exception as e:
            log(f'проверка обновлений не удалась: {str(e).splitlines()[0][:120]}')
        for _ in range(60):               # раз в минуту или сразу по кнопке
            if STATE.status.get('check_now'):
                STATE.status['check_now'] = False
                break
            time.sleep(1)


# ---------------------------------------------------------------- Telegram (просьба владельца 21.11)

class Telegram:
    """Уведомления о новых ставках основного способа (Б, цена с сайта конторы). Ключ бота и номер чата —
    в config.json; подключение — кнопкой в окне программы."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.q = []
        self.lock = threading.Lock()
        self.connecting = False
        threading.Thread(target=self.loop, daemon=True).start()

    def api(self, method, params, timeout=20):
        token = self.cfg.get('telegram_token', '')
        req = urllib.request.Request(f'https://api.telegram.org/bot{token}/{method}',
                                     data=json.dumps(params).encode('utf-8'),
                                     headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode('utf-8'))

    def ready(self):
        return bool(self.cfg.get('telegram_token') and self.cfg.get('telegram_chat_id'))

    def send(self, text):
        if self.ready():
            with self.lock:
                self.q.append(text)

    def loop(self):
        while True:
            time.sleep(1)
            with self.lock:
                batch, self.q = self.q[:5], self.q[5:]
            for text in batch:
                try:
                    self.api('sendMessage', {'chat_id': self.cfg['telegram_chat_id'], 'text': text,
                                             'disable_web_page_preview': True})
                    set_tg('подключён', ok=True)
                except Exception as e:
                    set_tg('не отправилось: ' + str(e).splitlines()[0][:120], ok=False)
                time.sleep(1)

    def connect(self, token):
        """владелец вставил ключ бота и написал боту что угодно — находим чат и запоминаем"""
        if self.connecting:
            return
        self.connecting = True
        self.cfg['telegram_token'] = token.strip()
        self.cfg['telegram_chat_id'] = ''
        set_tg('проверяю ключ…', ok=None)
        try:
            me = self.api('getMe', {})
            name = (me.get('result') or {}).get('username', '?')
            set_tg(f'ключ подходит (бот @{name}). Откройте этого бота в Telegram и напишите ему «старт» — жду 3 минуты', ok=None)
            t_end = time.time() + 180
            offset = 0
            while time.time() < t_end:
                upd = self.api('getUpdates', {'offset': offset, 'timeout': 20}, timeout=30)
                for u in upd.get('result') or []:
                    offset = u['update_id'] + 1
                    msg = u.get('message') or {}
                    chat = (msg.get('chat') or {}).get('id')
                    if chat:
                        self.cfg['telegram_chat_id'] = chat
                        save_config_keys({'telegram_token': self.cfg['telegram_token'], 'telegram_chat_id': chat})
                        self.api('sendMessage', {'chat_id': chat, 'text': 'Программа «Ставки» подключена. Сюда будут '
                                                 'приходить ставки основного способа, как только они появятся.'})
                        set_tg('подключён', ok=True)
                        log('Telegram подключён')
                        return
            set_tg('боту так и не написали — нажмите «Подключить» ещё раз', ok=False)
        except Exception as e:
            set_tg('ключ не подошёл или Telegram недоступен: ' + str(e).splitlines()[0][:120], ok=False)
        finally:
            self.connecting = False


def set_tg(text, ok):
    with STATE.lock:
        STATE.status['telegram'] = {'text': text, 'ok': ok}


def strat_min_ev(code, v):
    """-146: перевес, от которого способ берёт ставку (для «брать, если кф не ниже» в Telegram)"""
    if code in ('У', 'Ф'):
        return max(0.05, 0.15 * (1 - (v.get('chance') or 0.5)) + 0.04)
    return 0.05


def tg_text(v, code):
    bet, where = bet_info(v)
    bet = f'{bet_kind(event_of(v))[0]}: {bet}'
    start = datetime.datetime.fromtimestamp(v['start_ts'], MSK).strftime('%d.%m %H:%M')
    return (f"{v['bookmaker']}: {bet} — кф {v['odds']}\n{v.get('match', '')}, {start} МСК\n"
            f"шанс ~{round(100 * v['chance'])}% · перевес +{100 * v['ev']:.1f}%\n"
            f"брать, если кф не ниже {((1 + strat_min_ev(code, v) - (v.get('p_push') or 0)) / v['p_win'] if v.get('p_win') else v['fair'] * (1 + strat_min_ev(code, v))):.2f}"
            + (f"\n{v['bk_url']}" if v.get('bk_url') else ''))


def save_config_keys(upd):
    p = HERE / 'config.json'
    try:
        cur = json.loads(p.read_text(encoding='utf-8')) if p.exists() else {}
    except Exception:
        cur = {}
    cur.update(upd)
    p.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding='utf-8')


TG = None


# ---------------------------------------------------------------- статистика матчей (football-data.co.uk)

FD_DIVS = ['E0', 'E1', 'E2', 'E3', 'EC', 'SC0', 'SC1', 'SC2', 'SC3', 'D1', 'D2', 'I1', 'I2', 'SP1', 'SP2',
           'F1', 'F2', 'N1', 'B1', 'P1', 'T1', 'G1']
FD_URL = 'https://www.football-data.co.uk/mmz4281/{season}/{div}.csv'
FD_COLS = ['FTHG', 'FTAG', 'HTHG', 'HTAG', 'HC', 'AC', 'HY', 'AY', 'HF', 'AF', 'HS', 'AS', 'HST', 'AST']


def fd_season(dt):
    y = dt.year if dt.month >= 7 else dt.year - 1
    return f'{y % 100:02d}{(y + 1) % 100:02d}'


def fd_parse(text, div):
    """строки CSV football-data → кортежи для таблицы stats (дата — ГГГГ-ММ-ДД)"""
    import csv
    import io
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        try:
            d = r.get('Date') or ''
            dd, mm, yy = d.split('/')
            yy = ('20' + yy) if len(yy) == 2 else yy
            vals = []
            for c in FD_COLS:
                x = (r.get(c) or '').strip()
                vals.append(int(float(x)) if x else None)
            if vals[0] is None or not r.get('HomeTeam'):
                continue
            out.append((div, f'{yy}-{int(mm):02d}-{int(dd):02d}', r['HomeTeam'].strip(), r['AwayTeam'].strip(), *vals))
        except (ValueError, KeyError, AttributeError):
            continue
    return out


def stats_loop():
    """раз в 6 часов скачивает таблицы текущего сезона 22 лиг; своя связь с базой (отдельный поток)"""
    while True:
        con = None
        try:
            con = db_connect()
            season = fd_season(datetime.datetime.now(MSK))
            n, errs = 0, []
            for div in FD_DIVS:
                try:
                    req = urllib.request.Request(FD_URL.format(season=season, div=div),
                                                 headers={'User-Agent': 'Mozilla/5.0'})
                    with urllib.request.urlopen(req, timeout=40) as r:
                        raw = r.read()
                    try:
                        text = raw.decode('utf-8-sig')
                    except UnicodeDecodeError:
                        text = raw.decode('latin-1')
                    rows = fd_parse(text, div)
                    con.executemany('INSERT OR REPLACE INTO stats VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', rows)
                    con.commit()
                    n += len(rows)
                except Exception as e:
                    errs.append(f'{div}: {str(e).splitlines()[0][:60]}')
                time.sleep(2)
            total = con.execute('SELECT COUNT(*) FROM stats').fetchone()[0]
            with STATE.lock:
                STATE.status['stats'] = {'last_ok': time.time() if n else None, 'rows': total,
                                         'error': '; '.join(errs[:3]) if errs else ''}
            log(f'статистика матчей: загружено {n} строк из {len(FD_DIVS) - len(errs)} лиг, всего в базе {total}')
        except Exception as e:
            with STATE.lock:
                STATE.status['stats'] = {'last_ok': None, 'rows': 0, 'error': str(e).splitlines()[0][:120]}
        finally:
            if con:
                con.close()
        time.sleep(6 * 3600)


# -94 (владелец 22.11: «надо автозапуск программы после перезагрузки ноута, как у софта по монтажу роликов»): ярлык
# Stavki.bat в папке автозагрузки Windows (как avtozapusk.py программы роликов). Ярлык (.lnk), а не .bat: путь к папке
# бывает с русскими буквами; ярлык делает сама Windows (WScript.Shell через PowerShell), путь — переменной окружения.
# Срабатывает, когда в Windows вошли; окно Stavki.bat — свёрнутым. По умолчанию включено, выключается в «Подробнее».
AUTOSTART_LNK = 'Stavki.lnk'
AUTOSTART_PS = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:ST_LNK);"
                "$s.TargetPath = $env:ST_TARGET; $s.WorkingDirectory = $env:ST_DIR;"
                "$s.WindowStyle = 7; $s.Save()")


def autostart_path():
    appdata = os.environ.get('APPDATA')
    if sys.platform != 'win32' or not appdata:
        return None
    return Path(appdata) / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs' / 'Startup' / AUTOSTART_LNK


def autostart_set(on):
    """Привести автозагрузку к настройке. '' — получилось, иначе — почему нет."""
    y = autostart_path()
    if y is None:
        return 'автозапуск умеет только Windows'
    if not on:
        try:
            y.unlink()
        except FileNotFoundError:
            pass
        except Exception as e:
            return f'не удалось убрать ярлык: {e}'
        return ''
    if y.exists():
        return ''
    try:
        y.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', AUTOSTART_PS],
                           env=dict(os.environ, ST_LNK=str(y), ST_TARGET=str(HERE / 'Stavki.bat'), ST_DIR=str(HERE)),
                           capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
                           creationflags=0x08000000)
    except Exception as e:
        return f'не удалось создать ярлык: {e}'
    if r.returncode or not y.exists():
        tail = (r.stderr or r.stdout or '').strip().splitlines()[-1:]
        return 'не удалось создать ярлык' + (f': {tail[0]}' if tail else '')
    return ''


def autostart_apply(on):
    why = autostart_set(on)
    y = autostart_path()
    with STATE.lock:
        STATE.status['autostart'] = {'on': bool(y and y.exists()), 'want': bool(on), 'why': why}
    if why:
        log('автозапуск: ' + why)


def load_config():
    p = HERE / 'config.json'
    cfg = dict(DEFAULT_CONFIG)
    if p.exists():
        try:
            cfg.update(json.loads(p.read_text(encoding='utf-8')))
        except Exception as e:
            print('config.json не прочитан, беру настройки по умолчанию:', e)
    else:
        p.write_text(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2), encoding='utf-8')
    # -115: 8765 — привычный адрес программы монтажа владельца. Две программы на одном
    # адресе мешали друг другу (24.11: монтаж не открывался). Старый config.json переводим на 8770.
    if cfg.get('port') == MONTAZH_PORT:
        cfg['port'] = DEFAULT_CONFIG['port']
        try:
            save_config_keys({'port': cfg['port']})
            print(f'Адрес программы сменён на {cfg["port"]}: {MONTAZH_PORT} занят программой монтажа.')
        except Exception as e:
            print('не смог записать новый адрес в config.json:', e)
    return cfg


# -156 (владелец 02.12: «тут вот есть python, а его работу как-то можно облегчить? От чего это зависит?»): замер, на что
# уходит процессор самой программы. (1) По каждому потоку программы — сколько процессора он взял за 10 мин (у Windows —
# GetThreadTimes, у Linux — /proc/self/task): это точно. (2) Где именно: отдельный поток 20 раз в секунду смотрит, в какой
# строке сейчас каждый поток; строки ожидания (сон, ответ сети/браузера) отбрасываются, остальные считаются местом работы
# (функция программы ← функция внутри) — это приблизительно. Раз в 10 мин — сводка в status.py_load (в отчёт).
# Сам замер берёт меньше 1% ядра. Поведение программы не меняет.
PY_WAIT = {'sleep', 'select', 'poll', '_poll', 'epoll', 'wait', '_wait', 'acquire', 'recv', 'recv_into', 'readinto', 'accept',
           'read', 'readline', '_run_once', 'serve_forever', 'switch', '_worker', 'run_forever', 'getaddrinfo',
           'create_connection', 'connect', 'do_handshake'}
PY_WAIT_LINE = re.compile(r'sleep\(|\.recv|\.accept\(|\.wait\(|wait_for|select\(|urlopen\(|\.join\(|getresponse\(')


def thread_cpu(native_id):
    """процессорное время потока (с) по его системному номеру; None — не удалось"""
    try:
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.windll.kernel32
            k32.OpenThread.restype = wintypes.HANDLE
            k32.OpenThread.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            h = k32.OpenThread(0x0800, False, native_id)          # THREAD_QUERY_LIMITED_INFORMATION
            if not h:
                return None
            try:
                ft = [wintypes.FILETIME() for _ in range(4)]
                if not k32.GetThreadTimes(h, *[ctypes.byref(x) for x in ft]):
                    return None
                return sum(((x.dwHighDateTime << 32) | x.dwLowDateTime) for x in ft[2:]) / 1e7
            finally:
                k32.CloseHandle(h)
        with open(f'/proc/self/task/{native_id}/stat') as f:
            parts = f.read().rsplit(')', 1)[1].split()
        return (int(parts[11]) + int(parts[12])) / os.sysconf('SC_CLK_TCK')
    except Exception:
        return None


def proc_mem_mb(pid):
    """-157: память процесса (МБ): рабочий набор и выделенная им (Windows — K32GetProcessMemoryInfo, Linux — /proc)"""
    try:
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes

            class PMC(ctypes.Structure):
                _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD)] + [
                    (n, ctypes.c_size_t) for n in ('PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage',
                                                   'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage',
                                                   'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage',
                                                   'PrivateUsage')]
            k32 = ctypes.windll.kernel32
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            h = k32.OpenProcess(0x1000 | 0x0010, False, pid)
            if not h:
                return None
            try:
                c = PMC()
                c.cb = ctypes.sizeof(PMC)
                if not k32.K32GetProcessMemoryInfo(h, ctypes.byref(c), c.cb):
                    return None
                return {'ws': round(c.WorkingSetSize / 2 ** 20), 'private': round(c.PrivateUsage / 2 ** 20)}
            finally:
                k32.CloseHandle(h)
        with open(f'/proc/{pid}/status') as f:
            st = dict(l.split(':', 1) for l in f if ':' in l)
        return {'ws': round(int(st['VmRSS'].split()[0]) / 1024), 'private': round(int(st.get('RssAnon', '0 kB').split()[0]) / 1024)}
    except Exception:
        return None


def proc_table():
    """-158: все процессы машины: {pid: (родитель, имя в нижнем регистре)} (Windows — Toolhelp32, Linux — /proc)"""
    out = {}
    try:
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes

            class PE(ctypes.Structure):
                _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD),
                            ('th32DefaultHeapID', ctypes.c_size_t), ('th32ModuleID', wintypes.DWORD),
                            ('cntThreads', wintypes.DWORD), ('th32ParentProcessID', wintypes.DWORD),
                            ('pcPriClassBase', ctypes.c_long), ('dwFlags', wintypes.DWORD),
                            ('szExeFile', ctypes.c_wchar * 260)]
            k32 = ctypes.windll.kernel32
            k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            snap = k32.CreateToolhelp32Snapshot(0x2, 0)
            if not snap or snap == wintypes.HANDLE(-1).value:
                return out
            try:
                e = PE()
                e.dwSize = ctypes.sizeof(PE)
                ok = k32.Process32FirstW(snap, ctypes.byref(e))
                while ok:
                    out[e.th32ProcessID] = (e.th32ParentProcessID, e.szExeFile.lower())
                    ok = k32.Process32NextW(snap, ctypes.byref(e))
            finally:
                k32.CloseHandle(snap)
            return out
        for d in os.listdir('/proc'):
            if d.isdigit():
                try:
                    with open(f'/proc/{d}/stat') as f:
                        txt = f.read()
                    nm, rest = txt.split('(', 1)[1].rsplit(')', 1)
                    out[int(d)] = (int(rest.split()[1]), nm.lower())
                except Exception:
                    pass
    except Exception:
        pass
    return out


def descendants(root, table=None):
    """-158: все потомки процесса (дети, их дети…): [(pid, имя)]"""
    table = table if table is not None else proc_table()
    kids = {}
    for pid, (pp, nm) in table.items():
        kids.setdefault(pp, []).append(pid)
    out, todo = [], [root]
    while todo:
        for c in kids.get(todo.pop(), []):
            if c != root and c not in [x for x, _ in out]:
                out.append((c, table[c][1]))
                todo.append(c)
    return out


def child_pids(name_part):
    """-157: номера дочерних процессов программы, в имени которых есть name_part (посредник браузера — node)"""
    return [pid for pid, nm in descendants(os.getpid()) if name_part in nm]


def prog_memory():
    """-158: память программы ставок по частям (МБ): Python, посредник Node.js, скрытый браузер (все его процессы)"""
    out = {'python': proc_mem_mb(os.getpid()) or {}}
    for key, test in (('node', lambda nm: 'node' in nm), ('chrome', lambda nm: 'chrom' in nm or 'msedge' in nm)):
        ws = pr = n = 0
        for pid, nm in descendants(os.getpid()):
            if test(nm):
                m = proc_mem_mb(pid) or {}
                ws += m.get('ws', 0)
                pr += m.get('private', 0)
                n += 1
        out[key] = {'ws': ws, 'private': pr, 'n': n}
    return out


def py_waiting(fr):
    if fr.f_code.co_name in PY_WAIT:
        return True
    try:
        import linecache
        return bool(PY_WAIT_LINE.search(linecache.getline(fr.f_code.co_filename, fr.f_lineno) or ''))
    except Exception:
        return False


class PySampler:
    STEP, WINDOW = 0.05, 600

    def __init__(self):
        self.reset(time.time())
        self.last = None

    def threads(self):
        return {t.ident: (re.sub(r'^Thread-\d+ ', '', t.name), getattr(t, 'native_id', None)) for t in threading.enumerate()}

    def reset(self, now):
        self.t0, self.cpu0, self.n = now, time.process_time(), 0
        self.where = collections.Counter()
        self.tcpu0 = {}
        for name, nid in self.threads().values():
            c = thread_cpu(nid) if nid else None
            if c is not None:
                self.tcpu0[(name, nid)] = c

    def sample(self):
        me = threading.get_ident()
        names = self.threads()
        self.n += 1
        for tid, fr in sys._current_frames().items():
            if tid == me or py_waiting(fr):
                continue
            own, f = None, fr
            while f is not None:
                if f.f_code.co_filename.endswith('stavki.py'):
                    own = f.f_code.co_name
                    break
                f = f.f_back
            mod = os.path.basename(fr.f_code.co_filename).replace('.py', '')
            tname = names.get(tid, ('?',))[0]
            self.where[f'{tname}: {own or "—"} ← {mod}.{fr.f_code.co_name}'] += 1

    def summary(self, now):
        dt = max(1e-6, now - self.t0)
        thr = {}
        for (name, nid), c0 in self.tcpu0.items():
            c = thread_cpu(nid)
            if c is not None:
                thr[name] = round(thr.get(name, 0) + 100 * (c - c0) / dt, 1)
        k = 100.0 / max(1, self.n)
        return {'ts': now_str(), 'minutes': round(dt / 60, 1),
                'cpu_pct_one_core': round(100 * (time.process_time() - self.cpu0) / dt, 1),
                'threads_cpu_pct': dict(sorted(thr.items(), key=lambda kv: -kv[1])[:12]),
                'top_busy_pct': [(w, round(c * k, 1)) for w, c in self.where.most_common(25)]}

    def run(self):
        while True:
            time.sleep(self.STEP)
            try:
                self.sample()
                now = time.time()
                if now - self.t0 >= self.WINDOW:
                    self.last = self.summary(now)
                    with STATE.lock:
                        STATE.status['py_load'] = self.last
                    self.reset(now)
            except Exception as e:
                log('замер нагрузки программы: ' + str(e).splitlines()[0][:100])
                time.sleep(5)


HANG_DUMP_SEC = 300       # -167: круг программы стоит 5 мин — записать, где стоят все потоки (hang.txt)
HANG_RESTART_SEC = 720    # 12 мин — перезапуск через Stavki.bat (код 3), как при обновлении


MAIN_GLET = None         # -168: «зелёная нить» круга программы (Playwright работает в ней же)


def all_stacks():
    names = {t.ident: t.name for t in threading.enumerate()}
    out = []
    # -168: пока круг ждёт браузер, у главного потока виден только разборщик Playwright (asyncio _poll), а не то место
    # программы, откуда браузер позвали (отчёт 06.12 07:48). Оно лежит в приостановленной зелёной нити — gr_frame.
    try:
        fr = MAIN_GLET.gr_frame if MAIN_GLET is not None else None
        if fr is not None:
            out.append('--- круг программы (где ждёт браузер)\n' + ''.join(traceback.format_stack(fr)))
    except Exception as e:
        out.append(f'--- круг программы: не прочитать ({e})')
    for tid, fr in sys._current_frames().items():
        out.append(f'--- поток {names.get(tid, tid)}\n' + ''.join(traceback.format_stack(fr)))
    return '\n'.join(out)


def file_log(name, text):
    """-167: запись прямо в файл, без print — если чёрное окно не принимает вывод, print может стоять"""
    try:
        with open(HERE / name, 'a', encoding='utf-8') as f:
            f.write(f'===== {now_str()} {text}\n')
    except Exception:
        pass


def hang_restart(reason):
    file_log('log.txt', 'программа перезапускается сама: ' + reason)
    try:
        (HERE / 'restarting.flag').write_text(VERSION, encoding='utf-8')     # окно уже открыто — само переподключится
    except Exception:
        pass
    os._exit(RESTART_EXIT_CODE)


class HangGuard:
    """-167 (06.12: у владельца круг программы стоял 9+ мин — обновление не ставилось; ночью программа закрылась без
    объяснения): круг стоит 5 мин — стеки всех потоков в hang.txt; 12 мин — перезапуск через Stavki.bat. Сон ноутбука
    (сторож сам не просыпался дольше минуты) — не зависание: отсчёт заново."""
    STEP = 10

    def run(self):
        last, dumped = time.time(), False
        while True:
            time.sleep(self.STEP)
            now = time.time()
            if now - last > 60:
                STATE.loop_beat = now
                dumped = False
            last = now
            beat = getattr(STATE, 'loop_beat', None)
            if beat is None:
                continue
            stand = now - beat
            with STATE.lock:
                STATE.status['loop_stand'] = round(max(0, stand))
            if stand < HANG_DUMP_SEC:
                dumped = False
                continue
            if not dumped:
                dumped = True
                file_log('hang.txt', f'круг программы стоит {round(stand)} с — где стоят потоки:\n' + all_stacks())
            if stand >= HANG_RESTART_SEC:
                hang_restart(f'круг стоял {round(stand / 60)} мин (стеки — hang.txt)')


def main():
    global MY_BOOKMAKERS, STATS_DB, STATS_STAKE
    cfg = load_config()
    MY_BOOKMAKERS = list(cfg.get('my_bookmakers_list') or [])
    if 'Олимп' not in MY_BOOKMAKERS:                # -115: Олимп вместо Фонбета (владелец 24.11)
        MY_BOOKMAKERS.append('Олимп')
    STATS_STAKE = cfg.get('paper_stake_rub', 100)
    global TG
    TG = Telegram(cfg)
    global CFG, PROHOD
    CFG = cfg
    PROHOD = Prohod(cfg)
    set_tg('подключён' if TG.ready() else 'не подключён', ok=True if TG.ready() else None)
    url = f'http://localhost:{cfg["port"]}'
    try:
        srv = QuietServer(('127.0.0.1', cfg['port']), Handler)
    except OSError:
        # -94: с автозапуском программа может быть уже запущена — второй раз не запускаемся, открываем её окно
        print('Программа «Ставки» уже запущена — открываю её окно. Это чёрное окно можно закрыть.')
        try:
            webbrowser.open(url)
        except Exception:
            pass
        return
    # -137: база — только после того, как ясно, что программа не запущена второй раз (раньше второй запуск успевал
    # открыть базу, чистить старые цены Pinnacle и дописывать способы — и держал её, пока первая программа ждала)
    con = db_open()
    STATS_DB = db_connect(check_same_thread=False)
    threading.Thread(target=autostart_apply, args=(cfg.get('autostart', True),), daemon=True).start()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(f'«Ставки», версия {VERSION}. Окно программы: {url}')
    flag = HERE / 'restarting.flag'
    if flag.exists():                 # перезапуск после обновления: окно уже открыто, оно само переподключится
        flag.unlink()
    else:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    threading.Thread(target=update_checker, daemon=True).start()
    threading.Thread(target=stats_loop, daemon=True).start()
    threading.Thread(target=PySampler().run, daemon=True, name='замер').start()      # -156
    STATE.loop_beat = time.time()
    global MAIN_GLET
    try:
        import greenlet                       # -168: есть вместе с Playwright
        MAIN_GLET = greenlet.getcurrent()
    except Exception:
        MAIN_GLET = None
    threading.Thread(target=HangGuard().run, daemon=True, name='сторож').start()     # -167
    global COLLECTOR
    COLLECTOR = Collector(cfg, con)
    COLLECTOR.run()


if __name__ == '__main__':
    # -167 (06.12 ночью программа закрылась без единой строки о причине): падение внутри Python/браузера пишется в crash.txt,
    # ошибка в потоке — в log.txt; Ctrl+C и неожиданная ошибка после 3 мин работы — перезапуск через Stavki.bat
    T_START = time.time()
    try:
        import faulthandler
        CRASH_F = open(HERE / 'crash.txt', 'a', encoding='utf-8')
        CRASH_F.write(f'===== {now_str()} запуск {VERSION}\n')
        CRASH_F.flush()
        faulthandler.enable(file=CRASH_F, all_threads=True)
    except Exception:
        pass
    threading.excepthook = lambda a: file_log('log.txt', f'ошибка в потоке {getattr(a.thread, "name", "?")}:\n'
                                              + ''.join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback)))
    try:
        main()
    except KeyboardInterrupt:
        file_log('log.txt', 'программа получила Ctrl+C (KeyboardInterrupt); где стояли потоки:\n' + all_stacks())
        hang_restart('Ctrl+C')
    except SystemExit:
        raise
    except Exception:
        log('Программа остановилась:\n' + traceback.format_exc())
        if time.time() - T_START > 180:
            hang_restart('ошибка: ' + traceback.format_exc().strip().splitlines()[-1][:200])
        input('Нажмите Enter, чтобы закрыть окно')
