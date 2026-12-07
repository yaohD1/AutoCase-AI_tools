# -*- coding: utf-8 -*-
"""把 AutoCase 打成一个「解压就能双击」的便携包。

产物：dist_portable/AutoCase/
    启动AutoCase.bat      ← 双击这个
    launcher.py           ← 起服务 + 开浏览器
    runtime/python/       ← 便携 Python（含全部依赖，目标机不用装）
    backend/              ← 后端源码
    frontend/dist/        ← 已构建的前端
    opencode/opencode.exe ← 随包的命令行
    storage/              ← 数据库与历史数据
    opencode.json / opencode.models.json / .env

为什么要自己复制一份 Python 而不是用仓库里的 .venv：venv 的 pyvenv.cfg 里写的是
本机 Python 的绝对路径（base-prefix），换台机器直接失效。复制解释器本体 + 把
site-packages 铺进去，整包可以任意挪动。

用法：
    python tools/build_portable.py                 # 带历史数据
    python tools/build_portable.py --fresh-storage # 空库（只保留建表）
    python tools/build_portable.py --zip           # 额外压一个 zip
"""
import argparse
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # Auto_case
OUT_ROOT = ROOT / 'dist_portable'
OUT = OUT_ROOT / 'AutoCase'
TOOLS = ROOT / 'tools' / 'portable'

VENV_SP = ROOT / '.venv' / 'Lib' / 'site-packages'
DIST = ROOT / 'frontend' / 'dist'

# 解释器本体：默认取本机 3.9。可用环境变量覆盖。
PY_SRC = Path(os.environ.get('AUTOCASE_PY_SRC')
              or r'C:\Users\11031\AppData\Local\Programs\Python\Python39')

# Python 标准库里运行时用不到的部分。删掉只为省体积，不影响 import。
PY_TRIM = [
    'Doc', 'Tools', 'include', 'tcl',
    'Lib/test', 'Lib/idlelib', 'Lib/lib2to3', 'Lib/ensurepip', 'Lib/turtledemo',
    'Lib/site-packages',          # 用 venv 的那份覆盖，先删掉免得混进基础环境里的旧包
]

# venv 里运行时确实不需要的：pip 只用于安装，安装完成后没人 import 它。
SP_SKIP = {'pip', '__pycache__', 'pip-23.2.1.virtualenv',
           'setuptools-68.2.0.virtualenv', 'wheel-0.41.2.virtualenv'}

# 历史数据里哪些该带走：healer_sandbox 是每次修复的临时沙盒，app.db.broken-* 是损坏备份。
STORAGE_KEEP = ['app.db', 'uploads', 'exports', 'test-runs', 'recording-replays',
                'automation_controls']
STORAGE_MKDIR = ['automation_workspaces', 'automation_controls', 'uploads', 'exports',
                 'test-runs']

IGNORE_PYC = shutil.ignore_patterns('__pycache__', '*.pyc', '*.pyo', '.pytest_cache')


def say(text):
    print(text)
    sys.stdout.flush()


def size_of(path):
    total = 0
    for item in Path(path).rglob('*'):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


def mb(num):
    return '%.0f MB' % (num / 1024 / 1024)


def find_opencode():
    """找包里要带的那份 opencode.exe：优先 current，否则取版本号最大的一个。"""
    apps = Path(os.environ.get('AUTOCASE_OPENCODE_HOME')
                or r'C:\Users\11031\scoop\apps\opencode')
    current = apps / 'current' / 'opencode.exe'
    if current.is_file():
        return current
    candidates = sorted(apps.glob('*/opencode.exe'),
                        key=lambda p: p.parent.name, reverse=True)
    if not candidates:
        raise SystemExit('找不到 opencode.exe，可用 AUTOCASE_OPENCODE_HOME 指定目录')
    return candidates[0]


def copy_python():
    target = OUT / 'runtime' / 'python'
    say('· 复制 Python 运行时：%s' % PY_SRC)
    if not (PY_SRC / 'python.exe').is_file():
        raise SystemExit('这个路径下没有 python.exe：%s' % PY_SRC)
    shutil.copytree(PY_SRC, target, ignore=shutil.ignore_patterns('__pycache__'))
    for rel in PY_TRIM:
        path = target / rel
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
    say('  裁剪掉 %d 个非运行时目录' % len(PY_TRIM))
    return target


def copy_site_packages(py_target):
    target = py_target / 'Lib' / 'site-packages'
    target.mkdir(parents=True, exist_ok=True)
    say('· 铺 site-packages（跳过 pip / 缓存）')
    skipped = 0
    for item in VENV_SP.iterdir():
        if item.name in SP_SKIP or item.name.endswith('.virtualenv'):
            skipped += 1
            continue
        dst = target / item.name
        if item.is_dir():
            shutil.copytree(item, dst, ignore=IGNORE_PYC, dirs_exist_ok=True)
        else:
            shutil.copy2(item, dst)
    say('  跳过 %d 项' % skipped)


def copy_app():
    say('· 复制后端源码')
    shutil.copytree(ROOT / 'backend', OUT / 'backend', ignore=IGNORE_PYC)

    if not (DIST / 'index.html').is_file():
        raise SystemExit('前端还没构建：先在 frontend 下跑 npm run build')
    say('· 复制前端产物')
    shutil.copytree(DIST, OUT / 'frontend' / 'dist', ignore=IGNORE_PYC)


def copy_storage(with_data):
    target = OUT / 'storage'
    for name in STORAGE_MKDIR:
        (target / name).mkdir(parents=True, exist_ok=True)
    if not with_data:
        say('· storage：空库（--fresh-storage）')
        return
    say('· 复制历史数据')
    for name in STORAGE_KEEP:
        src = ROOT / 'storage' / name
        if not src.exists():
            continue
        dst = target / name
        if src.is_dir():
            shutil.copytree(src, dst, ignore=IGNORE_PYC, dirs_exist_ok=True)
        else:
            shutil.copy2(src, dst)
    say('  跳过 healer_sandbox（修复临时沙盒）与 app.db.broken-*（损坏备份）')


def copy_opencode():
    src = find_opencode()
    target = OUT / 'opencode' / 'opencode.exe'
    target.parent.mkdir(parents=True, exist_ok=True)
    say('· 复制 opencode：%s' % src)
    shutil.copy2(src, target)
    return target


def write_config():
    """配置文件按便携版重写：路径指回包内，别的调优项原样保留。"""
    say('· 写配置')
    for name in ('opencode.json', 'opencode.models.json'):
        src = ROOT / name
        if src.is_file():
            shutil.copy2(src, OUT / name)

    # .env：去掉三项必须由启动器在运行时决定的配置。
    #   OPENCODE_BIN          → 指向包内的 opencode.exe
    #   AUTOMATION_WORKSPACE_ROOT → 包内的 storage/automation_workspaces
    #   RECORDING_PANEL_URL   → 指向本机实际端口（开发时是 Vite 5173，包里没有）
    # 其余（录制面板布局、超时等）是纯偏好，原样带过去。
    # 留着它们只会误导：用户看见 .env 里写着 5173，会以为要自己改。
    runtime_keys = ('OPENCODE_BIN', 'AUTOMATION_WORKSPACE_ROOT', 'RECORDING_PANEL_URL')
    lines = []
    env_file = ROOT / '.env'
    if env_file.is_file():
        for raw in env_file.read_text(encoding='utf-8').splitlines():
            key = raw.split('=', 1)[0].strip()
            if not key or key.startswith('#') or key in runtime_keys:
                continue
            lines.append(raw)

    body = [
        '# 便携包配置（由 tools/build_portable.py 生成）',
        '# OPENCODE_BIN / AUTOMATION_WORKSPACE_ROOT / RECORDING_PANEL_URL',
        '# 这三项由 launcher.py 在启动时按包内路径与实际端口写入，不要在这里改。',
    ]
    body.extend(lines)
    (OUT / '.env').write_text('\n'.join(body) + '\n', encoding='utf-8')


def write_launcher_files():
    for name in ('launcher.py', '启动AutoCase.bat'):
        shutil.copy2(TOOLS / name, OUT / name)


def write_readme():
    text = """AutoCase 便携版
=====================

启动
----
双击「启动AutoCase.bat」。控制台窗口里会打印一个地址（默认 http://127.0.0.1:5050），
浏览器会自动打开。5050 被占用时会自动顺延到 5051、5052……
关闭控制台窗口 = 停止服务；浏览器可以随时关掉，服务不受影响。

目录说明
--------
runtime\\python\\   随包带的 Python 与全部依赖，目标机器不需要装 Python
backend\\          后端源码
frontend\\dist\\    已构建的前端（由本机的 Flask 直接发出）
opencode\\          生成脚本/任务书用的命令行
storage\\           数据库与历史数据

目标机器需要准备什么
--------------------
1. Chrome（录制和回放要用）。其它都不用装。
2. 能访问被测系统的网络。工作区（被测项目所在的目录）自己准备，
   打开界面后在「设置 / 录制」里重新选一次路径。

工作区选不到？
--------------
工作区根默认放开到「包所在的那个盘」，盘上的目录都能选。
想收紧（或工作区在别的盘 / 网络路径），在包根目录的 .env 里加一行：
    AUTOMATION_WORKSPACE_ROOT=D:////你的//目录
改了要重启（关掉控制台窗口再双击启动）。

迁移后要检查的两处
------------------
1. 工作区路径：数据库里存的是上一台机器上的绝对路径（比如 D:\\autoproject）。
   换机器后这些路径不存在，需要在界面上重新指定工作区，否则录制/生成会报找不到目录。
2. 模型配置：opencode.models.json 里带明文 API Key，随包一起带过去了；
   如果这份包要交给别人，先把 Key 换成对方自己的。

换端口 / 换监听地址
-------------------
在 launcher.py 前面加环境变量即可：
    set AUTOCASE_PORT=6000
    set AUTOCASE_HOST=0.0.0.0     （要给同网段其他人访问时才用）
    .\\runtime\\python\\python.exe launcher.py
"""
    (OUT / '使用说明.txt').write_text(text, encoding='utf-8-sig')


def make_zip():
    stamp = time.strftime('%Y%m%d')
    archive = OUT_ROOT / ('AutoCase-portable-%s.zip' % stamp)
    say('· 压缩：%s' % archive.name)
    if archive.exists():
        archive.unlink()
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for item in OUT.rglob('*'):
            if item.is_file():
                zf.write(item, Path(OUT.name) / item.relative_to(OUT))
    return archive


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--fresh-storage', action='store_true',
                        help='不带历史数据，只留空库')
    parser.add_argument('--zip', action='store_true', help='顺带压成 zip')
    args = parser.parse_args()

    started = time.time()
    say('输出目录：%s' % OUT)
    if OUT.exists():
        say('· 清理旧产物')
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    py_target = copy_python()
    copy_site_packages(py_target)
    copy_app()
    copy_storage(not args.fresh_storage)
    copy_opencode()
    write_config()
    write_launcher_files()
    write_readme()

    total = size_of(OUT)
    say('')
    say('完成：%s（%s，用时 %.1fs）' % (OUT, mb(total), time.time() - started))
    for part in ('runtime', 'backend', 'frontend', 'opencode', 'storage'):
        p = OUT / part
        if p.exists():
            say('  %-10s %s' % (part, mb(size_of(p))))
    if args.zip:
        archive = make_zip()
        say('  zip        %s' % mb(archive.stat().st_size))


if __name__ == '__main__':
    main()
