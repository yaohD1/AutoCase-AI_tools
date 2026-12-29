import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services.recording import emit, ir, toolchain

TARGET = 'tests/login.robot'


def _rf_step(no=1, text='输入用户名'):
    spec = {'kind': 'rf_id', 'method': 'locator', 'args': ['css=[id="user"]'], 'kwargs': {}, 'desc': 'rf id:user'}
    candidate = {'kind': 'rf_id', 'desc': 'rf id:user', 'count': 1, 'spec': spec}
    return {
        'no': no, 'type': 'fill', 'text': text, 'value': 'alice', 'label': None, 'url': None,
        'target': {'alias': '用户名', 'status': 'unique', 'candidates': [candidate], 'primary': candidate,
                   'snap': {'tag': 'input'}},
    }


class FakeRunner(object):
    """按顺序执行每次 emit 调用的动作：动作接收工作区路径，模拟 agent 写文件。

    规划（emit_planning）单独记一份 prompt：它和写手的提示词是两份东西，
    混在一起断言分不清是「谁看到了什么」。
    """

    def __init__(self, *actions, plan=None, plan_error=None, plan_partial=None):
        self.actions = list(actions)
        self.prompts = []
        self.writables = []
        self.plan_text = plan
        self.plan_error = plan_error
        self.plan_partial = plan_partial
        self.plan_prompts = []

    def emit_planning(self, workspace, model, prompt, timeout=420):
        self.plan_prompts.append(prompt)
        if self.plan_error:
            error = RuntimeError(self.plan_error)
            if self.plan_partial is not None:
                error.partial = self.plan_partial
            raise error
        return self.plan_text if self.plan_text is not None else '{}'

    def emit_recording(self, workspace, model, prompt, timeout=600, writable=None, **kwargs):
        self.prompts.append(prompt)
        self.writables.append(writable)
        if not self.actions:
            return 'no more actions'
        self.actions.pop(0)(Path(workspace))
        return 'done'


def write(rel, text):
    def action(root):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    return action


def ROBOT(text='Input Text    id:user    alice\n'):
    return '*** Test Cases ***\nLogin\n    %s' % text


KEYWORDS = [{'name': 'Input Text', 'args': ['locator', 'text', 'clear']}]
PATCH_KW = mock.patch.object(toolchain, 'export_keywords', return_value={'keywords': KEYWORDS})


PLAN = {
    'project_style': {'runner': 'custom TestModule', 'assertion': 'throw new Error'},
    'reusable': [{'file': 'src/pages/LoginPage.ts', 'symbol': 'LoginPage.login',
                  'import': "import { LoginPage } from '../../src/pages/LoginPage';",
                  'usage': 'await new LoginPage(page).login(u, p);'}],
    'steps': [{'no': 1, 'action': 'reuse', 'target': 'LoginPage.login',
               'note': '直接调 LoginPage.login'}],
    'target_path': TARGET,
}


class EmitTest(unittest.TestCase):
    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix='emit-ws-'))
        (self.ws / 'README.md').write_text('seed', encoding='utf-8')

    def tearDown(self):
        shutil.rmtree(self.ws, ignore_errors=True)

    def _gen(self, runner, dryrun_results, target=TARGET, overwrite=False, steps=None, plan=None,
             plan_feedback=None, actions=None):
        with PATCH_KW, mock.patch.object(toolchain, 'dryrun', side_effect=dryrun_results):
            return emit.generate(runner, self.ws, 'p/m', steps or [_rf_step()], 'robot-selenium',
                                 target, 'Login', python=sys.executable, overwrite=overwrite,
                                 plan=plan, plan_feedback=plan_feedback, actions=actions)

    def test_success_writes_only_the_target_file(self):
        runner = FakeRunner(write(TARGET, ROBOT()))
        result = self._gen(runner, [(True, 'ok')])
        self.assertTrue(result['validated'])
        self.assertEqual(result['changed'], [TARGET])
        self.assertEqual(result['outside'], [])
        # 写权限必须按目标文件下发，越界靠 opencode 在工具调用前拒绝。
        self.assertEqual(runner.writables, [TARGET])
        self.assertTrue((self.ws / TARGET).is_file())
        self.assertIn('Input Text', runner.prompts[0])

    def test_prompt_carries_locator_var_instead_of_raw_locator(self):
        """定位抽到资源文件后，提示词只给变量名。

        两样同时给的话写手一定挑省事的那条（它对长 xpath 有很强的改写冲动），
        资源文件就白建了。
        """
        runner = FakeRunner(write(TARGET, ROBOT()))
        self._gen(runner, [(True, 'ok')])
        prompt = runner.prompts[0]
        self.assertIn('"locator_var": "${tests用户名输入框}"', prompt)
        self.assertIn('"target_path": "tests/login.robot"', prompt)
        self.assertNotIn('css=[id=', prompt, '裸定位不该再进提示词')
        # 定位必须落在资源文件里，否则变量是空的
        body = (self.ws / '.autocase/locators/login页面元素.resource').read_text(encoding='utf-8')
        self.assertIn("css=[id='user']", body.replace('"', "'"))

    def test_script_gets_resource_line_and_reports_the_file(self):
        """资源文件路径要从用例目录往后退着写，并出现在「平台另外写入」里。

        路径写绝对路径换台机器就断；不报出来用户只会看到 .robot，目录里却多出
        .autocase/，账对不上。
        """
        runner = FakeRunner(write(TARGET, ROBOT()))
        result = self._gen(runner, [(True, 'ok')])
        text = (self.ws / TARGET).read_text(encoding='utf-8')
        self.assertIn(
            'Resource    ${CURDIR}/../.autocase/locators/login页面元素.resource', text)
        paths = [item['path'] for item in result['platform_files']]
        self.assertIn('.autocase/locators/login页面元素.resource', paths)
        self.assertEqual(result['locator']['variables'], 1)
        self.assertEqual(result['locator']['bare'], [], '正文不该留裸定位')

    def test_action_locator_gets_its_own_resource_import(self):
        """动作（登录这类）的定位在公共文件里，必须一起导入。

        只导用例那份时，Keyword 里的 ${登录用户名输入框} 在脚本里找不到定义，
        而且不报编译错——跑到那一步才 Variable not found，看着像模型写错了变量名。
        """
        action = {'id': 'act-1', 'name': '登录', 'params': [], 'steps': [_rf_step(no=1)]}
        steps = [{'no': 1, 'type': 'call', 'action': 'act-1', 'label': '登录'}]
        runner = FakeRunner(write(TARGET, ROBOT('    Input Text    ${登录用户名输入框}    alice\n')))
        self._gen(runner, [(True, 'ok')], steps=steps, actions={'act-1': action})
        text = (self.ws / TARGET).read_text(encoding='utf-8')
        self.assertIn(
            'Resource    ${CURDIR}/../.autocase/locators/公共/公共页面元素.resource', text)
        # 纯 call 用例没有可抽的步骤，用例那份文件不该凭空出现在头部
        self.assertNotIn('login页面元素.resource', text)

    def test_missing_resource_import_is_filled_in(self):
        """正文引用了资源文件里的变量，头部却没导入它 → 写盘前补上。

        这一步是兜底：清单由生成侧算，但模型可能引用了别处的变量。
        缺一行 Resource 只会在运行时炸，不如在这里补齐。
        """
        common = self.ws / '.autocase/locators/公共/公共页面元素.resource'
        common.parent.mkdir(parents=True, exist_ok=True)
        common.write_text(
            '# 由平台生成\n*** Variables ***\n${公共按钮}    xpath=//ok\n', encoding='utf-8')
        target = self.ws / TARGET
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            '*** Settings ***\n\n*** Test Cases ***\nLogin\n    Click Element    ${公共按钮}\n',
            encoding='utf-8')
        emit._normalize_rf_script(self.ws, TARGET, [], locator_libs=[])
        text = target.read_text(encoding='utf-8')
        self.assertIn(
            'Resource    ${CURDIR}/../.autocase/locators/公共/公共页面元素.resource', text)

    def test_generate_uses_the_confirmed_plan_and_does_not_plan_again(self):
        """规划已经独立成一步：写入只认传进来的任务书，不许自己再烧一次模型调用。"""
        runner = FakeRunner(write(TARGET, ROBOT()))
        result = self._gen(runner, [(True, 'ok')], plan=PLAN)

        self.assertEqual(runner.plan_prompts, [], '写入阶段不该再跑规划')
        self.assertIn('LoginPage.login', runner.prompts[0], '任务书里的步骤说明要进写手提示词')
        # project_style 不再下发：它的 auth_setup 写着「Suite Setup 登录」，而录制步骤里
        # 本来就有登录，下发它就是引导双重登录（实测踩过）；reusable / reference_files
        # 会勾着写手去调项目封装，把录制的定位白扔。
        self.assertNotIn('project_style', runner.prompts[0])
        self.assertEqual(result['plan']['steps'][0]['action'], 'reuse')
        # 写权限只在写入阶段申请一次。
        self.assertEqual(runner.writables, [TARGET])

    def test_user_feedback_on_the_plan_reaches_the_writer(self):
        """用户在任务书上选中片段写的意见，必须原样进写手提示词，否则界面上的批注只是装饰。"""
        runner = FakeRunner(write(TARGET, ROBOT()))
        self._gen(runner, [(True, 'ok')], plan=PLAN, plan_feedback=[
            {'quote': 'page.getByText("登 录")', 'comment': '用 getByRole("button")，文本里有空格'},
            {'quote': '', 'comment': '账号密码走环境变量'},
            {'quote': '空的', 'comment': '   '},
        ])
        prompt = runner.prompts[0]
        self.assertIn('用 getByRole', prompt)
        self.assertIn('账号密码走环境变量', prompt)
        self.assertNotIn('空的', prompt, '空意见不该占提示词')

    def test_plan_forces_target_path_and_keeps_the_model_suggestion(self):
        """模型改过的路径只能当建议：写入路径、权限与验收都只认请求里的 target_path。"""
        changed = json.dumps({
            'steps': [{'no': 1, 'action': 'write', 'note': 'x'}],
            'target_path': 'tests/ai-chat/login.robot',
            'target_path_reason': 'playwright.config.ts 的 testDir 是 ./tests',
        }, ensure_ascii=False)
        runner = FakeRunner(plan=changed)
        result = emit.plan(runner, self.ws, 'p/m', [_rf_step()], 'robot-selenium',
                           TARGET, 'Login', python=sys.executable)

        self.assertEqual(result['plan']['target_path'], TARGET)
        self.assertEqual(result['suggestion'], 'tests/ai-chat/login.robot')
        self.assertIn('testDir', result['reason'])
        self.assertEqual(result['steps'], 1)
        self.assertEqual(runner.prompts, [], '规划不该写文件')

    def test_plan_without_a_configured_path_adopts_the_model_choice(self):
        """配置留空 = 位置交给规划。这时它写的 target_path 就是正式路径，不是建议。"""
        chosen = json.dumps({
            'steps': [{'no': 1, 'action': 'write', 'note': 'x'}],
            'target_path': 'tests/login.robot',
            'target_path_reason': 'robot 文件都放在 tests/ 下',
        }, ensure_ascii=False)
        runner = FakeRunner(plan=chosen)
        result = emit.plan(runner, self.ws, 'p/m', [_rf_step()], 'robot-selenium',
                           '', 'Login', python=sys.executable)

        self.assertEqual(result['plan']['target_path'], 'tests/login.robot')
        self.assertEqual(result['target_path'], 'tests/login.robot')
        self.assertTrue(result['chosen'], '需要告诉界面「这是 AI 选的，等用户确认」')
        self.assertIsNone(result['suggestion'], '已经采纳成正式路径，不该再挂一条建议')
        self.assertIn('tests/', result['reason'])

    def test_plan_without_a_path_rejects_a_dangerous_model_choice(self):
        """「自己定位置」不是放权：模型提名的路径同样要过校验。"""
        bad = json.dumps({'steps': [{'no': 1, 'action': 'write'}],
                          'target_path': 'node_modules/x.robot'})
        runner = FakeRunner(plan=bad)
        with self.assertRaises(emit.EmitError) as ctx:
            emit.plan(runner, self.ws, 'p/m', [_rf_step()], 'robot-selenium', '', 'Login')
        self.assertIn('node_modules', str(ctx.exception))

    def test_target_problem_rejects_paths_that_cannot_be_the_target(self):
        cases = [
            ('playwright-ts', 'tests/a.robot', '扩展名'),
            ('playwright-ts', 'playwright.config.ts', '配置文件'),
            ('playwright-ts', 'node_modules/a.spec.ts', 'node_modules'),
            ('playwright-ts', '../a.spec.ts', '..'),
            ('playwright-ts', '', '没有写入路径'),
        ]
        for framework, path, expect in cases:
            with self.subTest(path=path):
                problem = emit.target_problem(self.ws, path, framework)
                self.assertIsNotNone(problem)
                self.assertIn(expect, problem)
        self.assertIsNone(emit.target_problem(self.ws, 'tests/a.spec.ts', 'playwright-ts'))

    def test_plan_payload_carries_project_facts(self):
        """测试目录和最近用例要提前给模型，省掉它为了定路径多跑几轮 glob。"""
        (self.ws / 'playwright.config.ts').write_text(
            "export default { testDir: './tests' };", encoding='utf-8')
        (self.ws / 'tests').mkdir()
        (self.ws / 'tests' / 'a.spec.ts').write_text('test("a", () => {});', encoding='utf-8')
        # AutoCase 自己跑出来的工作区副本不能被当成「项目写法」推荐给模型。
        copy = self.ws / 'autocase' / 'runs' / '20260101-000000' / 'tests' / 'b.spec.ts'
        copy.parent.mkdir(parents=True)
        copy.write_text('test("b", () => {});', encoding='utf-8')

        payload = emit._plan_payload('playwright-ts', [_rf_step()], '', 'Login',
                                     workspace=str(self.ws))
        self.assertEqual(payload['target_path'], '')
        self.assertEqual(payload['project_facts']['test_dir'], './tests')
        recent = payload['project_facts']['recent_tests']
        self.assertIn('tests/a.spec.ts', recent)
        self.assertNotIn('autocase/runs/20260101-000000/tests/b.spec.ts', recent)
        text = emit._plan_prompt(payload)
        self.assertIn('project_facts', text)

    def test_plan_failure_is_reported_not_swallowed(self):
        """规划已经是独立一步：失败要明确报错，不能悄悄降级成「没有任务书」。"""
        runner = FakeRunner(plan_error='模型超时')
        with self.assertRaises(emit.EmitError) as ctx:
            emit.plan(runner, self.ws, 'p/m', [_rf_step()], 'robot-selenium', TARGET, 'Login')
        self.assertIn('模型超时', str(ctx.exception))

    def test_aborted_run_keeps_the_task_sheet_it_already_wrote(self):
        """超时前正文里已经写完整份任务书时，别丢掉——实测就差了最后一次输出。"""
        finished = json.dumps({
            'steps': [{'no': 1, 'action': 'write', 'note': '填入用户名'}],
            'target_path': TARGET,
        }, ensure_ascii=False)
        runner = FakeRunner(
            plan_error='录制生成超过 420 秒仍未结束',
            plan_partial={'text': finished, 'rounds': 7, 'reasoning_chars': 11444},
        )
        result = emit.plan(runner, self.ws, 'p/m', [_rf_step()], 'robot-selenium', TARGET, 'Login')

        self.assertEqual(result['steps'], 1)
        self.assertEqual(result['plan']['steps'][0]['note'], '填入用户名')

    def test_aborted_run_reports_how_far_it_got(self):
        """抢救不到 JSON 时，至少要说清它跑了几轮、推理写了多少，而不是只报超时。"""
        runner = FakeRunner(
            plan_error='录制生成超过 420 秒仍未结束',
            plan_partial={'text': '让我再看看这个项目……', 'rounds': 7, 'reasoning_chars': 11444},
        )
        with self.assertRaises(emit.EmitError) as ctx:
            emit.plan(runner, self.ws, 'p/m', [_rf_step()], 'robot-selenium', TARGET, 'Login')
        message = str(ctx.exception)
        self.assertIn('420 秒', message)
        self.assertIn('已跑 7 轮', message)
        self.assertIn('推理 11444 字符', message)

    def test_project_facts_keep_our_own_output_apart_from_project_tests(self):
        """AutoCase 生成的旧版本不能混进「项目惯例」，否则规划会在覆盖/新建之间反复权衡。"""
        (self.ws / 'tests').mkdir()
        (self.ws / 'tests' / 'project.spec.ts').write_text(
            'import { test } from "@playwright/test";\n', encoding='utf-8')
        (self.ws / 'tests' / 'old-run.spec.ts').write_text(
            '// @autocase 录制自 https://example.com —— 上次生成的\n'
            'import { test } from "@playwright/test";\n', encoding='utf-8')

        facts = emit._project_facts(str(self.ws), 'playwright-ts')
        self.assertIn('tests/project.spec.ts', facts['recent_tests'])
        self.assertNotIn('tests/old-run.spec.ts', facts['recent_tests'])
        self.assertIn('tests/old-run.spec.ts', facts['previous_outputs'])

    def test_planner_prompt_budgets_exploration(self):
        """规划只负责路径、风格、每步说明；读项目不设硬上限，但要收敛。"""
        text = emit._plan_prompt(emit._plan_payload('playwright-ts', [_rf_step()], TARGET, 'Login'))
        self.assertNotIn('最多读 4 个文件', text)
        self.assertIn('不设硬上限', text)
        self.assertIn('15 分钟', text)
        self.assertIn('previous_outputs', text)
        self.assertIn('不要写定位表达式', text)

    def test_plan_must_cover_every_recorded_step(self):
        runner = FakeRunner(plan=json.dumps({'steps': [{'no': 2, 'action': 'write'}]}))
        with self.assertRaises(emit.EmitError) as ctx:
            emit.plan(runner, self.ws, 'p/m', [_rf_step()], 'robot-selenium', TARGET, 'Login')
        self.assertIn('对不上', str(ctx.exception))
        self.assertTrue(emit.plan_matches_steps({'steps': [{'no': '1'}]}, [_rf_step()]))
        # 步骤号一样、内容换了（删了再补一个新第 1 步）也要判成过期。
        self.assertFalse(emit.plan_matches_steps(
            {'steps': [{'no': 1}], 'steps_sig': '1:click:别的元素'}, [_rf_step()]))

    def test_plan_prompt_tells_the_planner_when_it_may_pick_the_path(self):
        text = emit._plan_prompt(emit._plan_payload('playwright-ts', [_rf_step()], TARGET, 'Login',
                                                   feedback=[{'quote': 'q', 'comment': 'c'}]))
        self.assertIn('必须原样返回', text)
        self.assertIn('feedback', text)
        self.assertIn('"comment": "c"', text)
        # 配置留空时必须明确说「你来选」，否则模型还是会绕着空路径纠结。
        blank = emit._plan_prompt(emit._plan_payload('playwright-ts', [_rf_step()], '', 'Login'))
        self.assertIn('为空表示由你按项目约定选一个', blank)

    def test_writer_prompt_names_only_the_payload_target_path(self):
        """任务书里的路径不再下发：它和 payload.target_path 冲突，只会让写手写错地方。

        原来靠一句「不要拿 plan.target_path 当主文件」兜着，那句话本身就是这个冲突的代价。
        """
        prompt = emit._prompt({'framework': 'robot-selenium', 'target_path': TARGET,
                               'steps': [], 'plan': emit._plan_for_prompt(PLAN)})
        self.assertIn('只写 target_path 这一个文件', prompt)
        self.assertNotIn('plan.target_path', prompt)
        self.assertNotIn('project_style', prompt)

    def test_prompt_makes_a_keyword_per_group(self):
        """分组要写成具名函数/关键字，正文只留一行调用。"""
        steps = emit._steps_for_prompt(
            [dict(_rf_step(), group='g1')], 'robot-selenium',
            groups=[{'id': 'g1', 'name': '登录网管'}])
        self.assertEqual('登录网管', steps[0].get('group'), '步骤上给的是组名，不是组 id')
        payload = {'framework': 'robot-selenium', 'target_path': TARGET, 'steps': steps,
                   'groups': [{'name': '登录网管', 'from': 1, 'to': 1}]}
        prompt = emit._prompt(payload)
        self.assertIn('payload.groups', prompt)
        self.assertIn('*** Keywords ***', prompt)
        # 不写「调用几次才抽」：段只出现一次，加这种门槛会让写手以为没生效。
        self.assertNotIn('调用多次', prompt)

    def test_prompt_silent_about_groups_when_there_are_none(self):
        prompt = emit._prompt({'framework': 'robot-selenium', 'target_path': TARGET, 'steps': []})
        self.assertNotIn('payload.groups', prompt)

    def test_plan_json_survives_code_fence_and_chatter(self):
        """模型常把 JSON 包进 ```json 或前面加一句废话，都要能抠出来。"""
        plan, error = emit._extract_plan('好的，任务书如下：\n```json\n{"steps": [{"no": 1}]}\n```\n')
        self.assertIsNone(error)
        self.assertEqual(plan['steps'], [{'no': 1}])

        plan, error = emit._extract_plan('{"project_style": {"runner": "x"}}')
        self.assertIsNone(error)
        self.assertEqual(plan['steps'], [], '缺 steps 要补成空数组，否则后面按步对账会炸')

        plan, error = emit._extract_plan('我不知道')
        self.assertIsNone(plan)
        self.assertIn('没有 JSON', error)

    def test_plan_prompt_does_not_carry_locator_candidates(self):
        """规划只判断「项目里有没有现成封装」，喂候选定位串纯属浪费 token。"""
        payload = emit._plan_payload('robot-selenium', [_rf_step()], TARGET, 'Login')
        text = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn('candidates', text)
        self.assertNotIn('css=[id=', text)
        self.assertIn('"no": 1', text)
        self.assertIn('"tag": "input"', text)

    def test_out_of_scope_write_is_reported_but_not_reverted(self):
        existing = self.ws / 'other.robot'
        existing.write_text('original', encoding='utf-8')
        runner = FakeRunner(lambda root: (write(TARGET, ROBOT())(root), write('other.robot', 'changed')(root)))
        result = self._gen(runner, [(True, 'ok')])
        # 越界只报告不回滚：文件保留 agent 写的内容，由用户决定是否 git checkout。
        self.assertEqual(existing.read_text(encoding='utf-8'), 'changed')
        self.assertEqual(result['outside'], ['other.robot'])
        self.assertIn(TARGET, result['changed'])
        self.assertTrue((self.ws / TARGET).is_file(), 'target must be kept on success')

    def test_validation_failure_is_repaired_once(self):
        runner = FakeRunner(write(TARGET, ROBOT('Input Text Typo    id:user\n')),
                            write(TARGET, ROBOT()))
        result = self._gen(runner, [(False, 'No keyword with name Input Text Typo'), (True, 'ok')])
        self.assertTrue(result['validated'])
        self.assertEqual(len(runner.prompts), 2)
        self.assertIn('Input Text Typo', runner.prompts[1])

    def test_validation_failure_after_repair_keeps_overwritten_target(self):
        existing = self.ws / TARGET
        existing.parent.mkdir(parents=True, exist_ok=True)
        existing.write_text('before', encoding='utf-8')
        runner = FakeRunner(write(TARGET, 'bad one'), write(TARGET, 'still bad'))
        with self.assertRaises(emit.EmitError) as ctx:
            self._gen(runner, [(False, 'err1'), (False, 'err2')], overwrite=True)
        self.assertIn('err2', ctx.exception.details[0])
        # 原本存在的目标文件不再自动回滚，只把恢复办法写在错误里。
        self.assertEqual(existing.read_text(encoding='utf-8'), 'still bad')
        self.assertTrue(any('git checkout' in str(d) for d in ctx.exception.details))

    def test_validation_failure_keeps_a_newly_written_file(self):
        """原来「失败就删」，结果一次无关的校验错误会把已经写对的内容一起抹掉。改成保留。"""
        runner = FakeRunner(write(TARGET, ROBOT()), write(TARGET, ROBOT()))
        with self.assertRaises(emit.EmitError) as ctx:
            self._gen(runner, [(False, 'err1'), (False, 'err2')])
        self.assertTrue((self.ws / TARGET).is_file(), '校验没过不等于内容没用，不该替用户删')
        self.assertTrue(any('已保留' in str(d) for d in ctx.exception.details))

    def test_no_target_file_is_an_error(self):
        runner = FakeRunner(lambda root: None)
        with self.assertRaises(emit.EmitError) as ctx:
            self._gen(runner, [])
        self.assertIn('没有写出目标文件', str(ctx.exception))

    def test_missing_target_reports_where_the_agent_actually_wrote(self):
        """模型把文件写到别的目录时，错误里要直接说出写到了哪，而不是只报「没写出」。"""
        runner = FakeRunner(write('tests/ai-chat/login.robot', ROBOT()))
        with self.assertRaises(emit.EmitError) as ctx:
            self._gen(runner, [])
        details = ' '.join(str(d) for d in ctx.exception.details)
        self.assertIn('tests/ai-chat/login.robot', details)
        self.assertIn('目标路径是', details)

    def test_existing_target_is_a_conflict_and_agent_is_not_called(self):
        (self.ws / TARGET).parent.mkdir(parents=True, exist_ok=True)
        (self.ws / TARGET).write_text('keep me', encoding='utf-8')
        runner = FakeRunner()
        with self.assertRaises(emit.EmitError) as ctx:
            self._gen(runner, [])
        self.assertTrue(ctx.exception.details[0].startswith('conflict:'))
        self.assertEqual(runner.prompts, [])
        self.assertEqual((self.ws / TARGET).read_text(encoding='utf-8'), 'keep me')

    def test_path_escape_is_rejected_before_any_call(self):
        runner = FakeRunner()
        for bad in ('../evil.robot', '/etc/x.robot', 'C:/x.robot', ''):
            with self.assertRaises(emit.EmitError):
                self._gen(runner, [], target=bad)
        self.assertEqual(runner.prompts, [])

    def test_missing_keyword_export_is_reported_not_skipped(self):
        runner = FakeRunner()
        with mock.patch.object(toolchain, 'export_keywords',
                               side_effect=toolchain.ToolchainError('未安装 SeleniumLibrary')):
            with self.assertRaises(emit.EmitError) as ctx:
                emit.generate(runner, self.ws, 'p/m', [_rf_step()], 'robot-selenium', TARGET, 'Login',
                              python=sys.executable)
        self.assertIn('未安装 SeleniumLibrary', str(ctx.exception))
        self.assertEqual(runner.prompts, [])

    def test_ambiguous_step_is_degraded_not_blocked(self):
        """定位不唯一不再整体拒绝：降级成「最窄候选 + 录制序号」，并在提示词里给出 nth。"""
        bad = _rf_step()
        bad['no'] = 7
        dup = {'kind': 'rf_css', 'desc': 'rf css:a.row-del', 'count': 2, 'index': 1,
               'spec': {'kind': 'rf_css', 'method': 'locator', 'args': ['css=a.row-del'], 'kwargs': {}, 'desc': 'x'}}
        bad['target']['candidates'] = [dup]
        bad['target']['primary'] = None
        runner = FakeRunner(write(TARGET, ROBOT()))
        result = self._gen(runner, [(True, 'ok')], steps=[_rf_step(), bad])
        self.assertTrue(result['validated'])
        self.assertEqual(len(result['degraded']), 1)
        self.assertEqual(result['degraded'][0]['no'], 7)
        self.assertEqual(result['degraded'][0]['matches'], 2)
        self.assertEqual(result['degraded'][0]['nth'], 1)
        # 带 class 的 css 带不了序号，nth 仍要告诉写手；定位本身已经是变量。
        self.assertIn('"nth": 1', runner.prompts[0])
        self.assertIn('${tests用户名输入框-2}', runner.prompts[0])
        self.assertIn('"match_count": 2', runner.prompts[0])
        self.assertTrue((self.ws / TARGET).is_file())

    def test_structural_css_ambiguous_step_inlines_nth_into_variable(self):
        """结构路径（纯标签 + nth-of-type）能转成带序号的 xpath，写进资源文件。"""
        bad = _rf_step()
        bad['no'] = 7
        css = 'css=div > div:nth-of-type(3) > input'
        dup = {'kind': 'rf_css', 'desc': 'rf css:' + css, 'count': 5, 'index': 3,
               'spec': {'kind': 'rf_css', 'method': 'locator', 'args': [css], 'kwargs': {}, 'desc': 'x'}}
        bad['target']['candidates'] = [dup]
        bad['target']['primary'] = None
        runner = FakeRunner(write(TARGET, ROBOT()))
        result = self._gen(runner, [(True, 'ok')], steps=[_rf_step(), bad])
        self.assertTrue(result['validated'])
        body = (self.ws / '.autocase/locators/login页面元素.resource').read_text(encoding='utf-8')
        self.assertIn('xpath=(//div/div[3]/input)[4]', body)
        self.assertNotIn(css, body)
        # 序号已经写进定位，提示词里不应再让写手拼 nth。
        self.assertNotIn('"nth": 3', runner.prompts[0])

    def test_rf_row_scoped_locator_reaches_the_resource_file(self):
        """行锚定的 RF 定位是一条自足的 xpath，原样进资源文件，不该再被 nth 改写。"""
        step = _rf_step(no=9, text='删除 WO-2 这一行')
        locator = ("xpath=//tr[contains(normalize-space(.), 'WO-2')]"
                   "//button[normalize-space(.)='删除']")
        row = {'kind': 'rf_row_scoped', 'desc': 'rf row:' + locator, 'count': 1,
               'relation': 'self',
               'spec': {'kind': 'rf_row_scoped', 'method': 'locator',
                        'args': [locator], 'kwargs': {}, 'desc': 'rf row:' + locator}}
        step['target']['candidates'] = [row]
        step['target']['primary'] = row
        runner = FakeRunner(write(TARGET, ROBOT()))
        self._gen(runner, [(True, 'ok')], steps=[_rf_step(), step])
        body = (self.ws / '.autocase/locators/login页面元素.resource').read_text(encoding='utf-8')
        self.assertIn(locator, body)
        # 唯一命中时不再下发 nth（纯冗余），定位也没有被拼上序号
        self.assertNotIn('"nth":', runner.prompts[0])
        self.assertNotIn(locator + '[', body)

    def test_target_that_matches_nothing_still_blocks(self):
        """连一条候选都命不中（元素已不在页面上）才拒绝——那种情况写不出任何定位。"""
        gone = _rf_step()
        gone['no'] = 7
        gone['target']['candidates'] = []
        gone['target']['primary'] = None
        runner = FakeRunner()
        with self.assertRaises(emit.EmitError) as ctx:
            self._gen(runner, [], steps=[_rf_step(), gone])
        self.assertIn('第 7 步', str(ctx.exception))
        self.assertEqual(runner.prompts, [])
        self.assertFalse((self.ws / TARGET).exists())

    def test_empty_steps_rejected(self):
        with self.assertRaises(emit.EmitError):
            emit.generate(FakeRunner(), self.ws, 'p/m', [], 'robot-selenium', TARGET, 'Login')

    def test_prompt_carries_framework_waits_and_frame_context(self):
        """两套框架的提示词必须是「各自的写法」：RF 要有显式等待，PW 要有 auto-wait 语义。"""
        step = _rf_step()
        step['page_index'] = 1
        step['target']['snap'] = {'tag': 'input', 'frame_url': 'http://a/frame.html', 'frame_name': 'inner'}
        rf_steps = emit._steps_for_prompt([step], 'robot-selenium')
        self.assertEqual(rf_steps[0]['page_index'], 1)
        self.assertEqual(rf_steps[0]['target']['frame'],
                         {'url': 'http://a/frame.html', 'name': 'inner'})

        rf_prompt = emit._prompt({'framework': 'robot-selenium', 'steps': rf_steps})
        self.assertIn('Wait Until Element Is Visible', rf_prompt)
        self.assertIn('Select Frame', rf_prompt)
        self.assertNotIn('自带 auto-wait', rf_prompt)

        pw_prompt = emit._prompt({'framework': 'playwright-ts', 'steps': []})
        self.assertIn('frameLocator', pw_prompt)
        self.assertNotIn('Wait Until Element Is Visible', pw_prompt)
        # 主框架的步骤不该带 frame 字段，否则模型会多写一层切框架。
        plain = emit._steps_for_prompt([_rf_step()], 'robot-selenium')[0]
        self.assertNotIn('frame', plain['target'])
        self.assertNotIn('page_index', plain)

    def test_prompt_maps_page_text_assertion_for_both_frameworks(self):
        """整页文字断言没有目标元素，提示词必须给出各自的写法，否则模型会自己编一个 locator。"""
        step = ir.make_step('assert', no=1)
        step['intent'] = {'type': 'page_text_contains', 'target': None, 'value': '登录成功', 'seconds': None}
        for framework, keyword in (('robot-selenium', 'Wait Until Page Contains'),
                                   ('playwright-ts', 'expect(page.locator("body")).toContainText')):
            prompt = emit._prompt({'framework': framework,
                                   'steps': emit._steps_for_prompt([step], framework)})
            self.assertIn(keyword, prompt, framework)
            self.assertIn('page_text_contains', prompt, framework)


    def test_prompt_maps_negative_assertions_for_both_frameworks(self):
        """「数据不在了」有两种写法：整页不含文字、元素不存在。

        提示词必须各自给出原生关键字。否则模型会拿 hidden / Element Should Not Be Visible
        顶替——那两个关键字要求元素先存在，查询后元素被移除时会直接报错，而不是通过。
        """
        text_step = ir.make_step('assert', no=1)
        text_step['intent'] = {'type': 'page_text_not_contains', 'target': None,
                               'value': '460880000000055', 'seconds': None}
        rf = emit._prompt({'framework': 'robot-selenium',
                           'steps': emit._steps_for_prompt([text_step], 'robot-selenium')})
        self.assertIn('Wait Until Page Does Not Contain', rf)
        self.assertIn('page_text_not_contains', rf)
        pw = emit._prompt({'framework': 'playwright-ts',
                           'steps': emit._steps_for_prompt([text_step], 'playwright-ts')})
        self.assertIn('not.toContainText', pw)

        absent_step = ir.make_step('assert', no=2)
        absent_step['intent'] = {'type': 'absent', 'target': None, 'value': None, 'seconds': None}
        rf2 = emit._prompt({'framework': 'robot-selenium',
                            'steps': emit._steps_for_prompt([absent_step], 'robot-selenium')})
        self.assertIn('Wait Until Page Does Not Contain Element', rf2)
        pw2 = emit._prompt({'framework': 'playwright-ts',
                            'steps': emit._steps_for_prompt([absent_step], 'playwright-ts')})
        self.assertIn('toHaveCount(0)', pw2)

    def test_prompt_counts_header_rows_for_download(self):
        """导出文件的表头要算进行数：变量取的是页面「共 N 条」，文件里还多一行表头。

        漏掉这一行，「至少 N 行」会被表头凑数——少导一条数据也照样通过。
        """
        step = ir.make_step('download', no=1, target=_rf_step()['target'],
                            expect={'name': '', 'min_bytes': 0, 'parse': 'xlsx',
                                    'min_rows': 0, 'min_rows_var': 'total',
                                    'header_rows': 1, 'timeout': 30})
        for framework in ('robot-selenium', 'playwright-ts'):
            prompt = emit._prompt({'framework': framework,
                                   'steps': emit._steps_for_prompt([step], framework)})
            self.assertIn('header_rows', prompt, framework)

    def test_prompt_maps_reload_for_both_frameworks(self):
        """刷新在脚本里不等于「打开同一个地址」，提示词必须给出各自的关键字，
        否则模型会写成 Go To / page.goto(page.url())，SPA 里可能根本不重载。"""
        step = ir.make_step('reload', no=1)
        rf = emit._prompt({'framework': 'robot-selenium',
                           'steps': emit._steps_for_prompt([step], 'robot-selenium')})
        self.assertIn('Reload Page', rf)
        pw = emit._prompt({'framework': 'playwright-ts',
                           'steps': emit._steps_for_prompt([step], 'playwright-ts')})
        self.assertIn('page.reload()', pw)
        # reload 没有目标元素也没有地址，别让模型去编一个
        self.assertNotIn('target', emit._steps_for_prompt([step], 'playwright-ts')[0])
        self.assertNotIn('url', emit._steps_for_prompt([step], 'playwright-ts')[0])


class NormalizeHeaderTest(unittest.TestCase):
    """头部由平台重写：证书、等待、收尾不能指望模型。

    录制侧用 ignore_https_errors 把证书警告页遮掉了，IR 里没有「继续前往」可录；
    生成的 Selenium 脚本裸跑会停在 NET::ERR_CERT_AUTHORITY_INVALID，而 Go To
    自己不报错，看起来像成功。所以头部必须由平台固定写。
    """

    TARGET = 'tests/norm.robot'
    STEPS = [{'no': 1, 'type': 'goto', 'url': 'https://x/#/'}]

    def _run(self, content):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(root), True)
        path = root / self.TARGET
        path.parent.mkdir(parents=True)
        path.write_text(content, encoding='utf-8')
        emit._normalize_rf_script(str(root), self.TARGET, self.STEPS,
                                  slider_lib='../.autocase/libraries/SliderLibrary.py')
        return path.read_text(encoding='utf-8')

    def test_rewrites_settings_and_keeps_one_boot(self):
        text = self._run(
            '*** Settings ***\nLibrary    SeleniumLibrary\nSuite Teardown    关闭浏览器\n\n'
            '*** Test Cases ***\n用例\n'
            "    ${options}=    Evaluate    sys.modules['selenium.webdriver'].ChromeOptions()    sys, selenium.webdriver\n"
            '    Call Method    ${options}    add_argument    --ignore-certificate-errors\n'
            '    Create Webdriver    Chrome    chrome_options=${options}\n'
            '    Go To    https://x/#/\n'
            '    Click Element    xpath=//a\n\n'
            '*** Keywords ***\n登录\n    Input Text    xpath=//i    1\n')
        self.assertIn('Suite Teardown    Close Browser', text)
        self.assertNotIn('关闭浏览器', text)
        self.assertEqual(text.count('Create Webdriver'), 1)
        self.assertEqual(text.count('--ignore-certificate-errors'), 1)
        self.assertIn('Set Selenium Implicit Wait', text)
        self.assertIn('Library    ${CURDIR}/../.autocase/libraries/SliderLibrary.py', text)
        self.assertIn('*** Keywords ***', text)

    def test_adds_goto_when_only_test_cases(self):
        text = self._run('*** Test Cases ***\n用例\n    Click Element    xpath=//a\n')
        self.assertIn('Go To    https://x/#/', text)
        self.assertIn('--ignore-certificate-errors', text)

    def test_drops_project_wrapper(self):
        text = self._run('*** Test Cases ***\n用例\n    打开谷歌浏览器并访问登录页面\n'
                         '    Click Element    xpath=//a\n')
        self.assertNotIn('打开谷歌浏览器并访问登录页面', text)
        self.assertIn('Go To    https://x/#/', text)

    def test_idempotent(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(root), True)
        path = root / self.TARGET
        path.parent.mkdir(parents=True)
        path.write_text('*** Test Cases ***\n用例\n    Go To    https://x/#/\n', encoding='utf-8')
        emit._normalize_rf_script(str(root), self.TARGET, self.STEPS)
        first = path.read_text(encoding='utf-8')
        emit._normalize_rf_script(str(root), self.TARGET, self.STEPS)
        self.assertEqual(path.read_text(encoding='utf-8'), first)


class NormalizePwScriptTest(unittest.TestCase):
    """Playwright 侧同一件事：自签名证书要靠 ignoreHTTPSErrors 放行。

    实测：不加这一项，page.goto 到自签名 https 直接抛
    net::ERR_CERT_AUTHORITY_INVALID；加上就正常进页面。
    """

    TARGET = 'autocase/a.spec.ts'

    def _run(self, content):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(root), True)
        path = root / self.TARGET
        path.parent.mkdir(parents=True)
        path.write_text(content, encoding='utf-8')
        changed = emit._normalize_pw_script(str(root), self.TARGET)
        return changed, path.read_text(encoding='utf-8')

    def test_inserts_test_use_after_import(self):
        changed, text = self._run(
            "import { test, expect } from '@playwright/test'\n\n"
            "test('t', async ({ page }) => { await page.goto('https://x/') })\n")
        self.assertTrue(changed)
        self.assertIn("test.use({ ignoreHTTPSErrors: true });", text)
        self.assertLess(text.index('ignoreHTTPSErrors'), text.index("test('t'"))

    def test_multiline_import(self):
        changed, text = self._run(
            "import {\n  test,\n  expect,\n} from '@playwright/test'\n\n"
            "test('t', async ({ page }) => {})\n")
        self.assertTrue(changed)
        self.assertLess(text.index('ignoreHTTPSErrors'), text.index("test('t'"))

    def test_skips_when_already_present(self):
        changed, text = self._run(
            "import { test } from '@playwright/test'\n"
            "test.use({ ignoreHTTPSErrors: true })\n")
        self.assertFalse(changed)

    def test_manual_new_context(self):
        changed, text = self._run(
            "import { chromium } from 'playwright'\n"
            'const context = await browser.newContext()\n')
        self.assertTrue(changed)
        self.assertIn('newContext({ ignoreHTTPSErrors: true })', text)

    def test_manual_new_context_with_options(self):
        changed, text = self._run(
            "import { chromium } from 'playwright'\n"
            "const context = await browser.newContext({ storageState: 's.json' })\n")
        self.assertTrue(changed)
        self.assertIn('ignoreHTTPSErrors: true', text)
        self.assertIn("storageState: 's.json'", text)

    def test_no_import_no_change(self):
        changed, _ = self._run("const x = 'ignore me'\n")
        self.assertFalse(changed)


class DownloadDirHeaderTest(unittest.TestCase):
    """有下载步骤时，平台补头要把浏览器下载目录绑到 FilesLibrary 用的那个目录。

    Chrome 的 download.default_directory 只认 Windows 原生反斜杠路径：
    `${CURDIR}/downloads` 这种混合斜杠会被**静默忽略**，文件落到用户默认下载目录，
    Download File 干等 30 秒报「没有出现下载完成的文件」——实测踩过。
    所以目录值必须由 FilesLibrary 自己算（它 resolve 过），不能平台另算一遍。
    """

    TARGET = 'tests/dl.robot'
    STEPS = [{'no': 1, 'type': 'goto', 'url': 'https://x/#/'}]
    BODY = ('*** Test Cases ***\n用例\n'
            '    Go To    https://x/#/\n'
            "    ${f}=    Download File    xpath=//b    min_bytes=1\n")

    def _run(self, files_lib='../.autocase/libraries/FilesLibrary.py'):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(root), True)
        path = root / self.TARGET
        path.parent.mkdir(parents=True)
        path.write_text(self.BODY, encoding='utf-8')
        emit._normalize_rf_script(str(root), self.TARGET, self.STEPS, files_lib=files_lib)
        return path.read_text(encoding='utf-8')

    def test_binds_download_dir_when_library_present(self):
        text = self._run()
        self.assertIn('Library    ${CURDIR}/../.autocase/libraries/FilesLibrary.py    ${CURDIR}/downloads', text)
        self.assertIn('${download_dir}=    Ensure Download Dir', text)
        self.assertIn('download.default_directory=${download_dir}', text)
        self.assertIn("download.prompt_for_download=${False}", text)
        # prefs 必须在创建 driver 之前设置，否则 Chrome 已经启动，改了也没用
        self.assertLess(text.index('add_experimental_option'),
                        text.index('Create Webdriver'))

    def test_no_pref_without_download_library(self):
        text = self._run(files_lib=None)
        self.assertNotIn('Ensure Download Dir', text)
        self.assertNotIn('add_experimental_option', text)


class SettlePromptTest(unittest.TestCase):
    """点击的「执行前等待」（新录步骤默认 5 秒）要原样进提示词。

    写错的地方只有两种：等错元素（写成下一步的），或给没有开关的步骤也补等待。
    所以数据和规则都要说清楚「等这一步自己的元素」「只对带 settle 的步骤」。
    """

    def test_prompt_step_keeps_settle(self):
        items = emit._steps_for_prompt(
            [{'no': 1, 'type': 'click', 'settle': {'timeout': 5}, 'target': None}],
            emit.RF_FRAMEWORK)
        self.assertEqual(items[0]['settle'], {'timeout': 5})

    def test_rules_tell_writer_to_wait_before_click(self):
        text = emit._settle_rules({
            'framework': emit.RF_FRAMEWORK,
            'steps': [{'no': 1, 'type': 'click', 'settle': {'timeout': 5}}],
        })
        self.assertIn('Wait Until Element Is Visible', text)
        self.assertIn('<settle.timeout>s', text)
        self.assertIn('没有 settle 的步骤一律不要加', text)

    def test_no_rules_without_settle(self):
        # 老草稿里的点击没有 settle，提示词里就不该出现等待规则。
        for framework in (emit.RF_FRAMEWORK, emit.PW_FRAMEWORK):
            self.assertEqual(emit._settle_rules({
                'framework': framework,
                'steps': [{'no': 1, 'type': 'click'}],
            }), '')


class RetryPromptTest(unittest.TestCase):
    """点击的「允许重试」：给的是整行调用，不让写手自己拼。

    两个单位是历史上踩过的坑：`2` 是 2 秒时间窗（实测跑了 193 次），`500` 是 500 秒。
    所以这里既断数据，也断格式。
    """

    def step(self, retry, locator_var=None):
        target = {'alias': '删除'} if locator_var is None else {'alias': '删除'}
        return {'no': 1, 'type': 'click', 'retry': retry, 'target': target}

    def test_prompt_step_keeps_retry_and_call(self):
        # 定位走资源文件的变量名（和真实 payload 一样由 locator_vars 注入），
        # 整行调用就用这个变量拼好给写手抄。
        items = emit._steps_for_prompt(
            [self.step({'times': 2, 'gap_ms': 500})], emit.RF_FRAMEWORK,
            locator_vars={'1': '${终端资产删除}'})
        self.assertEqual(items[0]['retry'], {'times': 2, 'gap_ms': 500})
        self.assertEqual(items[0]['click_call'],
                         'Wait Until Keyword Succeeds    2x    500ms    Click Element    ${终端资产删除}')

    def test_blank_locator_has_no_call(self):
        # 拿不到定位时不能给出一行半成品：写手会照抄成 `Click Element` 缺参数。
        items = emit._steps_for_prompt(
            [self.step({'times': 2, 'gap_ms': 500})], emit.RF_FRAMEWORK)
        self.assertNotIn('click_call', items[0])

    def test_old_steps_without_retry_stay_clean(self):
        items = emit._steps_for_prompt([{'no': 1, 'type': 'click'}], emit.RF_FRAMEWORK)
        self.assertNotIn('retry', items[0])
        self.assertNotIn('click_call', items[0])

    def test_playwright_does_not_get_retry(self):
        """PW 的 click 自带可操作性重试，再套一层只会把超时叠起来。"""
        items = emit._steps_for_prompt(
            [self.step({'times': 2, 'gap_ms': 500})], emit.PW_FRAMEWORK)
        self.assertNotIn('retry', items[0])
        self.assertNotIn('click_call', items[0])

    def test_rules_state_units_and_scope(self):
        text = emit._retry_rules({
            'framework': emit.RF_FRAMEWORK,
            'steps': [{'no': 1, 'type': 'click', 'retry': {'times': 2, 'gap_ms': 500}}],
        })
        self.assertIn('Wait Until Keyword Succeeds', text)
        self.assertIn('2x', text)
        self.assertIn('500ms', text)
        self.assertIn('总尝试次数', text)
        self.assertIn('重试只包住点击', text)

    def test_no_rules_without_retry(self):
        for framework in (emit.RF_FRAMEWORK, emit.PW_FRAMEWORK):
            self.assertEqual(emit._retry_rules({
                'framework': framework,
                'steps': [{'no': 1, 'type': 'click'}],
            }), '')

    # ---------- 生成后的兜底：写手漏写要能补上 ----------

    def test_call_map_only_for_unique_vars(self):
        """同一个变量被两步共用时不收：分不清该替换哪一行，宁可不动。"""
        steps = [
            {'no': 1, 'type': 'click', 'retry': {'times': 2, 'gap_ms': 500}},
            {'no': 2, 'type': 'click', 'retry': {'times': 2, 'gap_ms': 500}},
            {'no': 3, 'type': 'click', 'retry': {'times': 3, 'gap_ms': 200}},
        ]
        mapping = {'1': '${共用}', '2': '${共用}', '3': '${独占}'}
        calls = emit._retry_call_map(steps, mapping)
        self.assertEqual(list(calls), ['${独占}'])
        self.assertEqual(calls['${独占}'],
                         'Wait Until Keyword Succeeds    3x    200ms    Click Element    ${独占}')

    def test_ensure_retry_calls_keeps_indent(self):
        text = '*** Test Cases ***\n演示\n    Click Element    ${删除}\n'
        calls = {'${删除}': 'Wait Until Keyword Succeeds    2x    500ms    Click Element    ${删除}'}
        fixed, count = emit._ensure_retry_calls(text, calls)
        self.assertEqual(count, 1)
        self.assertIn('\n    Wait Until Keyword Succeeds', fixed)

    def test_ensure_retry_calls_ignores_wrapped_and_other(self):
        text = ('    Wait Until Keyword Succeeds    2x    500ms    Click Element    ${删除}\n'
                '    Click Element    ${别的}\n')
        calls = {'${删除}': 'Wait Until Keyword Succeeds    2x    500ms    Click Element    ${删除}'}
        fixed, count = emit._ensure_retry_calls(text, calls)
        self.assertEqual(count, 0)
        self.assertEqual(fixed, text)


class InputWaitTest(unittest.TestCase):
    """输入前补一行「等可编辑」。

    真实事故：新增下挂设备那一步，Input Text 设备名称框抛
    InvalidElementStateException: Element is not currently interactable。
    隐式等待只等「找得到」，写手对 Input Text 又基本不写前置等待，所以由平台兜这一层。
    「可见 + 可编辑」两条也试过：同一条用例在两条都通过的情况下仍然失败（380ms 就倒），
    那个框当时的怪状态不是等待能解决的，加 Sleep 更实在——所以这里只留一条。
    """

    def test_adds_enabled_wait_before_input(self):
        text = '*** Test Cases ***\n演示\n    Input Text    ${名称}    test\n'
        fixed, count = emit._ensure_input_waits(text)
        self.assertEqual(count, 1)
        self.assertIn('\n    Wait Until Element Is Enabled    ${名称}    10s\n'
                      '    Input Text    ${名称}    test\n', fixed)

    def test_idempotent(self):
        text = '    Input Text    ${名称}    test\n'
        once, count = emit._ensure_input_waits(text)
        self.assertEqual(count, 1)
        twice, count2 = emit._ensure_input_waits(once)
        self.assertEqual(count2, 0)
        self.assertEqual(twice, once)

    def test_skips_when_already_waited_even_with_comment(self):
        text = ('    Wait Until Element Is Enabled    ${名称}    10s\n'
                '    # 名称输入 test\n'
                '    Input Text    ${名称}    test\n')
        fixed, count = emit._ensure_input_waits(text)
        self.assertEqual(count, 0)
        self.assertEqual(fixed, text)

    def test_different_locator_still_waits(self):
        """前一行等的是别的元素（比如先等弹窗），这一步照样要补。"""
        text = ('    Wait Until Element Is Enabled    ${弹窗}    10s\n'
                '    Input Text    ${名称}    test\n')
        fixed, count = emit._ensure_input_waits(text)
        self.assertEqual(count, 1)
        self.assertIn('Wait Until Element Is Enabled    ${名称}', fixed)

    def test_press_keys_on_active_element_is_left_alone(self):
        """Press Keys    None    ENTER 是往当前活动元素打键，None 不是定位。"""
        text = '    Press Keys    None    ENTER\n'
        fixed, count = emit._ensure_input_waits(text)
        self.assertEqual(count, 0)
        self.assertEqual(fixed, text)

    def test_password_and_press_keys_get_the_wait(self):
        text = ('    Input Password    ${密码}    abc\n'
                '    Press Keys    ${名称}    ENTER\n')
        fixed, count = emit._ensure_input_waits(text)
        self.assertEqual(count, 2)
        self.assertEqual(fixed.count('Wait Until Element Is Enabled'), 2)

    def test_applied_by_normalize(self):
        """走一遍真正的归一化入口：补的行要真的落进文件。"""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(root), True)
        target = 'tests/input_wait.robot'
        path = root / target
        path.parent.mkdir(parents=True)
        path.write_text('*** Test Cases ***\n用例\n    Go To    https://x/#/\n'
                        '    Input Text    ${名称}    test\n', encoding='utf-8')
        notes = emit._normalize_rf_script(str(root), target, [{'no': 1, 'type': 'goto',
                                                              'url': 'https://x/#/'}])
        text = path.read_text(encoding='utf-8')
        self.assertIn('Wait Until Element Is Enabled    ${名称}    10s', text)
        self.assertTrue(any('补上输入前等待' in note for note in notes), notes)
        # 再归一化一次不应该叠加
        emit._normalize_rf_script(str(root), target, [{'no': 1, 'type': 'goto',
                                                       'url': 'https://x/#/'}])
        self.assertEqual(path.read_text(encoding='utf-8').count('Wait Until Element Is Enabled'), 1)


class InputClearTest(unittest.TestCase):
    """受控输入框（Vue/Vuetify）上 Input Text 自带的 clear() 可能清不掉旧值，
    会变成在原文本后面追加。输入前用 Press Key 发真实键盘事件全选删除最稳。

    工作区是 SeleniumLibrary 3.0.0，没有 Press Keys；Press Key 的键参数按
    Selenium 特殊键码写（\\ue009 是 CTRL、\\ue003 是 BACKSPACE），Robot 运行时会反转义。
    """

    def test_inserts_clear_before_input_text_and_password(self):
        text = ('    Input Text    ${名称}    test\n'
                '    Input Password    ${密码}    abc\n')
        fixed, count = emit._ensure_input_clears(text)
        self.assertEqual(count, 2)
        self.assertEqual(fixed, (
            '    Press Key    ${名称}    \\ue009a\n'
            '    Press Key    ${名称}    \\ue003\n'
            '    Input Text    ${名称}    test\n'
            '    Press Key    ${密码}    \\ue009a\n'
            '    Press Key    ${密码}    \\ue003\n'
            '    Input Password    ${密码}    abc\n'))

    def test_idempotent_and_keeps_indent_and_comments(self):
        text = '    # 用户名\n    Input Text    ${名称}    test\n'
        fixed, count = emit._ensure_input_clears(text)
        self.assertEqual(count, 1)
        self.assertIn('    # 用户名\n    Press Key    ${名称}    \\ue009a\n', fixed)
        again, count2 = emit._ensure_input_clears(fixed)
        self.assertEqual(count2, 0)
        self.assertEqual(again, fixed)

    def test_existing_clear_pair_is_kept(self):
        text = ('    Press Key    ${名称}    \\ue009a\n'
                '    # 等下拉数据加载完再输入\n'
                '    Press Key    ${名称}    \\ue003\n'
                '    Input Text    ${名称}    test\n')
        fixed, count = emit._ensure_input_clears(text)
        self.assertEqual((fixed, count), (text, 0))

    def test_skips_none_and_empty_locators(self):
        text = '    Input Text    none    hi\n    Input Text    ${empty}    hi\n'
        fixed, count = emit._ensure_input_clears(text)
        self.assertEqual((fixed, count), (text, 0))

    def test_wait_is_inserted_before_clear_lines(self):
        """清空本身也要等输入框可编辑，所以等待必须在清空行前面。"""
        text = '    Input Text    ${名称}    test\n'
        cleared, _ = emit._ensure_input_clears(text)
        fixed, count = emit._ensure_input_waits(cleared)
        self.assertEqual(count, 1)
        self.assertEqual(fixed, (
            '    Wait Until Element Is Enabled    ${名称}    10s\n'
            '    Press Key    ${名称}    \\ue009a\n'
            '    Press Key    ${名称}    \\ue003\n'
            '    Input Text    ${名称}    test\n'))
        # 再跑两个后处理都不应该叠加
        self.assertEqual(emit._ensure_input_waits(fixed), (fixed, 0))
        self.assertEqual(emit._ensure_input_clears(fixed), (fixed, 0))

    def test_applied_by_normalize(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(root), True)
        target = 'tests/input_clear.robot'
        path = root / target
        path.parent.mkdir(parents=True)
        path.write_text('*** Test Cases ***\n用例\n    Go To    https://x/#/\n'
                        '    Input Text    ${名称}    test\n', encoding='utf-8')
        steps = [{'no': 1, 'type': 'goto', 'url': 'https://x/#/'}]
        notes = emit._normalize_rf_script(str(root), target, steps)
        text = path.read_text(encoding='utf-8')
        self.assertTrue(any('补上输入前清空' in note for note in notes), notes)
        self.assertTrue(any('补上输入前等待' in note for note in notes), notes)
        self.assertIn('Wait Until Element Is Enabled    ${名称}    10s', text)
        self.assertIn('Press Key    ${名称}    \\ue009a', text)
        self.assertIn('Press Key    ${名称}    \\ue003', text)
        self.assertLess(text.index('Wait Until Element Is Enabled'),
                        text.index('Press Key    ${名称}    \\ue009a'))
        self.assertLess(text.index('Press Key    ${名称}    \\ue003'),
                        text.index('Input Text    ${名称}    test'))
        # 再归一化一次不应该叠加
        emit._normalize_rf_script(str(root), target, steps)
        again = path.read_text(encoding='utf-8')
        self.assertEqual(again.count('Press Key'), 2)
        self.assertEqual(again.count('Wait Until Element Is Enabled'), 1)


class EvaluateIndexRewriteTest(unittest.TestCase):
    """模型爱写 ${list}[${i} - 1]，Robot 会把它当变量下标解析后直接报错。

    实测报错：List '${numbers}' used with invalid index '1 - 1'。
    表达式里的算术根本没执行，所以必须在生成后改写成 $list[int($i) - 1]。
    """

    def test_minus_one_is_rewritten(self):
        text = "    ${number}=    Evaluate    ${numbers}[${index} - 1].replace(',', '')"
        out, count = emit._fix_evaluate_index(text)
        self.assertEqual(count, 1)
        self.assertEqual(
            out, "    ${number}=    Evaluate    $numbers[int($index) - 1].replace(',', '')")

    def test_any_offset_and_sign(self):
        text = ('    ${a}=    Evaluate    ${rows}[${i} - 2]\n'
                '    ${b}=    Evaluate    ${rows}[${i}+1]')
        out, count = emit._fix_evaluate_index(text)
        self.assertEqual(count, 2)
        self.assertIn('$rows[int($i) - 2]', out)
        self.assertIn('$rows[int($i) + 1]', out)

    def test_other_lines_untouched(self):
        text = ('    ${alive}=    Wait Until Keyword Succeeds    10s    1s    Check\n'
                '    Input Text    ${定位变量}    ${numbers}[${index} - 1]')
        out, count = emit._fix_evaluate_index(text)
        self.assertEqual(count, 0)
        self.assertEqual(out, text)

    def test_idempotent_after_rewrite(self):
        text = "    ${n}=    Evaluate    $numbers[int($index) - 1]"
        out, count = emit._fix_evaluate_index(text)
        self.assertEqual((out, count), (text, 0))


class ReusableScopeTest(unittest.TestCase):
    """任务书里的「可复用封装」只收 .autocase/。

    业务目录里的老前置看着现成，实际拖进来的是一条不可控的依赖链：那个 resource 开头
    带 8 个 Resource 和一个 Variables 模块（含它自己的登录地址和账号），还有自己的
    SeleniumLibrary 参数。复用等于把「连哪个环境、用哪个账号」交给别的文件，
    换个环境录制就登错地方。.autocase 下的东西是跟着这次生成写出来的，可以放心收。
    """

    def test_platform_dir_is_allowed(self):
        self.assertTrue(emit.reusable_allowed({'file': '.autocase/libraries/FilesLibrary.py'}))
        self.assertTrue(emit.reusable_allowed({'file': './.autocase/libraries/TableLibrary.py'}))
        self.assertTrue(emit.reusable_allowed(
            {'file': '${CURDIR}/../../../.autocase/locators/公共/公共页面元素.resource'}))
        self.assertTrue(emit.reusable_allowed({'file': '.autocase\\libraries\\SliderLibrary.py'}))

    def test_business_dirs_are_rejected(self):
        for path in ('测试用例层/登录/公共的前置后置.resource',
                     '页面对象层/登录/登录页面操作.resource',
                     '测试数据层/公共数据.py'):
            self.assertFalse(emit.reusable_allowed({'file': path}), path)

    def test_normalize_drops_out_of_scope_entries(self):
        plan = {'reusable': [
            {'file': '.autocase/libraries/FilesLibrary.py', 'symbol': 'download_file'},
            {'file': '测试用例层/登录/公共的前置后置.resource',
             'symbol': '打开浏览器并登录网管HA'},
        ], 'steps': []}
        out = emit._normalize_plan(plan, 'p/m.robot')
        self.assertEqual(['download_file'], [x['symbol'] for x in out['reusable']])

    def test_note_pushing_reuse_never_reaches_the_writer(self):
        """写手拿不到 reusable，但 note 是原样传下去的——这里必须换掉。"""
        plan = {'steps': [
            {'no': 1, 'note': 'Suite Setup 打开 123.135 环境并登录'},
            {'no': 2, 'note': '同一封装已含账号密码与滑块，勿重复登录'},
            {'no': 3, 'note': '点击一级菜单「终端管理」'},
            {'no': 4, 'note': '调用已封装的动作「登录网管」'},
        ]}
        out = emit._plan_for_prompt(plan)
        # 步骤一条不少：写手还要靠它知道「有这两步」，只是不能被告知去调封装。
        self.assertEqual([1, 2, 3, 4], [s['no'] for s in out['steps']])
        text = json.dumps(out['steps'], ensure_ascii=False)
        self.assertNotIn('Suite Setup 打开', text)
        self.assertNotIn('勿重复登录', text)
        self.assertIn('按录制下来的定位逐条写', out['steps'][0]['note'])
        # 正常说明原样保留：调用录制下来的动作是合法写法，不能误伤。
        self.assertEqual('点击一级菜单「终端管理」', out['steps'][2]['note'])
        self.assertEqual('调用已封装的动作「登录网管」', out['steps'][3]['note'])


class HiddenControlWaitTest(unittest.TestCase):
    """组件库 opacity:0 的原生勾选控件：Selenium 判不可见，Visible 等待必超时。"""

    def _checkbox_step(self, no=3):
        candidate = {'kind': 'rf_xpath', 'desc': "rf xpath://input[@type='checkbox']",
                     'count': 1, 'relation': 'self',
                     'spec': {'kind': 'rf_xpath', 'method': 'locator',
                              'args': ["xpath=//input[@type='checkbox']"], 'kwargs': {}, 'desc': 'x'}}
        return {
            'no': no, 'type': 'click', 'text': '打开开关', 'settle': {'timeout': 5},
            'target': {'alias': '开关', 'status': 'unique', 'candidates': [candidate],
                       'primary': candidate,
                       'snap': {'tag': 'input', 'type': 'checkbox'}},
        }

    def test_prompt_marks_hidden_control_only_for_rf_click(self):
        step = self._checkbox_step()
        item = emit._steps_for_prompt([step], emit.RF_FRAMEWORK,
                                      locator_vars={'3': '${开关}'})[0]
        self.assertTrue(item['target'].get('hidden_control'))
        pw = emit._steps_for_prompt([step], emit.PW_FRAMEWORK)[0]
        self.assertNotIn('hidden_control', pw['target'])

    def test_settle_rules_explain_hidden_control_exception(self):
        text = emit._settle_rules({
            'framework': emit.RF_FRAMEWORK,
            'steps': [{'no': 1, 'type': 'click', 'settle': {'timeout': 5},
                       'target': {'hidden_control': True}}],
        })
        self.assertIn('hidden_control', text)
        self.assertIn('Wait Until Element Is Enabled', text)

    def test_fix_rewrites_only_hidden_control_locator(self):
        text = ('    Wait Until Element Is Visible    ${开关}    5s\n'
                '    Click Element    ${开关}\n'
                '    Wait Until Element Is Visible    ${别的}    5s\n')
        fixed, count = emit._fix_hidden_control_waits(text, {'${开关}'})
        self.assertEqual(count, 1)
        self.assertIn('Wait Until Element Is Enabled    ${开关}    5s', fixed)
        self.assertIn('Wait Until Element Is Visible    ${别的}    5s', fixed)
        # 幂等：再跑一次不该再改。
        again, count2 = emit._fix_hidden_control_waits(fixed, {'${开关}'})
        self.assertEqual(count2, 0)
        self.assertEqual(again, fixed)

    def test_hidden_control_locators_uses_variable_name(self):
        step = self._checkbox_step()
        locator = {'vars': {'3': '${开关}'}, 'action_vars': {}}
        self.assertEqual(emit._hidden_control_locators([step], {}, locator), {'${开关}'})

    def test_generate_rewrites_visible_wait_to_enabled(self):
        ws = Path(tempfile.mkdtemp(prefix='emit-ws-'))
        self.addCleanup(shutil.rmtree, str(ws), True)
        (ws / 'README.md').write_text('seed', encoding='utf-8')
        body = ('*** Test Cases ***\nLogin\n'
                '    Wait Until Element Is Visible    ${tests开关}    5s\n'
                '    Click Element    ${tests开关}\n')
        runner = FakeRunner(write(TARGET, body))
        with PATCH_KW, mock.patch.object(toolchain, 'dryrun', side_effect=[(True, 'ok')]):
            result = emit.generate(runner, ws, 'p/m', [_rf_step(), self._checkbox_step()],
                                   'robot-selenium', TARGET, 'Login', python=sys.executable)
        self.assertTrue(result['validated'])
        text = (ws / TARGET).read_text(encoding='utf-8')
        self.assertIn('Wait Until Element Is Enabled    ${tests开关}    5s', text)
        self.assertNotIn('Wait Until Element Is Visible    ${tests开关}', text)
        self.assertIn('"hidden_control": true', runner.prompts[0])


class PlatformBackupTest(unittest.TestCase):
    """生成前拍快照，生成后只记录真正改过的平台文件，供撤销时一并回滚。"""

    def test_rf_candidates_cover_locators_libraries_and_slider_model(self):
        rels = emit._platform_candidates('测试用例层/配置优化/网元配置/用例.robot', 'robot-selenium')
        self.assertIn('.autocase/libraries/SliderLibrary.py', rels)
        self.assertIn('.autocase/libraries/TableLibrary.py', rels)
        self.assertIn('.autocase/slider_model.resource', rels)
        self.assertTrue(any(r.startswith('.autocase/locators/') for r in rels))
        self.assertIn('.autocase/locators/公共/公共页面元素.resource', rels)

    def test_playwright_candidates_are_next_to_the_target(self):
        rels = emit._platform_candidates('tests/a.spec.ts', 'playwright')
        self.assertIn('tests/utils/slider.ts', rels)
        self.assertIn('tests/utils/table.ts', rels)

    def test_backups_only_keep_changed_files(self):
        ws = Path(tempfile.mkdtemp(prefix='emit-ws-'))
        self.addCleanup(shutil.rmtree, str(ws), True)
        (ws / '.autocase').mkdir()
        (ws / '.autocase' / 'same.resource').write_bytes(b'same')
        (ws / '.autocase' / 'changed.resource').write_bytes(b'old')
        before = emit._capture_platform_files(ws, [
            '.autocase/same.resource', '.autocase/changed.resource', '.autocase/created.resource'])
        (ws / '.autocase' / 'changed.resource').write_bytes(b'new')
        (ws / '.autocase' / 'created.resource').write_bytes(b'created')
        backups = emit._platform_backups(ws, before)
        self.assertNotIn('.autocase/same.resource', backups)
        self.assertEqual(backups['.autocase/changed.resource']['before'], 'b2xk')
        self.assertIsNotNone(backups['.autocase/changed.resource']['after'])
        self.assertIsNone(backups['.autocase/created.resource']['before'])
        self.assertIsNotNone(backups['.autocase/created.resource']['after'])


if __name__ == '__main__':
    unittest.main()
