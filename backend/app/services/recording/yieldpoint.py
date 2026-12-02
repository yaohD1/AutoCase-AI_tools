"""耗时等待里的「让出控制权」。

回放的一步可能卡几十秒（等模型回话、等断言成立、固定等待）。这期间录制线程一直在
同步调用里出不来，命令队列就没人取——用户点「收起面板」「停止回放」全都没反应，
看起来像死机。

Playwright 的同步调用没法中断，但**我们自己的循环可以**。这里提供两个东西：

- `call()`：把阻塞的外部请求（HTTP）放到工作线程，前台每 200ms 让出一次；
- `sleep()`：把一次长睡拆成 250ms 一段。

两边都在每一段里调用 `pump()`，让调用方顺手处理掉「改窗口 / 停回放」这类安全命令。
"""

import queue
import time


class WaitTimeout(Exception):
    """等太久没结果。调用方负责翻译成自己的错误类型。"""


def call(fn, stop=None, pump=None, deadline=None, tick=0.2):
    """在后台线程里跑 fn，前台每 tick 秒让出一次。

    `stop` / `pump` 抛出的异常会原样往上冒（`ReplayStopped` 就靠这条路）。
    超时由 `deadline`（秒）兜：超了抛 WaitTimeout，后台线程不管它——
    它是 daemon，自己会随请求超时结束。
    """
    box = queue.Queue(maxsize=1)

    def run():
        try:
            box.put((True, fn()))
        except BaseException as exc:  # noqa: BLE001 - 原样交给调用方判断
            box.put((False, exc))

    import threading
    threading.Thread(target=run, daemon=True, name='yieldpoint').start()

    started = time.monotonic()
    while True:
        if stop:
            stop()
        if pump:
            pump()
        try:
            ok, value = box.get(timeout=tick)
        except queue.Empty:
            if deadline is not None and time.monotonic() - started >= deadline:
                raise WaitTimeout('等 %.0f 秒没有结果' % deadline)
            continue
        if ok:
            return value
        raise value


def sleep(page, ms, stop=None, pump=None, chunk=250.0):
    """分段等待：每 chunk 毫秒给一次停止检查 + 命令让出。

    整段睡过去的写法在「固定等待 30 秒」那一步上会把界面锁死 30 秒。
    """
    left = float(ms)
    while left > 0:
        if stop:
            stop()
        if pump:
            pump()
        piece = min(float(chunk), left)
        page.wait_for_timeout(piece)
        left -= piece
