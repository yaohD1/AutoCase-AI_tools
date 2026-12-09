"""class 里的「名字部分」：把 CSS Modules / BEM 的类名变成可用定位。

洞在哪：真实页面上大量控件没有 role、没有 aria、没有文本，class 是唯一的身份线索。
以前只采了结构路径（css），于是这类元素只能拿到 `div:nth-of-type(3) > div > button`——
它依赖「元素在第几个位置」，改个布局就指到别人。

现在采原始 class，剥掉构建哈希留下名字：

    _sidebarListHeaderAdd_ce5l0_53  →  [class*="_sidebarListHeaderAdd_"]
    user-card__name                 →  [class~="user-card__name"]

同时必须挡住两类噪音：Tailwind 的工具类（p-3、w-[15.368px]）和组件库的通用前缀
（ant-badge、el-input、t-icon）——前者改样式就变，后者全站同名，唯一也说明不了是谁。
"""
import unittest

from app.services.recording.locators import (
    PW_KINDS, RF_KINDS, build_specs, class_stem, class_stems, is_vendor_class, pick_for, pool_for,
)
from app.services.recording.session import TARGET_MARK_ATTR, RecordingSession

PW = 'playwright-ts'
RF = 'robot-selenium'

# 下面这些 class 全部来自真实录制页面的快照（.tmp-ai-locate/hard-elements.json），
# 不是编出来的例子：Vite CSS Modules 的 `_name_hash_line`、TDesign 的 t-、Tailwind 的原子类。
REAL = [
    ('_sidebarListHeaderAdd_ce5l0_53', ('_sidebarListHeaderAdd_', False)),
    ('_itemMenu_fxrlp_33', ('_itemMenu_', False)),
    ('_itemMenuIcon_fxrlp_45', ('_itemMenuIcon_', False)),
    ('_input_xsgme_1', ('_input_', False)),
    ('_iconWrapper_dz1io_37 _deleteIcon_dz1io_48', None),
]

UTILITY = [
    'p-3 border-2 rounded-xl',
    'w-[15.368px] h-[15.368px] cursor-pointer',
    'text-white bg-[#FBE9FF]',
    'w-7 h-7 rounded-full',
    'flex-shrink-0',
    'items-center justify-between',
    'absolute bottom-0 right-0 w-24 h-24',
]

# 构建哈希型前缀：名字本身就是哈希 / 实例序号，换版本或换次渲染就变，必须丢掉。
HASH_VENDOR = ['css-1l86wfl', 'sc-bdVaJa', '_ngcontent-c12']

# 组件库的语义型前缀：以前和上面那组一起丢，现在照常生成候选。
# 理由见 locators._CLASS_VENDOR_UI 的注释：它们不依赖元素位置，比 css 结构路径稳；
# 只是比项目自己的命名泛（同一个弹窗里的输入框都叫 v-field__input），所以排在后面。
UI_VENDOR = ['v-field__input', 'el-input__inner', 'ant-btn-primary', 't-icon-chevron-down']


class StemTest(unittest.TestCase):
    def test_css_modules_name_survives_hash(self):
        self.assertEqual(class_stem('_sidebarListHeaderAdd_ce5l0_53'),
                         ('_sidebarListHeaderAdd_', False))
        self.assertEqual(class_stem('_itemMenu_fxrlp_33'), ('_itemMenu_', False))

    def test_hash_without_digits_is_still_stripped(self):
        """fxrlp 里一个数字都没有，靠「短短的小写串」而不是「含数字」认出来。"""
        self.assertEqual(class_stems('_itemMenu_fxrlp_33')[0][0], '_itemMenu_')

    def test_bem_and_camel_are_kept_whole(self):
        """没有哈希可剥的就用整词精确匹配（~=），比 *= 更窄。"""
        self.assertEqual(class_stems('user-card__name'), [('user-card__name', True)])
        self.assertEqual(class_stems('sidebarListHeaderAdd'), [('sidebarListHeaderAdd', True)])
        self.assertEqual(class_stems('user-card--active'), [('user-card', True)])

    def test_utility_classes_are_rejected(self):
        for raw in UTILITY:
            self.assertEqual(class_stems(raw), [], raw)

    def test_hash_prefixes_are_rejected(self):
        """哈希 / 实例序号型的前缀仍然要挡住：它们每次构建或渲染都变。"""
        for raw in HASH_VENDOR:
            self.assertEqual(class_stems(raw), [], raw)

    def test_component_library_names_are_kept(self):
        """组件库的类名照常生成：它不依赖元素位置，比 css 结构定位稳。

        以前这里整类丢掉，结果「只有 id + css 的输入框」在定位详情里只剩两条可选，
        而 css 是 `div:nth-of-type(4) > …` 这种一改布局就指到别人的东西。
        """
        self.assertEqual(class_stems('v-field__input'), [('v-field__input', True)])
        self.assertEqual(class_stems('el-input__inner'), [('el-input__inner', True)])
        self.assertTrue(is_vendor_class('v-field__input'))
        self.assertFalse(is_vendor_class('user-card__name'))

    def test_bem_element_separator_is_not_a_hash(self):
        """`v-field__input` 里的 input 不是哈希：整词精确匹配，不要退成 v-field_ 前缀匹配。"""
        self.assertEqual(class_stem('v-field__input'), ('v-field__input', True))
        self.assertEqual(class_stem('user-card__name'), ('user-card__name', True))

    def test_project_names_come_before_library_names(self):
        """同一个元素上既有项目命名又有组件库命名时，项目的那条排前面。"""
        stems = class_stems('v-field__input user-field-code')
        self.assertEqual([s[0] for s in stems], ['user-field-code', 'v-field__input'])

    def test_vendor_prefix_needs_a_boundary(self):
        """只写 `t` 会把 tab / title / tooltip 全吃掉：前缀后面必须真的跟分隔符。"""
        self.assertEqual(class_stems('title-icon'), [])
        self.assertEqual(class_stems('tab-panel'), [('tab-panel', True)])
        # el- 是组件库前缀，element- 不是（少了边界就是误伤）
        self.assertEqual(class_stems('el-input__inner'), [('el-input__inner', True)])
        self.assertFalse(is_vendor_class('element-header'))
        self.assertEqual(class_stems('element-header'), [('element-header', True)])
        # el-header 仍然没有候选，但拦住它的不是组件库前缀，而是「名字里没信息量」：
        # header 是布局词（见 _CLASS_UTILITY），el-container / el-main 同理。
        self.assertEqual(class_stems('el-header'), [])

    def test_longest_name_wins(self):
        """父子组件同时挂 class 时，取名字长的那个——它才是真正的那个组件。"""
        stems = class_stems('_itemMenu_fxrlp_33 _itemMenuIcon_fxrlp_45')
        self.assertEqual([s[0] for s in stems], ['_itemMenuIcon_', '_itemMenu_'])

    def test_selector_characters_are_not_emitted(self):
        """带引号 / 方括号的值没法安全放进选择器，直接跳过，不要拼出一条坏字符串。"""
        self.assertEqual(class_stems('w-[15.368px]'), [])
        self.assertEqual(class_stems('a"b'), [])


def snap(**over):
    base = {'tag': 'button', 'role': 'button', 'name': None, 'text': None,
            'css': 'div:nth-of-type(3) > div > button'}
    base.update(over)
    return base


class SpecTest(unittest.TestCase):
    def _kinds(self, **over):
        return [(s['kind'], s['desc']) for s in build_specs(snap(**over))]

    def test_both_frameworks_get_a_candidate(self):
        kinds = dict(self._kinds(class_raw='_sidebarListHeaderAdd_ce5l0_53'))
        self.assertEqual(kinds['class_part'], "locator('[class*=\"_sidebarListHeaderAdd_\"]')")
        self.assertEqual(kinds['rf_class_part'], 'rf class:_sidebarListHeaderAdd_')
        # RF 的 desc 只是标签，真正写进脚本的是 args[0]（和其它 RF 候选一致）。
        spec = next(s for s in build_specs(snap(class_raw='_sidebarListHeaderAdd_ce5l0_53'))
                    if s['kind'] == 'rf_class_part')
        self.assertEqual(spec['args'][0],
                         "xpath=//*[contains(@class, '_sidebarListHeaderAdd_')]")

    def test_exact_token_uses_double_quoted_rf_xpath(self):
        spec = next(s for s in build_specs(snap(class_raw='user-card__name'))
                    if s['kind'] == 'rf_class_part')
        self.assertEqual(
            spec['args'][0],
            "xpath=//*[contains(concat(' ', normalize-space(@class), ' '), ' user-card__name ')]")

    def test_no_class_no_candidate(self):
        """老数据没有 class_raw：不能凭空多出候选，也不能因此报错。"""
        kinds = [k for k, _ in self._kinds()]
        self.assertNotIn('class_part', kinds)
        self.assertNotIn('rf_class_part', kinds)

    def test_priority_is_between_text_and_css(self):
        self.assertLess(PW_KINDS.index('text'), PW_KINDS.index('class_part'))
        self.assertLess(PW_KINDS.index('class_part'), PW_KINDS.index('css'))
        self.assertLess(RF_KINDS.index('rf_row_scoped'), RF_KINDS.index('rf_class_part'))
        self.assertLess(RF_KINDS.index('rf_class_part'), RF_KINDS.index('rf_css'))

    def test_vendor_specs_are_flagged(self):
        """组件库的类名要能标出来，界面据此提示「这是控件类型，不是哪一个」。"""
        vendor = [s for s in build_specs(snap(class_raw='v-field__input'))
                  if s['kind'] in ('class_part', 'rf_class_part')]
        self.assertEqual(len(vendor), 2)
        self.assertTrue(all(s.get('vendor') for s in vendor))
        own = [s for s in build_specs(snap(class_raw='user-field-code'))
               if s['kind'] in ('class_part', 'rf_class_part')]
        self.assertEqual(len(own), 2)
        self.assertFalse(any(s.get('vendor') for s in own))

    def test_vendor_class_ranks_after_own_class_before_css(self):
        """两条 class 同时存在时，项目自己的在前；组件库那条仍在 css 之前。"""
        counted = [{'kind': 'css', 'desc': 'css:x', 'count': 1},
                   {'kind': 'class_part', 'desc': 'pw:vendor', 'count': 1, 'vendor': True},
                   {'kind': 'class_part', 'desc': 'pw:own', 'count': 1}]
        self.assertEqual([c['desc'] for c in pool_for(PW, counted)],
                         ['pw:own', 'pw:vendor', 'css:x'])


PAGE = '''<!doctype html><html><head><meta charset="utf-8"></head><body>
<div class="app-shell">
  <aside class="_sidebar_1rfyg_12">
    <button class="_sidebarListHeaderAdd_ce5l0_53" data-idx="add">+</button>
    <ul>
      <li class="_itemMenu_fxrlp_33" data-idx="i1">会话一</li>
      <li class="_itemMenu_fxrlp_33" data-idx="i2">会话二</li>
      <li class="_itemMenu_fxrlp_33" data-idx="i3">会话三</li>
    </ul>
  </aside>
  <main class="p-3 border-2 rounded-xl">
    <button class="ant-btn ant-btn-primary" data-idx="ant">确定</button>
  </main>
</div>
</body></html>'''


IDX_JS = "els => els.map(e => e.getAttribute('data-idx'))"


class _Counter:
    _count = RecordingSession._count
    _relation = RecordingSession._relation
    _clear_marks = RecordingSession._clear_marks


class ClassLocatorOnRealPageTest(unittest.TestCase):
    """真正跑一遍：Playwright 的 css 引擎认不认 ~= / *=，RF 的 xpath 是不是同一个集合。"""

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch()
        cls._page = cls._browser.new_page()
        cls._page.set_content(PAGE)

    @classmethod
    def tearDownClass(cls):
        cls._browser.close()
        cls._pw.stop()

    def setUp(self):
        self.page = self._page
        self.counter = _Counter()

    def _mark(self, selector, mark='cm1'):
        self.page.evaluate(
            """([sel, attr, m]) => {
                 document.querySelectorAll('[' + attr + ']').forEach(e => e.removeAttribute(attr));
                 document.querySelector(sel).setAttribute(attr, m);
               }""",
            [selector, TARGET_MARK_ATTR, mark])
        return mark

    def _count(self, raw, mark):
        out = self.counter._count(self.page.main_frame, build_specs(snap(class_raw=raw)),
                                  mark=mark)
        return {c['kind']: c for c in out}

    def test_hash_prefix_matches_exactly_one_element(self):
        mark = self._mark('[data-idx="add"]')
        got = self._count('_sidebarListHeaderAdd_ce5l0_53 ant-btn', mark)
        self.assertEqual(got['class_part']['count'], 1)
        self.assertEqual(got['class_part']['relation'], 'self')

    def test_hash_prefix_is_not_confused_by_longer_sibling_class(self):
        """_itemMenu_ 不能吃掉 _itemMenuIcon_：名字后面的下划线就是边界。"""
        mark = self._mark('[data-idx="i2"]')
        got = self._count('_itemMenu_fxrlp_33 _itemMenuIcon_fxrlp_45', mark)
        # 页面上的两个类都只命中 1 个（i2 同时挂了两个 class 时才是 1）；
        # 这里 i2 只挂 _itemMenu_，所以命中 3 个、index 指向第 2 个。
        self.assertEqual(got['class_part']['count'], 3)
        self.assertEqual(got['class_part']['index'], 1)
        self.assertEqual(got['rf_class_part']['count'], 3)

    def test_exact_token_matches_only_that_token(self):
        mark = self._mark('[data-idx="i1"]')
        got = self._count('_itemMenu_fxrlp_33', mark)
        # 剥掉哈希后是 *=，三个 li 都命中；换成整词（user-card__name 那种）才是精确的。
        self.assertEqual(got['class_part']['count'], 3)
        self.assertEqual(got['rf_class_part']['count'], 3)

    def test_pick_prefers_class_over_css_when_nothing_else_is_unique(self):
        """没有 role / 文本可用时，class 候选必须赢过 css 结构路径。"""
        mark = self._mark('[data-idx="add"]')
        counted = self.counter._count(self.page.main_frame,
                                      build_specs(snap(class_raw='_sidebarListHeaderAdd_ce5l0_53')),
                                      mark=mark)
        for framework in (PW, RF):
            picked = pick_for(framework, counted)
            self.assertIsNotNone(picked, framework)
            self.assertEqual(picked['kind'],
                             'class_part' if framework == PW else 'rf_class_part')


VUITIFY_PAGE = '''<!doctype html><html><head><meta charset="utf-8"></head><body>
<div class="demo">
  <div class="v-field"><input class="v-field__input" id="input-v-450"></div>
  <div class="v-field"><input class="v-field__input" id="input-v-451"></div>
  <div class="v-field"><input class="v-field__input" id="input-v-452"></div>
</div>
</body></html>'''


class TopUpCandidatesTest(unittest.TestCase):
    """老草稿补候选：录制时按旧规则存下来的候选里没有 class，打开定位详情要能补上。

    真实场景（草稿 92edc80d 第 12 步）：快照是 `class="v-field__input"` 的输入框，
    但候选只有 rf_id_loose + rf_css —— 因为当时的规则把 v-* 整类丢掉了。
    """

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch()
        cls._page = cls._browser.new_page()
        cls._page.set_content(VUITIFY_PAGE)

    @classmethod
    def tearDownClass(cls):
        cls._browser.close()
        cls._pw.stop()

    def _target(self):
        snap = {'tag': 'input', 'id': 'input-v-451', 'class_raw': 'v-field__input',
                'css': '#input-v-451'}
        return {'alias': '输入框#2', 'snap': snap,
                'candidates': [
                    {'kind': 'rf_id_loose', 'desc': "rf id:input-v-451", 'count': 1,
                     'spec': {'kind': 'rf_id_loose', 'method': 'locator',
                              'args': ["xpath=//*[@id='input-v-451']"], 'kwargs': {},
                              'desc': "rf id:input-v-451"}},
                    {'kind': 'rf_css', 'desc': 'rf css:#input-v-451', 'count': 1,
                     'spec': {'kind': 'rf_css', 'method': 'locator', 'args': ['css=#input-v-451'],
                              'kwargs': {}, 'desc': 'rf css:#input-v-451'}},
                    {'kind': 'css', 'desc': "locator('#input-v-451')", 'count': 1,
                     'spec': {'kind': 'css', 'method': 'locator', 'args': ['#input-v-451'],
                              'kwargs': {}, 'desc': "locator('#input-v-451')"}},
                ],
                'primary': {'kind': 'rf_id_loose', 'desc': "rf id:input-v-451", 'count': 1}}

    def _session(self):
        import threading
        session = RecordingSession.__new__(RecordingSession)
        session._lock = threading.Lock()
        return session

    def test_fills_missing_class_candidates(self):
        target = self._target()
        session = self._session()
        step = {'no': 12, 'target': target}          # 没有 _doc：按「同一页面」处理
        added = session._top_up_candidates(step, target, self._page.main_frame, RF)
        self.assertEqual(added, 2)                   # 两套框架各一条 class 候选
        kinds = [c['kind'] for c in target['candidates']]
        self.assertEqual(kinds[:3], ['rf_id_loose', 'rf_css', 'css'])   # 已有候选原样在前
        self.assertIn('rf_class_part', kinds)
        self.assertIn('class_part', kinds)
        rf = next(c for c in target['candidates'] if c['kind'] == 'rf_class_part')
        self.assertEqual(rf['count'], 3)             # 页面上一共三个输入框
        self.assertEqual(rf['index'], 1)             # 指向被标记的那个（第 2 个）
        self.assertTrue(rf.get('vendor'))
        # 主定位不能被补候选改掉：老步骤生成出来的东西不该因为「点开看了一眼」而变
        self.assertEqual(target['primary']['desc'], "rf id:input-v-451")

    def test_second_call_adds_nothing(self):
        target = self._target()
        session = self._session()
        step = {'no': 12, 'target': target}
        session._top_up_candidates(step, target, self._page.main_frame, RF)
        before = len(target['candidates'])
        self.assertEqual(session._top_up_candidates(step, target,
                                                    self._page.main_frame, RF), 0)
        self.assertEqual(len(target['candidates']), before)

    def test_other_page_is_left_alone(self):
        """页面已经不是录它的那一页：补出来的候选没有可信的 relation，一条都不补。"""
        target = self._target()
        session = self._session()
        step = {'no': 12, 'target': target, '_doc': {'url': 'http://other/#/x'}}
        self.assertEqual(session._top_up_candidates(step, target,
                                                    self._page.main_frame, RF), 0)
        self.assertEqual(len(target['candidates']), 3)


if __name__ == '__main__':
    unittest.main()
