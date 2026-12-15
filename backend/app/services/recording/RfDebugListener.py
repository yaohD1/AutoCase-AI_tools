"""Robot 调试执行的子进程侧闸门。

**文件名必须是 RfDebugListener.py，且和下面的类名完全一致。** robot 加载
`--listener xxx.py` 时按文件名去找模块里的同名属性，对不上就退回整个模块，
然后报一句「Listener 没有 ROBOT_LISTENER_API_VERSION」——那个报错和真正的原因
毫无关系，所以这个文件不能改回 snake_case。

这个文件**必须自包含**：它以 `--listener` 的形式被 robot 子进程加载，跑在目标项目
自己的 Python 环境里（比如 Python 3.9 + Robot 3.1.2），不能 import 本项目的任何模块。

它做四件事：

1. 只把**顶层步骤**算作一步。Robot 的 listener 会把自定义关键字内部的调用也报上来，
   不按深度过滤的话，`登录网管` 一步会膨胀成十几步，对不上源码。
2. 每一步执行前在这里阻塞，等父进程写的 `control.json`。这就是「暂停 / 单步 / 继续」。
3. 顺便把**调用栈**上报出去（只用于显示，不影响闸门）：父进程据此把
   `*** Keywords ***` 里的当前行高亮出来，「这一步里面跑到哪一行」才看得见。
4. 步骤失败时同样阻塞，且**不返回**——用例没结束，`Suite Teardown    Close Browser`
   就不会执行，浏览器窗口留着给人查现场。这是这个功能最主要的价值。

为什么用文件而不是 HTTP：Flask 那个进程正在等 robot 结束，listener 又反过来请求它，
一旦哪边单线程就是死锁。文件是单向的，没有这种耦合，代价只是 60ms 的轮询延迟。

Robot 3.1.2 的 listener v2 **拿不到行号**（attrs 里只有 kwname/libname/args/doc/status…，
`lineno` 和 `source` 是 3.2 之后才有的）。所以这里只上报「第几步」，行号由父进程
预先解析源码、按顺序对齐得出。
"""
import json
import os
import time

STATE_FILE = 'state.json'
CONTROL_FILE = 'control.json'
# 60ms 足够跟上人手点击，又不至于把 CPU 烧起来（一次调试通常几十步）。
POLL_SECONDS = 0.06
# 单步之间不应该有可见的停顿：用户点「单步」就是要「走一步然后停」。
MAX_WAIT_SECONDS = 3600
# 这些报错说明浏览器窗口已经没了（用户手关、崩溃、休眠断开）：现场什么都不剩，
# 再在闸门上等「继续」只会让 robot 进程和运行记录一起僵在「执行中」。
BROWSER_GONE_MARKS = (
    'invalid session id',
    'session deleted as the browser has closed',
    'no such window',
    'browser has closed',
    'not connected to devtools',
    'chrome not reachable',
    'target page, context or browser has been closed',
    'disconnected: not connected',
)


def _atomic_write(path, data):
    """先写临时文件再 replace。父进程每 300ms 读一次，读到半截 JSON 会直接抛异常。

    **replace 必须重试**：Windows 上目标文件正被读取时，`os.replace` 会抛
    PermissionError（实测：两个读者并发读 + 3000 次替换，失败 2124 次）。父进程
    正好在读 state.json 的那几微秒撞上写入，整次状态更新就被丢掉——丢的要是
    `failed`，界面会永远停在 running，测试也永远等不到失败态。
    """
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False)
    for attempt in range(8):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.004 * (attempt + 1))
        except OSError:
            return


def _norm(name):
    """`BuiltIn.Log` 和源码里的 `Log` 是同一个关键字，比对时要去掉库前缀。"""
    return (name or '').split('.')[-1].strip().lower()


def _short(name):
    """上报给界面时也去掉库前缀：`BuiltIn.Sleep` 写成 `Sleep` 更像源码那一行。

    只用于展示，匹配仍走 `_norm`——两者对大小写的处理不同，不能合并。
    """
    return (name or '').split('.')[-1].strip()


class RfDebugListener:
    ROBOT_LISTENER_API_VERSION = 2

    def __init__(self):
        # `--listener` 冒号分隔参数，Windows 路径里的冒号会被当分隔符切碎，所以走环境变量。
        self.dir = os.environ.get('AUTOCASE_DEBUG_DIR') or ''
        self.index = 0
        self.depth = 0
        self.test = ''
        # 已经消费过的控制命令版本号。所有放行都由「rev 变大」触发，
        # 这样「继续 → 单步 → 继续」反复切换不会漏掉中间任何一次。
        self.seen_rev = 0
        self.auto = False
        self.stopped = False
        self.last_error = ''
        # 前置/后置（`Suite Setup` / `[Setup]` 这类）不是「第几步」，但失败最要命：
        # 套件前置挂了，用例体一步都不会执行，步骤表全是 pending，光看步骤表会以为
        # 一切正常。所以这里单独记一份，收尾时用它决定写 done 还是 failed。
        self.stage = None            # 'setup' / 'teardown'：当前跑的是哪一侧
        self.suite_error = ''        # 前置/后置失败的原话（带「套件前置失败：」前缀）
        self.suite_stage = None      # 失败发生在哪一侧，收尾时回填给界面
        self.in_test = False         # 已进入用例（用来区分套件级和用例级的前置）
        self.result = ''             # robot 给的整体结果：PASS / FAIL / SKIP
        self.result_message = ''     # 用例/套件级失败原因
        self.step_failed = False     # 已标红过某一步（收尾时不再重复报 failed）
        # 这一步在闸门里等了多久（毫秒），算步骤耗时时要从 robot 给的 elapsedtime 里扣掉。
        self.waited_ms = 0
        self.state = self._load_state()
        self.total = len(self.state.get('steps') or [])
        # `*** Keywords ***` 的正文：名字 → {lineno, end, calls}。父进程 prepare 时写好，
        # 这里只读一次（一次调试里源码不会变，变了就是 drift，另有一套提示）。
        self.keywords = self._load_keywords()
        # 当前调用栈，每层一个 {name, type, body, cursor, line, id, kw_parent}。
        # depth 只用来判断顶层，栈用来给「进到关键字里第几行」定位。
        self.stack = []
        # 「进入某一步内部」的焦点：停在哪一帧的内部，0 = 只看顶层。
        # 用帧 id 而不是名字：同一个关键字在循环/多处调用里名字一样，id 才是「这一次」。
        self.focus = 0
        self._frame_seq = 0
        self._frame_parent = {}   # 帧 id -> 最近的「关键字」祖先 id（已穿过 FOR/IF）
        self.state['status'] = 'running'

    # ---------- 文件协议 ----------

    def _path(self, name):
        return os.path.join(self.dir, name) if self.dir else ''

    def _load_keywords(self):
        path = self._path('keywords.json')
        if not path or not os.path.exists(path):
            return {}
        try:
            with open(path, encoding='utf-8') as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _load_state(self):
        path = self._path(STATE_FILE)
        if not path or not os.path.exists(path):
            return {'status': 'running', 'index': 0, 'total': 0, 'steps': [], 'error': None}
        try:
            with open(path, encoding='utf-8') as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {'status': 'running', 'index': 0, 'total': 0, 'steps': [], 'error': None}

    def _save(self, **fields):
        if not self.dir:
            return
        self.state.update(fields)
        self.state['index'] = self.index
        self.state['total'] = self.total
        try:
            _atomic_write(self._path(STATE_FILE), self.state)
        except OSError:
            # 写不进去不该把回放带崩：父进程读不到状态最多是界面不动，
            # 但 listener 抛异常会让整个用例失败，那是更坏的结局。
            pass

    def _read_control(self):
        path = self._path(CONTROL_FILE)
        if not path or not os.path.exists(path):
            return {}
        try:
            with open(path, encoding='utf-8') as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {}

    def _mark(self, **fields):
        steps = self.state.get('steps') or []
        if 0 <= self.index < len(steps):
            steps[self.index].update(fields)

    def _breaks(self):
        """断点步骤号集合。每次现读：运行中随时加断点要能立刻生效。

        读不到就当没有断点——断点是个辅助功能，不该因为文件半截就卡住整个回放。
        """
        raw = self._read_control().get('breaks') or []
        breaks = set()
        for item in raw:
            try:
                breaks.add(int(item))
            except (TypeError, ValueError):
                continue
        return breaks

    # ---------- 闸门 ----------

    def _apply_control(self, mode, frame=None):
        """把一条控制命令落到焦点和放行状态上。纯状态，不读文件，方便单测。

        焦点用帧 id：同一个关键字可能在循环里跑很多次，名字相同，只有 id 能区分
        「这一次」。`into` 钉在当前帧上，`out` 退回它的父帧，`run` 直接清空。
        """
        if mode == 'into':
            # 下钻一层：焦点落在当前这一帧上，它的第一个子关键字前就会停。
            self.focus = (frame or {}).get('id') or 0
            self.auto = False
        elif mode == 'out':
            # 退一层：焦点回到父关键字，父层的下一个子关键字前停。
            self.focus = self._frame_parent.get(self.focus, 0)
            self.auto = False
        elif mode == 'run':
            # 继续 = 不再需要内部停顿了：清掉焦点，全速跑到断点/失败/结束。
            self.focus = 0
            self.auto = True
        else:
            self.auto = False
        return mode in ('run', 'step', 'into', 'out')

    def _browser_gone(self, message):
        """失败原因是不是「浏览器已经没了」。"""
        low = (message or '').lower()
        return any(mark in low for mark in BROWSER_GONE_MARKS)

    def _gate(self, force_pause=False, paused_frame=None, frame=None):
        """返回 False 表示该收摊了。force_pause 用于失败后强制停住。

        `paused_frame` 是「正在等你的这一步」的正文。不传的话，单步停在第一步前
        时下半栏是空的——那正是用户最想看的时刻：这一步到底要干什么。

        `frame` 是正在被放行的那一帧：「进入」要拿它的 id 当焦点，才能停在它的
        子关键字前；失败后的 force_pause 没有帧可进，传 None 即可。
        """
        if force_pause:
            self.auto = False
        deadline = time.monotonic() + MAX_WAIT_SECONDS
        announced = False
        while True:
            if self.stopped:
                return False
            ctrl = self._read_control()
            if ctrl.get('stop'):
                self.stopped = True
                self._save(status='stopped')
                return False
            mode = ctrl.get('mode') or 'pause'
            rev = int(ctrl.get('rev') or 0)
            if rev > self.seen_rev:
                self.seen_rev = rev
                if self._apply_control(mode, frame):
                    # 记下「刚刚消费了什么、焦点落在哪」：排查「点了进入却没进去」时，
                    # 状态文件里能看到这一笔，不用去猜是命令没到还是匹配失败。
                    self._save(focus=self.focus)
                    return True
            if self.auto:
                return True
            if time.monotonic() > deadline:
                # 父进程失联（比如被强杀）时不能永远挂着，否则 robot 进程收不掉。
                return False
            if not announced:
                announced = True
                # 失败和断点是两种需要人处理的状态，前者提示「浏览器还开着」，
                # 后者提示「断在这里，点继续」。统一改写成 paused 会把这个区别抹掉。
                if self.state.get('status') not in ('failed', 'breakpoint'):
                    # 只改 status/current/frame：inside / focus / can_into 由调用方
                    # 在进闸门前写好（内部暂停要先置 inside=True）。这里再写一遍
                    # 「不是内部」会把刚进去的状态擦掉，界面上永远看不到「已进入」。
                    fields = {'status': 'paused', 'current': self.index + 1}
                    # 只在有正文时覆盖：库关键字（Sleep / Click Element）没有正文，
                    # 传 None 会把上一次的位置抹掉，那比不更新更糟。
                    if paused_frame:
                        fields['frame'] = paused_frame
                    self._save(**fields)
            time.sleep(POLL_SECONDS)

    # ---------- Robot 回调 ----------

    def start_test(self, name, attrs):
        self.test = name
        self.in_test = True
        self.index = 0
        self.depth = 0
        self.stack = []
        self.focus = 0
        self._frame_parent.clear()
        self.stage = None
        self._save(test=name, frame=None, stage=None)

    def start_keyword(self, name, attrs):
        self.depth += 1
        kind = attrs.get('type')
        # 每一层都入栈（包括 FOR / IF），靠 type 判断要不要更新界面：
        # 栈必须和 depth 严格对应，否则退回父层时找不到自己的位置。
        self._frame_seq += 1
        # 最近的「关键字」祖先，跳过 FOR / IF 这种控制结构：进入之后要停在 focus
        # 的直接子关键字前，中间隔着循环体也不能漏掉。
        kw_parent = 0
        for item in reversed(self.stack):
            if (item.get('type') or '').lower() == 'keyword' or item.get('body'):
                kw_parent = item.get('id') or 0
                break
        frame = {'name': name, 'type': kind, 'body': None, 'cursor': 0, 'line': None,
                 'id': self._frame_seq, 'kw_parent': kw_parent}
        # 前置/后置也是用户关键字（`打开浏览器及登录北京网管页面` 就是），正文一样要查：
        # 登录挂了是最常见的失败，这时更需要看到它跑到资源文件的哪一行。
        if kind in ('Keyword', 'Setup', 'Teardown'):
            frame['body'] = self.keywords.get(_norm(name))
        self.stack.append(frame)
        self._frame_parent[frame['id']] = kw_parent

        # 前置/后置不是「一步」：它们不在用例正文里，占掉序号会让后面的步骤全部错位。
        # 但要记下「现在跑的是前置」，否则它失败时没有任何地方能承接这条信息。
        if self.depth == 1 and kind in ('Setup', 'Teardown'):
            self.stage = ('test_' if self.in_test else 'suite_') + kind.lower()
            # 前置的正文常在资源文件里（`打开浏览器及登录北京网管页面`）。这里就把
            # frame 挂上：停在「等前置跑完」的那一刻，下半栏也能看到它现在跑到哪一行。
            self._save(stage=self.stage, frame=self._frame_of(frame, self_owner=True))
            return

        # 只有顶层的关键字才算「一步」。FOR / IF 这类结构不是关键字，靠 type 排除。
        if self.depth != 1:
            if kind == 'Keyword':
                self._locate(frame)
                frame_now = self._frame_of(frame)
                self._save(frame=frame_now)
                # 「进入」之后停在这里：focus 的直接子关键字——**包括库关键字**。
                # 一开始只停用户关键字，实测直接失效：大量用户关键字内部第一层就是
                # `Input Text` / `Click Element`，被过滤掉之后「进入」一步都没停。
                # 停在库关键字上是完全可用的：界面显示「在 X.resource 第 N 行调用
                # Input Text」并高亮那行，只是不能再往里进（can_into=False）。

                if (self.focus and frame['kw_parent'] == self.focus and not self.auto):
                    self.auto = False
                    self._save(status='paused', inside=True, focus=self.focus,
                               can_into=bool(frame.get('body')), frame=frame_now)
                    wait_from = time.monotonic()
                    if not self._gate(paused_frame=frame_now, frame=frame):
                        return
                    self.waited_ms += (time.monotonic() - wait_from) * 1000
                    self._save(status='running', inside=False, can_into=False)
            return
        if kind != 'Keyword':
            return
        step_no = self.index + 1
        steps = self.state.get('steps') or []
        if 0 <= self.index < len(steps):
            frame['line'] = steps[self.index].get('lineno')
        # 顶层步骤自己就可能是资源文件里的用户关键字（人工写的用例几乎都这样）。
        # 先把它的正文挂上，停在「等下一步」时下半栏才不是空的：用户想看的正是
        # 「这一步要干什么」，而不是等它内部再调一个关键字时才闪一下。
        frame_now = self._frame_of(frame, self_owner=True)
        # 能不能「进入」这一步：顶层往往就是资源文件里的用户关键字，有正文才进得去。
        # 现在这一步还没执行，立刻上报：界面停在它前面时，「进入」按钮要能点亮。
        can_into = bool(frame.get('body'))
        self._save(inside=False, focus=0, can_into=can_into)
        # 断点：这一步在执行前要先停一下。把它当成一次「强制暂停」处理——
        # 不能只是把 auto 设成 False 就完事，那样用户点过一次「继续」之后
        # auto 又变 True，下一轮跑到同一个断点（循环里很常见）就悄悄溜过去了。
        if step_no in self._breaks():
            self.auto = False
            self._save(status='breakpoint', current=step_no, frame=frame_now,
                       inside=False, can_into=can_into)
        wait_from = time.monotonic()
        # 暂停时也要看得到「这一步的实现」：把 frame_now 交给闸门，它写 paused 时带上。
        if not self._gate(paused_frame=frame_now, frame=frame):
            return
        # robot 的关键字计时在 listener 回调之前就开始了，所以在闸门里等用户点
        # 「单步」的那几秒会被算进这一步的耗时。不扣掉的话，一个瞬间完成的
        # Log 会显示 4384ms，用户会以为脚本慢得离谱。
        self.waited_ms = (time.monotonic() - wait_from) * 1000
        # 名字上报回去，父进程拿它和源码第 index 行比对：人名对不上就说明
        # 源码被改过或脚本里有循环，行号高亮会漂——这种情况必须让用户看见，
        # 而不是给一个看起来精确、实际错位的行号。
        self._mark(status='running', actual=name)
        self._save(status='running', current=step_no, error=None, frame=frame_now,
                   inside=False, can_into=False)

    def _owner_line(self):
        """栈里最近的、有确定行号的一层。全都没有就返回 None。"""
        for item in reversed(self.stack[:-1]):
            if item.get('line'):
                return item['line']
        return None

    def _locate(self, frame):
        """给「关键字体里的这次调用」找源码行。

        三种父层要分开处理：
        - 父层是用户关键字（有正文）→ 在正文的调用行里按名字找；
        - 父层是库关键字（比如 `Wait Until Keyword Succeeds`）→ 它的内部在项目里没有
          源码，沿用父层那一行就是最诚实的答案；
        - 父层是 FOR / IF 这类控制结构 → 它本身也在用户关键字正文里，往上穿一层，
          循环体里的调用仍然要对到真实行，否则一进循环高亮就丢了。

        按名字从上次位置往后找，走到末尾再从头找一遍：循环里同一句会重复出现，
        回绕比「按调用次数取模」稳，偶发的漂移由父进程的 drift 提示兜住。
        """
        parent = self.stack[-2] if len(self.stack) >= 2 else None
        if parent is None:
            return
        body = parent.get('body')
        if not body:
            if (parent.get('type') or '').lower() == 'keyword':
                frame['line'] = self._owner_line()
                return
            # 控制结构：找到它所在的那个关键字体，继续按名字对行。
            parent = None
            for item in reversed(self.stack[:-2]):
                if item.get('body'):
                    parent = item
                    break
            if parent is None:
                frame['line'] = self._owner_line()
                return
            body = parent['body']
        key = _norm(frame['name'])
        calls = body.get('calls') or []
        start = parent.get('cursor') or 0
        found = None
        for i in range(start, len(calls)):
            if _norm(calls[i].get('name')) == key:
                found = i
                break
        if found is None:
            for i in range(0, min(start, len(calls))):
                if _norm(calls[i].get('name')) == key:
                    found = i
                    break
        if found is None:
            frame['line'] = self._owner_line()
            return
        parent['cursor'] = found + 1
        frame['line'] = calls[found]['lineno']

    def _frame_of(self, frame, self_owner=False):
        """把「当前在哪个关键字体里」压成前端要的一小块。

        `owner` 取最近的、有正文的祖先——也就是当前这一行所属的关键字。
        这样嵌一层用户关键字时，下半栏会换成内层关键字的正文；而进到库关键字
        内部时，仍然停在调用它的那一行，不会跳到一个项目里不存在的定义。

        `self_owner` 用于顶层步骤自己就有正文的情况（关键字写在 Resource 里）：
        这时界面要显示的是「这一步的实现」，`lineno` 必须留空——用例文件那一行
        的行号拿去高亮资源文件，会指到完全无关的一行。同理 `file` 取正文所在的
        文件，前端据此去加载源码，而不是拿用例文件去切。
        """
        owner = frame if (self_owner and frame.get('body')) else None
        if owner is None:
            for item in reversed(self.stack[:-1]):
                if item.get('body'):
                    owner = item
                    break
        if owner is None:
            return None
        body = owner['body']
        return {
            'path': [_short(item['name']) for item in self.stack],
            'name': _short(frame['name']),
            'lineno': None if owner is frame else frame.get('line'),
            'kw': body['name'],
            'kw_start': body['lineno'],
            'kw_end': body['end'],
            'file': body.get('file') or '',
            'depth': len(self.stack),
        }

    def end_keyword(self, name, attrs):
        # 栈必须和 depth 严格对应：下面任何一条分支提前 return，都不能漏掉这一对。
        try:
            self._end_keyword(name, attrs)
        finally:
            if self.stack:
                self.stack.pop()
            self.depth -= 1

    def _end_keyword(self, name, attrs):
        kind = attrs.get('type')
        if self.depth == 1 and kind in ('Setup', 'Teardown'):
            self._finish_stage(kind, attrs)
            return
        if self.depth == 1 and kind == 'Keyword':
            ok = attrs.get('status') == 'PASS'
            elapsed = attrs.get('elapsedtime')
            ms = None
            if elapsed is not None:
                ms = max(0, int(elapsed) - int(self.waited_ms))
            self._mark(status='ok' if ok else 'failed', ms=ms,
                       error=None if ok else (self.last_error or '这一步执行失败'))
            self.waited_ms = 0
            self.index += 1
            if ok:
                # 一步成功就走干净：不清的话，停下时会显示上一步内部最后一行，
                # 看起来像「停在了那里」，实际那行已经执行完了。
                self._save(status='running', current=self.index, frame=None)
            else:
                message = self.last_error or '这一步执行失败'
                # 失败**保留** frame：出错的那一行正是用户最想看到的东西。
                self._save(status='failed', error=message, current=self.index,
                           browser='open', inside=False, can_into=False)
                self.last_error = ''
                self.step_failed = True
                # 浏览器已经关了/崩了：没有现场可保，挂着只会让进程永远不收尾，
                # 运行记录也一直停在「执行中」。放它正常走完，由收尾把结果落成 failed。
                if self._browser_gone(message):
                    return
                # 失败即停，且**不往下走**：用例没结束，teardown 不会跑，
                # 浏览器窗口留在失败现场。
                if not self._gate(force_pause=True):
                    return
                self._save(status='running', error=None)

    def _finish_stage(self, kind, attrs):
        """前置/后置跑完。失败时留在现场——这一步挂了，用例体一步都不会执行。

        这类失败在步骤表里**没有落点**（一步都还没开始），所以只能写进 error +
        stage。不卡住的话 teardown 会立刻把浏览器关掉，唯一的现场也丢了。
        """
        stage = self.stage or ('suite_' + kind.lower())
        self.stage = None
        if attrs.get('status') == 'PASS':
            return
        self.suite_stage = stage
        self.suite_error = self.last_error or attrs.get('message') or '这一步执行失败'
        self.result = 'FAIL'
        self.last_error = ''
        self._save(status='failed', error=self.suite_error, current=self.index,
                   browser='open', stage=stage, inside=False, can_into=False)
        # 前置/后置失败也一样：浏览器都没了，保现场没有意义，直接放行收尾。
        if self._browser_gone(self.suite_error):
            return
        if not self._gate(force_pause=True):
            return
        self._save(status='running', error=None, stage=None)

    def end_test(self, name, attrs):
        """用例级结果。前置失败时用例被直接判 FAIL，测试体里一个关键字都不会有——
        这时只有这里能拿到 robot 的判词，所以要记下来给收尾用。"""
        self.in_test = False
        self.stage = None
        if attrs.get('status') == 'FAIL':
            self.result = 'FAIL'
            self.result_message = str(attrs.get('message') or self.result_message)

    def end_suite(self, name, attrs):
        """套件级结果。`Suite setup failed: ...` 的原文在这里，作为最后一道兜底。"""
        if attrs.get('status') == 'FAIL':
            self.result = 'FAIL'
            message = str(attrs.get('message') or '').strip()
            if message and not self.suite_error:
                self.result_message = message

    def log_message(self, message):
        if message.get('level') == 'FAIL':
            self.last_error = str(message.get('message') or '')[:400]

    def close(self):
        if self.stopped:
            return
        # 这里原来无条件写 done。套件前置挂在登录上时用例体一步都没跑，步骤表全是
        # pending，界面就显示「已完成」——用户以为跑通了，实际一行都没执行。
        # 失败必须留得下来：前置/后置的失败优先，其次是没有落点的用例级失败。
        if self.suite_error:
            self._save(status='failed', error=self.suite_error, current=self.index,
                       stage=self.suite_stage)
            return
        if self.result == 'FAIL' and not self.step_failed:
            self._save(status='failed', error=self.result_message or '用例执行失败',
                       current=self.index)
            return
        self._save(status='done', current=self.index)
