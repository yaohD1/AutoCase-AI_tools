# -*- coding: utf-8 -*-
"""提取变量的定位：页面数字换了，定位不能跟着一起失效。

背景：录制「916终端总数」时，候选里最好的一条是 `//div[normalize-space(.)='916终端总数']`。
数字本身会被提取成变量，却又被写进了定位——第二天页面上是 917，这条命中 0，
回放报「读不到 total 的值」，看起来像元素没了，其实是定位跟着数据变了。

修法是给 capture 这类目标多一档定位：
  1) 优先选不含数字的候选（class / 结构），排序时把「文本里带数字」的沉底；
  2) 没有的话，用文字里的标签部分（终端总数）生成一条「数字通配」定位；
  3) 两档都不成立就保留原样，由界面标出「定位含数字」，不假装解决。

这里钉住的是：锚文本怎么切、候选怎么生成、排序怎么沉底、以及在真页面上
数字从 916 变成 917 之后还命中不命中。
"""
import unittest

from app.services.recording.locators import (build_locator, build_specs, num_anchor,
                                             num_wild_expr, pool_for, prefer_key, stale_check)

RF = 'robot-selenium'
PW = 'playwright-ts'


def wild_specs(**snap):
    """只取「数字通配」那一条候选。"""
    base = {'tag': 'div'}
    base.update(snap)
    return [s for s in build_specs(base) if s['kind'] == 'rf_num_wild']


def kind_specs(kind, **snap):
    base = {'tag': 'div'}
    base.update(snap)
    return [s for s in build_specs(base) if s['kind'] == kind]


def mk(kind, count=1, volatile=False, relation='self'):
    item = {'kind': kind, 'desc': kind, 'count': count, 'relation': relation}
    if volatile:
        item['volatile'] = True
    return item


class AnchorTest(unittest.TestCase):
    """锚文本：从「916终端总数」里切出「终端总数」。"""

    def test_number_in_front(self):
        self.assertEqual(num_anchor('916终端总数'), '终端总数')

    def test_number_behind(self):
        self.assertEqual(num_anchor('终端资产 915'), '终端资产')

    def test_number_in_middle(self):
        self.assertEqual(num_anchor('共915条记录'), '条记录')

    def test_longest_part_wins(self):
        # 「在线率 1.75% 今日」：切出来「在线率」「% 今日」，取长的那个当锚点。
        self.assertEqual(num_anchor('在线率 1.75% 今日'), '在线率')

    def test_thousands_separator_is_one_run(self):
        # 1,234 要当成一整段切掉；按单个字符切会剩下「，」和「 元」，
        # 拼不回原来的意思，还会拿「元」这种单字去定位。
        self.assertIsNone(num_anchor('1,234.56 元'))

    def test_single_char_anchor_rejected(self):
        # 单个「元」「条」当锚点会命中一大片，那不是定位，是碰运气。
        self.assertIsNone(num_anchor('共 915 条'))
        self.assertIsNone(num_anchor('915 元'))

    def test_two_letters_is_not_enough(self):
        # 「UE1220 5/7」里的 UE 只有两个字母：拿它定位，页面上 UE2、UE1221 全会命中，
        # 当前页恰好唯一不代表它是个好锚点。
        self.assertIsNone(num_anchor('UE1220 5/7'))

    def test_english_word_is_enough(self):
        # 五个字母够分量；半角按 0.5 算，所以要求比汉字更长的片段。
        self.assertEqual(num_anchor('Total 916 items'), 'Total')

    def test_no_digit_means_no_anchor(self):
        self.assertIsNone(num_anchor('终端总数'))
        self.assertIsNone(num_anchor(''))


class SpecTest(unittest.TestCase):
    """候选生成：什么时候给通配，怎么给。"""

    def test_generates_wild_candidate(self):
        specs = wild_specs(text='916终端总数')
        self.assertEqual(len(specs), 1)
        self.assertEqual(specs[0]['desc'], 'rf num:终端总数')
        self.assertTrue(specs[0]['args'][0].startswith('xpath='))

    def test_expression_drops_digits_not_text(self):
        expr = num_wild_expr('div', '终端总数')
        # 剔掉的只有数字和标点：文字一进这张表，「终端总数」和「终端数量」就会被当成同一个。
        self.assertIn("translate(normalize-space(.), '0123456789,. :/-', '')", expr)
        self.assertIn("= '终端总数'", expr)
        # 必须排除「文本正好就是锚」的那一层，否则最内层约束会选中标签节点，
        # 回放时读出来一个数字都没有。
        self.assertIn("normalize-space(.) != '终端总数'", expr)

    def test_pure_number_gets_no_wild(self):
        # 元素文字整段都是数字：没有标签可锚，这一档生成不出来——应该落到「标警告」那档，
        # 而不是编一条「包含 916」的定位（那还是把数字写进去了）。
        self.assertEqual(wild_specs(text='916'), [])

    def test_two_text_variants_make_one_candidate(self):
        # innerText 和 textContent 经常切出同一个锚，不能因此多出一条重复候选。
        specs = wild_specs(text='916终端总数', text_flat='916终端总数')
        self.assertEqual(len(specs), 1)

    def test_span_also_gets_wild(self):
        specs = wild_specs(tag='span', text='916终端总数')
        self.assertEqual(len(specs), 1)
        self.assertIn('//span[', specs[0]['args'][0])

    def test_text_without_digit_untouched(self):
        # 普通按钮不受影响：不生成通配，也不会被打上 volatile。
        specs = build_specs({'tag': 'button', 'text': '保存'})
        self.assertEqual([s for s in specs if s['kind'] == 'rf_num_wild'], [])
        self.assertFalse(any(s.get('volatile') for s in specs))


class VolatileMarkTest(unittest.TestCase):
    """含数字的文本候选要打标记，不含的不打。"""

    def test_rf_text_leaf_marked(self):
        specs = kind_specs('rf_text_leaf', text='916终端总数')
        self.assertEqual(len(specs), 1)
        self.assertTrue(specs[0].get('volatile'))

    def test_rf_xpath_text_marked(self):
        specs = kind_specs('rf_xpath', tag='button', text='查看 10 条')
        self.assertTrue(specs)
        self.assertTrue(all(s.get('volatile') for s in specs))

    def test_class_candidate_not_marked(self):
        specs = kind_specs('rf_class_part', text='916终端总数', class_raw='stat-item')
        self.assertTrue(specs)
        self.assertFalse(any(s.get('volatile') for s in specs))

    def test_pw_text_marked(self):
        specs = kind_specs('text', text='916终端总数')
        self.assertEqual(len(specs), 1)
        self.assertTrue(specs[0].get('volatile'))


class OrderTest(unittest.TestCase):
    """排序：class 先，通配其次，含数字的文本沉底但不删除。"""

    def test_class_beats_wild(self):
        # 有 class 用 class：它不依赖文字，数据变了也不受影响。
        pool = pool_for(RF, [mk('rf_num_wild'), mk('rf_class_part')])
        self.assertEqual([c['kind'] for c in pool], ['rf_class_part', 'rf_num_wild'])

    def test_wild_beats_volatile_text(self):
        pool = pool_for(RF, [mk('rf_text_leaf', volatile=True), mk('rf_num_wild')])
        self.assertEqual([c['kind'] for c in pool], ['rf_num_wild', 'rf_text_leaf'])

    def test_volatile_text_sinks_below_class(self):
        pool = pool_for(RF, [mk('rf_text_leaf', volatile=True), mk('rf_class_part')])
        self.assertEqual([c['kind'] for c in pool], ['rf_class_part', 'rf_text_leaf'])

    def test_volatile_text_still_used_when_alone(self):
        # 沉底不是删除：页面上没有别的东西可用时，它仍然是唯一能跑的那条。
        # 键越小越优先，所以它的键要比 css 小（排在 css 前面），而不是比它大。
        pool = pool_for(RF, [mk('rf_text_leaf', volatile=True), mk('rf_css')])
        self.assertEqual(pool[0]['kind'], 'rf_text_leaf')
        self.assertLess(prefer_key(pool[0], RF), prefer_key(pool[1], RF))

    def test_plain_text_keeps_its_place(self):
        # 不含数字的文本没有被降级，仍然压过 class：按钮写「导出」，文字就是它最好的身份。
        pool = pool_for(RF, [mk('rf_class_part'), mk('rf_text_leaf')])
        self.assertEqual([c['kind'] for c in pool], ['rf_text_leaf', 'rf_class_part'])

    def test_pw_text_sinks_below_class(self):
        pool = pool_for(PW, [mk('text', volatile=True), mk('class_part'), mk('css')])
        self.assertEqual([c['kind'] for c in pool], ['class_part', 'text', 'css'])


class StaleCheckTest(unittest.TestCase):
    """重新校验把主定位换掉时，别把「我们换得更稳」报成「页面变了」。"""

    def test_reranked_to_stable_candidate_is_not_stale(self):
        prev = {'kind': 'text', 'desc': "getByText('916终端总数')", 'volatile': True}
        new = {'kind': 'rf_num_wild', 'desc': 'rf num:终端总数', 'count': 1}
        # 原来那条带着会变的数字，新选的这条不带：这是定位策略升级，不是改版。
        self.assertEqual(stale_check(prev['desc'], new, prev), 'unique')

    def test_real_change_still_reported(self):
        # 页面真的换了元素、两条都不含数字：照样要报 stale，不能一律放过。
        prev = {'kind': 'text', 'desc': "getByText('保存')"}
        new = {'kind': 'text', 'desc': "getByText('提交')", 'count': 1}
        self.assertEqual(stale_check(prev['desc'], new, prev), 'stale')

    def test_without_previous_keeps_old_behaviour(self):
        # 老调用方不传 previous：行为与改造前一致。
        self.assertEqual(stale_check('a', {'kind': 'text', 'desc': 'b', 'count': 1}), 'stale')


class LiveTest(unittest.TestCase):
    """真浏览器：数字换了，通配定位还能命中；原来的文本定位会失效。"""

    CARD = """
    <div id="cards">
      <div class="stat-card"><div class="stat-num">%s</div><div class="stat-label">终端总数</div></div>
      <div class="stat-card"><div class="stat-num">16</div><div class="stat-label">在线总数</div></div>
      <div class="stat-card"><div class="stat-num">289</div><div class="stat-label">监控终端数</div></div>
    </div>
    """
    FLAT = '<div class="flat-item">%s终端总数</div>'

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch()
        cls._page = cls._browser.new_page()

    @classmethod
    def tearDownClass(cls):
        cls._browser.close()
        cls._pw.stop()

    def shot(self, html):
        self._page.set_content('<!doctype html><html><body>%s</body></html>' % html)

    def test_wild_survives_number_change(self):
        snap = {'tag': 'div', 'text': '916终端总数', 'text_flat': '916终端总数'}
        wild = wild_specs(**snap)[0]
        for num in ('916', '917', '1234'):
            self.shot(self.CARD % num)
            loc = build_locator(self._page, wild)
            self.assertEqual(loc.count(), 1, '%s 时通配命中数不对' % num)
            self.assertIn(num, loc.first.inner_text())

    def test_plain_text_locator_breaks(self):
        # 对照组：证明问题真实存在。录制时写的 '916终端总数'，页面上变成 917 就命中 0。
        self.shot(self.CARD % '917')
        stale = kind_specs('rf_text_leaf', text='916终端总数', text_flat='916终端总数')[0]
        self.assertEqual(build_locator(self._page, stale).count(), 0)

    def test_label_node_not_selected(self):
        # 最内层约束不能把标签节点选进来，否则回放读出来一个数字都没有。
        self.shot(self.CARD % '916')
        snap = {'tag': 'div', 'text': '916终端总数', 'text_flat': '916终端总数'}
        el = build_locator(self._page, wild_specs(**snap)[0]).first
        self.assertNotIn('stat-label', el.get_attribute('class') or '')
        self.assertIn('916', el.inner_text())

    def test_contained_label_is_not_confused(self):
        # 「监控终端总数」包含「终端总数」：只写 contains 会同时命中两张卡，
        # 通配候选直接不唯一、白做。translate 精确匹配要把它排除掉。
        self.shot('<div class="stat-card"><div class="stat-num">916</div>'
                  '<div class="stat-label">终端总数</div></div>'
                  '<div class="stat-card"><div class="stat-num">289</div>'
                  '<div class="stat-label">监控终端总数</div></div>')
        snap = {'tag': 'div', 'text': '916终端总数', 'text_flat': '916终端总数'}
        self.assertEqual(build_locator(self._page, wild_specs(**snap)[0]).count(), 1)

    def test_flat_structure(self):
        # 数字和标签在同一段文字里（没有独立的子节点）。
        snap = {'tag': 'div', 'text': '916终端总数', 'text_flat': '916终端总数'}
        wild = wild_specs(**snap)[0]
        for num in ('916', '917'):
            self.shot(self.FLAT % num)
            loc = build_locator(self._page, wild)
            self.assertEqual(loc.count(), 1)
            self.assertIn(num, loc.first.inner_text())

    def test_count_carries_the_volatile_mark(self):
        """候选这一层必须带上 volatile，否则排序静默失效。

        这是实际踩到的坑：build_specs 把 volatile 打在 spec 上，_count 重建候选项时
        只取了 kind/desc/count/spec，标记没搬过来 —— 候选有了、排序没生效，
        界面上明明摆着一条不含数字的候选，选出来的还是那条会跟着数据变的。
        """
        from app.services.recording.session import RecordingSession
        self.shot(self.CARD % '918')
        snap = {'tag': 'div', 'text': '918终端总数', 'text_flat': '918终端总数',
                'class_raw': 'stat-card'}
        session = RecordingSession.__new__(RecordingSession)
        counted = session._count(self._page, build_specs(snap))
        leaf = [c for c in counted if c['kind'] == 'rf_text_leaf']
        self.assertTrue(leaf, '没生成文本候选')
        self.assertTrue(leaf[0].get('volatile'), '候选项上丢了 volatile 标记')
        self.assertEqual(locators_pick(counted)['kind'], 'rf_num_wild')


def locators_pick(counted):
    from app.services.recording.locators import pick_for
    return pick_for(RF, counted)


if __name__ == '__main__':
    unittest.main()
