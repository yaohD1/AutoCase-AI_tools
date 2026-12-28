"""在目标项目里枚举用例、执行用例、读回结果。

和 `emit.py` 的区别：那边是「写代码并顺手跑一遍验证」，这边是「跑用户勾选的用例」。
共同点是都得借用目标项目自己的环境——node_modules / venv / playwright.config /
登录态全在项目里，另起沙箱等于把它们全丢掉（实测复制一份 node_modules 就要 47 秒）。

两个框架的差异都收在这一个文件里：

- Playwright 用 `--list --reporter=json` 枚举，用 `文件:行号` 定位单条用例（不用 --grep：
  用例名里全是中文标点和短横线，正则很容易跑偏）。
- Robot 用 `TestSuiteBuilder` 枚举（RF 3.1 的 Test 没有行号，只能按「文件 + 用例名」），
  用 `--test` 执行；`--test` 是模式匹配，所以拿到结果后要回验名字。

对外只有这几个入口：`discover()` / `start()` / `stop()` / `artifact_path()` /
`source_of()` / `save_source()` / `restore_source()`。
"""
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

from app.models import db
from app.models.test_run import TestRun
from app.services.recording import chromedriver, detect, rundebug, toolchain

logger = logging.getLogger(__name__)

# 枚举结果缓存：Playwright 25 条 2s、Robot 508 条 3s，每次开页面都重算太浪费。
# 用「刷新用例」按钮可以强制重来。
CACHE_TTL = 120
_CACHE = {}
_CACHE_LOCK = threading.Lock()

# 执行页右侧的代码视图：只认这几种后缀，避免这个接口变成「任意文件读取」。
# 少一个 .env / .pem 就少一个把密钥读出去的口子，白名单比黑名单稳。
SOURCE_SUFFIXES = (
    '.robot', '.resource', '.py', '.ts', '.js',
    '.json', '.yaml', '.yml', '.md', '.txt',
)
SOURCE_LANGUAGES = {
    '.robot': 'robotframework', '.resource': 'robotframework',
    '.py': 'python', '.ts': 'typescript', '.js': 'javascript',
    '.json': 'json', '.yaml': 'yaml', '.yml': 'yaml',
    '.md': 'markdown', '.txt': 'plaintext',
}
SOURCE_LIMIT = 1024 * 1024      # 超过 1MB 只读前 1MB
SOURCE_MAX_LINES = 5000         # 一次最多渲染 5000 行

# 能改的比能看的窄得多：.py/.json 也能「看」，但那两类一改就是改执行环境，
# 不是改用例。调试页的诉求只有「这一行 Wait 写错了」，够用就行。
WRITE_SUFFIXES = ('.robot', '.resource')
SOURCE_WRITE_LIMIT = 2 * 1024 * 1024
# 每次保存前留一份带时间戳的副本，按文件各留最近 10 份。
BACKUP_DIR = '.autocase/backups'
BACKUP_KEEP = 10
# 校验用的临时副本后缀。必须还是 .robot / .resource，否则 robot 会当成非法文件拒绝解析。
PROBE_MARK = '__acprobe__'

# 同一时间只跑一次：两批用例同时开浏览器会互相抢窗口焦点，报告也分不清谁是谁。
_ACTIVE = {}
_ACTIVE_LOCK = threading.Lock()
# 调试单条用例的超时：只算「实际执行」时间，暂停/断点/失败保现场等待不计入。
# 真实网管 E2E 一条正常就要 10 分钟，不能再沿用普通执行 600 秒的预算。
DEBUG_TIMEOUT_SECONDS = 30 * 60
DEBUG_WATCH_TICK = 0.5

MAX_TAIL = 6000
# 算作「失败」的状态。只用来统计失败条数和判断批次状态，
# 步骤树不按状态裁剪：执行过的每一条都存，见 _pw_jsonl_row / _rf_collect。
FAILED_STATUSES = ('failed', 'timedOut', 'interrupted', 'error')
# 结果 JSON 的体积兜底。步骤树改成「执行就存」之后，一次几百条的全量跑能堆到十几 MB；
# 库里的列吃得下，但接口和浏览器都不想接。真撞上了只留失败用例的步骤，
# 省掉的条数记进 env.steps_trimmed，报告里会写明。
RESULTS_BUDGET = 8 * 1024 * 1024
ANSI = re.compile(r'\x1b\[[0-9;]*m')
# Robot 控制台一行：`用例名(补空格) | PASS |`，长名字会被截断成 `...`，
# 所以这里只用来数进度，真正的结果以 output.xml 为准。
RF_LINE = re.compile(r'^(?P<name>.*?)\s+\|\s+(?P<status>PASS|FAIL|SKIP)\s+\|$')
# Playwright 控制台一行：`  ok 1 [chromium] › tests\a.spec.ts:6:7 › 标题 (2.5s)`
PW_LINE = re.compile(r'^\s+(?:ok|×|✘|✗|-)\s+\d+\s+\[[^\]]+\]\s+›'
                     r'|\s+(?:ok|×|✘|✗|-)\s+\d+\s+\[[^\]]+\]\s+›')

# AutoCase 自带的 Playwright reporter。放在这里而不是项目里：项目不用装包、
# 不用改 playwright.config，换一个项目也照样能用。它比 `--reporter=json` 多给
# 一棵 result.steps（每步耗时），报告里的「卡在哪一步」就靠它。
PW_REPORTER = Path(__file__).resolve().with_name('pw_reporter.js')
PW_REPORTER_MARK = '##AC##'

# Robot 项目里除了 venv 还有 tools（chromedriver），它自己的 run_case.bat 就是这么加 PATH 的。
RF_EXTRA_PATH = ('tools', 'venv/Scripts', '.venv/Scripts')
# 目标环境不健康时的报错标记：这种失败不该算到用例头上，也不值得重试。
ENV_ERROR_MARKS = (
    'ERR_CONNECTION_REFUSED', 'ECONNREFUSED', 'ERR_NAME_NOT_RESOLVED',
    'ERR_ADDRESS_UNREACHABLE', 'ERR_CERT_', 'ERR_SSL_', 'ERR_INTERNET_DISCONNECTED',
    'ERR_TIMED_OUT', 'ERR_EMPTY_RESPONSE', 'net::ERR_',
)
# 浏览器/驱动层面的环境错误：跟站点网络无关，但同样不是脚本写错了。
# selenium 3.14 的旧驱动遇到新 Chrome 时，maximize 等命令会被 Chrome 拒绝；
# 驱动与 Chrome 主版本不匹配则直接起不来会话。
DRIVER_ERROR_MARKS = (
    'Runtime.evaluate',
    'JavaScript code failed',
    'This version of ChromeDriver only supports Chrome version',
    'session not created',
    "executable needs to be in PATH",
    'unexpectedly exited',
)


def is_env_error(error):
    """这条失败是不是环境层面的（站点网络或浏览器/驱动），不是脚本写错了。"""
    text = str(error or '')
    return any(mark in text for mark in ENV_ERROR_MARKS + DRIVER_ERROR_MARKS)


class RunnerError(Exception):
    """执行相关的可预期失败。status 给路由用，免得每种错都在路由里判一次。"""
    status = 400


class RunnerNotFound(RunnerError):
    """文件/记录还在，但这次要的东西不在磁盘上——语义是 404，不是参数错。"""
    status = 404


class RunnerConflict(RunnerError):
    """要写的东西在这段时间里被别人改了——和参数错不同，重试一次可能就好了。"""
    status = 409


# ---------------------------------------------------------------- 公共小工具

def _posix(value):
    return str(value or '').replace('\\', '/')


def _rel(path, root):
    try:
        return _posix(Path(path).resolve().relative_to(Path(root).resolve()))
    except (ValueError, OSError):
        return _posix(path)


def _under(path, base):
    """只认 base 目录内的文件，返回相对路径；越界返回 None。

    报告里的附件路径来自目标项目的 reporter，可能是用户自己挂的任意绝对路径，
    不能因为「字符串不以 .. 开头」就当成产物发出去。
    """
    if not path:
        return None
    try:
        return _posix(Path(path).resolve().relative_to(Path(base).resolve()))
    except (ValueError, OSError):
        return None


def _tail(text):
    text = ANSI.sub('', text or '').strip()
    return text[-MAX_TAIL:] if len(text) > MAX_TAIL else text


def _clean(text):
    return ANSI.sub('', str(text or '')).strip()


def _json_blob(text):
    """从混了日志的 stdout 里抠出顶层 JSON。

    Playwright 项目常装 dotenvx 之类，会在 JSON 前面打几行带 `{` 的提示
    （`// tip: ⌘ multiple files { path: [...] }`），所以不能用第一个 `{`。
    顶层 JSON 一定顶格开始，按行首找。
    """
    match = re.search(r'^\{', text or '', re.M)
    if not match:
        return None
    try:
        return json.loads(text[match.start():])
    except ValueError:
        return None


def _env_for(root, driver_version=None):
    env = dict(os.environ)
    env['FORCE_COLOR'] = '0'
    env['PYTHONIOENCODING'] = 'utf-8'
    # Robot 项目把 chromedriver 放在 tools/，不放进 PATH 就是「driver 找不到」。
    extra = [str(Path(root) / item) for item in RF_EXTRA_PATH if (Path(root) / item).is_dir()]
    # 项目自带的驱动与 Chrome 主版本对不上时，优先用机器级共享缓存里的匹配版本。
    # 用户临时指定了缓存版本时用它（source='manual'）；缓存目录排在 tools/ 前面，
    # 两者里的文件都叫 chromedriver.exe，PATH 先命中的胜出。
    try:
        picked = chromedriver.resolve_driver(root, driver_version)
    except Exception:  # noqa: BLE001 - 版本检查失败不能挡住执行
        picked = {}
    if picked.get('path') and picked.get('source') in ('cache', 'manual'):
        extra.insert(0, str(Path(picked['path']).parent))
    if extra:
        env['PATH'] = os.pathsep.join(extra + [env.get('PATH', '')])
    return env


def _driver_info(root, driver_version=None):
    """这次执行用的驱动信息，随 env 落进结果里，报告与排障都能看到。"""
    try:
        return chromedriver.resolve_driver(root, driver_version)
    except Exception:  # noqa: BLE001
        return {}


def _kill_tree(proc):
    """连子进程一起杀：Playwright / robot 都会再起浏览器或 driver。"""
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == 'nt':
            subprocess.run(['taskkill', '/F', '/T', '/PID', str(proc.pid)],
                           capture_output=True, timeout=20)
        else:
            proc.terminate()
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.wait(timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def _watchdog(proc, seconds, note):
    """进程卡住不出声时也要能收场：光靠读 stdout 的循环永远等不到下一行。"""
    timer = threading.Timer(seconds, lambda: (_kill_tree(proc), note.append('timeout')))
    timer.daemon = True
    timer.start()
    return timer


class _DebugWatchdog:
    """调试执行专用看门狗：暂停/断点/失败保现场等用户的时间不算超时。

    普通执行用 Timer 固定墙钟；调试如果也按墙钟，用户停在断点上看几分钟现场
    就会被当成卡死杀掉。这里每 0.5 秒看一次 state.json，只在 running / starting
    时累加「实际执行时间」，到 DEBUG_TIMEOUT_SECONDS 才杀进程树。
    """

    def __init__(self, proc, seconds, note, debug, tick=DEBUG_WATCH_TICK):
        self.proc = proc
        self.seconds = seconds
        self.note = note
        self.debug = debug
        self.tick = tick
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name='debug-watchdog', daemon=True)

    def start(self):
        self._thread.start()
        return self

    def cancel(self):
        self._stop.set()

    def _run(self):
        last = time.monotonic()
        active = 0.0
        while not self._stop.wait(self.tick):
            try:
                if self.proc.poll() is not None:
                    return
            except Exception:  # noqa: BLE001 - 进程对象被收走只说明结束了
                return
            now = time.monotonic()
            delta = max(0.0, now - last)
            last = now
            try:
                phase = self.debug.phase()
            except Exception:  # noqa: BLE001 - 状态文件正在写，这一拍按执行中算
                phase = 'running'
            # 等用户操作的时间（暂停/断点/失败现场停留）不计入执行预算。
            if phase in ('paused', 'breakpoint', 'failed'):
                continue
            active += delta
            if active >= self.seconds:
                self.note.append('timeout')
                _kill_tree(self.proc)
                return


def _debug_watchdog(proc, seconds, note, debug, tick=DEBUG_WATCH_TICK):
    return _DebugWatchdog(proc, seconds, note, debug, tick=tick)


def _debug_timeout_message():
    return '执行超时（超过 %d 分钟未完成），已中止' % (DEBUG_TIMEOUT_SECONDS // 60)


# ---------------------------------------------------------------- Playwright

def _pw_bin(root):
    for name in ('playwright.cmd', 'playwright'):
        candidate = Path(root) / 'node_modules' / '.bin' / name
        if candidate.exists():
            return candidate
    return None


def _pw_config(root):
    return toolchain._project_config(Path(root))


def _pw_prefix(root):
    """CLI 前缀。没有项目配置时写一份最小的临时配置，别让默认配置把 node_modules 扫一遍。"""
    binary = _pw_bin(root)
    if binary is None:
        raise RunnerError('目标项目缺少 @playwright/test（node_modules/.bin/playwright），请先安装项目依赖')
    base = [str(binary), 'test']
    config = _pw_config(root)
    if config:
        return base + ['--config', config]
    temp = Path(root) / '.autocase.run.config.ts'
    if not temp.exists():
        temp.write_text(toolchain.VERIFY_CONFIG_STANDALONE, encoding='utf-8')
    return base + ['--config', temp.name]


def _pw_walk(node, chain, bucket):
    """把 suites 树拍平。文件级 suite 的标题不用进 describe 链，它就是文件名。"""
    title = node.get('title') or ''
    is_file = bool(node.get('file'))
    here = chain if is_file else (chain + ([title] if title else []))
    for spec in node.get('specs') or []:
        spec['_chain'] = here
        bucket.append(spec)
    for child in node.get('suites') or []:
        _pw_walk(child, here, bucket)


def _pw_cases(root):
    cmd = _pw_prefix(root) + ['--list', '--reporter=json']
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8',
                                errors='replace', timeout=180, cwd=str(root), env=_env_for(root))
    except subprocess.TimeoutExpired:
        raise RunnerError('枚举用例超时（180 秒）：项目配置里可能有很慢的 globalSetup')
    except OSError as exc:
        raise RunnerError('无法启动 Playwright：%s' % exc)

    data = _json_blob(result.stdout or '')
    if data is None:
        raise RunnerError('Playwright 没能列出用例：%s'
                          % _tail((result.stderr or '') + (result.stdout or ''))[-400:])

    root_dir = (data.get('config') or {}).get('rootDir') or str(root)
    specs = []
    for suite in data.get('suites') or []:
        _pw_walk(suite, [], specs)

    cases = []
    for spec in specs:
        rel = _posix(spec.get('file') or '')
        if not rel:
            continue
        absolute = Path(root_dir) / rel
        display = _rel(absolute, root)
        describe = ' › '.join(spec.get('_chain') or [])
        line = spec.get('line') or 0
        title = spec.get('title') or ''
        for test in spec.get('tests') or []:
            project = test.get('projectName') or ''
            cases.append({
                'id': 'pw|%s|%s|%s|%s' % (project, display, line, title),
                'framework': 'playwright-ts',
                'file': display,
                'dir': _posix(Path(display).parent),
                'title': title,
                'suite': describe,
                'project': project,
                'line': line,
                'tags': list(spec.get('tags') or []),
                'generated': detect.is_generated_by_autocase(absolute),
                # 传给 CLI 的路径：Playwright 按 rootDir 解析，--list 给的 file 就是相对 rootDir 的。
                'run_path': rel,
            })
    cases.sort(key=lambda item: (item['file'], item['line'], item['project'], item['title']))
    return cases


def _pw_exec(cmd, root, handle, budget, on_progress, extra_env=None):
    """跑一组 Playwright，返回 stdout 全文。进度按行回调，几行算一条由调用方决定。"""
    env = _env_for(root)
    env.update(extra_env or {})
    proc = subprocess.Popen(cmd, cwd=str(root), env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding='utf-8',
                            errors='replace', bufsize=1)
    handle.attach(proc)
    stalled = []
    timer = _watchdog(proc, budget, stalled)

    buffer = []
    done = 0
    assert proc.stdout is not None
    for line in proc.stdout:
        buffer.append(line)
        # 自带 reporter 发 `##AC##`；退回官方 reporter 时是 list 的 `ok 1 [chromium] ›`
        if PW_REPORTER_MARK in line or PW_LINE.search(line):
            done += 1
            on_progress(done)
    proc.wait()
    timer.cancel()
    handle.detach()

    text = ''.join(buffer)
    if stalled:
        text += '\n[执行超时，已中止]\n'
    handle.log_tail = _tail(text)
    return text


def _pw_read_jsonl(path, artifacts):
    """读自带 reporter 的 JSONL。返回 (rows, env)；同一用例的多次重试只留最后一次。"""
    if not path.exists():
        return [], {}
    env = {}
    rows = {}
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if item.get('type') == 'env':
            env = item
            continue
        row = _pw_jsonl_row(item, artifacts, env.get('root_dir'))
        key = (row['file'], row['line'], row['title'], row['project'])
        # onTestEnd 每次重试都会回调一次，最后一次才是最终状态
        if key not in rows or row['retry'] >= rows[key]['retry']:
            rows[key] = row
    return list(rows.values()), env


def _pw_jsonl_row(item, artifacts, root_dir):
    file = _posix(item.get('file') or '')
    base = _posix(root_dir or '').rstrip('/')
    # reporter 的 file 是绝对路径，列表里用的是相对 rootDir 的路径，要对齐才能回填 id
    if base and file.startswith(base + '/'):
        file = file[len(base) + 1:]

    shots, extras = [], []
    for attachment in item.get('attachments') or []:
        rel = _under(attachment.get('path') or '', artifacts)
        if rel is None:
            continue
        extras.append({'name': attachment.get('name') or '', 'path': rel,
                       'type': attachment.get('type') or ''})
        if (attachment.get('type') or '').startswith('image/'):
            shots.append(rel)

    error = _clean(item.get('error') or '')[:1500]
    err_loc = item.get('error_location') or {}
    where = ''
    if err_loc.get('file'):
        where = '%s:%s' % (_posix(err_loc.get('file')), err_loc.get('line') or 0)
        if err_loc.get('column'):
            where += ':%s' % err_loc['column']
    status = item.get('status') or 'skipped'
    return {
        'id': '',
        'file': file,
        'line': item.get('line') or 0,
        'title': item.get('title') or '',
        'project': item.get('project') or '',
        'status': status,
        'duration_ms': int(item.get('duration_ms') or 0),
        'start_time': item.get('start_time') or '',
        'error': error,
        'where': where,
        'tags': item.get('tags') or [],
        'annotations': item.get('annotations') or [],
        'screenshots': shots,
        'artifacts': extras,
        'retry': int(item.get('retry') or 0),
        'worker': item.get('worker'),
        # 执行过就留步骤树：回看「走了哪几步、卡在哪一步、哪一步最慢」不只用得上失败用例
        'steps': item.get('steps') or [],
        'env_error': any(mark in (error or '') for mark in ENV_ERROR_MARKS),
    }


def _pw_reporter_broken(text):
    """自带 reporter 没加载起来时的特征。老版本 Playwright 或者路径被策略挡住会这样。"""
    marks = ('Cannot find module', 'ERR_MODULE_NOT_FOUND', 'No tests found',
             'Invalid reporter', 'reporter was not found')
    return any(mark in (text or '') for mark in marks)


def _pw_run(root, handle, selected, artifacts, report):
    """按 project 分组跑：同一个文件可能属于多个 project，混在一起会跑重。"""
    prefix = _pw_prefix(root)
    groups = {}
    for case in selected:
        groups.setdefault(case.get('project') or '', []).append(case)

    results = []
    env = {}
    for index, (project, items) in enumerate(groups.items()):
        if handle.stopped:
            break
        out_dir = artifacts / ('pw-%d' % index)
        out_dir.mkdir(parents=True, exist_ok=True)
        args = ['%s:%s' % (item['run_path'], item['line']) for item in items]
        label = '（%s）' % project if project else ''
        budget = max(300, 90 * len(items))

        def progress(done, _label=label):
            report('已执行 %d / %d 条%s' % (len(results) + done, len(selected), _label),
                   len(results) + done, len(selected))

        report('正在执行 %d 条用例%s' % (len(items), label), len(results), len(selected))

        # 先用 AutoCase 自带的 reporter：只有它能拿到 result.steps（每步耗时）。
        jsonl = artifacts / ('pw-%d.jsonl' % index)
        cmd = prefix + args + ['--reporter', str(PW_REPORTER), '--output', str(out_dir)]
        if project:
            cmd += ['--project', project]
        text = _pw_exec(cmd, root, handle, budget, progress,
                        extra_env={'AUTOCASE_PW_OUT': str(jsonl)})
        rows, found_env = _pw_read_jsonl(jsonl, artifacts)
        if found_env:
            env = found_env

        if not rows:
            # 自带 reporter 没产出：老版本 Playwright 或加载被挡。退回官方 JSON reporter，
            # 少一份步骤明细，但结果不能丢。
            if not _pw_reporter_broken(text):
                raise RunnerError('Playwright 没有产出结果：%s' % _tail(text)[-500:])
            json_path = artifacts / ('pw-%d.json' % index)
            text = _pw_exec(prefix + args + ['--reporter=list,json', '--output', str(out_dir)],
                            root, handle, budget, progress,
                            extra_env={'PLAYWRIGHT_JSON_OUTPUT_NAME': str(json_path)})
            data = None
            if json_path.exists():
                data = _json_blob(json_path.read_text(encoding='utf-8', errors='replace'))
            if data is None:
                data = _json_blob(text)
            if data is None:
                raise RunnerError('Playwright 没能启动或没有产出报告：%s' % _tail(text)[-500:])
            rows = _pw_collect(data, artifacts)
            env = env or {'framework': 'playwright', 'version': (data.get('config') or {}).get('version') or ''}
        results.extend(rows)

    return results, env


def _pw_collect(data, artifacts):
    specs = []
    for suite in data.get('suites') or []:
        _pw_walk(suite, [], specs)

    rows = []
    for spec in specs:
        file = _posix(spec.get('file') or '')
        line = spec.get('line') or 0
        title = spec.get('title') or ''
        for test in spec.get('tests') or []:
            project = test.get('projectName') or ''
            results = test.get('results') or []
            last = results[-1] if results else {}
            status = last.get('status') or 'skipped'
            error = _clean((last.get('error') or {}).get('message'))[:1500]
            shots, extras = [], []
            for attachment in last.get('attachments') or []:
                path = attachment.get('path') or ''
                if not path:
                    continue
                rel = _under(path, artifacts)
                if rel is None:
                    continue
                extras.append({'name': attachment.get('name') or '', 'path': rel,
                                'type': attachment.get('contentType') or ''})
                if (attachment.get('contentType') or '').startswith('image/'):
                    shots.append(rel)
            rows.append({
                'id': '',
                'file': file,
                'line': line,
                'title': title,
                'project': project,
                'status': status,
                'duration_ms': int(last.get('duration') or 0),
                'error': error,
                'screenshots': shots,
                'artifacts': extras,
                'retry': int(last.get('retry') or 0),
                'env_error': any(mark in (error or '') for mark in ENV_ERROR_MARKS),
            })
    return rows


# ---------------------------------------------------------------- Robot Framework

RF_DUMP = r'''
import json, sys
from robot.api import TestSuiteBuilder
suite = TestSuiteBuilder().build(sys.argv[1])
rows = []
def walk(node, path):
    here = path + ([node.name] if getattr(node, 'name', None) else [])
    for test in getattr(node, 'tests', []) or []:
        rows.append({
            'name': test.name,
            'suite': ' > '.join(here[:-1]),
            'source': getattr(node, 'source', '') or '',
            'tags': list(getattr(test, 'tags', []) or []),
        })
    for child in getattr(node, 'suites', []) or []:
        walk(child, here)
walk(suite, [])
sys.stdout.write(json.dumps(rows, ensure_ascii=False))
'''


def _rf_python(root):
    found, _basis = detect.find_python(root)
    return found


def _rf_test_root(root):
    """从哪开始枚举。项目习惯把用例放在「测试用例层」，有就只扫它，省得把 libspecs 也读一遍。"""
    root_path = Path(root)
    for name in ('测试用例层', 'tests', 'test', 'suites'):
        candidate = root_path / name
        if candidate.is_dir():
            return candidate
    return root_path


def _rf_rows(target, root, python):
    """对 target（目录或单个 .robot 文件）枚举一次，返回 TestSuiteBuilder 的原始行。"""
    try:
        result = subprocess.run([python, '-c', RF_DUMP, str(target)],
                                capture_output=True, text=True, encoding='utf-8',
                                errors='replace', timeout=300, cwd=str(root), env=_env_for(root))
    except subprocess.TimeoutExpired:
        raise RunnerError('枚举用例超时（300 秒）')
    except OSError as exc:
        raise RunnerError('无法启动 Python：%s' % exc)

    if 'No module named' in (result.stderr or ''):
        raise RunnerError('目标环境没有安装 robotframework（%s），无法枚举用例' % python)
    if result.returncode != 0:
        raise RunnerError('枚举用例失败：%s' % _tail(result.stderr)[-400:])

    text = result.stdout or ''
    match = re.search(r'^\[', text, re.M)
    if not match:
        raise RunnerError('枚举用例没有返回结果')
    return json.loads(text[match.start():])


def _rf_case(row, source, root):
    file = _rel(source, root) if source else ''
    return {
        'id': 'rf|%s|%s' % (file, row.get('name') or ''),
        'framework': 'robot-selenium',
        'file': file,
        'dir': _posix(Path(file).parent),
        'title': row.get('name') or '',
        'suite': row.get('suite') or '',
        'project': '',
        'line': 0,
        'tags': list(row.get('tags') or []),
        'generated': detect.is_generated_by_autocase(Path(source)) if source else False,
        'run_path': file,
    }


def _rf_cases(root, python):
    rows = _rf_rows(_rf_test_root(root), root, python)
    cases = [_rf_case(row, row.get('source') or '', root) for row in rows]
    cases.sort(key=lambda item: (item['file'], item['title']))
    return cases


def cases_in(workspace, files):
    """只枚举指定文件的用例。生成完脚本要立刻跳到执行页时用它。

    不能复用 discover() 的两个原因：它缓存 2 分钟，刚写出来的文件还在缓存里看不见；
    它只扫「测试用例层 / tests」这几个约定目录，文件写到别处就永远找不到。
    这里文件写在哪就解析哪。

    解析失败只记进 missing，不抛错：脚本已经生成成功了，不能因为「列不出用例」
    反过来把一次成功判成失败。
    """
    root = Path(str(workspace or '')).resolve()
    if not root.is_dir():
        raise RunnerError('工作区不存在：%s' % workspace)

    wanted, missing = {}, []
    for item in files or []:
        rel = _posix(str(item or '')).strip('/')
        if not rel:
            continue
        absolute = (root / rel).resolve()
        if absolute != root and root not in absolute.parents:
            missing.append(rel)
            continue
        if absolute.is_file():
            wanted[rel] = absolute
        else:
            missing.append(rel)

    framework = _framework(root)
    if not wanted:
        return {'framework': framework, 'cases': [], 'root': str(root), 'missing': missing}

    cases = []
    if framework == 'robot-selenium':
        python = _rf_python(str(root))
        if not python:
            raise RunnerError('工作区里没有 Python 环境（venv/.venv），无法枚举 Robot 用例')
        for rel, absolute in wanted.items():
            try:
                rows = _rf_rows(absolute, root, python)
            except RunnerError as exc:
                logger.warning('按文件枚举失败（%s）：%s', rel, exc)
                missing.append(rel)
                continue
            for row in rows:
                cases.append(_rf_case(row, row.get('source') or str(absolute), root))
        cases.sort(key=lambda item: (item['file'], item['title']))
    elif framework == 'playwright-ts':
        try:
            listed = _pw_cases(str(root))
        except RunnerError as exc:
            logger.warning('按文件枚举失败：%s', exc)
            missing.extend(wanted)
        else:
            cases = [case for case in listed if case['file'] in wanted]
    else:
        raise RunnerError('这个工作区既没有 .robot 用例，也没有 @playwright/test（package.json），无法执行')

    # 与 discover() 保持一致：_rf_run 靠 file_total 判断「整个文件都被选中」。
    totals = {}
    for case in cases:
        totals[case['file']] = totals.get(case['file'], 0) + 1
    for case in cases:
        case['file_total'] = totals[case['file']]
    return {'framework': framework, 'cases': cases, 'root': str(root), 'missing': missing}


def _rf_run(root, handle, selected, artifacts, report, debug=None):
    python = _rf_python(root)
    if not python:
        raise RunnerError('目标项目没有可用的 Python，无法执行 Robot 用例')

    # 整个文件都被选中时不必加 --test；只选了一部分的文件要单跑，否则 --test 会跨文件误伤。
    picked = {}
    for case in selected:
        picked.setdefault(case['file'], []).append(case)
    whole = [file for file, items in picked.items()
             if len(items) >= (items[0].get('file_total') or len(items))]
    partial = {file: items for file, items in picked.items() if file not in whole}

    jobs = []
    if debug is not None:
        # 调试只跑一条：一份 state.json 只装得下一份步骤表，两条用例会互相覆盖，
        # 界面上看到的就是「第 3 步」跳到另一条用例的第 3 步。调用方已经在入口拦过了。
        case = selected[0]
        picked = {case['file']: [case]}
        jobs.append(([case['file']], [case['title']]))
    else:
        if whole:
            jobs.append((whole, []))
        for file, items in partial.items():
            jobs.append(([file], [item['title'] for item in items]))

    results = []
    env = {}
    done = 0
    for index, (files, names) in enumerate(jobs):
        if handle.stopped:
            break
        out_dir = artifacts / ('rf-%d' % index)
        out_dir.mkdir(parents=True, exist_ok=True)
        cmd = [python, '-m', 'robot', '--outputdir', str(out_dir), '--output', 'output.xml',
               '--log', 'NONE', '--report', 'NONE']
        for name in names:
            cmd += ['--test', name]
        proc_env = _env_for(root, handle.driver_version if handle else None)
        if debug is not None:
            # listener 走绝对路径：robot 在目标项目目录下跑，相对路径会解析到那边去。
            cmd += ['--listener', debug.listener_path()]
            proc_env.update(debug.env())
        cmd += files

        count = sum(len(picked[f]) for f in files)
        report('正在执行 %d 条用例' % count, done, len(selected))
        proc = subprocess.Popen(cmd, cwd=str(root), env=proc_env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding='utf-8',
                                errors='replace', bufsize=1)
        handle.attach(proc)
        stalled = []
        if debug is not None:
            timer = _debug_watchdog(proc, DEBUG_TIMEOUT_SECONDS, stalled, debug).start()
        else:
            timer = _watchdog(proc, max(600, 120 * count), stalled)

        buffer = []
        assert proc.stdout is not None
        for line in proc.stdout:
            buffer.append(line)
            if RF_LINE.match(line.rstrip()):
                done += 1
                report('已执行 %d / %d 条' % (done, len(selected)), done, len(selected))
        proc.wait()
        timer.cancel()
        handle.detach()

        text = ''.join(buffer)
        if stalled:
            if debug is not None:
                handle.timed_out = True
            text += '\n[执行超时，已中止]\n'
        handle.log_tail = _tail(text)
        rows, found_env = _rf_collect(out_dir, artifacts, root)
        env = env or found_env
        results.extend(rows)

    # 报告/排障用的驱动信息：实际选中的驱动、版本、是否与 Chrome 匹配。
    info = _driver_info(root, handle.driver_version if handle else None)
    if info:
        env = dict(env or {})
        env['chromedriver'] = info
    return results, env


def _rf_stamp(value):
    """RF 的时间戳是 `20261119 16:33:58.870`，转成 epoch 好算耗时。"""
    try:
        # 格式固定 17 位日期时间 + `.毫秒`，多切一位会把小数点带进 strptime。
        return time.mktime(time.strptime(value[:17], '%Y%m%d %H:%M:%S')) + float(value[17:] or 0)
    except (ValueError, TypeError, IndexError):
        return None


def _rf_steps(test):
    """把 Robot 的 keyword 树拍平。这是 RF 报告里最有价值的一块：
    每个 keyword 都有库名、状态、起止时间，能直接看出「时间花在哪一步、失败在哪一步」。"""
    rows = []
    limit = 200

    def walk(node, depth):
        for kw in node.findall('kw'):
            if len(rows) >= limit:
                return
            status = kw.find('status')
            raw = (status.get('status') if status is not None else '') or ''
            start = _rf_stamp(status.get('starttime')) if status is not None else None
            end = _rf_stamp(status.get('endtime')) if status is not None else None
            rows.append({
                'title': kw.get('name') or '',
                'category': kw.get('library') or '',
                'duration_ms': int(max(0, (end - start) * 1000)) if start and end else 0,
                'status': 'passed' if raw == 'PASS' else ('skipped' if raw == 'SKIP' else 'failed'),
                'error': '',
                'depth': depth,
            })
            walk(kw, depth + 1)

    walk(test, 0)
    return rows


def _rf_env(root):
    raw = root.get('generator') or ''
    # 形如 `Robot 3.1.2 (Python 3.9.13 on win32)`
    match = re.match(r'(.+?)\s+([\d][\w.]*)\s*\((.*?)\)', raw)
    if match:
        return {'framework': 'robot-selenium', 'tool': match.group(1).strip(),
                'version': match.group(2), 'runtime': match.group(3).strip(),
                'generator': raw}
    return {'framework': 'robot-selenium', 'version': '', 'runtime': '', 'generator': raw}


def _rf_collect(out_dir, artifacts, workspace=None):
    xml_path = Path(out_dir) / 'output.xml'
    if not xml_path.exists():
        return [], {}
    try:
        root = ET.parse(str(xml_path)).getroot()
    except ET.ParseError:
        return [], {}

    rows = []

    def walk_suite(suite, inherited_teardown=''):
        # 按 suite 遍历而不是 iter('test')：只有这样才能拿到用例所属文件的 source，
        # 报告里的用例名匹配失败时还有文件可以兜底。
        source = suite.get('source') or ''
        rel_file = _rel(source, workspace) if (source and workspace) else _posix(source)
        suite_status = suite.find('status')
        suite_state = (suite_status.get('status') if suite_status is not None else '') or ''
        suite_message = _clean(suite_status.text) if suite_status is not None else ''
        # 套件后置失败：Robot 只把套件记 FAIL，用例自己仍是 PASS，控制台统计却把
        # 整棵子树里的用例都算失败。这条判词要往子套件传，别让整轮跑成「全部通过」。
        teardown_error = inherited_teardown
        if (not teardown_error and suite_state == 'FAIL'
                and 'suite teardown failed' in suite_message.lower()):
            teardown_error = suite_message
        for test in suite.findall('test'):
            status = test.find('status')
            raw = (status.get('status') if status is not None else '') or ''
            start = _rf_stamp(status.get('starttime')) if status is not None else None
            end = _rf_stamp(status.get('endtime')) if status is not None else None
            duration = int(max(0, (end - start) * 1000)) if start and end else 0
            state = 'passed' if raw == 'PASS' else ('skipped' if raw == 'SKIP' else 'failed')

            messages = [(m.get('level'), _clean(m.text)) for m in test.iter('msg')]
            # RF 把完整判词写在 <status> 正文里：套件前置失败（用例里没有任何 FAIL 消息）、
            # 用例自己失败后接的「Also teardown failed: …」都只在这里；正文为空才退回 FAIL 消息。
            status_text = _clean(status.text) if status is not None else ''
            error = status_text[:1500] if (state == 'failed' and status_text) else ''
            if not error:
                for level, text in messages:
                    if level == 'FAIL' and text:
                        error = text[:1500]
                        break
            if teardown_error and state == 'passed':
                state = 'failed'
                error = teardown_error[:1500]

            # 用例自己 Capture Page Screenshot 的产物：msg 里有 href="xxx.png"，按文件名归属。
            shots = []
            for _level, text in messages:
                for name in re.findall(r'href="([^"]+\.(?:png|jpg|jpeg))"', text or '', re.I):
                    candidate = Path(out_dir) / name
                    if candidate.exists():
                        rel = _under(candidate, artifacts)
                        if rel and rel not in shots:
                            shots.append(rel)

            doc = test.find('doc')
            # Robot 3.x 把标签放在 <tags><tag>..</tag></tags> 里，
            # 老格式才是 <test> 下直接挂 <tag>；两种都收。
            tags = [tag.text for tag in test.findall('tags/tag') if tag.text]
            if not tags:
                tags = [tag.text for tag in test.findall('tag') if tag.text]
            rows.append({
                'id': '',
                'file': rel_file,
                'line': 0,
                'title': test.get('name') or '',
                'project': '',
                'status': state,
                'duration_ms': duration,
                'start_time': (status.get('starttime') if status is not None else '') or '',
                'error': error,
                'where': '',
                'tags': tags,
                'annotations': [],
                'doc': _clean(doc.text)[:300] if doc is not None and doc.text else '',
                'screenshots': shots,
                'artifacts': [],
                'retry': 0,
                'worker': None,
                # 跟 Playwright 一样：跑过的用例一律留步骤，不只失败的那几条
                'steps': _rf_steps(test),
                # 站点网络不通、浏览器/驱动不匹配都算环境出错，不是脚本写错了。
                'env_error': is_env_error(error),
            })
        for child in suite.findall('suite'):
            walk_suite(child, teardown_error)

    for top in root.findall('suite'):
        walk_suite(top)

    return rows, _rf_env(root)


# ---------------------------------------------------------------- 统一入口

def _framework(workspace):
    found = detect.detect(str(workspace))
    return (found or {}).get('framework')


def discover(workspace, force=False):
    """返回 {framework, cases, note}。不执行任何用例。"""
    text = str(workspace or '').strip()
    if not text:
        raise RunnerError('还没有选择工作区')
    root = Path(text).resolve()
    if not root.is_dir():
        raise RunnerError('工作区不存在：%s' % text)

    framework = _framework(root)
    key = (str(root), framework)
    now = time.time()
    if not force:
        with _CACHE_LOCK:
            hit = _CACHE.get(key)
        if hit and now - hit[0] < CACHE_TTL:
            return hit[1]

    note = None
    if framework == 'robot-selenium':
        python = _rf_python(str(root))
        if not python:
            raise RunnerError('工作区里没有 Python 环境（venv/.venv），无法枚举 Robot 用例')
        cases = _rf_cases(str(root), python)
    elif framework == 'playwright-ts':
        cases = _pw_cases(str(root))
    else:
        raise RunnerError('这个工作区既没有 .robot 用例，也没有 @playwright/test（package.json），无法执行')

    if not cases:
        note = '没有找到可执行的用例'

    # 文件级总数：Robot 用它判断「整个文件都选中了」，可以省掉 --test 参数。
    totals = {}
    for case in cases:
        totals[case['file']] = totals.get(case['file'], 0) + 1
    for case in cases:
        case['file_total'] = totals[case['file']]

    data = {'framework': framework, 'cases': cases, 'note': note,
            'root': str(root), 'discovered_at': now}
    with _CACHE_LOCK:
        _CACHE[key] = (now, data)
    return data


class RunHandle:
    """一次运行的可变状态：线程、子进程、已停止标记、实时进度。

    进度只放内存不落库：一次几百条用例，每来一行就写 sqlite 会把库锁住。
    """

    def __init__(self, run_id, debug=None):
        self.run_id = run_id
        self.proc = None
        self.stopped = False
        self.thread = None
        self.message = '准备执行'
        self.done = 0
        self.total = 0
        self.lock = threading.Lock()
        # 用户临时指定的共享缓存驱动版本（空串表示自动匹配）；不落库、不跨次保留。
        self.driver_version = ''
        # 本次实际生效的缓存驱动版本（自动命中缓存或手动指定时），删除驱动前据此拦截。
        self.resolved_cache_version = ''
        # 调试执行时挂一个 rundebug.DebugRun：它持有状态文件和闸门命令。
        self.debug = debug
        # 调试失败后 listener 会把进程停在闸门上保现场（浏览器还开着给人查）。
        # 这时候数据库里的记录必须已经是 failed，不能一直显示「执行中」；
        # 记下当时写进去的错误和时间，_persist 收尾时原样保留、不被 stopped 盖掉。
        self.debug_failed = None
        # 调试看门狗超时杀过进程：收尾时 state.json 要落成 timeout，数据库也要写清原因。
        self.timed_out = False
        self.finished = False

    def attach(self, proc):
        with self.lock:
            self.proc = proc

    def detach(self):
        with self.lock:
            self.proc = None

    def report(self, message, done, total):
        with self.lock:
            self.message = message
            self.done = done
            self.total = total

    def stop(self):
        self.stopped = True
        with self.lock:
            proc = self.proc
        _kill_tree(proc)

    def snapshot(self):
        with self.lock:
            return {'message': self.message, 'done': self.done, 'total': self.total,
                    'stopped': self.stopped}


def progress(run_id):
    with _ACTIVE_LOCK:
        handle = _ACTIVE.get(run_id)
    return handle.snapshot() if handle else None


def active_driver_versions():
    """正在被运行中的任务使用的共享缓存驱动版本集合（删除驱动前要拦一下）。"""
    with _ACTIVE_LOCK:
        handles = list(_ACTIVE.values())
    versions = set()
    for handle in handles:
        version = str(getattr(handle, 'resolved_cache_version', '') or '').strip()
        if version:
            versions.add(version)
    return versions


def debug_pid(run_id):
    """这次调试的 robot 进程号；跑完/注销后返回 0。

    调试拼接靠它认人：被测浏览器是 robot 的子孙进程，只有从这里往下找才不会
    错抓用户桌面上另外那个 Chrome。
    """
    with _ACTIVE_LOCK:
        handle = _ACTIVE.get(run_id)
    if handle is None:
        return 0
    with handle.lock:
        proc = handle.proc
    return int(proc.pid) if proc is not None and proc.poll() is None else 0


def _watch_debug(app, run_id, handle):
    """盯着调试状态文件：listener 写 failed 就把运行记录收成 failed。

    调试失败时进程会被故意留在闸门上（浏览器开着给人看现场），`_execute` 还阻塞在
    读 robot 输出上，不会走到落库那一步。不补这一手的话，界面「运行记录」里这条
    会一直显示「执行中」，哪怕浏览器早就被关了、现场已经没了。
    """
    dbg = handle.debug
    while not handle.finished:
        try:
            state = dbg.state() or {}
        except Exception:  # noqa: BLE001 - 状态文件正在写/还没写好，下一轮再看
            state = {}
        if state.get('status') == 'failed':
            error = state.get('error') or '调试执行失败'
            try:
                with app.app_context():
                    run = db.session.get(TestRun, run_id)
                    if run is not None and run.status == 'running':
                        now = datetime.utcnow()
                        duration = (int((now - run.started_at).total_seconds() * 1000)
                                    if run.started_at else 0)
                        run.status = 'failed'
                        run.error = error
                        run.finished_at = now
                        run.duration_ms = max(0, duration)
                        # 失败现场已经定了：立刻把这条结果写进报告，别等被强杀的进程
                        # 写完 output.xml（它写不完，原因见 _debug_row_from_state）。
                        row = _debug_row_from_state(state, error=error,
                                                    duration_ms=max(0, duration))
                        run.results_json = _dump_results(run.env() or {}, [row])
                        run.total = 1
                        run.passed = 0
                        run.failed = 1
                        run.skipped = 0
                        run.flaky = 0
                        db.session.commit()
                        handle.debug_failed = {'error': error, 'at': now,
                                               'duration_ms': max(0, duration),
                                               'state': state}
            except Exception:  # noqa: BLE001 - 线程里记日志，别让 sqlite 抖动打断调试
                logger.warning('同步调试失败状态到运行记录失败', exc_info=True)
            return
        time.sleep(0.4)


def debug_state(run_id):
    """调试执行的状态。跑完被注销后仍要能读——前端最后一轮轮询拿到的是终态，
    这时回一个 404 会让人以为记录丢了。"""
    dbg = rundebug.current(run_id)
    if dbg is not None:
        state = dbg.state()
        successor = rundebug.successor(run_id)
        if successor:
            state['successor_run_id'] = successor
        return state
    dbg = rundebug.DebugRun(run_id, None, {}, Path(_artifacts_root()) / run_id)
    if not (dbg.dir / 'state.json').exists():
        raise RunnerError('这次调试执行不存在或已被清理')
    state = dbg.state()
    # 兜底：进程已注销、state.json 却还停在运行/暂停态（老版本超时/异常退出留下的）。
    # 以数据库里的终态为准把文件补齐，界面就不会永远显示「运行中」。
    if state.get('status') in ('starting', 'running', 'paused', 'breakpoint'):
        try:
            run = db.session.get(TestRun, run_id)
        except Exception:  # noqa: BLE001 - 没有应用上下文/库抖动时保持原样
            try:
                db.session.rollback()
            except Exception:  # noqa: BLE001 - 没有应用上下文时 rollback 也会抛
                pass
            run = None
        if run is not None and run.status:
            if run.status == 'passed':
                mapped = 'done'
            elif run.status == 'failed':
                mapped = 'failed'
            elif run.status == 'stopped':
                mapped = 'stopped'
            elif run.status == 'error':
                mapped = 'timeout' if '执行超时' in (run.error or '') else 'error'
            else:
                mapped = ''
            if mapped:
                error = run.error or state.get('error')
                try:
                    rundebug.finalize_state(dbg.dir, mapped, error,
                                            mark_current_failed=mapped in ('timeout', 'error'))
                except Exception:  # noqa: BLE001 - 补写失败也返回映射后的终态
                    logger.warning('兜底补写调试终态失败', exc_info=True)
                state = dbg.state()
                if state.get('status') not in rundebug.TERMINAL_STATUSES:
                    state.update({'status': mapped, 'error': error, 'browser': 'closed'})
    successor = rundebug.successor(run_id)
    if successor:
        state['successor_run_id'] = successor
    return state


def debug_control(run_id, action):
    dbg = rundebug.current(run_id)
    if dbg is None:
        raise RunnerError('这次调试执行已经结束了')
    return dbg.control(action)


def debug_set_breaks(run_id, steps):
    dbg = rundebug.current(run_id)
    if dbg is None:
        raise RunnerError('这次调试执行已经结束了')
    return dbg.set_breaks(steps)


def debug_pick(run_id, action):
    """开始 / 结束在调试现场拾取元素定位。调试已结束或未运行时返回错误。"""
    dbg = rundebug.current(run_id)
    if dbg is None:
        raise RunnerError('这次调试执行已经结束了')
    return dbg.pick(action)


def debug_preview(run_id, locator=''):
    """悬停预览：把定位写进控制文件，listener 在被测页面里画红框（空 = 收框）。"""
    dbg = rundebug.current(run_id)
    if dbg is None:
        raise RunnerError('这次调试执行已经结束了')
    return dbg.preview(locator)


def start(app, workspace, selection, framework=None, debug=None, driver_version=None):
    """建立运行记录并起线程。selection 是用例 id 列表。

    `debug` 非空时进入调试执行：只跑一条用例，每一步停下来等人点「继续 / 单步」。
    传进来的是 `{'mode': 'pause'|'run'}`——用字典而不是布尔，是为了以后加断点
    之类的参数时不用再改签名。
    `driver_version` 是用户临时指定的共享缓存驱动版本（空表示自动匹配），只作用于本次运行。
    """
    root = Path(str(workspace or '')).resolve()
    data = discover(str(root))
    framework = framework or data['framework']
    known = {case['id']: case for case in data['cases']}
    picked = [case_id for case_id in (selection or []) if case_id in known]
    if not picked:
        raise RunnerError('选中的用例在当前工作区里已经找不到了，请刷新用例后重选')
    if debug is not None:
        if framework != 'robot-selenium':
            raise RunnerError('调试执行目前只支持 Robot 用例')
        if len(picked) > 1:
            # 一份 state.json 只装得下一份步骤表，两条用例的步骤会互相覆盖。
            raise RunnerError('调试执行一次只能选一条用例')
    wanted_driver = str(driver_version or '').strip()
    if wanted_driver:
        try:
            manual = chromedriver.cache_driver_path(wanted_driver)
        except RuntimeError as exc:
            raise RunnerError(str(exc))
        if not manual.is_file():
            raise RunnerError('所选驱动不存在：%s' % wanted_driver)

    replaced_debug_id = ''
    with _ACTIVE_LOCK:
        if _ACTIVE:
            occupant = next(iter(_ACTIVE.values()))
            if occupant.debug is None:
                raise RunnerError('已经有一次运行在进行中，等它结束再开始')
            replaced_debug_id = occupant.run_id
            # 上一次调试还挂在闸门上。它多半是因为前端崩了、页面被强关、或者
            # 电脑合盖——没有人会再来点「继续」了。调试是交互式的，用户重新点
            # 「调试执行」就说明上一次不要了，直接收掉比让他去翻进程表合理。
            _ACTIVE.clear()
            try:
                occupant.stop()
            except Exception:  # noqa: BLE001 - 收尸失败不该挡住新的一次
                logger.warning('清理上一次调试执行失败', exc_info=True)
        run = TestRun(workspace=str(root), framework=framework, status='running',
                      total=len(picked), selection_json=json.dumps(picked, ensure_ascii=False))
        db.session.add(run)
        db.session.commit()
        handle = RunHandle(run.id)
        handle.total = len(picked)
        handle.driver_version = wanted_driver
        try:
            picked_driver = chromedriver.resolve_driver(root, wanted_driver or None)
        except Exception:  # noqa: BLE001 - 解析失败不挡住执行，后面照常走
            picked_driver = {}
        if picked_driver.get('source') in ('cache', 'manual'):
            handle.resolved_cache_version = str(picked_driver.get('version') or '')
        _ACTIVE[run.id] = handle

    if debug is not None:
        # 放到锁外：这里要读源码、解析步骤、落两个 json，占着全局锁会拖住别的请求。
        try:
            handle.debug = rundebug.register(rundebug.DebugRun(
                run.id, root, known[picked[0]],
                Path(_artifacts_root()) / run.id,
            ).prepare(mode=debug.get('mode') or 'pause'))
            if replaced_debug_id:
                rundebug.set_successor(replaced_debug_id, run.id)
        except Exception as exc:  # noqa: BLE001 - 准备失败不能让记录停在 running
            with _ACTIVE_LOCK:
                _ACTIVE.pop(run.id, None)
            run.status = 'error'
            run.error = '调试执行准备失败：%s' % exc
            run.finished_at = datetime.utcnow()
            db.session.commit()
            raise RunnerError(str(exc))

    thread = threading.Thread(target=_execute, args=(app, run.id, handle, known),
                              name='test-run-%s' % run.id, daemon=True)
    handle.thread = thread
    thread.start()
    if debug is not None:
        threading.Thread(target=_watch_debug, args=(app, run.id, handle),
                         name='test-watch-%s' % run.id, daemon=True).start()
    return run


def stop(run_id):
    with _ACTIVE_LOCK:
        handle = _ACTIVE.get(run_id)
    if handle is None:
        return False
    handle.stop()
    if handle.debug is not None:
        # 先给状态文件落 stopped，再等执行线程把库收完：前端 stopRun 会立刻 refresh，
        # 只靠线程异步收尾的话那一轮还会读到「运行中」。failed 是终态，不会被覆盖。
        try:
            rundebug.finalize_state(handle.debug.dir, 'stopped')
        except Exception:  # noqa: BLE001 - 写状态失败由线程收尾兜底
            logger.warning('停止时补写调试状态失败', exc_info=True)
        for _ in range(20):
            if handle.finished:
                break
            time.sleep(0.05)
    return True


def reconcile_interrupted():
    """把上一次进程留下的 running 记录收尾，返回处理条数。

    运行线程活在当前进程里，进程一重启就没了，但数据库里的 running 会永远停在
    「执行中」：界面按 status 轮询，永远等不到结束；点「停止」也杀不到东西
    （`_ACTIVE` 里没有这条 handle），于是这条记录谁也关不掉。
    启动时统一标成 error 并写清原因，用户才知道「这次没有结果，重跑一次」。

    只处理确实没有线程在跑的：同一进程里被重复调用（测试、热重载）时，
    正在执行的 run 还在 `_ACTIVE` 里，必须跳过。
    """
    running = TestRun.query.filter_by(status='running').all()
    if not running:
        return 0
    now = datetime.utcnow()
    handled = 0
    for run in running:
        with _ACTIVE_LOCK:
            if run.id in _ACTIVE:
                continue
        run.status = 'error'
        run.error = run.error or '服务重启，这次运行被中断，没有结果；请重新执行'
        run.finished_at = run.finished_at or now
        # 不补 duration：进程早就不在了，按「现在 - 开始」算会显示成「跑了 26 分钟」，
        # 比留空更误导。界面看到 0 显示「—」，配合 error 文案已经说清是中断。
        handled += 1
        # 调试状态文件也要收尾：不补的话调试页轮询 state.json 会永远显示「运行中」。
        try:
            base = Path(run.artifacts_dir) if run.artifacts_dir \
                else Path(_artifacts_root()) / run.id
            rundebug.finalize_state(base / 'debug', 'error', run.error,
                                    mark_current_failed=True)
        except Exception:  # noqa: BLE001 - 单份坏文件不该挡住其它记录的收尾
            logger.warning('启动收尾调试状态失败：%s', run.id, exc_info=True)
    if handled:
        db.session.commit()
    return handled


def _finalize_debug_state(run_id, handle):
    """执行线程收尾时给 state.json 补终态。

    listener 被杀/异常退出时不会写 done，前端轮询到已注销的 state.json 就会一直
    显示「运行中」。这里按真实结局补 stopped / timeout / error / done。
    listener 已经写了终态（done / failed）时 finalize_state 会原样保留。
    """
    dbg = handle.debug
    if dbg is None:
        return
    try:
        current = dbg.phase()
    except Exception:  # noqa: BLE001 - 状态文件坏了也要往下补
        current = ''
    if current in rundebug.TERMINAL_STATUSES:
        return
    db_status = ''
    db_error = ''
    try:
        run = db.session.get(TestRun, run_id)
        if run is not None:
            db_status = run.status or ''
            db_error = run.error or ''
    except Exception:  # noqa: BLE001 - 查不到库时按 handle 上的信号判断
        try:
            db.session.rollback()
        except Exception:  # noqa: BLE001 - 没有应用上下文时 rollback 也会抛
            pass
    if handle.timed_out:
        status, error, mark = 'timeout', _debug_timeout_message(), True
    elif handle.debug_failed:
        status = 'failed'
        error = handle.debug_failed.get('error') or db_error or '调试执行失败'
        mark = False
    elif handle.stopped or db_status == 'stopped':
        status, error, mark = 'stopped', None, False
    elif db_status == 'passed':
        status, error, mark = 'done', None, False
    elif db_status == 'failed':
        status, error, mark = 'failed', db_error or None, False
    elif db_status == 'error':
        if '执行超时' in (db_error or ''):
            status, error, mark = 'timeout', db_error, True
        else:
            status = 'error'
            error = db_error if db_error and '没有执行到任何用例' not in db_error \
                else '调试进程意外退出，没有收到结束状态'
            mark = True
    else:
        status, error, mark = 'error', '调试进程意外退出，没有收到结束状态', True
    try:
        rundebug.finalize_state(dbg.dir, status, error, mark_current_failed=mark)
    except Exception:  # noqa: BLE001 - 收尾写状态失败不能拖垮线程清理
        logger.warning('补写调试终态失败', exc_info=True)


def _execute(app, run_id, handle, cases):
    with app.app_context():
        run = db.session.get(TestRun, run_id)
        if run is None:
            return
        artifacts = Path(_artifacts_root()) / run_id
        artifacts.mkdir(parents=True, exist_ok=True)
        run.artifacts_dir = str(artifacts)
        db.session.commit()

        started = time.time()
        try:
            selected = [cases[case_id] for case_id in run.selection() if case_id in cases]
            if run.framework == 'robot-selenium':
                rows, env = _rf_run(Path(run.workspace), handle, selected, artifacts,
                                    handle.report, debug=handle.debug)
                rows = _label(rows, selected, by_name=True)
            else:
                rows, env = _pw_run(Path(run.workspace), handle, selected, artifacts, handle.report)
                rows = _label(rows, selected, by_name=False)
            _persist(run, rows, started, handle, env)
        except RunnerError as exc:
            if handle.debug_failed:
                _keep_debug_failed(run, handle.debug_failed)
            else:
                run.status = 'stopped' if handle.stopped else 'error'
                run.error = str(exc)
                run.finished_at = datetime.utcnow()
                run.duration_ms = int((time.time() - started) * 1000)
            db.session.commit()
        except Exception as exc:  # noqa: BLE001 - 线程里不能把异常吞掉，要落到记录上
            db.session.rollback()
            run.status = 'error'
            run.error = '执行器内部错误：%s' % exc
            run.finished_at = datetime.utcnow()
            db.session.commit()
        finally:
            if handle.debug is not None:
                # 先补 state.json 终态，再注销 registry：前端下一轮轮询从 state.json
                # 重建时拿到的必须是 stopped / timeout / error，不能是 running。
                _finalize_debug_state(run_id, handle)
            handle.finished = True
            with _ACTIVE_LOCK:
                _ACTIVE.pop(run_id, None)
            if handle.debug is not None:
                # 把还挂在闸门上的 listener 放掉，再注销：否则子进程收不干净，
                # 下一次调试执行会看到上一次残留的 control.json。
                handle.debug.release()
                rundebug.drop(run_id)
            _prune()


def _dump_results(env, rows):
    return json.dumps({'env': env, 'rows': rows}, ensure_ascii=False)


def _trim_steps(rows):
    """把通过用例的步骤清掉，只留失败的。返回清掉了多少条。

    只在结果超过 RESULTS_BUDGET 时兜底调用：正常选几十条跑远到不了这个量级。
    """
    dropped = 0
    for row in rows:
        if row.get('steps') and row['status'] not in FAILED_STATUSES:
            row['steps'] = []
            dropped += 1
    return dropped


_DEBUG_STAGE_NAMES = {
    'suite_setup': '套件前置',
    'test_setup': '用例前置',
    'suite_teardown': '套件后置',
    'test_teardown': '用例后置',
}


def _debug_row_from_state(state, error=None, duration_ms=None):
    """把调试现场（state.json）拼成一条 failed 的结果行。

    调试失败后进程挂在闸门上保现场，用户结束时是 taskkill /F：Robot 来不及把
    output.xml 写完（实测文件断在一条 msg 中间，连 <test> 都没有），`_rf_collect`
    解析失败只能返回空行——报告就成了「有失败，但通过/失败/跳过全是 0」。
    现场状态里步骤、失败步骤和报错原文都在，用它补出这条结果。
    """
    if not isinstance(state, dict):
        state = {}
    text = str(error or state.get('error') or '调试执行失败')
    file = str(state.get('file') or '')
    title = str(state.get('test') or '')
    steps = []
    failed = False
    where = ''
    for item in state.get('steps') or []:
        if not isinstance(item, dict):
            continue
        raw = str(item.get('status') or '').strip().lower()
        if raw in ('ok', 'pass', 'passed'):
            status = 'passed'
        elif raw in ('fail', 'failed'):
            status = 'failed'
            failed = True
            if not where and item.get('lineno'):
                where = '%s:%s' % (file, item.get('lineno'))
        else:
            # pending / running：还没跑到就结束了，按「跳过」展示，不冒充通过
            status = 'skipped'
        steps.append({
            'title': item.get('name') or item.get('text') or '',
            'category': '',
            'duration_ms': int(item.get('ms') or 0),
            'status': status,
            'error': str(item.get('error') or ''),
            'depth': 0,
        })
    stage = str(state.get('stage') or '')
    if stage and not failed:
        # 前置/后置失败不占步骤号：补一条失败行，否则列表里全是「跳过」看不出挂在哪
        steps.insert(0, {
            'title': _DEBUG_STAGE_NAMES.get(stage, stage),
            'category': '',
            'duration_ms': 0,
            'status': 'failed',
            'error': text,
            'depth': 0,
        })
    shot = str(state.get('shot') or '')
    return {
        'id': 'rf|%s|%s' % (file, title),
        'file': file,
        'line': 0,
        'title': title,
        'project': '',
        'status': 'failed',
        'duration_ms': int(duration_ms if duration_ms is not None
                           else (state.get('elapsed_ms') or 0)),
        'start_time': '',
        'error': text,
        'where': where,
        'tags': [],
        'annotations': [],
        'doc': '',
        'screenshots': [shot] if shot else [],
        'artifacts': [],
        'retry': 0,
        'worker': None,
        'steps': steps,
        'env_error': is_env_error(text),
    }


def _debug_rows_fallback(handle):
    """output.xml 没收全（调试失败被强杀）时，从失败现场补一条结果行。"""
    pinned = handle.debug_failed
    if pinned:
        return [_debug_row_from_state(pinned.get('state'), error=pinned.get('error'),
                                      duration_ms=pinned.get('duration_ms'))]
    dbg = getattr(handle, 'debug', None)
    if dbg is None:
        return []
    try:
        live = dbg.state() or {}
    except Exception:  # noqa: BLE001 - 状态文件读不到就按没有处理
        return []
    if live.get('status') != 'failed':
        return []
    # watcher 每 0.4 秒才看一次：失败后马上被结束的，这里兜底认出来
    error = live.get('error') or '调试执行失败'
    handle.debug_failed = {'error': error, 'state': live}
    return [_debug_row_from_state(live, error=error)]


def backfill_failed_row(run):
    """老记录 / 收尾没赶上的：报告行空着但失败现场还在 → 从 state.json 补一行。

    只认「状态 failed、results 为空、产物目录里还有 debug/state.json」的；
    补完写回库，打开报告页时计数就能对上。返回是否补过。
    """
    if run is None or run.status != 'failed' or run.results():
        return False
    root = Path(run.artifacts_dir) if run.artifacts_dir else None
    if root is None or not (root / 'debug' / 'state.json').is_file():
        return False
    try:
        state = rundebug.DebugRun(run.id, None, {}, root).state() or {}
    except Exception:  # noqa: BLE001 - 读不到现场就当没有，别把报告页拖垮
        return False
    if state.get('status') != 'failed':
        return False
    row = _debug_row_from_state(state, error=state.get('error') or run.error,
                                duration_ms=run.duration_ms or None)
    run.results_json = _dump_results(run.env() or {}, [row])
    run.total = 1
    run.passed = 0
    run.failed = 1
    run.skipped = 0
    run.flaky = 0
    db.session.commit()
    return True


def _keep_debug_failed(run, pinned):
    """沿用调试失败那一刻记下的结果（状态、错误原文、耗时）。"""
    run.status = 'failed'
    run.error = pinned.get('error') or run.error or '调试执行失败'
    if pinned.get('at') is not None:
        run.finished_at = pinned['at']
    if pinned.get('duration_ms') is not None:
        run.duration_ms = pinned['duration_ms']


def _persist(run, rows, started, handle, env=None):
    # results_json 从「一个数组」扩成 {env, rows}：报告头部要展示「什么环境跑出来的」，
    # 但 test_runs 表已经是既有的，加列不会自动迁移，只能塞进这个 JSON 列。
    # 读取侧兼容旧的纯数组格式，见 TestRun.results()。
    env = dict(env or {})
    if not rows:
        # 调试失败被强杀时 output.xml 是半截的，_rf_collect 只能返回空行：
        # 用失败现场的状态补一条 failed 结果，别让报告变成「有失败但 0/0/0/0」。
        rows = _debug_rows_fallback(handle)
    text = _dump_results(env, rows)
    if len(text.encode('utf-8')) > RESULTS_BUDGET:
        env['steps_trimmed'] = _trim_steps(rows)
        text = _dump_results(env, rows)
    run.results_json = text
    run.total = len(rows)
    run.passed = sum(1 for row in rows if row['status'] == 'passed')
    run.failed = sum(1 for row in rows if row['status'] in FAILED_STATUSES)
    run.skipped = sum(1 for row in rows if row['status'] == 'skipped')
    # 重试过才通过的才算 flaky。Playwright 的 status 永远不会有 'flaky' 这个值，
    # 之前按 status 数，所以这一栏一直是 0。
    run.flaky = sum(1 for row in rows if row['status'] == 'passed' and row.get('retry'))
    run.duration_ms = int((time.time() - started) * 1000)
    run.finished_at = datetime.utcnow()
    if handle.debug_failed:
        # 失败时已经落过一次库（那一刻执行其实就结束了，后面只是挂着浏览器看现场）。
        # 收尾再按 rows / stopped 写会把 failed 覆盖成「没有执行到用例」或「已停止」。
        _keep_debug_failed(run, handle.debug_failed)
    elif handle.stopped:
        run.status = 'stopped'
    elif handle.timed_out and not rows:
        # 超时杀进程后 Robot 没写完 output.xml，不能报成「没有执行到任何用例」。
        run.status = 'error'
        run.error = _debug_timeout_message()
    elif not rows:
        run.status = 'error'
        if handle.debug is not None:
            run.error = run.error or '调试进程意外退出，没有收到结束状态'
        else:
            run.error = run.error or '没有执行到任何用例'
    elif run.failed:
        run.status = 'failed'
    else:
        run.status = 'passed'
    db.session.commit()


def _label(rows, selected, by_name=False):
    """把报告里的条目对回用例列表里的那条。

    Playwright 报告的 file 是相对 rootDir 的，跟列表里相对工作区的路径不是一套，
    所以优先用「run_path + 行号 + 标题 + project」精确匹配，退回「文件名 + 标题」。
    Robot 的 output.xml 没有文件归属，只能按名字对。
    """
    if by_name:
        buckets = {}
        for case in selected:
            buckets.setdefault(case['title'], []).append(case)
        for row in rows:
            bucket = buckets.get(row['title']) or []
            hit = bucket.pop(0) if bucket else None
            if hit:
                row['id'] = hit['id']
                row['file'] = hit['file']
                row['project'] = hit['project']
            else:
                row['id'] = 'rf|%s|%s' % (row['file'], row['title'])
        return rows

    exact = {(case['run_path'], case['line'], case['title'], case['project']): case
             for case in selected}
    loose = {}
    for case in selected:
        loose.setdefault((Path(case['file']).name, case['title'], case['project']), []).append(case)

    for row in rows:
        hit = exact.get((row['file'], row['line'], row['title'], row['project']))
        if hit is None:
            bucket = loose.get((Path(row['file']).name, row['title'], row['project'])) or []
            hit = bucket.pop(0) if bucket else None
        if hit:
            row['id'] = hit['id']
            row['file'] = hit['file']
    return rows


# ---------------------------------------------------------------- 产物

def _artifacts_root():
    from flask import current_app
    try:
        configured = current_app.config.get('TEST_RUN_FOLDER')
    except RuntimeError:
        configured = None
    root = Path(configured) if configured else (Path(__file__).resolve().parents[4] / 'storage' / 'test-runs')
    root.mkdir(parents=True, exist_ok=True)
    return root


def _source_target(workspace, rel, suffixes=SOURCE_SUFFIXES, verb='查看'):
    """把前端传来的相对路径解析成工作区里的真文件，顺带挡住越界。

    读和写共用这一套：写如果比读宽松，等于绕过读那侧的校验直接改文件。
    校验顺序固定——先挡绝对路径和 `..`，再 resolve 后确认仍在工作区内
    （软链接指到外面也算越界），最后才看后缀。
    """
    root = Path(workspace).resolve()
    text = _posix(rel).strip()
    if not text:
        raise RunnerError('没有指定文件')
    if len(text) > 400:
        raise RunnerError('文件路径太长')
    relative = Path(text)
    if relative.is_absolute() or '..' in relative.parts or relative.drive:
        raise RunnerError('非法的文件路径')
    try:
        target = (root / relative).resolve()
    except OSError:
        raise RunnerNotFound('文件不存在或已经被移动：%s' % text)
    if target == root or root not in target.parents:
        raise RunnerError('文件不在工作区内')
    suffix = target.suffix.lower()
    if suffix not in suffixes:
        raise RunnerError('这类文件不能在这里%s' % verb)
    return root, text, relative, target, suffix


def _decode_source(raw):
    """按 BOM → utf-8 → gbk 依次试，返回 (内容, 实际编码)。

    项目里的 .robot 不全是 AutoCase 生成的：老脚本还有 GBK 的。直接用 utf-8 + replace
    会得到一屏问号。写回时沿用这里判出来的编码，才不会把一份 GBK 文件改成半边乱码。

    只有**真的有 BOM**才算 utf-8-sig：utf-8-sig 解码器对没有 BOM 的字节也照样成功，
    如果无条件先试它，每份普通 UTF-8 文件都会被判成「带 BOM」，写回时凭空多出三个字节。
    """
    if raw.startswith(b'\xef\xbb\xbf'):
        try:
            return raw.decode('utf-8-sig'), 'utf-8-sig'
        except UnicodeDecodeError:
            pass
    for candidate in ('utf-8', 'gbk'):
        try:
            return raw.decode(candidate), candidate
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', errors='replace'), 'utf-8(replace)'


def source_of(workspace, rel):
    """读工作区里一个脚本的源码，给执行页右侧的代码视图用。

    只读，不落库、不缓存（文件随时可能被重新生成，缓存交给前端按 mtime 判断）。
    路径来自前端，校验都在 `_source_target` 里。
    """
    root, text, relative, target, suffix = _source_target(workspace, rel)
    if not target.is_file():
        raise RunnerNotFound('文件不存在或已经被移动：%s' % text)
    try:
        stat = target.stat()
    except OSError:
        raise RunnerNotFound('文件读不到：%s' % text)

    # 超过上限只读前 1MB：这里的目的是「看代码」，不是下载文件。
    # 截断时按字节切，可能切断一个多字节字符，下面的 errors='replace' 兜住。
    truncated = stat.st_size > SOURCE_LIMIT
    try:
        with target.open('rb') as handle:
            raw = handle.read(SOURCE_LIMIT if truncated else -1)
    except OSError:
        raise RunnerNotFound('文件读不到：%s' % text)

    content, encoding = _decode_source(raw)

    # 目标项目里的脚本是 CRLF 写的。不统一换行，行号列会多出一个 '\r'，
    # 前端按 '\n' 切行时每行末尾带不可见字符，复制出去也会带上。
    content = content.replace('\r\n', '\n').replace('\r', '\n')

    lines = content.split('\n') if content else []
    if content.endswith('\n'):
        # 末尾换行不是一「行」，不然行号会比代码多一个。
        # content 也要一起改：只 pop 行号列表的话，前端渲染会多出一个空行，
        # 行号列和代码就错开了。
        lines.pop()
        content = '\n'.join(lines)
    if len(lines) > SOURCE_MAX_LINES:
        lines = lines[:SOURCE_MAX_LINES]
        content = '\n'.join(lines)
        truncated = True

    parent = _posix(relative.parent)
    return {
        'path': text,
        'name': target.name,
        'dir': '' if parent == '.' else parent,
        'language': SOURCE_LANGUAGES.get(suffix, 'plaintext'),
        'content': content,
        'lines': len(lines),
        'size': stat.st_size,
        'mtime': stat.st_mtime,
        'truncated': truncated,
        'encoding': encoding,
        # 有没有可回退的历史，决定界面上「恢复上一版」要不要出现。
        'backups': [_backup_row(row) for row in _backups_for(root, relative, target)],
    }


def _backup_dir(root, relative):
    """备份跟着原文件的目录结构走，出问题时能一眼看出是哪份脚本的哪一版。

    放在 .autocase 下而不是脚本旁边：用户目录里不该被平台塞一堆 .bak。
    """
    return root / BACKUP_DIR / relative.parent


def _backups_for(root, relative, target):
    """这个文件的历史版本，新的在前。"""
    folder = _backup_dir(root, relative)
    if not folder.is_dir():
        return []
    rows = []
    for item in folder.glob('%s.*.bak' % target.name):
        try:
            stat = item.stat()
        except OSError:
            continue
        rows.append({'path': item, 'name': item.name,
                     'mtime': stat.st_mtime, 'size': stat.st_size})
    rows.sort(key=lambda row: row['name'], reverse=True)
    return rows


def _backup_row(row):
    return {'name': row['name'], 'mtime': row['mtime'], 'size': row['size']}


def _write_backup(root, relative, target, raw):
    """保存前留一份原样字节。返回相对工作区的路径，失败返回空串。

    备份失败不阻断保存：调试时最常见的诉求就是「先让我改上」，留不下历史是可惜，
    但比把人挡在门外强。日志里会留痕。
    """
    folder = _backup_dir(root, relative)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        path = folder / ('%s.%s.bak' % (target.name, stamp))
        path.write_bytes(raw)
    except OSError:
        logger.warning('保存源码前备份失败：%s', target, exc_info=True)
        return ''
    for row in _backups_for(root, relative, target)[BACKUP_KEEP:]:
        try:
            row['path'].unlink()
        except OSError:
            pass
    try:
        return _posix(path.relative_to(root))
    except ValueError:
        return ''


_LIB_IMPORT_ERROR_RE = re.compile(
    r"Importing test library ['\"]([^'\"]+)['\"] failed", re.IGNORECASE)


def _split_library_errors(message):
    """把 dryrun 的错误摘要分成「库加载失败（库名集合）」和「其余错误条目」。

    库加载失败是运行环境缺库，不是脚本语法错误：原文件里本来就有的这类错误
    不该挡住对同一文件其它行的修改（例如 AI 改法去掉吞错的 Run Keyword And Ignore Error）。
    """
    names = set()
    rest = []
    for part in [item.strip() for item in str(message or '').split(' / ') if item.strip()]:
        match = _LIB_IMPORT_ERROR_RE.search(part)
        if match:
            names.add(match.group(1).strip().lower())
        else:
            rest.append(part)
    return names, rest


def _rf_dryrun(root, path):
    """用项目自己的解释器把一份脚本解析一遍，不执行任何关键字。

    返回 (通过?, 错误摘要, 耗时秒)。用 `_rf_python` + `_env_for` 和真跑完全一致：
    换一个解释器去校验，校验过的和跑起来的不是同一个环境，等于没校验。

    `.resource` 不能直接交给 robot——它会报 `Unsupported file format 'resource'`。
    在它旁边放一个只引用它的临时 `.robot` 包装再 dryrun。引用必须写相对文件名：
    Robot 会把反斜杠当转义符，Windows 绝对路径传进去会被吃掉分隔符。
    包装里的用例永远 PASS，资源文件自身的解析错误只以 `[ ERROR ]` 打在输出里、
    退出码仍是 0，所以资源文件要额外看输出里有没有 `[ ERROR ]`。
    """
    python = _rf_python(root)
    if not python:
        return True, '（项目没有可用的 Python，本次未校验）', 0.0
    out_dir = tempfile.mkdtemp(prefix='ac-dryrun-')
    started = time.time()
    source = Path(str(path))
    wrapper = None
    try:
        target = source
        if source.suffix.lower() == '.resource':
            # source 是 save_source 建的校验副本（名字里已经带 PROBE_MARK），
            # 包装再用它当 stem 会变成 `x.__acprobe__.__acprobe__.robot`；剥掉再拼。
            base = source.stem
            if PROBE_MARK in base:
                base = base.split(PROBE_MARK)[0].rstrip('._') or 'check'
            wrapper = source.with_name(base + PROBE_MARK + '.robot')
            wrapper.write_text(
                '*** Settings ***\nResource    %s\n\n*** Test Cases ***\n'
                'AutoCase Syntax Check\n    Log    ok\n' % source.name,
                encoding='utf-8')
            target = wrapper
        result = subprocess.run(
            [python, '-m', 'robot', '--dryrun', '--outputdir', out_dir,
             '--output', 'output.xml', '--log', 'NONE', '--report', 'NONE', str(target)],
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            cwd=str(root), env=_env_for(root), timeout=120)
    except subprocess.TimeoutExpired:
        return False, '语法校验超时（120 秒），文件没有改动', time.time() - started
    except OSError as exc:
        return True, '（校验没能启动：%s，已跳过）' % exc, time.time() - started
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)
        if wrapper is not None:
            try:
                wrapper.unlink()
            except OSError:
                pass
    elapsed = time.time() - started
    combined = (result.stdout or '') + (result.stderr or '')
    # 落到 PATH 上的 python 未必装了 robot（Playwright 项目就是这样）。那不是脚本写错了，
    # 真报「校验没通过」会把人挡在门外，所以只提示、不拦。
    if 'No module named' in combined and 'robot' in combined:
        return True, '（这个环境里没有 robot，本次未校验）', elapsed
    if result.returncode == 0:
        if wrapper is not None and '[ ERROR ]' in combined:
            return False, _dryrun_message(result.stdout or '', result.stderr or ''), elapsed
        return True, '', elapsed
    return False, _dryrun_message(result.stdout or '', result.stderr or ''), elapsed


def _numbered_failures(lines):
    """收 `Several failures occurred:` 后面的编号条目。

    每条通常是两行：`1) No keyword with name 'Press Keys' found. Did you mean:` +
    缩进的建议 `SeleniumLibrary.Press Key`。只拿第一行会把建议丢掉，
    而建议才是用户要照抄的东西。
    """
    out = []
    for index, line in enumerate(lines):
        text = line.strip()
        match = re.match(r'^\d+\)\s+(.*)$', text)
        if not match:
            continue
        item = match.group(1).strip()
        for nxt in lines[index + 1:]:
            guess = nxt.strip()
            if not guess or re.match(r'^\d+\)\s', guess) or guess.startswith('-'):
                break
            item = '%s（%s）' % (item, guess)
            break
        out.append(item)
    return out


def _dryrun_message(stdout, stderr):
    """从 robot 的输出里挑出真正有用的那几行。

    整段控制台有横幅、用例统计，几百字里只有一两行是错因；原样返回会撑爆提示框。
    dryrun 的失败原因有四种写法，都要认：
      - `[ ERROR ] Error in file '...': ...`（解析期）
      - `Several failures occurred:` + `1) No keyword with name ...`（关键字解析期，
        多条错误并列时只会给出这一句，真正的原因在编号清单里）
      - `用例名 | FAIL |` 的下一行 `No keyword with name '...' found.`（单条）
      - 什么都没有，只剩统计（此时退回最后几行，总比空着强）
    """
    lines = (stdout + '\n' + stderr).splitlines()
    errors = []
    for line in lines:
        text = line.strip()
        if '[ ERROR ]' in text:
            errors.append(text.replace('[ ERROR ]', '').strip())
    if errors:
        return ' / '.join(errors[:3])[:400]

    # 编号清单优先于 FAIL 行：FAIL 行后面那句「Several failures occurred:」不含任何
    # 有效信息，用户看完仍然不知道哪一行、哪个关键字不对。
    numbered = _numbered_failures(lines)
    if numbered:
        counts = {}
        for item in numbered:
            counts[item] = counts.get(item, 0) + 1
        picked = [item + ('（共 %d 处）' % count if count > 1 else '')
                  for item, count in counts.items()]
        return ' / '.join(picked[:3])[:400]

    picked = []
    for index, line in enumerate(lines):
        text = line.strip()
        if not text:
            continue
        # 失败用例那一行的下一行才是原因。取到分隔线或统计行为止。
        if text.endswith('| FAIL |') and not re.match(r'^\d+\s', text):
            for nxt in lines[index + 1:]:
                reason = nxt.strip()
                if not reason or reason.startswith('-') or reason.startswith('='):
                    break
                if re.match(r'^\d+\s+(critical\s+)?test', reason):
                    break
                picked.append(reason)
                break
    if not picked:
        tail = [line.strip() for line in lines
                if line.strip() and not line.strip().startswith('=')]
        picked = tail[-2:]
    message = ' / '.join(picked[:3])
    return message[:400] or 'robot 解析失败，未给出原因'


def save_source(workspace, rel, text, expect_mtime=None, validate=True, suffixes=WRITE_SUFFIXES):
    """把调试页改过的内容写回工作区里的脚本。

    顺序是刻意的：**先校验、后落盘**。校验写的是同目录的临时副本，robot 解析它时
    资源引用仍然相对同一层目录，所以校验结论和真跑一致；不通过就删掉副本，
    磁盘上的文件一个字节都没动过。

    suffixes 是允许写的后缀白名单：默认只有 .robot/.resource；AI 改法执行通道
    额外允许 .py（变量文件），校验退化为内存里的 compile()，不执行代码。
    """
    root, text_path, relative, target, suffix = _source_target(
        workspace, rel, suffixes, '修改')
    if not target.is_file():
        raise RunnerNotFound('文件不存在或已经被移动：%s' % text_path)
    try:
        raw = target.read_bytes()
        stat = target.stat()
    except OSError:
        raise RunnerNotFound('文件读不到：%s' % text_path)

    # 乐观锁：前端带的是它读到那一刻的 mtime。中间被重新生成过一次就冲突，
    # 否则会拿一份旧内容盖掉刚生成的新脚本。
    if expect_mtime is not None:
        try:
            same = abs(float(expect_mtime) - stat.st_mtime) < 0.001
        except (TypeError, ValueError):
            same = False
        if not same:
            raise RunnerConflict('这个文件刚被别处改过（可能是重新生成），刷新看过再保存')

    body = str(text if text is not None else '')
    if len(body.encode('utf-8', errors='replace')) > SOURCE_WRITE_LIMIT:
        raise RunnerError('内容超过 2MB，这个页面不适合改这么大的文件')
    body = body.replace('\r\n', '\n').replace('\r', '\n')

    # 读那侧抹掉了末尾换行，写回时按原文件补回来。否则每存一次都会多一条
    # 「\ No newline at end of file」的 diff，反而看不清改了什么。
    trailing = raw.endswith(b'\n')
    body = body.rstrip('\n')
    if body and trailing:
        body += '\n'

    _, encoding = _decode_source(raw)
    if encoding == 'utf-8-sig':
        data = b'\xef\xbb\xbf' + body.encode('utf-8')
    elif encoding == 'gbk':
        try:
            data = body.encode('gbk')
        except UnicodeEncodeError:
            raise RunnerError('这个文件原来是 GBK 编码，新内容里有它表示不了的字符')
    else:
        data = body.encode('utf-8')
    if b'\r\n' in raw:
        data = data.replace(b'\n', b'\r\n')
    if data == raw:
        return {'path': text_path, 'unchanged': True, 'lines': body.count('\n'),
                'bytes': len(raw), 'mtime': stat.st_mtime, 'backup': '',
                'checked': {'ok': True, 'ms': 0, 'note': '内容没有变化'}}

    checked = {'ok': True, 'ms': 0, 'note': ''}
    if validate and suffix == '.py':
        # Python 变量文件：只做语法检查（compile 不执行），出错同样不落盘。
        started = time.time()
        try:
            compile(body, target.name, 'exec')
        except SyntaxError as exc:
            detail = '%s（第 %s 行）' % (exc.msg, exc.lineno) if exc.lineno else str(exc)
            raise RunnerError('语法校验没通过，文件没有改动：%s' % detail)
        checked = {'ok': True, 'ms': int((time.time() - started) * 1000),
                   'note': 'Python 语法检查通过（未执行）'}
    elif validate and suffix in ('.robot', '.resource'):
        # 校验：同目录同后缀的临时副本，robot 才肯把它当脚本解析。
        probe = target.with_name('%s.%s%s' % (target.stem, PROBE_MARK, target.suffix))

        def _check(payload):
            try:
                probe.write_bytes(payload)
            except OSError as exc:
                raise RunnerError('没能在脚本目录里建校验副本：%s' % exc)
            ok, message, elapsed = _rf_dryrun(root, probe)
            # 报错原文里出现的是临时校验副本 / 包装的名字（`x.__acprobe__.resource`、
            # `x__acprobe__.robot`），换回真实文件名，用户才知道报的是哪个文件。
            message = str(message or '')
            for alias in (probe.name, '%s%s.robot' % (target.stem, PROBE_MARK),
                          '%s%s%s' % (target.stem, PROBE_MARK, target.suffix)):
                if alias != target.name:
                    message = message.replace(alias, target.name)
            return ok, message, elapsed

        try:
            ok, message, elapsed = _check(data)
            checked = {'ok': ok, 'ms': int(elapsed * 1000), 'note': message}
            if not ok:
                new_libs, other_errors = _split_library_errors(message)
                # 原文件本来就有的库加载失败（环境缺库）不是这次改坏的：只有修改后
                # 新增的库错误或任何语法错误才拦截，否则缺库会让 AI 改法永远写不进去。
                if new_libs and not other_errors:
                    base_ok, base_message, _base_elapsed = _check(raw)
                    base_libs, _base_other = _split_library_errors(base_message)
                    if not base_ok and new_libs <= base_libs:
                        checked = {'ok': True, 'ms': int(elapsed * 1000),
                                   'note': '文件原有的库加载错误（本次未新增）：%s' % message}
                        ok = True
                if not ok:
                    raise RunnerError('语法校验没通过，文件没有改动：%s' % message)
        finally:
            try:
                probe.unlink()
            except OSError:
                pass

    backup = _write_backup(root, relative, target, raw)
    tmp = target.with_name(target.name + '.tmp')
    try:
        with open(tmp, 'wb') as handle:
            handle.write(data)
        os.replace(str(tmp), str(target))
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass

    try:
        new_stat = target.stat()
    except OSError:
        raise RunnerError('写完了但读不到文件状态：%s' % text_path)
    return {
        'path': text_path,
        'unchanged': False,
        'lines': body.count('\n') + (0 if body.endswith('\n') else 1),
        'bytes': len(data),
        'mtime': new_stat.st_mtime,
        'backup': backup,
        'encoding': encoding,
        'checked': checked,
    }


def restore_source(workspace, rel, name=None, suffixes=WRITE_SUFFIXES):
    """把上一次保存前的版本放回去。不传 name 就取最近的一份。"""
    root, text_path, relative, target, suffix = _source_target(
        workspace, rel, suffixes, '修改')
    rows = _backups_for(root, relative, target)
    if not rows:
        raise RunnerError('这个文件还没有备份，没有可恢复的版本')
    pick = rows[0]
    if name:
        pick = next((row for row in rows if row['name'] == name), None)
        if pick is None:
            raise RunnerError('找不到这份备份：%s' % name)
    try:
        data = pick['path'].read_bytes()
    except OSError:
        raise RunnerNotFound('备份读不到：%s' % pick['name'])
    tmp = target.with_name(target.name + '.tmp')
    try:
        with open(tmp, 'wb') as handle:
            handle.write(data)
        os.replace(str(tmp), str(target))
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    try:
        stat = target.stat()
    except OSError:
        stat = None
    return {'path': text_path, 'restored': pick['name'],
            'mtime': stat.st_mtime if stat else None}


# AI 改法执行通道额外允许改的文件类型：变量文件（.py/.yaml）也算。
PATCH_SUFFIXES = WRITE_SUFFIXES + ('.py', '.yaml', '.yml')
# 动作型改法（copy_file / install_library）的执行上限与超时。
COPY_MAX_FILES = 200
COPY_MAX_BYTES = 20 * 1024 * 1024
PIP_TIMEOUT = 180
PIP_OUTPUT_CHARS = 4000


def _debug_folder(run_id):
    return Path(_artifacts_root()) / str(run_id or '') / 'debug'


def _norm_text_line(text):
    return str(text or '').replace('\r\n', '\n').replace('\r', '\n').rstrip()


def apply_patch(workspace, patch, expect_mtime=None):
    """把一条 AI 改法（patch）应用到工作区文件，返回 save_source 的结果。

    edits 按行号从大到小应用，避免前面的替换把后面的行号顶偏；
    每一条都先核对 before/anchor 原文——不一致说明文件已经变了，抛 RunnerConflict。
    """
    from app.services.recording import debug_analysis

    patch = debug_analysis._clean_patch(patch) if hasattr(debug_analysis, '_clean_patch') else patch
    if not isinstance(patch, dict) or not patch.get('file') or not patch.get('edits'):
        raise RunnerError('这条改法没有可执行的修改内容')
    root, text_path, relative, target, suffix = _source_target(
        workspace, patch.get('file'), PATCH_SUFFIXES, '修改')
    if not target.is_file():
        raise RunnerNotFound('文件不存在或已经被移动：%s' % text_path)
    try:
        raw = target.read_bytes()
    except OSError:
        raise RunnerNotFound('文件读不到：%s' % text_path)
    content, _encoding = _decode_source(raw)
    lines = content.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    # 末尾换行不是一「行」：和 source_of 的行号口径保持一致。
    if lines and lines[-1] == '':
        lines.pop()

    edits = sorted(patch.get('edits') or [], key=lambda item: (
        int(item.get('line') or 0),
        0 if item.get('kind') == 'insert' else 1,
        int(item.get('end_line') or item.get('line') or 0)))
    # 从后往前改：先算好每条的替换区间 [start, end) 与插入的新行，再统一拼。
    spans = []
    for edit in edits:
        kind = str(edit.get('kind') or 'replace')
        try:
            line = int(edit.get('line'))
        except (TypeError, ValueError):
            raise RunnerError('改法的行号不合法')
        if kind == 'replace':
            end_line = int(edit.get('end_line') or line)
            if line < 1 or end_line < line or end_line > len(lines):
                raise RunnerConflict('第 %s 行已不在文件里（文件只有 %d 行），请重新分析' % (line, len(lines)))
            before = _norm_text_line(edit.get('before')).split('\n')
            actual = [_norm_text_line(item) for item in lines[line - 1:end_line]]
            if [_norm_text_line(item) for item in before] != actual:
                raise RunnerConflict('文件内容和分析时不一致（第 %s 行已变化），请重新分析' % line)
            after = str(edit.get('after') or '').replace('\r\n', '\n').replace('\r', '\n')
            new_lines = after.split('\n') if after else []
            spans.append((line - 1, end_line, new_lines, line))
        elif kind == 'insert':
            if line < 0 or line > len(lines):
                raise RunnerConflict('要在第 %s 行后插入，但文件只有 %d 行，请重新分析' % (line, len(lines)))
            anchor = edit.get('anchor')
            if anchor and line > 0 and _norm_text_line(anchor) != _norm_text_line(lines[line - 1]):
                raise RunnerConflict('文件内容和分析时不一致（第 %s 行已变化），请重新分析' % line)
            after = str(edit.get('after') or '').replace('\r\n', '\n').replace('\r', '\n')
            new_lines = after.split('\n') if after else []
            spans.append((line, line, new_lines, line))
        else:
            raise RunnerError('不认识的修改方式：%s' % kind)

    # 区间不能重叠：重叠说明模型给的两处修改互相踩了。
    # replace 占 [start, end) 行；insert 在 line 行之后插（占位点 = line）。
    # 规则：同一点只允许一个 insert；insert 不能落在某个 replace 的 [start, end) 内部。
    spans.sort(key=lambda item: (item[0], item[1]))
    for index, prev in enumerate(spans):
        prev_insert = prev[0] == prev[1]
        for cur in spans[index + 1:]:
            cur_insert = cur[0] == cur[1]
            if prev_insert and cur_insert:
                if cur[0] == prev[0]:
                    raise RunnerError('这条改法在同一行后插了两次，无法执行')
                continue
            if prev_insert:
                # prev 是插入点、cur 是 replace：插入点落在 replace 区间内部才算冲突；
                # 紧贴区间起点（插在替换块前面）或终点（插在后面）都是合法的。
                if cur[0] < prev[0] < cur[1]:
                    raise RunnerError('这条改法的多处修改行区间重叠，无法执行')
                continue
            if cur_insert:
                if prev[0] < cur[0] < prev[1]:
                    raise RunnerError('这条改法的多处修改行区间重叠，无法执行')
                continue
            if cur[0] < prev[1]:
                raise RunnerError('这条改法的多处修改行区间重叠，无法执行')

    new_lines = list(lines)
    for start, end, replacement, _line in sorted(spans, key=lambda item: item[0], reverse=True):
        new_lines[start:end] = replacement
    new_text = '\n'.join(new_lines)
    return save_source(workspace, text_path, new_text, expect_mtime=expect_mtime,
                       validate=True, suffixes=PATCH_SUFFIXES)


def _load_debug_analysis(run_id):
    from app.services.recording import debug_analysis

    folder = _debug_folder(run_id)
    data = debug_analysis.read_analysis(folder)
    if not data:
        raise RunnerNotFound('这次调试还没有 AI 分析结果')
    return folder, data


def _workspace_rel(value):
    """工作区相对路径校验：返回规范 `/` 路径；越界/非法返回空串。"""
    text = str(value or '').strip().replace('\\', '/')
    if not text or text.startswith('/') or '..' in text.split('/') or len(text) > 400:
        return ''
    if re.match(r'^[A-Za-z]:', text) or '\x00' in text:
        return ''
    return text.rstrip('/')


def _inside(root, path):
    try:
        resolved = path.resolve()
    except OSError:
        return False
    return resolved != root and root in resolved.parents


def _backup_target(root, rel, target):
    """备份将被覆盖的文件/目录到 .autocase/backups/<rel>.<时间戳>.bak，返回相对路径。"""
    folder = _backup_dir(root, Path(rel))
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    dest = folder / ('%s.%s.bak' % (target.name, stamp))
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if target.is_dir():
            shutil.copytree(target, dest, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        else:
            shutil.copy2(target, dest)
    except OSError:
        logger.warning('备份目标失败：%s', target, exc_info=True)
        return ''
    return _posix(dest.relative_to(root))


def _restore_target(root, rel, target, backup_rel):
    """把 copy_file 改动的目标恢复到执行前：有备份就还原，没有就删除新建的目标。"""
    if backup_rel:
        backup = (root / backup_rel).resolve()
        if not _inside(root, backup) or not backup.exists():
            raise RunnerNotFound('备份已经不在了，无法撤销：%s' % backup_rel)
        if target.exists():
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
        target.parent.mkdir(parents=True, exist_ok=True)
        if backup.is_dir():
            shutil.copytree(backup, target)
        else:
            shutil.copy2(backup, target)
        return {'path': rel, 'restored': True}
    if target.exists():
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
    return {'path': rel, 'restored': False}


def copy_workspace_path(workspace, action):
    """执行 copy_file：把工作区内已有文件/目录复制到工作区内目标（如 libs → venv site-packages）。"""
    root = Path(workspace).resolve()
    src_rel = _workspace_rel(action.get('from'))
    dst_rel = _workspace_rel(action.get('to'))
    if not src_rel or not dst_rel:
        raise RunnerError('复制动作的源/目标路径不合法')
    src = (root / src_rel).resolve()
    dst = (root / dst_rel).resolve()
    if not _inside(root, src):
        raise RunnerError('复制源不在工作区内：%s' % src_rel)
    if not _inside(root, dst):
        raise RunnerError('复制目标不在工作区内：%s' % dst_rel)
    if src_rel in ('venv', '.venv') or src_rel.startswith(('venv/', '.venv/')):
        raise RunnerError('不能复制 venv 环境自身')
    if src == dst or src in dst.parents or dst in src.parents:
        raise RunnerError('复制源和目标不能互相包含')
    if not src.exists():
        raise RunnerNotFound('复制源不存在：%s' % src_rel)
    files = []
    if src.is_dir():
        for item in src.rglob('*'):
            if '__pycache__' in item.parts or item.suffix.lower() == '.pyc':
                continue
            if item.is_file():
                files.append(item)
        if len(files) > COPY_MAX_FILES:
            raise RunnerError('要复制的目录文件太多（%d 个，上限 %d）' % (len(files), COPY_MAX_FILES))
        total = sum(item.stat().st_size for item in files)
        if total > COPY_MAX_BYTES:
            raise RunnerError('要复制的目录太大（%.1f MB，上限 %.1f MB）' % (
                total / 1024.0 / 1024.0, COPY_MAX_BYTES / 1024.0 / 1024.0))
    backup = ''
    if dst.exists():
        backup = _backup_target(root, dst_rel, dst)
        if not backup:
            raise RunnerError('目标已存在，但备份失败，不能覆盖：%s' % dst_rel)
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            if dst.exists() and not dst.is_dir():
                dst.unlink()
            shutil.copytree(src, dst, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        else:
            if dst.exists() and dst.is_dir():
                shutil.rmtree(dst)
            shutil.copy2(src, dst)
    except OSError as exc:
        if backup:
            try:
                _restore_target(root, dst_rel, dst, backup)
            except Exception:  # noqa: BLE001
                logger.warning('复制失败后恢复备份也失败', exc_info=True)
        raise RunnerError('复制失败：%s' % exc)
    return {
        'kind': 'copy_file', 'from': src_rel, 'to': dst_rel, 'path': dst_rel,
        'mtime': dst.stat().st_mtime, 'backup': backup,
        'backup_name': Path(backup).name if backup else '',
        'files': len(files) if src.is_dir() else 1,
        'checked': {'ok': True, 'note': '已复制 %s → %s' % (src_rel, dst_rel)},
    }


def _pip_distributions(python, timeout=60):
    """pip list --format=json → {包名小写: 版本}；读不到返回 {}。"""
    try:
        proc = subprocess.run(
            [python, '-m', 'pip', 'list', '--format=json', '--disable-pip-version-check'],
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}
    text = (proc.stdout or '').strip()
    start = text.find('[')
    if start < 0:
        return {}
    try:
        rows = json.loads(text[start:])
    except ValueError:
        return {}
    out = {}
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get('name'):
            out[str(row['name']).lower()] = str(row.get('version') or '')
    return out


def install_workspace_library(workspace, action):
    """执行 install_library：用工作区自己的 venv 跑 pip install，记录新增/升级的包以便撤销。"""
    root = Path(workspace).resolve()
    python, basis = detect.find_python(workspace)
    if not python or not str(basis or '').startswith('workspace:'):
        raise RunnerError('没有找到工作区自己的虚拟环境（venv/.venv），不能把库安装到全局 Python')
    source = _workspace_rel(action.get('source'))
    name = str(action.get('name') or '').strip()
    version = str(action.get('version') or '').strip()
    if source:
        src = (root / source).resolve()
        if not _inside(root, src) or not src.exists():
            raise RunnerNotFound('本地安装源不存在或不在工作区内：%s' % source)
        spec = str(src)
        label = source
    else:
        if not re.match(r'^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?$', name):
            raise RunnerError('要安装的包名不合法：%s' % name)
        if version and not re.match(r'^[A-Za-z0-9][A-Za-z0-9._!+\-]*$', version):
            raise RunnerError('版本号不合法：%s' % version)
        spec = name + ('==' + version if version else '')
        label = spec
    before = _pip_distributions(python)
    args = [python, '-m', 'pip', 'install', '--disable-pip-version-check', '--no-input', spec]
    try:
        proc = subprocess.run(args, cwd=str(root), capture_output=True, text=True,
                              encoding='utf-8', errors='replace', timeout=PIP_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise RunnerError('pip install 超时（%d 秒）' % PIP_TIMEOUT)
    except OSError as exc:
        raise RunnerError('pip install 启动失败：%s' % exc)
    stdout = (proc.stdout or '')[-PIP_OUTPUT_CHARS:]
    stderr = (proc.stderr or '')[-PIP_OUTPUT_CHARS:]
    if proc.returncode != 0:
        tail = (stderr or stdout or '').strip().splitlines()
        raise RunnerError('pip install 失败：%s' % (' / '.join(tail[-3:])[:300] or ('退出码 %d' % proc.returncode)))
    after = _pip_distributions(python)
    new_names = [key for key in after if key not in before]
    changed = [key for key in after if key in before and after[key] != before[key]]
    installed = new_names + changed
    preexisting = any(key in before for key in installed)
    return {
        'kind': 'install_library', 'name': name, 'version': version, 'source': source,
        'label': label, 'python': python, 'python_source': basis,
        'installed': installed, 'preexisting': preexisting,
        'stdout': stdout, 'stderr': stderr,
        'path': '', 'mtime': None, 'backup': '', 'backup_name': '',
        'checked': {'ok': True, 'note': '已安装 %s' % (', '.join(installed) or label)},
    }


def _revert_copy_file(workspace, applied):
    root = Path(workspace).resolve()
    rel = _workspace_rel(applied.get('path') or applied.get('to'))
    if not rel:
        raise RunnerError('复制改法没有记录目标路径，无法撤销')
    target = (root / rel).resolve()
    if not _inside(root, target):
        raise RunnerError('复制目标不在工作区内，无法撤销')
    expect = applied.get('mtime')
    if target.exists() and not target.is_dir() and expect is not None:
        try:
            same = abs(float(expect) - target.stat().st_mtime) < 0.001
        except (TypeError, ValueError, OSError):
            same = False
        if not same:
            raise RunnerConflict('目标在执行之后又被改过，不能自动撤销；请手工恢复')
    result = _restore_target(root, rel, target, applied.get('backup') or '')
    result['mtime'] = target.stat().st_mtime if target.exists() else None
    return result


def _revert_install_library(workspace, applied):
    python = str(applied.get('python') or '')
    source = str(applied.get('python_source') or '')
    if not python or not Path(python).is_file() or not source.startswith('workspace:'):
        python, source = detect.find_python(workspace)
    if not python or not str(source or '').startswith('workspace:'):
        raise RunnerError('找不到工作区自己的虚拟环境，无法卸载库')
    if applied.get('preexisting'):
        raise RunnerConflict('这个库在安装前就存在（本次是升级/重装），不能自动卸载；请手动恢复原版本')
    installed = [str(name) for name in (applied.get('installed') or []) if str(name).strip()]
    if not installed:
        raise RunnerConflict('没有记录到本次新增的包，不能自动卸载；请手动处理')
    for name in installed:
        try:
            proc = subprocess.run(
                [python, '-m', 'pip', 'uninstall', '-y', '--disable-pip-version-check', name],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=PIP_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise RunnerError('卸载 %s 超时（%d 秒）' % (name, PIP_TIMEOUT))
        except OSError as exc:
            raise RunnerError('卸载 %s 启动失败：%s' % (name, exc))
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or '').strip().splitlines()
            raise RunnerError('卸载 %s 失败：%s' % (name, ' / '.join(tail[-3:])[:300] or proc.returncode))
    return {'uninstalled': installed, 'mtime': None}


def debug_apply_fix(run_id, index):
    """执行 AI 分析里的第 index 条改法：行级 patch / copy_file / install_library。"""
    from app.services.recording import debug_analysis

    if debug_running(run_id):
        raise RunnerConflict('这次调试正在执行，先暂停或停止再改')
    folder, data = _load_debug_analysis(run_id)
    fixes = data.get('fixes') or []
    try:
        idx = int(index)
    except (TypeError, ValueError):
        raise RunnerError('改法序号不合法')
    if idx < 0 or idx >= len(fixes):
        raise RunnerNotFound('找不到这条改法')
    fix = fixes[idx]
    if not isinstance(fix, dict) or not (fix.get('patch') or fix.get('action')):
        raise RunnerError('这条改法只是建议，没有可以自动执行的修改')
    if fix.get('applied') and not fix.get('reverted'):
        raise RunnerConflict('这条改法已经执行过了')
    state = {}
    try:
        with open(folder / 'state.json', encoding='utf-8') as fh:
            state = json.load(fh) or {}
    except (OSError, ValueError):
        pass
    workspace = state.get('workspace') or ''
    if not workspace:
        raise RunnerError('这次调试没有记录工作区路径，无法写回脚本')
    patch = fix.get('patch')
    if patch:
        allowed = set(data.get('writable_files') or [])
        patch_file = str((patch or {}).get('file') or '').replace('\\', '/')
        if not allowed or patch_file not in allowed:
            raise RunnerError('这条改法要改的文件不在本次分析的可写清单里，不能执行：%s' % patch_file)
        result = apply_patch(workspace, patch)
        applied = {
            'at': datetime.utcnow().isoformat(timespec='seconds'),
            'kind': 'patch',
            'path': result.get('path') or patch_file,
            'mtime': result.get('mtime'),
            'backup': result.get('backup') or '',
            'backup_name': Path(result.get('backup') or '').name,
            'lines': result.get('lines'),
            'checked': result.get('checked') or {},
        }
    else:
        action = debug_analysis._clean_action(fix.get('action'))
        if not action:
            raise RunnerError('这条改法的动作内容不合法，不能执行')
        if action['kind'] == 'copy_file':
            result = copy_workspace_path(workspace, action)
        elif action['kind'] == 'install_library':
            result = install_workspace_library(workspace, action)
        else:
            raise RunnerError('不支持的改法类型：%s' % action.get('kind'))
        applied = {
            'at': datetime.utcnow().isoformat(timespec='seconds'),
            'kind': action['kind'],
            'path': result.get('path') or '',
            'mtime': result.get('mtime'),
            'backup': result.get('backup') or '',
            'backup_name': result.get('backup_name') or '',
            'lines': result.get('files'),
            'checked': result.get('checked') or {},
            'action': action,
            'from': result.get('from') or '',
            'to': result.get('to') or '',
            'name': result.get('name') or '',
            'version': result.get('version') or '',
            'source': result.get('source') or '',
            'python': result.get('python') or '',
            'python_source': result.get('python_source') or '',
            'installed': result.get('installed') or [],
            'preexisting': bool(result.get('preexisting')),
            'stdout': result.get('stdout') or '',
            'stderr': result.get('stderr') or '',
        }
    fix['applied'] = applied
    fix.pop('reverted', None)
    data['fixes'] = fixes
    debug_analysis.write_analysis(folder, data)
    return {'analysis': data, 'result': result}


def debug_revert_fix(run_id, index):
    """撤销一条已经执行的 AI 改法：patch 按备份还原；copy_file 恢复/删除；install_library 卸载。"""
    from app.services.recording import debug_analysis

    if debug_running(run_id):
        raise RunnerConflict('这次调试正在执行，先暂停或停止再改')
    folder, data = _load_debug_analysis(run_id)
    fixes = data.get('fixes') or []
    try:
        idx = int(index)
    except (TypeError, ValueError):
        raise RunnerError('改法序号不合法')
    if idx < 0 or idx >= len(fixes):
        raise RunnerNotFound('找不到这条改法')
    fix = fixes[idx]
    applied = fix.get('applied') if isinstance(fix, dict) else None
    if not applied or fix.get('reverted'):
        raise RunnerError('这条改法还没有执行或已经撤销过了')
    state = {}
    try:
        with open(folder / 'state.json', encoding='utf-8') as fh:
            state = json.load(fh) or {}
    except (OSError, ValueError):
        pass
    workspace = state.get('workspace') or ''
    if not workspace:
        raise RunnerError('这次调试没有记录工作区路径，无法还原脚本')
    kind = str(applied.get('kind') or '').strip()
    if kind == 'copy_file':
        result = _revert_copy_file(workspace, applied)
    elif kind == 'install_library':
        result = _revert_install_library(workspace, applied)
    else:
        path = applied.get('path') or ''
        root, _text, _relative, target, _suffix = _source_target(
            workspace, path, PATCH_SUFFIXES, '修改')
        # 执行之后又被改过（手工编辑/重新分析覆盖）：不能盲目还原，否则会盖掉新内容。
        try:
            current = target.stat().st_mtime
        except OSError:
            raise RunnerNotFound('要还原的文件已经不在了：%s' % path)
        expect = applied.get('mtime')
        if expect is not None:
            try:
                same = abs(float(expect) - current) < 0.001
            except (TypeError, ValueError):
                same = False
            if not same:
                raise RunnerConflict('文件在执行之后又被改过，不能自动撤销；请到编辑器里手工恢复')
        name = applied.get('backup_name') or ''
        if not name:
            raise RunnerError('这条改法没有留下备份记录，无法撤销')
        result = restore_source(workspace, path, name=name, suffixes=PATCH_SUFFIXES)
    fix['reverted'] = {
        'at': datetime.utcnow().isoformat(timespec='seconds'),
        'mtime': (result or {}).get('mtime'),
    }
    data['fixes'] = fixes
    debug_analysis.write_analysis(folder, data)
    return {'analysis': data, 'result': result}


def debug_running(run_id):
    """这次调试是否还在执行。写源码前用它挡并发。

    listener 和 robot 进程活着的时候改文件没有意义：suite 早就解析进内存了，
    改完只有「重新开始」才生效；更糟的是用户会以为改了就生效。
    """
    dbg = rundebug.current(str(run_id or ''))
    if dbg is None:
        return False
    try:
        status = (dbg.state() or {}).get('status') or ''
    except Exception:  # noqa: BLE001 - 状态读不到不该挡住保存
        return False
    return status in ('starting', 'running')


def artifact_path(run, rel):
    """只允许读这次运行目录里的文件：路径参数来自前端，不能直接拼。"""
    if not run.artifacts_dir:
        raise RunnerError('这次运行没有产物目录')
    base = Path(run.artifacts_dir).resolve()
    target = (base / str(rel or '')).resolve()
    if target != base and base not in target.parents:
        raise RunnerError('非法的产物路径')
    if not target.is_file():
        raise RunnerError('产物不存在')
    return target


def _prune():
    """产物只留最近 N 次；记录本身不清，报告页还能看到结论和错误。"""
    from flask import current_app
    try:
        keep = int(current_app.config.get('TEST_RUN_KEEP', 20) or 20)
    except RuntimeError:
        keep = 20
    runs = TestRun.query.order_by(TestRun.started_at.desc()).all()
    for run in runs[keep:]:
        if not run.artifacts_dir:
            continue
        path = Path(run.artifacts_dir)
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        run.artifacts_dir = None
    db.session.commit()
