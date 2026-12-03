"""-149: Олимп отвечает 200, но не данными — причина в отчёт, 3 раза подряд — страница заново, адрес данных — из её запросов."""
import sys, json
sys.path.insert(0, '/home/user/stavki')
import stavki as S
T = [1796100000.0]
S.time.time = lambda: T[0]
S.PARK = False      # -153: парковка вкладки проверяется в test_park153 (здесь поддельная страница)

class Req:
    def __init__(self, u): self.url = u

class Page:
    def __init__(self, f):
        self.f, self.goto_n, self.url = f, 0, 'https://www.olimp.bet/line/futbol-1'
        self.answers = []
        self.cbs = {}
        self.cbs = {}
        class M:
            def wheel(self, x, y): pass
        self.mouse = M()
    def on(self, ev, cb): self.cbs[ev] = cb
    def goto(self, url, **kw):
        self.goto_n += 1
        for u in ('https://www.olimp.bet/static/a.js', 'https://www.olimp.bet/api/v5/0/line/sports-with-categories?x=1',
                  'https://www.olimp.bet/api/v5/0/line/top'):
            self.cbs['request'](Req(u))
    def wait_for_timeout(self, ms): pass
    def inner_text(self, sel): return 'Линия футбол'
    def title(self): return 'Олимп'
    def evaluate(self, js, url):
        self.asked = url
        return self.answers.pop(0)

f = S.OlimpFeed(); f.API = 'https://www.olimp.bet/api/v4/0/line/'; f.SAMPLES = 25   # -152: проверка запасных адресов на старой базе
pg = Page(f)
class B:
    def new_page(self, **kw): return pg
# страница спрашивает v5 — сразу НЕ переключаемся (v4 мог работать), только запоминаем запасной адрес
f.start(B())
assert f.API == 'https://www.olimp.bet/api/v4/0/line/', f.API
assert f.stat['api_alt'][0] == 'https://www.olimp.bet/api/v5/0/line/', f.stat['api_alt']
assert f.stat['page_api'] and f.stat['page_title'] == 'Олимп'
html = '<!DOCTYPE html><html><head><title>Олимп</title></head><body>…</body></html>'
# v4 отвечает страницей, v5 — данными: переключаемся и отдаём данные сразу
pg.answers = [{'s': 200, 't': html}, {'s': 200, 't': '{"payload": [1]}'}]
assert f.get('top') == '{"payload": [1]}' and f.API.endswith('/api/v5/0/line/') and pg.asked.endswith('/api/v5/0/line/top')
assert f.stat['api_switch']['to'] == f.API and f.bad_streak == 0
# дальше и запасные адреса отвечают не данными — 3 раза подряд: в отчёт что пришло, страница заново один раз
f.API = 'https://www.olimp.bet/api/v4/0/line/'
alt = len(f.api_bases()[:3])
for i in range(3):
    pg.answers = [{'s': 200, 't': html}] * (1 + alt)
    try:
        f.get('sports-with-competitions-with-events?vids%5B%5D=1%3A')
        raise AssertionError('должна быть ошибка')
    except RuntimeError as e:
        msg = str(e)
assert 'не данными' in msg and 'DOCTYPE' in msg, msg
assert f.stat['bad']['streak'] == 3 and f.stat['bad']['head'].startswith('<!DOCTYPE')
assert pg.goto_n == 2 and f.stat.get('reloaded'), pg.goto_n
for i in range(3):
    pg.answers = [{'s': 200, 't': ''}] * (1 + len(f.api_bases()[:3]))
    try: f.get('x')
    except RuntimeError as e: msg = str(e)
assert pg.goto_n == 2 and 'пусто' in msg, (pg.goto_n, msg)      # не чаще раза в 30 мин
pg.answers = [{'s': 200, 't': '{"payload": []}'}]
assert f.get('x') == '{"payload": []}' and f.bad_streak == 0
# -150: 10 раз подряд не данными — poll не спрашивает сайт 5 мин
f.bad_streak = 9; pg.answers = [{'s': 200, 't': html}] * (1 + len(f.api_bases()[:3]))
try: f.get('x')
except RuntimeError as e: msg = str(e)
assert f.bad_until > T[0] and 'переделан' in msg
n_before = len(pg.answers)
try: f.poll(); raise AssertionError('poll должен сразу отказать')
except RuntimeError as e: assert 'не данными' in str(e)
T[0] += 301; pg.answers = [{'s': 200, 't': html}] * 5
try: f.poll()
except RuntimeError: pass
assert len(pg.answers) < 5                    # через 5 мин снова спросил
# сайт переехал: запасной адрес — тот же путь на новом адресе страницы
f2 = S.OlimpFeed(); f2.page_api = []; f2.page_url = 'https://olimp-new.bet/line/futbol-1'
assert f2.api_bases() == ['https://olimp-new.bet/platform-api/', 'https://olimp.bet/platform-api/'], f2.api_bases()  # -157: + olimp.bet без www
f3 = S.OlimpFeed(); f3.page_api = []; f3.page_url = 'https://www.olimp.bet/line/football-100'
assert f3.api_bases() == ['https://olimp.bet/platform-api/'], f3.api_bases()   # -157
print('ВСЁ ОК')
