"""新增属性定位：测试钩子属性、PW id/name、aria-labelledby、alt/title。

两组用例：
- 纯函数：build_specs 是否按快照生成候选、优先级是否正确、动态 id 是否仍被挡住；
- 真浏览器 + 真 recorder.js：点一下元素，读它 emit 的快照，再用 Playwright 真跑候选。
"""
import json
import unittest

from app.services.recording.locators import (
    PW_KINDS, RF_KINDS, build_locator, build_specs, pick_for,
)
from app.services.recording.session import RECORDER_JS


class PriorityOrderTest(unittest.TestCase):
    def test_pw_order_matches_agreed_priority(self):
        self.assertEqual(PW_KINDS, (
            'testid', 'test_attr', 'id', 'name', 'role', 'row_scoped', 'label', 'alt',
            'placeholder', 'title', 'role_bare', 'text', 'class_part', 'id_loose', 'css'))

    def test_rf_order_matches_agreed_priority(self):
        self.assertEqual(RF_KINDS, (
            'rf_testid', 'rf_test_attr', 'rf_id', 'rf_name', 'rf_aria', 'rf_label', 'rf_alt',
            'rf_xpath', 'rf_text_leaf', 'rf_title', 'rf_row_scoped', 'rf_class_part',
            'rf_num_wild', 'rf_id_loose', 'rf_css'))

    def test_test_attrs_rank_between_testid_and_id(self):
        counted = [
            {'kind': 'id', 'desc': 'id', 'count': 1},
            {'kind': 'role', 'desc': 'role', 'count': 1},
            {'kind': 'test_attr', 'desc': 'test_attr', 'count': 1},
            {'kind': 'testid', 'desc': 'testid', 'count': 1},
        ]
        self.assertEqual(pick_for('playwright-ts', counted)['kind'], 'testid')
        counted = [c for c in counted if c['kind'] != 'testid']
        self.assertEqual(pick_for('playwright-ts', counted)['kind'], 'test_attr')

    def test_pw_id_and_name_rank_before_role(self):
        counted = [
            {'kind': 'role', 'desc': 'role', 'count': 1},
            {'kind': 'name', 'desc': 'name', 'count': 1},
            {'kind': 'id', 'desc': 'id', 'count': 1},
        ]
        self.assertEqual(pick_for('playwright-ts', counted)['kind'], 'id')
        counted = [c for c in counted if c['kind'] != 'id']
        self.assertEqual(pick_for('playwright-ts', counted)['kind'], 'name')

    def test_loose_id_is_below_class_part_but_above_css(self):
        counted = [
            {'kind': 'css', 'desc': 'css', 'count': 1},
            {'kind': 'id_loose', 'desc': 'loose', 'count': 1},
            {'kind': 'class_part', 'desc': 'class', 'count': 2},
        ]
        self.assertEqual(pick_for('playwright-ts', counted)['kind'], 'id_loose')
        counted[2]['count'] = 1
        self.assertEqual(pick_for('playwright-ts', counted)['kind'], 'class_part')


class SpecsTest(unittest.TestCase):
    def _pw(self, snap, kind):
        return [s for s in build_specs(snap) if s['kind'] == kind]

    def _rf(self, snap, kind):
        return [s for s in build_specs(snap) if s['kind'] == kind]

    def test_test_hook_attrs_are_projected_to_both_frameworks(self):
        snap = {
            'tag': 'button', 'role': 'button', 'css': 'div > button',
            'test_attrs': {
                'data-test': 'dt', 'data-test-id': 'dti', 'data-qa': 'qa',
                'data-cy': 'cy', 'data-automation-id': 'auto', 'data-id': 'business',
            },
        }
        pw = self._pw(snap, 'test_attr')
        rf = self._rf(snap, 'rf_test_attr')
        self.assertEqual([s['args'][0] for s in pw], [
            '[data-test="dt"]', '[data-test-id="dti"]', '[data-qa="qa"]',
            '[data-cy="cy"]', '[data-automation-id="auto"]'])
        self.assertEqual([s['desc'] for s in pw][0], "locator('[data-test=\"dt\"]')")
        self.assertEqual(len(rf), 5)
        self.assertEqual(rf[0]['args'][0], "xpath=//*[@data-test='dt']")
        self.assertNotIn('business', ' '.join(s['desc'] for s in build_specs(snap)))

    def test_pw_stable_id_and_name_candidates(self):
        snap = {'tag': 'input', 'role': 'textbox', 'id': 'account-id',
                'attr_name': 'account', 'css': 'div > input'}
        pw_id = self._pw(snap, 'id')
        pw_name = self._pw(snap, 'name')
        self.assertEqual(pw_id[0]['args'], ['#account-id'])
        self.assertEqual(pw_id[0]['desc'], "locator('#account-id')")
        self.assertEqual(pw_name[0]['args'], ['[name="account"]'])
        self.assertEqual(self._rf(snap, 'rf_id')[0]['args'], ["xpath=//*[@id='account-id']"])
        self.assertEqual(self._rf(snap, 'rf_name')[0]['args'], ["xpath=//*[@name='account']"])
        # 含冒号等 CSS 特殊字符的 id 退回属性选择器，避免 #user:1 被当成伪类
        self.assertEqual(self._pw(dict(snap, id='user:1'), 'id')[0]['args'],
                         ['[id="user:1"]'])

    def test_dynamic_ids_stay_dropped_for_both_frameworks(self):
        for element_id in ('el-id-749-6', 'input-v-153', 'react-select-3-input', ':r1:'):
            with self.subTest(id=element_id):
                snap = {'tag': 'input', 'role': 'textbox', 'id': element_id, 'css': 'input'}
                kinds = [s['kind'] for s in build_specs(snap)]
                self.assertNotIn('id', kinds)
                self.assertNotIn('id_loose', kinds)
                self.assertNotIn('rf_id', kinds)
                self.assertNotIn('rf_id_loose', kinds)
                self.assertNotIn(element_id, ' '.join(s['desc'] for s in build_specs(snap)))

    def test_loose_ids_are_downgraded_for_both_frameworks(self):
        for element_id in ('btn-1234', 'input-0', 'order-20261028-001'):
            with self.subTest(id=element_id):
                snap = {'tag': 'input', 'role': 'textbox', 'id': element_id, 'css': 'input'}
                self.assertEqual(len(self._pw(snap, 'id_loose')), 1)
                self.assertEqual(self._pw(snap, 'id'), [])
                self.assertEqual(len(self._rf(snap, 'rf_id_loose')), 1)
                self.assertEqual(self._rf(snap, 'rf_id'), [])

    def test_aria_labelledby_feeds_accessible_name_and_rf_aria(self):
        snap = {
            'tag': 'input', 'role': 'textbox', 'id': None, 'attr_name': None,
            'aria_labelledby': '邮箱', 'aria_labelledby_ids': ['lbl-email'],
            'css': 'div > input',
        }
        roles = self._pw(snap, 'role')
        self.assertEqual(roles[0]['desc'],
                         "getByRole('textbox', { name: '邮箱', exact: true })")
        rf = self._rf(snap, 'rf_aria')
        self.assertEqual(len(rf), 1)
        self.assertEqual(rf[0]['args'],
                         ["xpath=//*[@aria-labelledby=//*[normalize-space(.)='邮箱']/@id]"])

    def test_aria_labelledby_multiple_ids(self):
        snap = {
            'tag': 'input', 'role': 'textbox',
            'aria_labelledby': '姓 名', 'aria_labelledby_ids': ['lbl-a', 'lbl-b'],
            'css': 'input',
        }
        rf = self._rf(snap, 'rf_aria')
        self.assertEqual(len(rf), 1)
        self.assertIn("contains(concat(' ', normalize-space(@aria-labelledby), ' '), ' lbl-a ')",
                      rf[0]['args'][0])
        self.assertIn("contains(concat(' ', normalize-space(@aria-labelledby), ' '), ' lbl-b ')",
                      rf[0]['args'][0])
        # 引用 id 是动态的就不把 id 写进 xpath，避免刷新后失效
        snap['aria_labelledby_ids'] = ['el-id-1-2', 'lbl-b']
        self.assertEqual(self._rf(snap, 'rf_aria'), [])

    def test_alt_and_title_candidates(self):
        snap = {'tag': 'img', 'role': 'img', 'alt': '公司Logo', 'title': '提示',
                'css': 'div > img'}
        self.assertEqual(self._pw(snap, 'alt')[0]['desc'],
                         "getByAltText('公司Logo', { exact: true })")
        self.assertEqual(self._pw(snap, 'title')[0]['desc'],
                         "getByTitle('提示', { exact: true })")
        self.assertEqual(self._rf(snap, 'rf_alt')[0]['args'],
                         ["xpath=//*[@alt='公司Logo']"])
        self.assertEqual(self._rf(snap, 'rf_title')[0]['args'],
                         ["xpath=//*[@title='提示']"])

    def test_alt_ranks_above_title_and_title_above_bare_role(self):
        counted = [
            {'kind': 'role_bare', 'desc': 'bare', 'count': 1},
            {'kind': 'title', 'desc': 'title', 'count': 1},
            {'kind': 'alt', 'desc': 'alt', 'count': 1},
        ]
        self.assertEqual(pick_for('playwright-ts', counted)['kind'], 'alt')
        counted = [c for c in counted if c['kind'] != 'alt']
        self.assertEqual(pick_for('playwright-ts', counted)['kind'], 'title')

    def test_numeric_title_and_alt_are_volatile(self):
        snap = {'tag': 'img', 'alt': '图 3', 'title': '第 3 项', 'css': 'img'}
        specs = build_specs(snap)
        self.assertTrue(next(s for s in specs if s['kind'] == 'alt').get('volatile'))
        self.assertTrue(next(s for s in specs if s['kind'] == 'title').get('volatile'))
        self.assertTrue(next(s for s in specs if s['kind'] == 'rf_alt').get('volatile'))
        self.assertTrue(next(s for s in specs if s['kind'] == 'rf_title').get('volatile'))


HTML = '''<!doctype html><html><head><meta charset="utf-8"></head><body style="padding:20px">
<div style="display:flex;flex-direction:column;gap:14px;align-items:flex-start">
  <button id="id-only" type="button" style="width:120px;height:24px"></button>
  <button id="hook" data-testid="tid-1" data-test="dt-1" data-qa="qa-1"
          data-cy="cy-1" data-test-id="dti-1" data-automation-id="auto-1"
          type="button" style="width:120px;height:24px"></button>
  <img id="logo" alt="公司Logo" width="24" height="24"
       src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='24' height='24'/%3E">
  <button id="tip-btn" title="提示按钮" type="button" style="width:120px;height:24px"></button>
  <span id="lbl-email">邮箱</span><input id="email" aria-labelledby="lbl-email" type="text">
  <input id="account" name="account" type="text">
</div></body></html>'''


class RecorderCaptureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls._browser.close()
        cls._pw.stop()

    def setUp(self):
        self.page = self._browser.new_page()

    def tearDown(self):
        self.page.close()

    def _snap_of_click(self, selector):
        self.page.set_content(HTML)
        self.page.evaluate("""() => {
            window.__pwRecorderInstalled = false;
            window.__events = [];
            window.__pwEmit = (raw) => window.__events.push(raw);
        }""")
        self.page.add_script_tag(path=RECORDER_JS)
        self.page.click(selector)
        events = [json.loads(raw) for raw in self.page.evaluate('window.__events')]
        clicks = [e for e in events if e.get('type') == 'click']
        self.assertTrue(clicks, '没有录到 click 事件：%s' % [e.get('type') for e in events])
        return clicks[-1]['snap']

    def _assert_candidate(self, snap, kind, expected_count=1):
        specs = [s for s in build_specs(snap) if s['kind'] == kind]
        self.assertTrue(specs, '快照没有生成 %s 候选' % kind)
        for spec in specs:
            self.assertEqual(build_locator(self.page, spec).count(), expected_count, spec['desc'])

    def test_hook_attrs_are_captured_and_resolve(self):
        snap = self._snap_of_click('#hook')
        self.assertEqual(snap['testid'], 'tid-1')
        self.assertEqual(snap['test_attrs'], {
            'data-test': 'dt-1', 'data-test-id': 'dti-1', 'data-qa': 'qa-1',
            'data-cy': 'cy-1', 'data-automation-id': 'auto-1',
        })
        self._assert_candidate(snap, 'testid')
        self._assert_candidate(snap, 'test_attr')
        self._assert_candidate(snap, 'rf_testid')
        self._assert_candidate(snap, 'rf_test_attr')

    def test_id_and_name_are_captured_and_resolve(self):
        snap = self._snap_of_click('#id-only')
        self.assertEqual(snap['id'], 'id-only')
        self._assert_candidate(snap, 'id')
        self._assert_candidate(snap, 'rf_id')

        snap = self._snap_of_click('#account')
        self.assertEqual(snap['attr_name'], 'account')
        self._assert_candidate(snap, 'name')
        self._assert_candidate(snap, 'rf_name')

    def test_alt_title_and_aria_labelledby_are_captured_and_resolve(self):
        snap = self._snap_of_click('#logo')
        self.assertEqual(snap['alt'], '公司Logo')
        self._assert_candidate(snap, 'alt')
        self._assert_candidate(snap, 'rf_alt')

        snap = self._snap_of_click('#tip-btn')
        self.assertEqual(snap['title'], '提示按钮')
        self._assert_candidate(snap, 'title')
        self._assert_candidate(snap, 'rf_title')

        snap = self._snap_of_click('#email')
        self.assertEqual(snap['aria_labelledby'], '邮箱')
        self.assertEqual(snap['aria_labelledby_ids'], ['lbl-email'])
        self.assertEqual(snap['name'], '邮箱')
        self._assert_candidate(snap, 'role')
        self._assert_candidate(snap, 'rf_aria')


if __name__ == '__main__':
    unittest.main()
