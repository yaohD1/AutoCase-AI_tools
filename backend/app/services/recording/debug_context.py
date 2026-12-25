# -*- coding: utf-8 -*-
"""给 AI 分析补充「文件事实」与「关键字/库检索」——第 1、2 类上下文。

之前喂给模型的只有出错行前后几十行 + 所属关键字那一段，于是它会把
`安全日志页面操作.resource` 里明明有的 `Library    DateTime` / `Library    MyTestLibrary`
说成「文件开头只有 Variables 导入」；也看不到 `Date Dec One Min` 其实在 libspec、
别的资源文件里出现过。这里做两件事：

1. `file_facts`：把出错文件（资源文件）的 `*** Settings ***` 导入段、变量段原文、
   本文件自己定义的关键字名都摘出来，连同结构化 imports。
2. `keyword_lookup`：按报错 / 出错行里的关键字名，在整个工作区里查——
   用户关键字定义在哪个文件哪一行、哪些 libspec 的库导出过它、哪些文件调用过它、
   出错文件到底有没有导入它；找不到精确命中时给近似候选。

只读、只解析，不改任何脚本。全部是纯函数，方便单测。
"""
import json
import os
import re
import subprocess
import xml.etree.ElementTree as ET
from difflib import SequenceMatcher
from pathlib import Path

SECTION_RE = re.compile(r'^\*{2,}\s*(.*?)\s*\*{2,}\s*$')
# Robot 的单元格分隔是「2 个以上空格」或制表符，单个空格属于单元格内容。
CELL_RE = re.compile(r'\t| {2,}')
ASSIGN_RE = re.compile(r'^[$@&]\{[^}]*\}=?$')
NO_KEYWORD_RE = re.compile(r"no keyword with name ['\"]([^'\"]+)['\"]\s+found", re.IGNORECASE)

# 上限：这些都是给提示词增肥的东西，够定位就行。
MAX_SETTINGS_LINES = 80
MAX_VARIABLES_LINES = 40
MAX_DEFINED_KEYWORDS = 80
MAX_LOOKUP_TERMS = 2
MAX_LOOKUP_DEFS = 6
MAX_LOOKUP_USAGES = 4
MAX_SIMILAR = 5
MAX_SCAN_FILES = 1500
SIMILAR_THRESHOLD = 0.72

# 关键字正文里的控制结构，不是「调用」，别拿去检索。
_KEYWORD_STRUCTURE = {'for', 'end', 'if', 'else', 'else if', 'while', 'try', 'except',
                      'finally', 'return', 'break', 'continue', 'var'}
# 这些关键字把别的关键字名当参数传，要连参数一起看。
_NESTED_CALLS = {'runkeywordif', 'runkeywordunless', 'runkeyword', 'runkeywords',
                 'waituntilkeywordsucceeds', 'repeatkeyword'}
_SKIP_DIRS = {'node_modules', '.git', '.venv', 'venv', '__pycache__', 'libspecs',
              'screenshots', 'reports', 'dist_portable'}


def norm_kw(name):
    """Robot 匹配关键字时忽略大小写、空格和下划线。"""
    return re.sub(r'[\s_]+', '', str(name or '').strip().lower())


def _read_text(path):
    """按 BOM → utf-8 → gbk 依次试：老项目里 `Resource` 有 GBK 的。"""
    raw = Path(path).read_bytes()
    if raw.startswith(b'\xef\xbb\xbf'):
        return raw.decode('utf-8-sig', errors='replace')
    for encoding in ('utf-8', 'gbk'):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', errors='replace')


def _render(rows, title):
    while rows and not rows[-1][1].strip():
        rows.pop()
    if not rows:
        return ''
    head = '# %s（第 %d~%d 行）\n' % (title, rows[0][0], rows[-1][0])
    return head + '\n'.join('   %4d  %s' % (no, raw) for no, raw in rows)


def file_facts(lines):
    """出错文件的分段事实：imports（结构化）、settings/variables 原文、自定义关键字名。"""
    imports = []
    settings_rows = []
    variables_rows = []
    defined = []
    section = ''
    settings_seen = False
    variables_seen = False

    for no, raw in enumerate(lines, 1):
        head = SECTION_RE.match(raw)
        if head:
            section = head.group(1).strip().lower()
            if section in ('settings', 'setting') and not settings_seen:
                settings_seen = True
                settings_rows.append((no, raw))
            elif section in ('variables', 'variable') and not variables_seen:
                variables_seen = True
                variables_rows.append((no, raw))
            continue
        stripped = raw.strip()
        if section in ('settings', 'setting'):
            if settings_seen and len(settings_rows) < MAX_SETTINGS_LINES:
                settings_rows.append((no, raw))
            if not stripped or stripped.startswith('#'):
                continue
            cells = [c.strip() for c in CELL_RE.split(stripped) if c.strip()]
            cells = [c for c in cells if not c.startswith('#')]
            if len(cells) >= 2 and cells[0].lower() in ('library', 'resource', 'variables'):
                imports.append({
                    'line': no,
                    'kind': cells[0].capitalize(),
                    'target': cells[1].strip().strip('"\''),
                    'args': '    '.join(cells[2:]),
                })
            continue
        if section in ('variables', 'variable'):
            if len(variables_rows) < MAX_VARIABLES_LINES:
                variables_rows.append((no, raw))
            continue
        if section in ('keywords', 'keyword'):
            if (stripped and not stripped.startswith('#') and not stripped.startswith('...')
                    and raw[:1] not in (' ', '\t')):
                if len(defined) < MAX_DEFINED_KEYWORDS:
                    defined.append({'name': stripped, 'lineno': no})
            continue

    facts = {}
    if imports:
        facts['imports'] = imports
    text = _render(settings_rows, '*** Settings ***')
    if text:
        facts['settings'] = text
    text = _render(variables_rows, '*** Variables ***')
    if text:
        facts['variables'] = text
    if defined:
        facts['defined_keywords'] = defined
    return facts


def _call_of_line(line):
    """出错行里最先调用的那个关键字名（去掉 `x=` 赋值、参数、控制结构）。"""
    stripped = (line or '').strip()
    if not stripped or stripped.startswith('#'):
        return ''
    cells = [c.strip() for c in CELL_RE.split(stripped) if c.strip()]
    while len(cells) > 1 and ASSIGN_RE.match(cells[0]):
        cells = cells[1:]
    if not cells:
        return ''
    name = cells[0].strip()
    if name.startswith('[') or norm_kw(name) in _KEYWORD_STRUCTURE:
        return ''
    if '${' in name or '%{' in name or '@{' in name or '&{' in name:
        return ''
    return name


def lookup_terms(error, line_text, extra_terms=None):
    """要检索的关键字名：报错里点名的 → 前置/后置失败的关键字 → 出错行调用的。

    extra_terms 来自 stage_trace：当前失败只是表面现象时（例如页面还停在登录页），
    真正缺失的关键字在 Suite Setup 里被 ignore 掉了，只查当前出错行的 Click Element
    会让模型拿不到「这个关键字在项目/库里到底有没有定义」的事实。
    """
    terms = []

    def add(name):
        text = str(name or '').strip()
        if text and norm_kw(text) not in {norm_kw(t) for t in terms}:
            terms.append(text)

    for match in NO_KEYWORD_RE.finditer(error or ''):
        add(match.group(1))
    for name in extra_terms or []:
        add(name)
    call = _call_of_line(line_text)
    if call:
        add(call)
    return terms[:MAX_LOOKUP_TERMS]


def _iter_robot_files(root):
    count = 0
    for base, dirs, files in os.walk(str(root)):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.startswith('.')]
        for name in files:
            if not name.lower().endswith(('.resource', '.robot')):
                continue
            yield Path(base) / name
            count += 1
            if count >= MAX_SCAN_FILES:
                return


def _rel(path, root):
    try:
        return Path(path).resolve().relative_to(root).as_posix()
    except (ValueError, OSError):
        return str(path).replace('\\', '/')


def _scan(workspace, terms):
    """一次扫完工作区：所有用户关键字定义 + 这些 term 的调用点。"""
    root = Path(workspace).resolve()
    defs = {}
    usages = {}
    term_keys = {norm_kw(t) for t in terms if norm_kw(t)}
    for path in _iter_robot_files(root):
        try:
            text = _read_text(path)
        except OSError:
            continue
        rel = _rel(path, root)
        section = ''
        for no, raw in enumerate(text.splitlines(), 1):
            head = SECTION_RE.match(raw)
            if head:
                section = head.group(1).strip().lower()
                continue
            stripped = raw.strip()
            if not stripped or stripped.startswith('#'):
                continue
            if raw[:1] not in (' ', '\t'):
                if section in ('keywords', 'keyword') and not stripped.startswith('...'):
                    defs.setdefault(norm_kw(stripped), []).append(
                        {'name': stripped, 'file': rel, 'line': no})
                continue
            if not term_keys:
                continue
            cells = [c.strip() for c in CELL_RE.split(stripped) if c.strip()]
            while len(cells) > 1 and ASSIGN_RE.match(cells[0]):
                cells = cells[1:]
            if not cells:
                continue
            positions = [0]
            if norm_kw(cells[0]) in _NESTED_CALLS:
                positions = list(range(len(cells)))
            for idx in positions:
                key = norm_kw(cells[idx])
                if key not in term_keys:
                    continue
                bucket = usages.setdefault(key, [])
                if len(bucket) >= MAX_LOOKUP_USAGES:
                    continue
                if any(item['file'] == rel and item['line'] == no for item in bucket):
                    continue
                bucket.append({'file': rel, 'line': no, 'text': stripped[:140]})
    return defs, usages


def _scan_libspecs(workspace):
    """libspecs/*.libspec（robot libdoc 导出的 XML）里每个库导出了哪些关键字。"""
    result = {}
    folder = Path(workspace) / 'libspecs'
    if not folder.is_dir():
        return result
    for path in sorted(folder.glob('*.libspec')):
        try:
            root = ET.parse(str(path)).getroot()
        except (ET.ParseError, OSError):
            continue
        library = root.attrib.get('name') or path.stem
        for node in root.iter():
            if node.tag.split('}')[-1] != 'kw':
                continue
            name = (node.attrib.get('name') or '').strip()
            if not name:
                continue
            result.setdefault(norm_kw(name), []).append(
                {'name': name, 'library': library, 'libspec': path.name})
    return result


def _lib_key(value):
    text = str(value or '').strip().strip('"\'')
    text = text.replace('\\', '/').rsplit('/', 1)[-1]
    if text.lower().endswith('.py'):
        text = text[:-3]
    return text.lower()


MAX_LIBRARY_PROBE = 8
LIB_PROBE_TIMEOUT = 40

# 在目标项目自己的 Python 里调一次 Robot 的库加载器。libspec 只是 libdoc 导出的文档，
# 工程里带着它 ≠ 这个解释器里装了这个库；装没装只有 import 一次才知道。
_LIB_PROBE = r'''
import json
import sys

try:
    # RF 3.1 里这是个工厂函数（TestLibrary(name, args)），4.x 起是带 from_name 的类。
    # 直接调用它两种情况都兼容。
    from robot.running.testlibraries import TestLibrary
except Exception as exc:
    print(json.dumps({'fatal': 'robot 不可用：%s' % exc}))
    sys.exit(0)

rows = []
for item in json.load(sys.stdin):
    entry = {'name': item.get('name'), 'line': item.get('line'),
             'ok': False, 'error': ''}
    try:
        TestLibrary(item['name'], item.get('args') or None)
        entry['ok'] = True
    except Exception as exc:
        lines = (str(exc) or exc.__class__.__name__).strip().splitlines()
        entry['error'] = (lines[0] if lines else '')[:220]
    rows.append(entry)
print(json.dumps(rows, ensure_ascii=False))
'''


def _probe_targets(imports):
    """从 file_facts 的 imports 里挑出可探测的 Library 条目。

    带变量（``${CURDIR}/x.py``）或 ``WITH NAME`` 的先不探：解析不确定，
    探出来的失败会把「不知道」说成「不可用」，比不探更糟。
    """
    targets = []
    seen = set()
    for imp in imports or []:
        if imp.get('kind') != 'Library':
            continue
        name = str(imp.get('target') or '').strip().strip('"\'')
        if not name or '${' in name or '%{' in name or '@{' in name:
            continue
        args, keep = [], True
        for cell in str(imp.get('args') or '').split():
            if cell.lower() == 'with':
                keep = False
            elif keep:
                args.append(cell)
        marker = (name.lower(), tuple(args))
        if marker in seen:
            continue
        seen.add(marker)
        targets.append({'name': name, 'args': args, 'line': imp.get('line')})
    return targets[:MAX_LIBRARY_PROBE]


def library_imports(workspace, imports, python=None, timeout=LIB_PROBE_TIMEOUT):
    """文件里每条 ``Library`` 在**运行时**能否真的加载，返回 ``[{line,name,ok,error}]``。

    这是「关键字找不到」的关键证据：libspec 里查得到、文件里也写了 ``Library X``，
    但 X 根本没装进项目的 venv 时，X 的所有关键字都不可用——和「版本不一致」是
    两回事，修法也完全不同（一个是装库，一个是换路径）。

    探测不了（没有 Python、非 Library 导入、参数带变量）就不返回该项：
    提示词里「缺席」不等于「可用」。
    """
    targets = _probe_targets(imports)
    if not targets:
        return []
    if not python:
        # 懒导入：让纯函数部分（file_facts / keyword_lookup）保持无副作用、好测。
        from app.services.recording import detect

        python, _basis = detect.find_python(workspace)
    if not python:
        return []
    try:
        result = subprocess.run(
            [python, '-c', _LIB_PROBE], cwd=str(workspace),
            input=json.dumps(targets, ensure_ascii=False),
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return []
    out = (result.stdout or '').strip().splitlines()
    for line in reversed(out):
        line = line.strip()
        if not line.startswith(('{', '[')):
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue
        # 探测脚本自己挂了（目标环境没装 robot）：不是「库不可用」，是「没查成」。
        if isinstance(data, list):
            return data
        return []
    return []


def _resolve_resource(root, source_file, source_dir, target):
    text = str(target or '').strip().strip('"\'')
    if not text or text.startswith('#') or not source_file:
        base = root
    else:
        base = (root / source_file).parent
    text = text.replace('${CURDIR}', str(source_dir)).replace('${EXECDIR}', str(root))
    if '${' in text or '%{' in text:
        return ''
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = base / candidate
    try:
        candidate = candidate.resolve()
    except OSError:
        return ''
    try:
        return candidate.relative_to(root).as_posix()
    except ValueError:
        return ''


def _similar(key, defs, libspecs):
    scored = []
    if not key:
        return []
    for other, items in defs.items():
        score = SequenceMatcher(None, key, other).ratio()
        if key in other or other in key:
            score = max(score, 0.8)
        if score >= SIMILAR_THRESHOLD and items:
            item = items[0]
            scored.append((score, {'name': item['name'], 'source': 'user_keyword',
                                   'file': item['file'], 'line': item['line']}))
    for other, items in libspecs.items():
        score = SequenceMatcher(None, key, other).ratio()
        if key in other or other in key:
            score = max(score, 0.8)
        if score >= SIMILAR_THRESHOLD and items:
            item = items[0]
            scored.append((score, {'name': item['name'], 'source': 'library',
                                   'library': item['library']}))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    seen = set()
    out = []
    for _score, item in scored:
        marker = (item['name'].lower(), item.get('library') or item.get('file'))
        if marker in seen:
            continue
        seen.add(marker)
        out.append(item)
        if len(out) >= MAX_SIMILAR:
            break
    return out


def _status_map(lib_status):
    """库名 → 运行时可加载性。libspec 里的 name 可能是短名（YamlEditLibrary），
    `Library` 里写的可能是全路径（AutoLibrary.yamllib.YamlEditLibrary），两种键都放。"""
    mapping = {}
    for item in lib_status or []:
        key = _lib_key(item.get('name'))
        if not key:
            continue
        status = {'ok': bool(item.get('ok')), 'error': item.get('error') or ''}
        mapping[key] = status
        short = re.split(r'[./]', key)[-1]
        mapping.setdefault(short, status)
    return mapping


def keyword_lookup(workspace, source_file, imports, terms, lib_status=None):
    """按 term 出检索结果：定义在哪、哪个库导出、谁调用过、出错文件有没有导入。"""
    if not workspace or not terms:
        return []
    root = Path(workspace).resolve()
    if not root.is_dir():
        return []
    defs, usages = _scan(str(root), terms)
    libspecs = _scan_libspecs(str(root))
    status_map = _status_map(lib_status)

    resource_imports = set()
    direct_libs = set()
    for imp in imports or []:
        if imp.get('kind') == 'Resource':
            resolved = _resolve_resource(root, source_file, str((root / source_file).parent),
                                        imp.get('target'))
            if resolved:
                resource_imports.add(resolved)
        elif imp.get('kind') == 'Library':
            direct_libs.add(_lib_key(imp.get('target')))

    out = []
    for term in terms:
        key = norm_kw(term)
        if not key:
            continue
        user_defs = defs.get(key, [])
        lib_defs = libspecs.get(key, [])
        entry = {'asked': term, 'found_in_project': bool(user_defs or lib_defs)}
        if user_defs:
            entry['defined_as_user_keyword'] = user_defs[:MAX_LOOKUP_DEFS]
        if lib_defs:
            seen_libs = set()
            libraries = []
            for item in lib_defs:
                if item['library'] in seen_libs:
                    continue
                seen_libs.add(item['library'])
                row = {'library': item['library'], 'libspec': item['libspec']}
                status = status_map.get(_lib_key(item['library']))
                if status is not None:
                    # 探测过才有这个字段：没探到（没有 Python / 参数带变量）就是不写，
                    # 别让模型把「没查」当成「可用」。
                    row['import_ok'] = status['ok']
                    if not status['ok']:
                        row['import_error'] = status['error']
                libraries.append(row)
            entry['defined_in_libraries'] = libraries[:MAX_LOOKUP_DEFS]
            probed = [row for row in libraries if 'import_ok' in row]
            if probed and not any(row['import_ok'] for row in probed):
                # 只有这种情况才能说「这个库在这个环境里加载不了」：它导出的关键字全都不可用。
                entry['library_unavailable'] = True
        if not user_defs and not lib_defs:
            similar = _similar(key, defs, libspecs)
            if similar:
                entry['similar_keywords'] = similar
        if user_defs:
            files = {item['file'] for item in user_defs}
            if source_file and source_file in files:
                entry['imported_by_failing_file'] = 'same_file'
            else:
                entry['imported_by_failing_file'] = any(f in resource_imports for f in files)
        if lib_defs:
            entry['library_imported_by_failing_file'] = any(
                _lib_key(item['library']) in direct_libs for item in lib_defs)
        if usages.get(key):
            entry['used_in'] = usages[key][:MAX_LOOKUP_USAGES]
        out.append(entry)
    return out


# ---------------------------------------------------------------- 变量定义与可写文件

# 变量定义查找上限：够定位就行，给多了提示词会肥。
MAX_VAR_DEFS = 8
MAX_CHAIN_FILES = 40
MAX_CHAIN_DEPTH = 6
VAR_REF_RE = re.compile(r'\$\{([^{}]+)\}')
# 变量名里的下标/属性/扩展：`${x}[0]`、`${x.attr}` 都只看 x 本身。
VAR_EXT_RE = re.compile(r'[\[.].*$')
# Python 顶层赋值：`name = ...`（允许类型注解）；缩进、注释、下划线开头的不算。
PY_ASSIGN_RE = re.compile(r'^([A-Za-z_]\w*)\s*(?::[^=]+)?=\s*(.*)$')
YAML_KEY_RE = re.compile(r'^([A-Za-z_][\w.-]*)\s*:(.*)$')


def var_names_in_line(line):
    """出错行里引用的标量变量名（去重、保持出现顺序；@{} / &{} 不算）。"""
    out = []
    for match in VAR_REF_RE.finditer(str(line or '')):
        name = VAR_EXT_RE.sub('', match.group(1)).strip()
        if not name or any(ch in name for ch in '[]{}'):
            continue
        if name not in out:
            out.append(name)
    return out


def _var_key(name):
    """Robot 变量名不区分大小写、空格和下划线（和 locator_vars.normalize_name 一致）。"""
    return re.sub(r'[\s_]+', '', str(name or '').strip().lower())


def _read_lines(root, rel):
    try:
        return _read_text(root / rel).splitlines()
    except (OSError, ValueError):
        return []


def _file_imports(root, rel):
    """读一个 .robot/.resource 文件的 Settings 段，返回 file_facts 的 imports。"""
    lines = _read_lines(root, rel)
    if not lines:
        return []
    return file_facts(lines).get('imports') or []


def resource_chain(workspace, source_file, imports=None):
    """沿 Resource 导入递归展开的文件（规范相对路径），不含 source_file 自己。

    循环导入、缺失文件、带变量的路径都安全跳过；先 import 的排前面（先定义者优先）。
    """
    if not workspace:
        return []
    root = Path(workspace).resolve()
    if not root.is_dir():
        return []
    start = str(source_file or '').replace('\\', '/')
    queue = [(start, imports if imports is not None else _file_imports(root, start), 1)]
    seen = {start} if start else set()
    out = []
    while queue:
        current, current_imports, depth = queue.pop(0)
        if depth > MAX_CHAIN_DEPTH or len(out) >= MAX_CHAIN_FILES:
            continue
        source_dir = str((root / current).parent) if current else str(root)
        for imp in current_imports or []:
            if imp.get('kind') != 'Resource':
                continue
            resolved = _resolve_resource(root, current, source_dir, imp.get('target'))
            if not resolved or resolved in seen:
                continue
            seen.add(resolved)
            out.append(resolved)
            if len(out) >= MAX_CHAIN_FILES:
                break
            queue.append((resolved, _file_imports(root, resolved), depth + 1))
    return out


def _variables_imports(root, rel, imports):
    """一个文件的 Variables 导入解析成规范相对路径（.py/.yaml/.yml 都保留）。"""
    source_dir = str((root / rel).parent) if rel else str(root)
    out = []
    for imp in imports or []:
        if imp.get('kind') != 'Variables':
            continue
        target = str(imp.get('target') or '').strip().strip('"\'')
        if not target:
            continue
        resolved = _resolve_resource(root, rel, source_dir, target)
        if resolved and resolved not in out:
            out.append(resolved)
    return out


def variable_files(workspace, source_file, imports=None):
    """出错文件可触达的变量来源文件：Resource 链 + 每个文件的 Variables 导入。"""
    if not workspace:
        return []
    root = Path(workspace).resolve()
    if not root.is_dir():
        return []
    start = str(source_file or '').replace('\\', '/')
    start_imports = imports if imports is not None else _file_imports(root, start)
    files = []
    for rel in [start] + resource_chain(workspace, start, start_imports):
        rel_imports = start_imports if rel == start else _file_imports(root, rel)
        for item in _variables_imports(root, rel, rel_imports):
            if item not in files:
                files.append(item)
    return files


def _robot_variable_defs(root, rel, wanted):
    """在一个 .robot/.resource 的 *** Variables *** 段找 ${name} 定义行。

    wanted 是 _var_key(name) 的集合。返回 {key: {name, line, text}}。
    """
    out = {}
    lines = _read_lines(root, rel)
    section = ''
    for no, raw in enumerate(lines, 1):
        head = SECTION_RE.match(raw)
        if head:
            section = head.group(1).strip().lower()
            continue
        if section not in ('variables', 'variable'):
            continue
        stripped = raw.strip()
        if not stripped or stripped.startswith('#') or stripped.startswith('...'):
            continue
        cells = [c.strip() for c in CELL_RE.split(stripped) if c.strip()]
        if not cells or not cells[0].startswith('${') or not cells[0].endswith('}'):
            continue
        name = cells[0][2:-1].strip()
        key = _var_key(name)
        if key in wanted and key not in out:
            out[key] = {'line': no, 'text': raw.rstrip(), 'name': name}
    return out


def _py_variable_defs(root, rel, wanted, loose=None):
    """在 Python 变量文件里找顶层赋值 `name = ...`；先精确（大小写敏感），再按 loose 兜底。"""
    out = {}
    try:
        lines = _read_text(root / rel).splitlines()
    except (OSError, ValueError):
        return out
    for no, raw in enumerate(lines, 1):
        if not raw or raw[0] in (' ', '\t', '#'):
            continue
        match = PY_ASSIGN_RE.match(raw)
        if not match:
            continue
        name = match.group(1)
        if name in wanted and name not in out:
            out[name] = {'line': no, 'text': raw.rstrip(), 'name': name}
    if loose:
        for no, raw in enumerate(lines, 1):
            if not raw or raw[0] in (' ', '\t', '#'):
                continue
            match = PY_ASSIGN_RE.match(raw)
            if not match:
                continue
            name = match.group(1)
            if name.lower() in loose and name not in out:
                out[name] = {'line': no, 'text': raw.rstrip(), 'name': name}
    return out


def _yaml_variable_defs(root, rel, wanted):
    """在 YAML 变量文件里找顶层 `name: value`。"""
    out = {}
    try:
        lines = _read_text(root / rel).splitlines()
    except (OSError, ValueError):
        return out
    for no, raw in enumerate(lines, 1):
        if not raw or raw[0] in (' ', '\t', '#'):
            continue
        match = YAML_KEY_RE.match(raw)
        if not match:
            continue
        name = match.group(1)
        if name in wanted and name not in out:
            out[name] = {'line': no, 'text': raw.rstrip(), 'name': name}
    return out


MAX_SETUP_KEYWORDS = 4
MAX_SETUP_BODY_LINES = 120


def _setup_calls(lines):
    """用例文件 Settings/用例体里 Setup、Teardown、Template 调用的关键字名与行号。"""
    out = []
    section = ''
    for no, raw in enumerate(lines or [], 1):
        head = SECTION_RE.match(raw)
        if head:
            section = head.group(1).strip().lower()
            continue
        stripped = str(raw or '').strip()
        if not stripped or stripped.startswith('#'):
            continue
        cells = [c.strip() for c in CELL_RE.split(stripped) if c.strip()]
        if not cells:
            continue
        label = cells[0].strip()
        norm = re.sub(r'[\s\[\]]+', '', label).lower()
        if section in ('settings', 'setting') and raw[:1] not in (' ', '\t'):
            if norm in ('suitesetup', 'testsetup', 'suiteteardown', 'testteardown', 'testtemplate'):
                if len(cells) > 1 and cells[1] and not cells[1].startswith('#'):
                    out.append({'setting': label, 'name': cells[1], 'call_line': no})
        elif section in ('test cases', 'test case', 'tasks', 'task') and raw[:1] in (' ', '\t'):
            if norm in ('setup', 'teardown', 'template'):
                if len(cells) > 1 and cells[1] and not cells[1].startswith('#'):
                    out.append({'setting': '[%s]' % label.strip('[]'), 'name': cells[1],
                                'call_line': no})
    return out[:MAX_SETUP_KEYWORDS]


def _keyword_body(lines, lineno):
    """从关键字定义行（1-based）截出正文，直到下一个顶层行或新段。"""
    body = []
    for idx in range(lineno - 1, len(lines)):
        raw = lines[idx]
        if idx > lineno - 1 and SECTION_RE.match(raw):
            break
        if idx > lineno - 1 and raw and raw[0] not in (' ', '\t'):
            break
        body.append({'no': idx + 1, 'text': raw})
        if len(body) >= MAX_SETUP_BODY_LINES:
            break
    return body


def setup_keywords(workspace, case_file):
    """顺着用例文件的 Suite/Test Setup 等调用，追到关键字定义、正文和正文里的变量定义。

    Suite Setup 往往调一个写在公共资源里的关键字（如「打开浏览器并登录网管IMS」），
    账号/密码等变量又来自它 Variables 导入的 .py。只给用例文件的话，模型看不到这些，
    只能让用户补充文件。返回 [{setting, name, call_line, file, line, body, variables}]。
    """
    if not workspace or not case_file:
        return []
    root = Path(workspace).resolve()
    if not root.is_dir():
        return []
    start = str(case_file).replace('\\', '/')
    try:
        lines = _read_text(root / start).splitlines()
    except (OSError, ValueError):
        return []
    calls = _setup_calls(lines)
    if not calls:
        return []
    imports = file_facts(lines).get('imports') or []
    chain = [start] + [rel for rel in resource_chain(workspace, start, imports) if rel != start]
    out = []
    scanned = None
    for call in calls:
        want = norm_kw(call.get('name'))
        if not want:
            continue
        found = None
        for rel in chain:
            try:
                rel_lines = _read_text(root / rel).splitlines()
            except (OSError, ValueError):
                continue
            for kw in file_facts(rel_lines).get('defined_keywords') or []:
                if norm_kw(kw.get('name')) == want:
                    found = (rel, rel_lines, int(kw.get('lineno') or 0))
                    break
            if found:
                break
        if not found:
            # 资源链没覆盖到（导入路径带变量等）时，在工作区里兜底找一次定义。
            if scanned is None:
                scanned = _scan(str(root), [c.get('name') for c in calls])[0]
            for item in scanned.get(want) or []:
                rel = item.get('file')
                try:
                    rel_lines = _read_text(root / rel).splitlines()
                except (OSError, ValueError):
                    continue
                found = (rel, rel_lines, int(item.get('line') or 0))
                break
        if not found or not found[2]:
            continue
        rel, rel_lines, lineno = found
        body = _keyword_body(rel_lines, lineno)
        body_text = '\n'.join(row.get('text') or '' for row in body)
        rel_imports = file_facts(rel_lines).get('imports') or []
        try:
            variables = variable_defs(workspace, rel, rel_imports, [body_text])
        except Exception:  # noqa: BLE001 - 变量只是补充材料，查不到不影响
            variables = []
        out.append({
            'setting': call.get('setting') or '',
            'name': call.get('name') or '',
            'call_line': call.get('call_line'),
            'file': rel,
            'line': lineno,
            'body': body,
            'variables': variables,
        })
    return out


def variable_defs(workspace, source_file, imports, lines, names=None):
    """出错行里的 ${变量} 定义在哪：当前文件 Variables 段 → Resource 链 → Variables 导入的 .py/.yaml。

    返回 [{name, file, line, text, kind}]（kind: variables / python / yaml）。
    先定义者优先；同名定义只取第一条。找不到的变量不出现（宁缺毋滥）。
    """
    if not workspace or not lines:
        return []
    root = Path(workspace).resolve()
    if not root.is_dir():
        return []
    start = str(source_file or '').replace('\\', '/')
    line_text = lines[-1] if isinstance(lines, (list, tuple)) else str(lines or '')
    raw_names = list(names or []) or var_names_in_line(line_text)
    if not raw_names:
        return []
    # key（规范化）→ 原始变量名；loose 给 Python 变量文件忽略大小写兜底用。
    wanted = {}
    for name in raw_names:
        wanted.setdefault(_var_key(name), name)
    loose = {key: name for key, name in wanted.items()}
    for name in raw_names:
        loose.setdefault(str(name).strip().lower(), name)

    out = []
    found = set()

    def take(rel, kind, mapping):
        for key, item in mapping.items():
            norm = _var_key(key)
            if norm in found:
                continue
            found.add(norm)
            out.append({
                'name': wanted.get(norm, item.get('name') or key),
                'file': rel, 'line': item['line'], 'text': item['text'], 'kind': kind,
            })

    if start and (root / start).is_file():
        take(start, 'variables', _robot_variable_defs(root, start, set(wanted)))
    chain = []
    if len(found) < len(wanted):
        chain = resource_chain(workspace, start, imports)
        for rel in chain:
            if len(found) >= len(wanted):
                break
            if (root / rel).is_file():
                take(rel, 'variables', _robot_variable_defs(root, rel, set(wanted)))
    if len(found) < len(wanted):
        for rel in variable_files(workspace, start, imports):
            if len(found) >= len(wanted):
                break
            if not (root / rel).is_file():
                continue
            suffix = Path(rel).suffix.lower()
            if suffix == '.py':
                take(rel, 'python', _py_variable_defs(root, rel, set(wanted), loose))
            elif suffix in ('.yaml', '.yml'):
                take(rel, 'yaml', _yaml_variable_defs(root, rel, set(wanted)))
    return out[:MAX_VAR_DEFS]
