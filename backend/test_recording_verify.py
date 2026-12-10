"""插入前验证：「当前页面状态」与「停止后能否继续操作」的真实浏览器用例。

断言要能在插入前验证，就必须有一个活着的页面。停止即关浏览器之后，验证与拾取
都只在录制 / 暂停阶段可用——这里把「停止后确实不可用」也钉住，免得以后又退回
「停止后页面还留着」的旧假设。
"""
import http.server
import threading
import unittest

from app.services.recording.session import RecordingError, RecordingSession

PAGE = (
    '<!doctype html><html><head><meta charset="utf-8"></head><body>'
    '<h1>当前页</h1>'
    '<p>登录成功</p>'
    '<button>提交</button>'
    '<button>取消</button>'
    '<input placeholder="关键词">'
    '</body></html>'
)

# 两行各有一个「删除」：同名不同元素，别名不许合并（合并就会静默指错行）。
TABLE_PAGE = (
    '<!doctype html><html><head><meta charset="utf-8"></head><body>'
    '<table><tbody>'
    '<tr><td>第一行</td><td><button>删除</button></td></tr>'
    '<tr><td>第二行</td><td><button>删除</button></td></tr>'
    '</tbody></table>'
    '</body></html>'
)


# 先展开才点得到的元素：普通点击会被拾取模式拦掉，Alt+点击必须放行。
MENU_PAGE = (
    '<!doctype html><html><head><meta charset="utf-8"></head><body>'
    '<button id="more">更多</button>'
    '<div id="menu" style="display:none"><button>导出</button></div>'
    '<script>document.getElementById("more").addEventListener("click", function () {'
    ' document.getElementById("menu").style.display = "block"; });</script>'
    '</body></html>'
)

# 两值比较的预演：按钮文字里带数字，提取变量存的是「第 1 个数字」这条规则。
# 两个 67 用来验「成立」，一个 68 用来验「不成立」。
NUMBERS_PAGE = (
    '<!doctype html><html><head><meta charset="utf-8"></head><body>'
    '<button>合计 67 件</button>'
    '<button>小计 67 件</button>'
    '<button>应付 68 件</button>'
    '</body></html>'
)


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith('/table'):
            body = TABLE_PAGE
        elif self.path.startswith('/menu'):
            body = MENU_PAGE
        elif self.path.startswith('/numbers'):
            body = NUMBERS_PAGE
        else:
            body = PAGE
        body = body.encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _scenario(session, page):
    # 把 page 交给测试：后面的「停止后再点击 / 再拾取」必须在录制线程里执行，
    # Playwright 的同步对象不能跨线程用。
    session._test_page = page
    page.get_by_placeholder('关键词').fill('已有内容')
    page.wait_for_timeout(150)
    session._process_inbox()
    page.get_by_role('button', name='提交').click()
    page.wait_for_timeout(200)
    session._process_inbox()


def _table_scenario(session, page):
    session._test_page = page
    page.get_by_role('button', name='删除').first.click()
    page.wait_for_timeout(150)
    session._process_inbox()


def _idle_scenario(session, page):
    session._test_page = page


def _numbers_scenario(session, page):
    """点三个带数字的按钮：每个按钮都会被录成一步，别名供提取变量引用。"""
    session._test_page = page
    for name in ('合计 67 件', '小计 67 件', '应付 68 件'):
        page.get_by_role('button', name=name).click()
        page.wait_for_timeout(150)
        session._process_inbox()


def _in_recording_thread(session, fn, timeout=15):
    """把一段页面操作排进录制线程执行（inbox 由 _loop 消费）。"""
    done = threading.Event()
    box = {}

    def task():
        try:
            box['value'] = fn()
        except Exception as exc:  # noqa: BLE001 - 交回测试线程再抛
            box['error'] = exc
        finally:
            done.set()

    session._inbox.put(task)
    if not done.wait(timeout):
        raise AssertionError('录制线程没有执行排入的操作')
    if 'error' in box:
        raise box['error']
    return box.get('value')


def _wait_for(predicate, timeout=10):
    deadline = threading.Event()
    step = 0.05
    waited = 0.0
    while waited < timeout:
        if predicate():
            return True
        deadline.wait(step)
        waited += step
    return predicate()


def _intent(kind, target=None, value=None):
    return {'type': kind, 'target': target, 'value': value, 'seconds': None}


class VerifyOnLivePageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = 'http://127.0.0.1:%d/index.html' % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        RecordingSession._current = None

    def tearDown(self):
        RecordingSession.dispose_current()

    def _record(self):
        return RecordingSession.start_new(self.base, headless=True, ask_daemon=False, driver=_scenario)

    def test_text_contains_reports_the_actual_text(self):
        session = self._record()
        hit = session.verify_intent(_intent('text_contains', '提交', '提交'))
        self.assertTrue(hit['ok'], hit)
        self.assertEqual(hit['actual'], '提交')
        miss = session.verify_intent(_intent('text_contains', '提交', '并不存在'))
        self.assertFalse(miss['ok'])
        # 实际值必须给出来，否则用户没法判断这条断言该怎么写
        self.assertEqual(miss['actual'], '提交')

    def test_visibility_and_value_are_read_from_the_page(self):
        session = self._record()
        self.assertTrue(session.verify_intent(_intent('visible', '提交'))['ok'])
        hidden = session.verify_intent(_intent('hidden', '提交'))
        self.assertFalse(hidden['ok'])
        self.assertEqual(hidden['actual'], '可见')
        value = session.verify_intent(_intent('value_equals', '关键词', '已有内容'))
        self.assertTrue(value['ok'], value)
        self.assertEqual(value['actual'], '已有内容')

    def test_page_text_assertion_needs_no_target(self):
        session = self._record()
        self.assertTrue(session.verify_intent(_intent('page_text_contains', None, '登录成功'))['ok'])
        missing = session.verify_intent(_intent('page_text_contains', None, '查无此文'))
        self.assertFalse(missing['ok'])
        self.assertIn('没有这段内容', missing['detail'])

    def test_verify_needs_live_page_after_stop(self):
        """停止即关浏览器：之后没有页面可读，验证要明确报错而不是给个假结论。"""
        session = self._record()
        session.stop()
        with self.assertRaises(RecordingError):
            session.verify_intent(_intent('text_contains', '提交', '提交'))

    def test_stop_closes_browser_so_inspection_is_gone(self):
        """停止后浏览器已关：普通点击不会变成步骤，拾取也没有页面可拾。

        「停止 = 结束」的前提是这些事在暂停阶段做完；停止之后只剩数据可改。
        """
        session = self._record()
        before = len(session.ir())
        alias_before = session.aliases()
        session.stop()
        with self.assertRaises(RecordingError):
            session.set_pick(True)
        self.assertEqual(len(session.ir()), before)
        self.assertEqual(session.aliases(), alias_before)


class ValuesMatchPreviewTest(unittest.TestCase):
    """两值比较的「验证当前页面」。

    录制阶段变量本来没有值（capture 存的是「取第几个数字」这条规则），预演只能把
    规则在当前页面上重跑一遍。这里钉住三件事：两个值都要报出来、方向不能反、
    缺步骤时要说明预演不了而不是抛个 None 出来。
    """

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = 'http://127.0.0.1:%d/numbers.html' % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        RecordingSession._current = None

    def tearDown(self):
        RecordingSession.dispose_current()

    def _record(self):
        return RecordingSession.start_new(self.base, headless=True, ask_daemon=False,
                                          driver=_numbers_scenario)

    def _aliases(self, session):
        clicks = [s for s in session._steps if s.get('type') == 'click']
        self.assertEqual(len(clicks), 3, [s.get('type') for s in session._steps])
        return [s['target']['alias'] for s in clicks]

    def _capture_all(self, session):
        aliases = self._aliases(session)
        for alias, var in zip(aliases, ('total_a', 'total_b', 'total_c')):
            session.add_capture_step({'target_alias': alias, 'var': var,
                                      'mode': 'number', 'nth': 1})
        return aliases

    def _match(self, left, right_var=None, target=None, op='equal', right_const=None):
        out = {'type': 'values_match', 'target': target, 'value': None,
               'left_var': left, 'right_var': right_var, 'op': op, 'compare': 'auto'}
        if right_const is not None:
            out['right_const'] = right_const
        return out

    def test_two_variables_are_compared_on_live_values(self):
        session = self._record()
        self._capture_all(session)
        hit = session.verify_intent(self._match('total_a', 'total_b'))
        self.assertTrue(hit['ok'], hit)
        # 期望放右边、实际放左边，和表单里「左值是基准」的读法一致
        self.assertEqual(hit['actual'], 'total_a = 67')
        self.assertEqual(hit['expected'], 'total_b = 67')

        miss = session.verify_intent(self._match('total_a', 'total_c'))
        self.assertFalse(miss['ok'], miss)
        self.assertEqual(miss['actual'], 'total_a = 67')
        self.assertEqual(miss['expected'], 'total_c = 68')

    def test_not_equal_flips_the_conclusion_and_the_expectation(self):
        session = self._record()
        self._capture_all(session)
        miss = session.verify_intent(self._match('total_a', 'total_b', op='not_equal'))
        self.assertFalse(miss['ok'], miss)
        # 「不相等」时期望要写成 ≠，否则结果块里两个值看起来自相矛盾
        self.assertTrue(miss['expected'].startswith('≠ '), miss['expected'])
        hit = session.verify_intent(self._match('total_a', 'total_c', op='not_equal'))
        self.assertTrue(hit['ok'], hit)

    def test_element_side_reads_the_whole_text_and_says_so(self):
        """右值直接读元素拿到的是整段文字，和归一化过的数字全等比较必然不成立。"""
        session = self._record()
        aliases = self._capture_all(session)
        miss = session.verify_intent(self._match('total_a', target=aliases[2]))
        self.assertFalse(miss['ok'], miss)
        self.assertEqual(miss['actual'], 'total_a = 67')
        self.assertIn('应付 68 件', miss['expected'])
        self.assertIn('整段文字', miss['note'])

    def test_missing_capture_step_says_preview_is_impossible(self):
        session = self._record()
        self._capture_all(session)
        with self.assertRaises(RecordingError) as caught:
            session.verify_intent(self._match('total_a', 'never_captured'))
        self.assertIn('预演不了', str(caught.exception))
        self.assertIn('never_captured', str(caught.exception))

    def test_preview_never_reports_none_as_an_element(self):
        """右值是变量时这一步没有元素：回归「没有名为 None 的元素」。"""
        session = self._record()
        self._capture_all(session)
        hit = session.verify_intent(self._match('total_a', 'total_b'))
        self.assertNotIn('None', str(hit.get('detail') or ''))
        self.assertNotIn('名为', str(hit.get('detail') or ''))

    def test_constant_right_side_previews_against_the_live_left_value(self):
        """右边是常量时不去碰页面：左值照旧按提取规则现读，右边直接用字面量。"""
        session = self._record()
        self._capture_all(session)
        hit = session.verify_intent(self._match('total_a', right_const='67'))
        self.assertTrue(hit['ok'], hit)
        self.assertEqual(hit['actual'], 'total_a = 67')
        self.assertEqual(hit['expected'], '常量 67 = 67')

    def test_constant_preview_reports_mismatch_with_the_constant(self):
        session = self._record()
        self._capture_all(session)
        miss = session.verify_intent(self._match('total_a', right_const='0'))
        self.assertFalse(miss['ok'], miss)
        self.assertEqual(miss['expected'], '常量 0 = 0')


class CompareInsertTest(unittest.TestCase):
    """一条「两值比较」= 取两个值 + 比一次。

    表单里直接拾两侧时走 add_compare_steps：产物必须是标准三条步骤（两条提取 +
    一条比较），而不是把变量藏进断言里——变量看得见、改得动，后面还能复用。
    """

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = 'http://127.0.0.1:%d/numbers.html' % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        RecordingSession._current = None

    def tearDown(self):
        RecordingSession.dispose_current()

    def _record(self):
        session = RecordingSession.start_new(self.base, headless=True, ask_daemon=False,
                                             driver=_numbers_scenario)
        clicks = [s for s in session._steps if s.get('type') == 'click']
        self.assertEqual(len(clicks), 3, [s.get('type') for s in session._steps])
        return session, [s['target']['alias'] for s in clicks]

    def test_two_elements_become_two_captures_and_one_compare(self):
        session, aliases = self._record()
        session.add_compare_steps({
            'op': 'equal',
            'left': {'target_alias': aliases[0], 'mode': 'number', 'nth': 1},
            'right': {'target_alias': aliases[2], 'mode': 'number', 'nth': 1},
        })
        tail = session._steps[-3:]
        self.assertEqual([s['type'] for s in tail], ['capture', 'capture', 'assert'])
        # 名字自动取，不用在插入前先想两个名字
        self.assertEqual(tail[0]['capture'], {'mode': 'number', 'nth': 1, 'var': 'cmp_1'})
        self.assertEqual(tail[1]['capture']['var'], 'cmp_2')
        match = tail[2]['intent']
        self.assertEqual(match['type'], 'values_match')
        self.assertEqual((match['left_var'], match['right_var']), ('cmp_1', 'cmp_2'))
        self.assertEqual(match['op'], 'equal')
        # 比较这一步没有元素：值都来自变量，断言不该再去页面上找东西
        self.assertIsNone(tail[2]['target'])

    def test_auto_name_skips_names_already_taken(self):
        session, aliases = self._record()
        session.add_capture_step({'target_alias': aliases[0], 'var': 'cmp_1',
                                  'mode': 'number', 'nth': 1})
        session.add_compare_steps({
            'left': {'var': 'cmp_1'},
            'right': {'target_alias': aliases[1], 'mode': 'number', 'nth': 1},
        })
        # 引用已有变量时不再新建提取步骤，只多一条比较
        self.assertEqual(session._steps[-1]['type'], 'assert')
        self.assertEqual(session._steps[-1]['intent']['right_var'], 'cmp_2')

    def test_name_collision_leaves_nothing_behind(self):
        """先校验后插入：报错时列表里不能留下半截步骤。"""
        session, aliases = self._record()
        session.add_capture_step({'target_alias': aliases[0], 'var': 'dup',
                                  'mode': 'number', 'nth': 1})
        before = len(session._steps)
        with self.assertRaises(RecordingError) as caught:
            session.add_compare_steps({
                'left': {'target_alias': aliases[1], 'var': 'dup'},
                'right': {'target_alias': aliases[2]},
            })
        self.assertIn('已经用过', str(caught.exception))
        self.assertEqual(len(session._steps), before)

    def test_preview_works_before_insert_using_element_sides(self):
        """草稿还没插入时变量并不存在：预演直接按别名 + 规则读一次。"""
        session, aliases = self._record()
        hit = session.verify_intent({
            'type': 'values_match', 'target': None, 'value': None,
            'left_element': {'target': aliases[0], 'mode': 'number', 'nth': 1},
            'right_element': {'target': aliases[1], 'mode': 'number', 'nth': 1},
            'op': 'equal', 'compare': 'auto',
        })
        self.assertTrue(hit['ok'], hit)
        self.assertTrue(hit['actual'].endswith('= 67'), hit)
        self.assertTrue(hit['expected'].endswith('= 67'), hit)

        miss = session.verify_intent({
            'type': 'values_match', 'target': None, 'value': None,
            'left_element': {'target': aliases[0], 'mode': 'number', 'nth': 1},
            'right_element': {'target': aliases[2], 'mode': 'number', 'nth': 1},
            'op': 'equal', 'compare': 'auto',
        })
        self.assertFalse(miss['ok'], miss)
        self.assertTrue(miss['expected'].endswith('= 68'), miss)


class AliasOnLivePageTest(unittest.TestCase):
    """真实浏览器上同名元素的别名：录制一个「删除」、再拾取另一个「删除」。"""

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = 'http://127.0.0.1:%d/table.html' % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        RecordingSession._current = None

    def tearDown(self):
        RecordingSession.dispose_current()

    def _record(self):
        return RecordingSession.start_new(self.base, headless=True, ask_daemon=False, driver=_table_scenario)

    def _pick_second(self, session):
        session.set_pick(True)
        try:
            _in_recording_thread(
                session, lambda: session._test_page.get_by_role('button', name='删除').nth(1).click())
            self.assertTrue(_wait_for(lambda: len(session.aliases()) == 2), session.aliases())
        finally:
            session.set_pick(False)

    def test_two_rows_named_delete_get_two_aliases(self):
        session = self._record()
        self.assertEqual(session.aliases(), ['删除'])
        self._pick_second(session)
        self.assertEqual(session.aliases(), ['删除', '删除#2'])

    def test_each_alias_points_at_its_own_row(self):
        session = self._record()
        self._pick_second(session)
        first = session._find_target('删除')
        second = session._find_target('删除#2')
        self.assertIn('tr:nth-of-type(1)', first['snap']['css'])
        self.assertIn('tr:nth-of-type(2)', second['snap']['css'])
        # 隐藏第一行的按钮：如果两个别名指的是同一个元素，这里会一起变
        _in_recording_thread(
            session,
            lambda: session._test_page.evaluate("document.querySelectorAll('button')[0].style.display='none'"))
        self.assertTrue(session.verify_intent(_intent('visible', '删除#2'))['ok'])
        self.assertFalse(session.verify_intent(_intent('visible', '删除'))['ok'])


class PickPassthroughTest(unittest.TestCase):
    """拾取模式默认拦掉点击（防止误点「删除」），Alt+点击放行（用于展开菜单）。"""

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = 'http://127.0.0.1:%d/menu.html' % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        RecordingSession._current = None

    def tearDown(self):
        RecordingSession.dispose_current()

    def test_plain_click_is_blocked_and_alt_click_passes_through(self):
        session = RecordingSession.start_new(self.base, headless=True, ask_daemon=False, driver=_idle_scenario)
        session.set_pick(True)
        try:
            _in_recording_thread(session, lambda: session._test_page.click('#more'))
            self.assertTrue(_wait_for(lambda: len(session.aliases()) == 1), session.aliases())
            self.assertFalse(
                _in_recording_thread(session, lambda: session._test_page.is_visible('#menu')),
                '默认点击应当被拦掉，菜单不该展开')
            # Alt+点击：照样拾取，同时让页面真的把菜单展开——否则菜单里的元素根本拾取不到
            _in_recording_thread(session, lambda: session._test_page.click('#more', modifiers=['Alt']))
            self.assertTrue(
                _in_recording_thread(session, lambda: session._test_page.is_visible('#menu')),
                'Alt+点击应当放行默认行为')
        finally:
            session.set_pick(False)


if __name__ == '__main__':
    unittest.main()