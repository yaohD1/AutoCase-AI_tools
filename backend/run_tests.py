"""并行跑录制测试（backend/test_recording_*.py）。

为什么能并行：每个测试文件本来就是「单独起一个进程也能跑」的——
HTTP 服务绑的是 port 0（系统分配）、数据库落在各自的 tempfile 临时目录、
Playwright 实例各自持有。这里只是把文件分给几个进程同时跑，
**不改任何测试代码，也不动测试里的等待和超时逻辑**。

一个测试文件始终在一个进程里完整跑完，所以文件内部那些共享 setUpClass、
同一个浏览器实例的用例，行为跟串行时完全一致。

用法（在 backend 目录下，用项目自己的 venv）：
    ../.venv/Scripts/python.exe run_tests.py          # 全量，默认 3 路
    ../.venv/Scripts/python.exe run_tests.py -j 2     # 浏览器多的时候调小
    ../.venv/Scripts/python.exe run_tests.py -k locator   # 只跑文件名含 locator 的
    ../.venv/Scripts/python.exe run_tests.py --slow   # 只跑碰浏览器/子进程的那批
    ../.venv/Scripts/python.exe run_tests.py --list   # 只看分组，不跑

并发数上限建议 4：一个 worker 可能同时开着一个 Chromium 和一个 robot 子进程，
3~4 路已经能拿到大部分收益，再往上主要是抢内存和 CPU，机器会发卡。
"""

import argparse
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOG_DIR = HERE / '.test-logs'
# 每个文件的真实耗时缓存：第一次跑完写进来，之后用来做均衡分片。
# 只影响「谁先跑、怎么分」，不影响测试本身。
TIME_CACHE = HERE / '.test-times.json'

# 认的是真正的启动动作，不是源码里出现的名字。
# （用 'robot' 当关键字会把 robot-selenium 这种字符串也算进来，分错层。）
SLOW_PATTERNS = [
    re.compile(r'^\s*(from|import)\s+playwright', re.M),
    re.compile(r'sync_playwright\('),
    re.compile(r'chromium\.launch'),
    re.compile(r'Popen\('),
    re.compile(r'ThreadingHTTPServer\(\('),
    re.compile(r"'robot'"),
]
# 没有耗时缓存时的兜底权重。慢层给个大一点的数，别全堆到一个 worker 上。
DEFAULT_FAST_SECONDS = 1.0
DEFAULT_SLOW_SECONDS = 8.0


def find_tests():
    return sorted(p.stem for p in HERE.glob('test_recording_*.py'))


def is_slow(name):
    try:
        src = (HERE / (name + '.py')).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return False
    return any(rx.search(src) for rx in SLOW_PATTERNS)


def load_times():
    try:
        return {k: float(v) for k, v in json.loads(TIME_CACHE.read_text(encoding='utf-8')).items()}
    except (OSError, ValueError):
        return {}


def save_times(times):
    try:
        TIME_CACHE.write_text(json.dumps(times, ensure_ascii=False, indent=1), encoding='utf-8')
    except OSError:
        pass


def weight_of(name, times):
    """分片用的权重：有实测耗时用实测，没有就按层给个保守值。"""
    if name in times:
        return times[name]
    return DEFAULT_SLOW_SECONDS if is_slow(name) else DEFAULT_FAST_SECONDS


def count_cases(name):
    try:
        src = (HERE / (name + '.py')).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return 0
    return len(re.findall(r'^\s+def test_', src, re.M))


# ---------------------------------------------------------------- 改动影响面
# 只用来「改完先快速看一眼有没有砸掉相关的地方」，不能替代全量：
# 它靠 import 关系推，改了函数签名或行为跨界时，推不到的地方照样会挂。

# 聚合模块：它们 import 谁，不代表「谁变了就要跑它名下所有测试」，
# 否则改任何一个底层模块都会一路放大到全量（session 被 47 个测试文件引用）。
HUB_MODULES = {'session', 'emit', 'emit_session'}


def _module_deps(path):
    """一个 .py 文件 import 了哪些 app.* 模块。"""
    import ast
    try:
        tree = ast.parse(path.read_text(encoding='utf-8', errors='replace'))
    except (OSError, SyntaxError):
        return set()
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            out.add(node.module)
            # from app.services.recording import values  →  补成具体子模块
            for alias in node.names:
                out.add(node.module + '.' + alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                out.add(alias.name)
    return {d for d in out if d.startswith('app')}


def _module_of(rel_path):
    """app/services/recording/locators.py → app.services.recording.locators"""
    parts = list(Path(rel_path).with_suffix('').parts)
    return '.'.join(parts)


def changed_modules(spec):
    """把 --changed 的入参换成一组要关心的模块名。"""
    if spec and spec != 'HEAD':
        out = set()
        for item in str(spec).replace(',', ' ').split():
            p = Path(item)
            out.add(_module_of(p.relative_to(HERE) if p.is_absolute() else p)
                    if str(p).endswith('.py') else item)
        return out

    # 没给具体值：用工作区里未提交的改动
    modules = set()
    try:
        diff = subprocess.run(['git', 'diff', '--name-only', 'HEAD'],
                              cwd=str(HERE), capture_output=True, text=True,
                              encoding='utf-8', errors='replace')
        names = [n for n in (diff.stdout or '').splitlines() if n.strip()]
        if not names:
            others = subprocess.run(['git', 'status', '--porcelain'],
                                    cwd=str(HERE), capture_output=True, text=True,
                                    encoding='utf-8', errors='replace')
            names = [line[3:].strip() for line in (others.stdout or '').splitlines()
                     if len(line) > 3]
    except Exception:                                          # noqa: BLE001
        return set()
    base = HERE.parent
    for name in names:
        path = (base / name)
        if path.suffix == '.py':
            try:
                modules.add(_module_of(path.relative_to(HERE)))
            except ValueError:
                modules.add(_module_of(path))
    return modules


def impact_tests(modules, tests):
    """改这些模块，哪些测试文件值得先跑。"""
    app_files = list((HERE / 'app').rglob('*.py'))
    reverse = {}
    for path in app_files + [HERE / (t + '.py') for t in tests]:
        if not path.exists():
            continue
        try:
            me = _module_of(path.relative_to(HERE))
        except ValueError:
            me = path.stem
        for dep in _module_deps(path):
            reverse.setdefault(dep, set()).add(me)

    picked = set()
    for raw in modules:
        # 入参可能是完整模块名、也可能只是 values / locators 这种短名，按后缀补齐。
        if raw in reverse:
            targets = [raw]
        else:
            targets = [k for k in reverse if k.endswith('.' + raw)] or [raw]
        for module in targets:
            importers = reverse.get(module, set())
            for name in importers:
                if name.startswith('test_'):
                    picked.add(name.replace('test_recording_', ''))
            for name in importers:
                if name.startswith('test_') or name.split('.')[-1] in HUB_MODULES:
                    continue
                for up in reverse.get(name, set()):
                    if up.startswith('test_'):
                        picked.add(up.replace('test_recording_', ''))
            # 文件名同名的（改 locators 也跑 *locator* 那几个）
            short = module.split('.')[-1]
            if short:
                for name in tests:
                    if short in name.replace('test_recording_', ''):
                        picked.add(name.replace('test_recording_', ''))
    return [t for t in tests if t.replace('test_recording_', '') in picked]


def run_one(name):
    """跑一个测试文件。返回 (是否通过, 耗时秒, 输出, 实际用例数)。"""
    started = time.monotonic()
    try:
        proc = subprocess.run(
            [sys.executable, '-m', 'unittest', name],
            cwd=str(HERE), capture_output=True, text=True,
            encoding='utf-8', errors='replace',
        )
        out = (proc.stdout or '') + (proc.stderr or '')
        # 用 unittest 自己报的用例数，比自己数 def test_ 准（有 skip / 子类继承）。
        hit = re.search(r'^Ran (\d+) test', out, re.M)
        return proc.returncode == 0, time.monotonic() - started, out, \
            int(hit.group(1)) if hit else 0
    except Exception as exc:                                  # noqa: BLE001
        return False, time.monotonic() - started, '启动子进程失败：%s' % exc, 0


def main():
    parser = argparse.ArgumentParser(
        description='并行跑录制测试（只调度，不改测试代码）')
    parser.add_argument('-j', '--jobs', type=int, default=3,
                        help='并发进程数，默认 3；建议不超过 4')
    parser.add_argument('-k', '--filter', default='',
                        help='只跑文件名包含这个片段的，比如 -k locator')
    parser.add_argument('--fast', action='store_true',
                        help='只跑不碰浏览器/子进程/HTTP 的文件')
    parser.add_argument('--slow', action='store_true',
                        help='只跑碰浏览器/子进程/HTTP 的文件')
    parser.add_argument('--list', action='store_true', help='只列分组，不跑')
    parser.add_argument('--changed', nargs='?', const='HEAD', default=None,
                        help='只跑和改动相关的文件：不带值就用 git 未提交的改动，'
                             '也可以直接给模块名或路径，如 --changed values'
                             '（快速反馈用，不等于全量覆盖）')
    parser.add_argument('--no-cache', action='store_true', help='不读也不写耗时缓存')
    parser.add_argument('--retry', type=int, default=1,
                        help='失败的文件在全部跑完后单进程重跑几次（默认 1）。'
                             '并行时 robot/浏览器子进程冷启动会变慢，个别带等待的用例'
                             '可能因此超时；重跑通过会单独标出来，不当作真失败。')
    args = parser.parse_args()

    files = find_tests()
    scope_note = ''
    if args.changed is not None:
        modules = changed_modules(args.changed)
        if not modules:
            scope_note = '没读到改动（工作区干净或不是 git 仓库），按全量跑'
        else:
            picked = impact_tests(modules, find_tests())
            print('改动涉及：%s' % ', '.join(sorted(modules)))
            print('推断相关测试 %d 个文件：%s' % (
                len(picked), ', '.join(p.replace('test_recording_', '') for p in picked)))
            if len(picked) > len(find_tests()) * 0.6:
                scope_note = '相关面太大，直接按全量跑更省心'
            else:
                scope_note = '这是相关子集，提交前仍要跑一次全量'
                files = [f for f in files if f in set(picked)]
                if args.filter:
                    scope_note += '（已叠加 -k 过滤）'
            print()
    if args.filter:
        files = [f for f in files if args.filter.lower() in f.lower()]
    if args.fast:
        files = [f for f in files if not is_slow(f)]
    if args.slow:
        files = [f for f in files if is_slow(f)]
    if not files:
        print('没有匹配的测试文件')
        return 1

    if args.list:
        fast = [f for f in files if not is_slow(f)]
        slow = [f for f in files if is_slow(f)]
        print('快层 %d 个（不碰浏览器/子进程）：' % len(fast))
        for f in fast:
            print('   ', f)
        print('慢层 %d 个（会开浏览器或起子进程）：' % len(slow))
        for f in slow:
            print('   ', f)
        return 0

    jobs = max(1, args.jobs)
    times = {} if args.no_cache else load_times()

    # 清掉上一轮的失败日志：留着容易让人以为这次也挂了。
    if LOG_DIR.exists():
        import shutil
        shutil.rmtree(LOG_DIR, ignore_errors=True)

    # 长的先入队，worker 空下来就取下一个：既保均衡，也避免最后被一个慢文件拖住。
    pending = sorted(files, key=lambda f: -weight_of(f, times))
    work = queue.Queue()
    for name in pending:
        work.put(name)

    results = {}
    lock = threading.Lock()
    print_lock = threading.Lock()
    started = time.monotonic()
    done_count = [0]

    def worker(idx):
        while True:
            try:
                name = work.get_nowait()
            except queue.Empty:
                return
            ok, seconds, out, cases = run_one(name)
            if not cases:
                cases = count_cases(name)
            log_path = ''
            if not ok:
                LOG_DIR.mkdir(exist_ok=True)
                log_path = LOG_DIR / (name + '.log')
                try:
                    log_path.write_text(out, encoding='utf-8')
                except OSError:
                    log_path = ''
            with lock:
                results[name] = (ok, seconds, log_path, cases)
                times[name] = round(seconds, 2)
                done_count[0] += 1
                finished = done_count[0]
            mark = '通过' if ok else '失败'
            with print_lock:
                print('[w%d] %s %-38s %6.1fs %3d 项  (%d/%d)' % (
                    idx, mark, name, seconds, cases, finished, len(files)), flush=True)
                if not ok and log_path:
                    print('      日志：%s' % log_path, flush=True)

    threads = [threading.Thread(target=worker, args=(i + 1,), daemon=True)
               for i in range(min(jobs, len(files)))]
    for t in threads:
        t.start()
    try:
        for t in threads:
            t.join()
    except KeyboardInterrupt:
        print('\n中断：已停止派发新文件（正在跑的那几个会自己结束）')
        return 130

    elapsed = time.monotonic() - started
    if not args.no_cache:
        save_times(times)

    # 并行时「起子进程」的用例会互相拖慢（同时拉起多个 python -m robot，
    # 冷启动能慢到 3~5 倍），个别内部带 20 秒等待的用例可能因此超时。
    # 所以失败的文件不直接判死：单进程再跑一次，真失败才报。
    flaky = []
    first_failed = [n for n, (ok, _, _, _) in results.items() if not ok]
    for attempt in range(max(0, args.retry)):
        if not first_failed:
            break
        still_bad = []
        for pos, name in enumerate(sorted(first_failed), 1):
            print()
            print('[重跑 %d/%d] %s' % (pos, len(first_failed), name), flush=True)
            ok, seconds, out, cases = run_one(name)
            if not cases:
                cases = count_cases(name)
            old = results[name]
            if ok:
                flaky.append(name)
                results[name] = (True, seconds, '', old[3] or cases)
                print('[重跑 %d/%d] 通过 —— 前面那次是并发带来的抖动' % (pos, len(first_failed)),
                      flush=True)
            else:
                LOG_DIR.mkdir(exist_ok=True)
                log_path = LOG_DIR / (name + '.log')
                try:
                    log_path.write_text(out, encoding='utf-8')
                except OSError:
                    log_path = ''
                results[name] = (False, old[1], log_path, old[3] or cases)
                print('[重跑 %d/%d] 仍然失败' % (pos, len(first_failed)), flush=True)
                still_bad.append(name)
        first_failed = still_bad

    total_cases = sum(item[3] for item in results.values())
    failed = [n for n, (ok, _, _, _) in results.items() if not ok]
    passed = len(results) - len(failed)
    serial = sum(item[1] for item in results.values())

    print()
    print('=' * 72)
    if failed:
        print('结果：%d 个文件通过，%d 个失败（共 %d 项测试）' % (passed, len(failed), total_cases))
        print('用时：%.1fs（%d 路并行）' % (elapsed, jobs))
        print()
        print('失败的文件：')
        for name in sorted(failed):
            print('  %-40s %s' % (name, results[name][2] or '（输出已丢失）'))
        print()
        print('看某个文件的完整输出：')
        print('  %s -m unittest %s' % (sys.executable, sorted(failed)[0]))
    else:
        print('结果：%d 个文件全部通过（共 %d 项测试）' % (passed, total_cases))
        print('用时：%.1fs（%d 路并行）' % (elapsed, jobs))
        if serial and elapsed:
            print('各文件耗时相加 %.1fs，并行省下 %.1fs（%.1fx）'
                  % (serial, serial - elapsed, serial / elapsed if elapsed else 0))
    if flaky:
        print()
        print('注意：这 %d 个文件首次失败、单独重跑通过，属于并发抖动（多半是内部等待被拖长）：'
              % len(flaky))
        for name in sorted(flaky):
            print('  ', name)
        print('  下次跑可以用更小的 -j 避开它们。')
    if scope_note:
        print()
        print('提示：%s' % scope_note)
    print('=' * 72)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
