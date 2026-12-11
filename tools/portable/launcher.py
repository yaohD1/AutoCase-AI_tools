# -*- coding: utf-8 -*-
"""AutoCase 便携包启动器。

双击 `启动AutoCase.bat` 后跑的就是这个文件：

1. 把包内的 opencode 指给后端（覆盖 .env 里可能残留的本机绝对路径）；
2. 找一个空闲端口；
3. 起 Flask，再把浏览器打开到那个端口；
4. 这个控制台窗口就是服务本体——关掉窗口，进程随之结束，不会在后台留下孤儿。

不用 reloader：便携包是给别人用的，代码不会边跑边改，开着 reloader 只会多一个子进程，
关窗口时容易杀不干净。
"""
import os
import socket
import sys
import threading
import traceback
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / 'backend'


def _free_port(start=5050, span=20):
    """从 5050 往后找一个没被占的端口。

    固定端口最省事，但用户的 5050 可能被别的服务占着，报错又难看；往后挪一个，
    浏览器那行也跟着挪，用户感觉不到差别。
    """
    for port in range(start, start + span):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(('127.0.0.1', port))
            except OSError:
                continue
            return port
    raise SystemExit('端口 %d–%d 都被占用了，先关掉占用它们的程序再启动。'
                     % (start, start + span - 1))


def _prepare():
    """把运行时依赖的位置摆正。必须在 import app 之前做完。"""
    os.chdir(str(ROOT))
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))

    # 先让包内 .env 生效：用户想调调优项（超时、面板宽度）或收紧工作区根，都在那里改。
    # 不在这里先读的话，下面 setdefault 的值会赢，.env 改了也不生效。
    try:
        from dotenv import load_dotenv
        load_dotenv(str(ROOT / '.env'))
    except Exception:      # noqa: BLE001 - 依赖缺失不该挡住启动
        pass

    # 包里的 opencode 是随包带的，优先于 .env / 系统 PATH 里的那个：
    # 换台机器不可能还留着上一个人 scoop 装的路径。
    exe = ROOT / 'opencode' / 'opencode.exe'
    if exe.is_file():
        os.environ['OPENCODE_BIN'] = str(exe)

    # Playwright 的浏览器也随包带（--with-browser 打进去的）。它的默认位置是当前用户的
    # %LOCALAPPDATA%\ms-playwright —— 换台机器、换个用户那个目录就是空的，录制/回放
    # 会直接报 Executable doesn't exist。指到包内，解压就能用。
    browsers = ROOT / 'runtime' / 'ms-playwright'
    if browsers.is_dir():
        os.environ['PLAYWRIGHT_BROWSERS_PATH'] = str(browsers)

    # 工作区根限制着「能选到哪些目录」（浏览接口和 _resolve_workspace 都按它校验）。
    # 默认放开到包所在盘的根：公司机器的被测项目通常不在包里面，卡在 storage 下会让
    # 人连工作区都选不出来。要收紧就在 .env 里设 AUTOMATION_WORKSPACE_ROOT，它优先。
    os.environ.setdefault('AUTOMATION_WORKSPACE_ROOT', Path(ROOT).anchor or str(ROOT))


def _heal_image_paths():
    """修掉随包迁移过来的绝对路径。

    `images.file_path` 是上传那一刻写死的绝对路径（比如 D:\\autoproject\\Auto_case\\
    storage\\uploads\\xxx.png）。换台机器后文件其实还在包里的 storage/uploads 下，只是前缀
    变了，于是界面里所有历史图片都读不出来。

    只在「原路径确实不存在」时才改，而且要求同名文件真的在 uploads 里；找不到就原样留着，
    让用户自己重传，不猜。这样反复启动也不会改动任何正常数据。
    """
    import sqlite3

    db_path = ROOT / 'storage' / 'app.db'
    uploads = ROOT / 'storage' / 'uploads'
    if not db_path.is_file() or not uploads.is_dir():
        return
    try:
        conn = sqlite3.connect(str(db_path))
        rows = conn.execute('select id, file_path from images').fetchall()
    except sqlite3.Error:
        return
    fixed = 0
    try:
        for image_id, path in rows:
            if not path:
                continue
            old = Path(path)
            if not old.is_absolute() or old.exists():
                continue
            candidate = uploads / old.name
            if candidate.is_file():
                conn.execute('update images set file_path = ? where id = ?',
                             (str(candidate), image_id))
                fixed += 1
        conn.commit()
    except sqlite3.Error:
        return
    finally:
        conn.close()
    if fixed:
        print('  · 已修正 %d 条图片路径（旧机器的绝对路径 → 当前目录）' % fixed)


def main():
    _prepare()
    _heal_image_paths()
    port = _free_port(int(os.environ.get('AUTOCASE_PORT') or 5050))
    url = 'http://127.0.0.1:%d' % port

    # 录制时后端会另起一个浏览器窗口/iframe 打开「录制页」，地址就是这一项。
    # 开发时它指向 Vite 的 5173；便携包里没有 Vite，必须按实际端口改写成自己。
    # 要在 import app.config 之前设好——Config 的类属性是在 import 那一刻固化的。
    os.environ['RECORDING_PANEL_URL'] = url + '/recording'

    from app import create_app
    app = create_app()

    # 打包脚本自检时用得上：无头环境下弹浏览器只会开一堆窗口。
    if os.environ.get('AUTOCASE_NO_BROWSER') != '1':
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()

    print('=' * 56)
    print('  AutoCase 已启动：%s' % url)
    print('  关闭这个窗口即可停止服务（浏览器可以直接关掉）')
    print('  工作目录：%s' % ROOT)
    print('=' * 56)
    sys.stdout.flush()

    app.run(host=os.environ.get('AUTOCASE_HOST') or '127.0.0.1',
            port=port, threaded=True, use_reloader=False)


if __name__ == '__main__':
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        # 双击启动时窗口一闪而过什么都看不到，把栈打出来再停住。
        traceback.print_exc()
        try:
            input('\n启动失败，按回车关闭窗口……')
        except EOFError:
            pass
        sys.exit(1)
