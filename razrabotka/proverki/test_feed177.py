"""-177: (1) браузер перезапущен, а odds.ru не открылся — вкладки контор и Pinnacle всё равно открываются заново (раньше ошибка
вылетала из start_browser и конторы опрашивали закрытые вкладки до перезапуска программы); первый запуск — как раньше.
(2) опрос конторы ответил «Target page, context or browser has been closed» — вкладка открывается заново сразу. Настоящий браузер."""
import sys, tempfile, pathlib
sys.path.insert(0, '/home/user/stavki')
import stavki as S
S.HERE = pathlib.Path(tempfile.mkdtemp())


class Feed:
    def __init__(self, name):
        self.name, self.page, self.fails, self.last_poll, self.started = name, None, 0, 0, 0
        self.page_url = self.host = ''

    def start(self, browser, timeout=90000):
        self.started += 1
        self.page = browser.new_page()

    def poll(self):
        self.page.evaluate('1')


class Pin:
    page, mode, fails, diag, last_error = None, None, 0, {}, ''

    def start(self, browser):
        self.started = getattr(self, 'started', 0) + 1
        self.mode = 'thread'
        self.page = browser.new_page()
S.park_feed = lambda *a, **k: None                    # облегчение вкладок здесь не проверяем
c = S.Collector.__new__(S.Collector)
c.cfg = {'headless': True, 'direct_poll_sec': 0}
c.pw, c.browser = None, None
c.feeds = [Feed('Олимп'), Feed('PARI')]
c.pin = Pin()
c.poll_pin = lambda: None
c.save_scores = c.fill_links = c.direct_values_for = lambda f: None   # после удачного опроса — не здесь
from playwright.sync_api import sync_playwright
c.pw = sync_playwright().start()
_launch = type(c.pw.chromium).launch
type(c.pw.chromium).launch = lambda self, **kw: _launch(self, **{k: v for k, v in kw.items() if k != 'channel'},
                                                        executable_path='/opt/pw-browsers/chromium')
# odds.ru отсюда не открывается (сеть машины разработки) — то же, что обрыв связи у владельца
c.ever_ok = False
try:
    c.start_browser()
    assert False, 'первый запуск без odds.ru должен падать, как раньше'
except AssertionError:
    raise
except Exception:
    pass
assert all(f.started == 0 for f in c.feeds)
c.ever_ok = True
c.restart_browser()                                   # перезапуск: odds.ru не открылся — конторы откроются по одной за круг
assert all(f.started == 0 and f.need_start and f.page is None for f in c.feeds), [f.started for f in c.feeds]
assert c.pin.started == 1
assert 'odds.ru не открылся при перезапуске' in str(S.STATE.status.get('errors')), S.STATE.status.get('errors')
c.poll_feeds()
assert [f.started for f in c.feeds] == [1, 0]         # один сайт за круг
c.poll_feeds()
assert [f.started for f in c.feeds] == [1, 1] and all(f.page is not None and not f.need_start for f in c.feeds)
# браузер перезапущен снаружи — старые вкладки контор мертвы; опрос видит «has been closed» и открывает сайт заново
old = c.browser
c.browser = c.pw.chromium.launch(headless=True)
old.close()
for f in c.feeds:
    f.parked = True; f.fails = 2                      # облегчённая вкладка: «вернуть сайт» (unpark) на закрытой — нельзя
c.poll_feeds()
assert all(f.need_start and f.page is None and not f.parked for f in c.feeds), [(f.need_start, f.page) for f in c.feeds]
assert not any(getattr(f, 'no_park', False) for f in c.feeds)
c.poll_feeds(); c.poll_feeds()
assert all(f.started == 2 and f.page is not None and not f.need_start for f in c.feeds), [f.started for f in c.feeds]
c.poll_feeds()
assert all(f.fails == 3 for f in c.feeds)             # дальше опрос идёт без ошибок
# закрылась снова сразу после открытия — не мгновенно, а через обычную отсрочку
c.feeds[0].page.close()
c.poll_feeds()
f0 = c.feeds[0]
assert f0.need_start and f0.start_try > 0
c.poll_feeds()
assert f0.started == 2                                # не открывали заново в тот же миг
c.browser.close()
print('ВСЁ ОК')
