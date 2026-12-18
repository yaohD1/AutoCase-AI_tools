# -*- coding: utf-8 -*-
"""chromedriver 的机器级共享缓存与版本检查。

为什么需要它：Chrome 和自己带的 chromedriver 必须同主版本，而 Chrome 自动升级
之后，被测项目 `tools/` 里那份驱动就落后了。只错一个主版本也会偶发被 Chrome
拒绝命令（例如 selenium 3.14 + Chrome 158 下 `Maximize Browser Window` 报
`Runtime.evaluate wasn't found`）。

共享缓存放在 `%LOCALAPPDATA%/AutoCase/chromedriver/<完整版本>/chromedriver.exe`：
同一台机器只有一个 Chrome 版本，所以驱动按「Chrome 版本」共用一份，不按项目
各放一份。执行时优先项目自带的驱动（版本对得上就用它），对不上才用缓存。

这个模块只读/下载，不启动浏览器；网络请求用标准库，下载失败只返回原因，
不抛到执行流程外。
"""
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

# 版本号形如 158.0.8127.108；`ChromeDriver 157.0.8103.50 (...)` 也靠它提取。
_VERSION_RE = re.compile(r'(\d+\.\d+\.\d+\.\d+)')
_MAJOR_RE = re.compile(r'^\s*(\d+)')

# Chrome for Testing 的版本清单与下载源。国内直连 storage.googleapis.com 常超时，
# 所以镜像放前面；最后一项是官方清单里给出的 URL。
KNOWN_GOOD_URL = ('https://googlechromelabs.github.io/chrome-for-testing/'
                  'known-good-versions-with-downloads.json')
MIRROR_URL = 'https://cdn.npmmirror.com/binaries/chrome-for-testing/{ver}/win64/chromedriver-win64.zip'
OFFICIAL_URL = ('https://storage.googleapis.com/chrome-for-testing-public/'
                '{ver}/win64/chromedriver-win64.zip')

CHROME_DIRS = (
    r'C:\Program Files\Google\Chrome\Application',
    r'C:\Program Files (x86)\Google\Chrome\Application',
    os.path.join(os.environ.get('LOCALAPPDATA') or '', 'Google', 'Chrome', 'Application'),
)
EDGE_DIRS = (
    r'C:\Program Files (x86)\Microsoft\Edge\Application',
    r'C:\Program Files\Microsoft\Edge\Application',
)
# 驱动的调用名必须保持 chromedriver.exe：PATH 查找按文件名，不能叫别的名字。
DRIVER_NAME = 'chromedriver.exe'
DOWNLOAD_TIMEOUT = 60

# 浏览器/驱动层面的环境错误：跟站点网络无关，但同样不是脚本写错了。
# selenium 3.14 的旧驱动遇到新 Chrome 时，maximize 等命令会被 Chrome 拒绝；
# 驱动与 Chrome 主版本不匹配则直接起不来会话。
DRIVER_ERROR_MARKS = (
    'Runtime.evaluate',
    'JavaScript code failed',
    'This version of ChromeDriver only supports Chrome version',
    'session not created',
    'executable needs to be in PATH',
    'unexpectedly exited',
)


def is_driver_error(text):
    """这条报错是不是浏览器/驱动层面的环境问题（不是脚本或定位写错）。"""
    blob = str(text or '')
    return any(mark in blob for mark in DRIVER_ERROR_MARKS)


def major(version):
    """`158.0.8127.108` → `158`；取不到返回 None。"""
    text = str(version or '').strip()
    if not text:
        return None
    found = _MAJOR_RE.match(text)
    return found.group(1) if found else None


def _version_from_dirs(dirs):
    """目录名里就是版本号：`.../Application/158.0.8127.108`。取最大的那个。"""
    candidates = []
    for folder in dirs:
        if not folder:
            continue
        base = Path(folder)
        if not base.is_dir():
            continue
        for item in base.iterdir():
            if item.is_dir() and _VERSION_RE.fullmatch(item.name):
                candidates.append(item.name)
    if not candidates:
        return None
    return max(candidates, key=lambda v: tuple(int(p) for p in v.split('.')))


def _version_from_registry():
    """注册表 `Http\...` 之外的 Application 键里有 version；读不到就返回 None。"""
    try:
        import winreg
    except ImportError:
        return None
    names = (r'SOFTWARE\Google\Chrome\Application',
             r'SOFTWARE\WOW6432Node\Google\Chrome\Application')
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for name in names:
            try:
                with winreg.OpenKey(hive, name) as key:
                    value, _kind = winreg.QueryValueEx(key, 'version')
            except OSError:
                continue
            found = _VERSION_RE.search(str(value or ''))
            if found:
                return found.group(1)
    return None


def chrome_version():
    """本机 Chrome 的版本（如 158.0.8127.108），找不到 Chrome 退 Edge；都没有返回 None。"""
    found = _version_from_registry()
    if found:
        return found
    return _version_from_dirs(CHROME_DIRS) or _version_from_dirs(EDGE_DIRS)


def _version_of_file(exe):
    """调 `<driver> --version` 读版本号。读不到返回 None。"""
    try:
        result = subprocess.run([str(exe), '--version'], capture_output=True, text=True,
                                encoding='utf-8', errors='replace', timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    blob = (result.stdout or '') + ' ' + (result.stderr or '')
    found = _VERSION_RE.search(blob)
    return found.group(1) if found else None


def driver_version(exe):
    """驱动文件的版本号；文件不存在或跑不起来返回 None。"""
    path = Path(str(exe or ''))
    if not str(exe or '').strip() or not path.is_file():
        return None
    return _version_of_file(path)


def cache_root():
    """共享缓存根目录：`%LOCALAPPDATA%/AutoCase/chromedriver`。"""
    base = os.environ.get('LOCALAPPDATA') or os.environ.get('XDG_CACHE_HOME') \
        or str(Path.home() / '.cache')
    return Path(base) / 'AutoCase' / 'chromedriver'


def _cached_dirs(root):
    root = Path(root)
    if not root.is_dir():
        return []
    return [item for item in root.iterdir()
            if item.is_dir() and _VERSION_RE.fullmatch(item.name)]


def find_cached(major_version, root=None):
    """在共享缓存里找同主版本的驱动，返回 (exe 路径, 版本) 或 (None, '')。

    同主版本可能缓存了多个完整版本（Chrome 小版本升级），优先取完整版本最大的。
    """
    want = str(major_version or '').strip()
    if not want:
        return None, ''
    best = None
    for item in _cached_dirs(root or cache_root()):
        if major(item.name) != want:
            continue
        exe = item / DRIVER_NAME
        if not exe.is_file():
            continue
        try:
            key = tuple(int(part) for part in item.name.split('.'))
        except ValueError:
            key = (0,)
        if best is None or key > best[0]:
            best = (key, exe, item.name)
    if best is None:
        return None, ''
    return best[1], best[2]


def project_driver(workspace):
    """项目自带驱动（工作区 `tools/chromedriver.exe`）；没有返回 None。"""
    candidate = Path(str(workspace or '')) / 'tools' / DRIVER_NAME
    return candidate if candidate.is_file() else None


def cache_driver_path(version, root=None):
    """共享缓存里某个完整版本的驱动路径；版本号不合法直接抛 RuntimeError。

    版本号只认 `数字.数字.数字.数字`，避免拼路径时把 `../` 之类的片段带进来。
    """
    text = str(version or '').strip()
    if not _VERSION_RE.fullmatch(text):
        raise RuntimeError('驱动版本号格式不正确：%s' % (text or '(空)'))
    base = Path(root) if root else cache_root()
    return base / text / DRIVER_NAME


def list_cached(root=None):
    """列出共享缓存里可用的驱动（带 chromedriver.exe 的版本目录），按版本从大到小。"""
    items = []
    for folder in _cached_dirs(root or cache_root()):
        exe = folder / DRIVER_NAME
        try:
            if not exe.is_file():
                continue
            stat = exe.stat()
        except OSError:
            continue
        try:
            key = tuple(int(part) for part in folder.name.split('.'))
        except ValueError:
            key = (0,)
        items.append((key, {
            'version': folder.name,
            'major': major(folder.name) or '',
            'path': str(exe),
            'size': stat.st_size,
            'modified_at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(stat.st_mtime)),
        }))
    items.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in items]


def delete_cached(version, root=None):
    """删除共享缓存里某个版本的驱动目录。不存在或删不掉抛 RuntimeError（消息给用户看）。"""
    exe = cache_driver_path(version, root=root)
    folder = exe.parent
    if not folder.is_dir() or not exe.is_file():
        raise RuntimeError('共享缓存里没有这个版本的驱动：%s' % version)
    try:
        shutil.rmtree(str(folder))
    except OSError as exc:
        raise RuntimeError('删除驱动失败（可能正被占用）：%s' % str(exc)[:160])
    return {'version': str(version).strip(), 'path': str(exe)}


def project_driver_info(workspace):
    """项目自带驱动信息（只读展示用）；没有驱动返回 None。"""
    exe = project_driver(workspace)
    if exe is None:
        return None
    return {
        'workspace': str(workspace or ''),
        'path': str(exe),
        'version': _version_of_file(exe) or '',
    }


def status(workspace=None, chrome=None):
    """当前 Chrome 与项目驱动的版本对照。只读，不联网。

    返回 {chrome_version, driver_version, driver_path, match, cached_version,
          cached_path, source, reason}。
    source: 'project'（项目自带且匹配）/ 'cache'（项目不匹配但有共享缓存）/
            'project-mismatch'（项目不匹配且没有缓存）/ 'missing'（没有驱动）
    """
    chrome = chrome if chrome is not None else chrome_version()
    project = project_driver(workspace)
    proj_ver = _version_of_file(project) if project else None
    chrome_major = major(chrome)
    cached_path, cached_ver = find_cached(chrome_major) if chrome_major else (None, '')
    matched = bool(chrome_major and proj_ver and major(proj_ver) == chrome_major)
    if matched:
        source = 'project'
        reason = ''
    elif cached_path:
        source = 'cache'
        reason = '项目自带的驱动与 Chrome 主版本不一致，将使用共享缓存里的匹配版本'
    elif project:
        source = 'project-mismatch'
        reason = '项目自带的驱动与 Chrome 主版本不一致，且没有共享缓存；可点「下载匹配驱动」'
    else:
        source = 'missing'
        reason = '没有找到 chromedriver，可点「下载匹配驱动」'
    return {
        'chrome_version': chrome or '',
        'driver_version': proj_ver or '',
        'driver_path': str(project) if project else '',
        'match': matched,
        'cached_version': cached_ver,
        'cached_path': str(cached_path) if cached_path else '',
        'source': source,
        'reason': reason,
    }


def resolve_driver(workspace=None, version=None):
    """执行时实际该用的驱动：项目自带优先（主版本匹配）；不匹配才用缓存。

    `version` 是用户临时指定的共享缓存版本：文件存在就用它（source='manual'），
    不存在/没指定时退回自动匹配。
    返回 {path, version, chrome_version, matched, source}；都没有时 path 为空。
    """
    info = status(workspace)
    chrome_major = major(info['chrome_version'])
    wanted = str(version or '').strip()
    if wanted:
        try:
            manual = cache_driver_path(wanted)
        except RuntimeError:
            manual = None
        if manual is not None and manual.is_file():
            return {'path': str(manual), 'version': wanted,
                    'chrome_version': info['chrome_version'],
                    'matched': bool(chrome_major and major(wanted) == chrome_major),
                    'source': 'manual'}
    if info['match'] and info['driver_path']:
        return {'path': info['driver_path'], 'version': info['driver_version'],
                'chrome_version': info['chrome_version'], 'matched': True,
                'source': 'project'}
    if info['cached_path']:
        return {'path': info['cached_path'], 'version': info['cached_version'],
                'chrome_version': info['chrome_version'],
                'matched': bool(chrome_major and major(info['cached_version']) == chrome_major),
                'source': 'cache'}
    if info['driver_path']:
        return {'path': info['driver_path'], 'version': info['driver_version'],
                'chrome_version': info['chrome_version'], 'matched': False,
                'source': 'project-mismatch'}
    return {'path': '', 'version': '', 'chrome_version': info['chrome_version'],
            'matched': False, 'source': 'missing'}


def _known_good_version(target):
    """到 Chrome for Testing 清单里确认这个版本存在，并取官方下载地址。"""
    request = urllib.request.Request(KNOWN_GOOD_URL, headers={'User-Agent': 'AutoCase'})
    with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:
        import json
        data = json.loads(response.read().decode('utf-8', errors='replace'))
    for entry in data.get('versions') or []:
        if entry.get('version') != target:
            continue
        for item in (entry.get('downloads') or {}).get('chromedriver') or []:
            if item.get('platform') == 'win64' and item.get('url'):
                return item['url']
    return ''


def _fetch(url, timeout=DOWNLOAD_TIMEOUT):
    request = urllib.request.Request(url, headers={'User-Agent': 'AutoCase'})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def download(chrome=None, root=None):
    """下载与本机 Chrome 同版本的 chromedriver 到共享缓存。

    返回 {ok, path, version, source}；失败抛 RuntimeError（消息可直接给用户看）。
    先查清单确认版本存在，再依次试镜像和官方地址；下载后跑一次 --version 校验，
    校验通过才原子换进缓存目录，失败清理临时文件。
    """
    target = (chrome or chrome_version() or '').strip()
    if not target or not _VERSION_RE.fullmatch(target):
        raise RuntimeError('没有检测到本机 Chrome 版本，无法确定要下载哪个版本的驱动')
    try:
        official = _known_good_version(target)
    except Exception as exc:  # noqa: BLE001 - 清单拿不到也要让镜像先试一次
        official = ''
    urls = [MIRROR_URL.format(ver=target)]
    if official:
        urls.append(official)
    else:
        urls.append(OFFICIAL_URL.format(ver=target))

    errors = []
    payload = None
    used = ''
    for url in urls:
        try:
            payload = _fetch(url)
            used = url
            break
        except Exception as exc:  # noqa: BLE001 - 试下一个源
            errors.append('%s: %s' % (url, str(exc)[:120]))
    if payload is None:
        raise RuntimeError('下载驱动失败（Chrome %s）：%s' % (target, '；'.join(errors)[:300]))

    temp_dir = Path(tempfile.mkdtemp(prefix='ac-chromedriver-'))
    try:
        try:
            archive = zipfile.ZipFile(io.BytesIO(payload))
        except zipfile.BadZipFile:
            raise RuntimeError('下载到的不是有效的压缩包（Chrome %s）' % target)
        member = None
        for name in archive.namelist():
            if name.replace('\\', '/').endswith('/' + DRIVER_NAME) or name == DRIVER_NAME:
                member = name
                break
        if member is None:
            raise RuntimeError('压缩包里没有 %s（Chrome %s）' % (DRIVER_NAME, target))
        staged = temp_dir / DRIVER_NAME
        staged.write_bytes(archive.read(member))
        got = _version_of_file(staged)
        if not got or major(got) != major(target):
            raise RuntimeError('下载到的驱动版本不对：期望 Chrome %s，实际 %s' % (target, got or '未知'))
        dest_dir = Path(root) / target if root else cache_root() / target
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / DRIVER_NAME
        try:
            os.replace(str(staged), str(dest))
        except OSError:
            # Windows 上目标文件正被占用时 replace 会失败：先删再换，仍失败就报错。
            if dest.exists():
                dest.unlink()
            os.replace(str(staged), str(dest))
        return {'ok': True, 'path': str(dest), 'version': got, 'source': used}
    finally:
        try:
            for item in temp_dir.iterdir():
                item.unlink()
            temp_dir.rmdir()
        except OSError:
            pass
