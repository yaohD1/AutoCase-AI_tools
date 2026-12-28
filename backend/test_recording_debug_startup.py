"""调试启动阶段：浏览器/地址/登录这些准备步骤自动跑完，再停在第一个业务步骤前。

真实案例：新生成的 Robot 用例没有 Suite Setup，把 Create Webdriver、Go To、
登录并进入xxx 都写在用例正文里。调试按单步启动时会停在第一步 Evaluate 之前，
浏览器都没起来，界面看起来像调试卡住。现在启动准备步骤自动放行。
"""
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from app.services.recording.RfDebugListener import RfDebugListener

STEPS = [
    'Evaluate', 'Call Method', 'Create Webdriver', 'Set Selenium Implicit Wait',
    'Maximize Browser Window', 'Go To', '登录并进入IMS80', '修改两处参数值',
]


class _Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-startup-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        steps = [{'no': i + 1, 'name': name, 'lineno': 10 + i,
                  'status': 'pending', 'ms': None, 'error': None}
                 for i, name in enumerate(STEPS)]
        (self.dir / 'state.json').write_text(json.dumps({
            'status': 'starting', 'index': 0, 'total': len(steps), 'current': None,
            'steps': steps, 'error': None,
        }, ensure_ascii=False), encoding='utf-8')
        (self.dir / 'keywords.json').write_text('{}', encoding='utf-8')
        self._control('pause', 1)
        self._env = mock.patch.dict(os.environ, {'AUTOCASE_DEBUG_DIR': str(self.dir)})
        self._env.start()
        self.addCleanup(self._env.stop)

    def _control(self, mode, rev, stop=False):
        (self.dir / 'control.json').write_text(json.dumps({
            'mode': mode, 'rev': rev, 'stop': stop, 'breaks': [],
            'pick': {'id': 0, 'on': False, 'step': None},
            'preview': {'seq': 0, 'locator': ''},
        }), encoding='utf-8')

    def _state(self):
        return json.loads((self.dir / 'state.json').read_text(encoding='utf-8'))


class StartupStepTest(_Base):
    def test_startup_keywords_are_classified(self):
        listener = RfDebugListener()
        for name in ('Evaluate', 'Call Method', 'Create Webdriver', 'Set Selenium Implicit Wait',
                     'Maximize Browser Window', 'Go To', 'Ensure Download Dir', 'Create Dictionary',
                     '登录并进入IMS80', '进入网元列表', '打开下挂设备列表'):
            self.assertTrue(listener._startup_step(name), name)
        for name in ('修改两处参数值', 'Click Element', 'Input Text', '查询操作日志'):
            self.assertFalse(listener._startup_step(name), name)

    def test_initial_pause_is_not_treated_as_user_command(self):
        listener = RfDebugListener()
        self.assertEqual(listener.seen_rev, 1)
        self.assertTrue(listener._startup)

    def test_user_control_ends_startup_auto(self):
        listener = RfDebugListener()
        self.assertTrue(listener._startup)
        listener._apply_control('step', {})
        self.assertFalse(listener._startup)


class StartupAutoRunTest(_Base):
    def test_startup_runs_through_then_pauses_before_business_step(self):
        listener = RfDebugListener()
        # 前 7 步是启动准备：不阻塞，直接跑完。
        for name in STEPS[:7]:
            started = time.monotonic()
            listener.start_keyword(name, {'type': 'Keyword'})
            self.assertLess(time.monotonic() - started, 1.0, '启动准备步骤停住了：%s' % name)
            listener.end_keyword(name, {'type': 'Keyword', 'status': 'PASS'})
        self.assertEqual(listener.index, 7)

        # 第 8 步是业务步骤：必须停下来等用户。
        worker = threading.Thread(
            target=listener.start_keyword, args=('修改两处参数值', {'type': 'Keyword'}), daemon=True)
        worker.start()
        self.addCleanup(lambda: worker.is_alive() and self._control('run', 99, stop=True))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = self._state()
            if state.get('status') == 'paused' and state.get('current') == 8:
                break
            time.sleep(0.02)
        state = self._state()
        self.assertEqual(state.get('status'), 'paused')
        self.assertEqual(state.get('current'), 8)
        self.assertTrue(worker.is_alive(), '业务步骤前应该停住等用户')

        self._control('run', 2)
        worker.join(5)
        self.assertFalse(worker.is_alive())


if __name__ == '__main__':
    unittest.main()
