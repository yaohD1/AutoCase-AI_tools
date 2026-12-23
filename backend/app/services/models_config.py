# -*- coding: utf-8 -*-
"""opencode 模型配置的唯一读写口。

数据放在项目根的 `opencode.models.json`（已 gitignore，含明文密钥），格式就是
opencode 原生配置，只写 `provider` / `model` 两段，外加一个 opencode 会忽略的
`autocase` 段存 AutoCase 自己的采样参数：

    {
      "model": "cctq-codex/gpt-6-luna",
      "provider": {
        "cctq-codex": {
          "npm": "@ai-sdk/openai",
          "options": {"baseURL": "...", "apiKey": "sk-..."},
          "models": {"gpt-6-luna": {"name": "luna"}},
          "whitelist": ["gpt-6-luna"]        // 只在要砍掉全局模型时才写
        }
      },
      "autocase": {"models": {"cctq-codex/gpt-6-luna": {"temperature": 0.7,
                                                        "maxTokens": 4000,
                                                        "vision": true}}}
    }

三个必须记住的实测结论（1.18.31）：

- 项目级 provider 与全局 `~/.config/opencode/opencode.json` 是**深合并**，所以
  全局有的模型删不掉；要砍只能用 `whitelist`（实测 `opencode models` 立刻只剩
  白名单里的）。`disabled: true` 写在模型上会被 opencode 直接丢弃，不能用。
- `disabled_providers` 能让整个 provider 消失，用于「隐藏整个服务」。
- `OPENCODE_CONFIG` 与工作区自带的 `opencode.json` 是叠加的，所以本文件作为
  额外一层传入即可，不需要把 provider 塞进那份进仓库的配置。
"""
import copy
import json
import os
import threading
import time
from pathlib import Path

import requests

LOCAL_FILE = 'opencode.models.json'
BASE_FILE = 'opencode.json'
RUNTIME_FILE = 'opencode.runtime.json'
DEBUG_RUNTIME_FILE = 'opencode.runtime.debug.json'
MAX_MODELS_PER_PROVIDER = 200
MAX_PROVIDERS = 50

_LOCK = threading.RLock()


class ModelConfigError(Exception):
    """配置读写失败，消息直接给前端看。"""


def project_root():
    return Path(__file__).resolve().parents[3]


def local_path():
    return project_root() / LOCAL_FILE


def base_path():
    return project_root() / BASE_FILE


def runtime_path():
    return project_root() / RUNTIME_FILE


def debug_runtime_path():
    return project_root() / DEBUG_RUNTIME_FILE


def global_path():
    return Path.home() / '.config' / 'opencode' / 'opencode.json'


def mask_key(key):
    """只露前 6 后 4。短 key 全遮，避免「脱敏」成明文。"""
    if not key:
        return None
    key = str(key)
    if len(key) <= 12:
        return '•' * len(key)
    return '%s••••%s' % (key[:6], key[-4:])


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ModelConfigError('读取 %s 失败：%s' % (Path(path).name, exc))


def _write_json(path, data):
    """原子写：先写临时文件再替换，避免半截 JSON 让 opencode 起不来。"""
    path = Path(path)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(str(tmp), str(path))


def _deep_merge(base, extra):
    """对象深合并、数组整体替换——和 opencode 自己合并配置的规则保持一致。"""
    if not isinstance(base, dict) or not isinstance(extra, dict):
        return copy.deepcopy(extra)
    out = copy.deepcopy(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _public_provider(data):
    """去掉密钥再给前端。apiKey 只留掩码，baseURL 留着。"""
    out = {k: copy.deepcopy(v) for k, v in data.items() if k not in ('options',)}
    options = dict(data.get('options') or {})
    key = options.pop('apiKey', None)
    out['options'] = options
    out['has_key'] = bool(key)
    out['key_masked'] = mask_key(key)
    return out


def empty_local():
    return {'$schema': 'https://opencode.ai/config.json', 'provider': {},
            'autocase': {'models': {}}}


def load_local(create=True):
    """读本地配置。首次使用时从全局导一份，避免页面一片空白。"""
    path = local_path()
    if not path.is_file():
        if not create:
            return empty_local()
        data = _import_from_global()
        _write_json(path, data)
        return data
    data = _read_json(path)
    if not isinstance(data, dict):
        raise ModelConfigError('%s 不是一个 JSON 对象' % LOCAL_FILE)
    data.setdefault('provider', {})
    data.setdefault('autocase', {}).setdefault('models', {})
    return data


def _import_from_global():
    """首次初始化：把全局 provider 抄一份过来。

    用户本机的 key 本来就在全局配置里，抄过来开箱即用；此后只维护本地这份，
    改全局不会反过来影响 AutoCase。
    """
    data = empty_local()
    glob = _read_json(global_path())
    providers = glob.get('provider') or {}
    if isinstance(providers, dict) and providers:
        data['provider'] = copy.deepcopy(providers)
    if glob.get('model'):
        data['model'] = glob['model']
    return data


def save_local(data):
    """落盘并让 runtime 配置失效。"""
    with _LOCK:
        _write_json(local_path(), data)
        runtime_path().unlink(missing_ok=True)


# ---------------------------------------------------------------- AI 自愈模型

def default_model():
    """全局默认模型（opencode 的 `model`）。"""
    with _LOCK:
        data = load_local()
    return str(data.get('model') or '').strip()


def healer_model_explicit():
    """单独配的 healer 模型；空字符串表示「跟随全局默认」。"""
    with _LOCK:
        data = load_local()
    return str((data.get('autocase') or {}).get('healer_model') or '').strip()


def healer_model():
    """录制回放里「AI 自愈」用的模型。没单独配就回落到全局默认。

    为什么要单独一个：回放页的 healer 是长链路（跑测试、改文件、重跑），
    实测有些模型能跑单轮但多轮工具调用会返回空，而生成链路的默认模型未必合适。
    这条配置只影响 healer，不动 `model`，免得改一个设置把整条生成链路换掉。
    """
    with _LOCK:
        data = load_local()
    ref = str((data.get('autocase') or {}).get('healer_model') or '').strip()
    return ref or str(data.get('model') or '').strip()


def set_healer_model(ref):
    """保存 healer 模型。空字符串表示「跟随全局默认」。"""
    ref = (ref or '').strip()
    with _LOCK:
        data = load_local()
        autocase = dict(data.get('autocase') or {})
        if not ref:
            autocase.pop('healer_model', None)
        else:
            try:
                known = {str(m.get('id') or '') for m in flat_models(include_hidden=True)}
            except Exception:  # noqa: BLE001 - 读不到列表就不挡保存
                known = set()
            if known and ref not in known:
                raise ModelConfigError('模型不存在：%s。请先在模型服务里添加。' % ref)
            autocase['healer_model'] = ref
        if autocase:
            data['autocase'] = autocase
        else:
            data.pop('autocase', None)
        save_local(data)
    return healer_model()


# ---------------------------------------------------------------- 滑块模型

# 滑块求解必须读图，纯文本模型接了也是白接。所以这里不提供「跟随全局默认」：
# 默认直接指向内置登记好的豆包视觉 provider，用户配了别的就用别的。
SLIDER_DEFAULT_REF = 'doubao-vision/ark-code-latest'


def slider_model_explicit():
    """单独配的滑块模型；空字符串表示「用内置默认」。"""
    with _LOCK:
        data = load_local()
    return str((data.get('autocase') or {}).get('slider_model') or '').strip()


def slider_model():
    """滑块验证码求解用的模型。

    和 healer 的差别只有一处：**不回落全局默认**。全局默认可能是纯文本模型
    （生成链路用的就是这种），拿它去读图只会得到一句「看不懂这张图」，
    而这个错要等 40 秒超时之后才暴露，非常难查。所以宁可在这里返回空，
    让调用方立刻提示「去设置里选一个能看图的模型」。
    """
    ref = slider_model_explicit()
    if ref:
        return ref
    # 内置默认只在那个 provider 真的还在时才返回：用户可能把它删了。
    try:
        known = {str(m.get('id') or '') for m in flat_models(include_hidden=True)}
    except Exception:  # noqa: BLE001 - 读不到列表就当它还在，别把默认值一起弄丢
        known = set()
    return SLIDER_DEFAULT_REF if (not known or SLIDER_DEFAULT_REF in known) else ''


def set_slider_model(ref):
    """保存滑块模型。空字符串表示「回到内置默认」。"""
    ref = (ref or '').strip()
    with _LOCK:
        data = load_local()
        autocase = dict(data.get('autocase') or {})
        if not ref:
            autocase.pop('slider_model', None)
        else:
            try:
                known = {str(m.get('id') or '') for m in flat_models(include_hidden=True)}
            except Exception:  # noqa: BLE001 - 读不到列表就不挡保存
                known = set()
            if known and ref not in known:
                raise ModelConfigError('模型不存在：%s。请先在模型服务里添加。' % ref)
            autocase['slider_model'] = ref
        if autocase:
            data['autocase'] = autocase
        else:
            data.pop('autocase', None)
        save_local(data)
    return slider_model()


# ---------------------------------------------------------------- 生成参数
#
# 这里存的是「录制生成 / AI 分组」这条链路用的参数，和滑块那一套完全分开：
# 滑块读的是 autocase.models[ref] 里的 temperature / maxTokens，并在请求里写死
# thinking:disabled；这里只写 reasoning / thinking / maxOutput，落进 opencode 的
# 模型条目，不会回头影响滑块（滑块慢不慢跟这里无关）。

# 端点返回的档位名。不在这里校验具体值——每个模型支持的不一样，白名单只会把
# 新模型挡在外面；只挡明显不是档位名的东西（空 / 太长 / 带空格）。
_REASONING_MAX_LEN = 16

_UNSET = object()


def _params_of(entry):
    entry = entry or {}
    max_output = entry.get('maxOutput')
    try:
        max_output = int(max_output) if max_output not in (None, '') else None
    except (TypeError, ValueError):
        max_output = None
    return {
        'reasoning': str(entry.get('reasoning') or '').strip() or None,
        'thinking': entry.get('thinking') if isinstance(entry.get('thinking'), bool) else None,
        'maxOutput': max_output,
    }


def model_params(ref):
    """某个 `服务/模型` 的生成参数。没配过就都是 None（= 端点默认）。"""
    ref = (ref or '').strip()
    with _LOCK:
        data = load_local()
    entry = ((data.get('autocase') or {}).get('models') or {}).get(ref)
    return _params_of(entry)


def set_model_params(ref, reasoning=_UNSET, thinking=_UNSET, max_output=_UNSET):
    """保存生成参数。None / 空串表示「回到端点默认」，会把键删掉。

    只动 autocase.models[ref] 的这三个键，别的（temperature / maxTokens / vision）
    原样保留——那是别的调用链路在用的。
    """
    ref = (ref or '').strip()
    if '/' not in ref:
        raise ModelConfigError('模型引用应形如「服务/模型」')
    if reasoning is not _UNSET and reasoning not in (None, ''):
        reasoning = str(reasoning).strip().lower()
        if not reasoning or len(reasoning) > _REASONING_MAX_LEN or ' ' in reasoning:
            raise ModelConfigError('思考强度只能是端点给出的档位名')
    if thinking is not _UNSET and thinking is not None and not isinstance(thinking, bool):
        raise ModelConfigError('深度思考只能是开或关')
    if max_output is not _UNSET and max_output not in (None, ''):
        try:
            max_output = int(max_output)
        except (TypeError, ValueError):
            raise ModelConfigError('最大输出必须是整数') from None
        if max_output <= 0 or max_output > 2_000_000:
            raise ModelConfigError('最大输出要在 1 ~ 2,000,000 之间')
    else:
        max_output = None

    with _LOCK:
        data = load_local()
        entry = data.setdefault('autocase', {}).setdefault('models', {}).setdefault(ref, {})
        if reasoning is not _UNSET:
            if reasoning:
                entry['reasoning'] = str(reasoning).strip().lower()
            else:
                entry.pop('reasoning', None)
        if thinking is not _UNSET:
            if thinking is None:
                entry.pop('thinking', None)
            else:
                entry['thinking'] = bool(thinking)
        if max_output is not _UNSET:
            if max_output:
                entry['maxOutput'] = max_output
            else:
                entry.pop('maxOutput', None)
        if not entry:
            # 全空就把这条记录删掉，别在配置里留一个空对象
            (data.get('autocase', {}).get('models') or {}).pop(ref, None)
        save_local(data)
    return model_params(ref)


# ---------------------------------------------------------------- 模型能力

_CAPS_TTL = 300          # 端点目录缓存 5 分钟：档位不会一天变十次，但换模型要能看见
_CAPS_TIMEOUT = 8
_caps_cache = {}


def _parse_capabilities(item):
    """从 `/models` 的一条记录里取「能配什么」。

    只有方舟这类网关会返回这些字段；OpenAI 兼容中转通常只有 id，此时返回的
    effort / thinking 都是 None，前端据此把思考那两组收起来，而不是瞎猜。
    """
    features = item.get('features') or {}
    thinking = features.get('thinking') or {}
    effort = item.get('effort') or {}
    limits = item.get('token_limits') or {}
    modalities = item.get('modalities') or {}
    return {
        'effort': {
            'levels': [str(v) for v in (effort.get('supported_levels') or [])],
            'default': str(effort.get('default_level') or '') or None,
        } if effort else None,
        'thinking': {'types': [str(v) for v in (thinking.get('types') or [])]} if thinking else None,
        'limits': {
            'context': limits.get('context_window') or item.get('context_window'),
            'output': limits.get('max_output_token_length') or item.get('max_output_tokens'),
        },
        'modalities': {
            'input': list((modalities.get('input_modalities') or [])),
            'output': list((modalities.get('output_modalities') or [])),
        },
        'tools': bool((features.get('tools') or {}).get('function_calling')),
    }


def model_capabilities(ref):
    """问端点这个模型支持哪些参数。

    拿不到不是错误：返回 available=False + reason，前端只显示「端点未声明」，
    参数就按默认走。只有 key / baseURL 缺失这种才是配置问题。
    """
    ref = (ref or '').strip()
    provider_id, _, model_id = ref.partition('/')
    if not provider_id or not model_id:
        raise ModelConfigError('模型引用应形如「服务/模型」')
    raw = _raw_provider(provider_id)
    options = raw.get('options') or {}
    base = str(options.get('baseURL') or '').rstrip('/')
    key = str(options.get('apiKey') or '')
    if not base:
        return {'available': False, 'reason': '这个服务没有配置 Base URL', 'capabilities': None}
    cache_key = (base, model_id)
    now = time.time()
    cached = _caps_cache.get(cache_key)
    if cached and now - cached[0] < _CAPS_TTL:
        return cached[1]

    url = base if base.endswith('/models') else base + '/models'
    try:
        resp = requests.get(url, headers={'Authorization': 'Bearer %s' % key,
                                          'Accept': 'application/json'},
                            timeout=_CAPS_TIMEOUT)
    except requests.RequestException as exc:
        return {'available': False, 'reason': '连不上端点：%s' % str(exc)[:120],
                'capabilities': None}
    if resp.status_code != 200:
        return {'available': False, 'reason': '端点没有返回模型目录（%s）' % resp.status_code,
                'capabilities': None}
    try:
        data = resp.json()
    except ValueError:
        return {'available': False, 'reason': '端点返回的不是 JSON', 'capabilities': None}
    items = data.get('data') if isinstance(data, dict) else data
    item = None
    for row in items or []:
        if isinstance(row, dict) and str(row.get('id') or '') == model_id:
            item = row
            break
    if item is None:
        return {'available': False, 'reason': '端点目录里没有这个模型，参数按默认走',
                'capabilities': None}
    result = {'available': True, 'reason': '', 'capabilities': _parse_capabilities(item)}
    _caps_cache[cache_key] = (now, result)
    return result


# ---------------------------------------------------------------- 视图

def _vision_flag(model, extra):
    """模型能不能收图。

    真相在 opencode 的 `modalities.input`——它也是 opencode 自己判断收不收图依据。
    用户在设置页显式勾过「支持图片」时以勾选为准（runtime 会把勾选同步成 modalities，
    两边最终一致）。都看不出来就算不支持，避免界面写「可看图」、实际被 opencode 拒绝。
    """
    explicit = (extra or {}).get('vision')
    if explicit is not None:
        return bool(explicit)
    inputs = ((model or {}).get('modalities') or {}).get('input') or []
    return 'image' in inputs


def merged_view():
    """全局 + 本地合并后的只读视图，前端就渲染这个。

    source 说明：
      provider.source = local  → 本地文件里定义了（可改可删）
                        global → 只在全局里有（只能砍模型或整个隐藏）
      model.source    = local  → 本地 models 里定义
                        global → 全局带的
    """
    local = load_local()
    glob = _read_json(global_path())
    base = _read_json(base_path())
    local_providers = local.get('provider') or {}
    glob_providers = glob.get('provider') or {}
    base_providers = base.get('provider') or {}
    meta = (local.get('autocase') or {}).get('models') or {}
    disabled_providers = list(local.get('disabled_providers') or [])

    order = list(dict.fromkeys(
        list(glob_providers.keys()) + list(local_providers.keys())))

    providers = []
    for pid in order[:MAX_PROVIDERS]:
        g = glob_providers.get(pid) or {}
        l = local_providers.get(pid) or {}
        merged = _deep_merge(g, l)
        models = merged.get('models') or {}
        # whitelist 是本地的裁剪手段：写了就只认列出来的模型。
        whitelist = l.get('whitelist')
        local_models = l.get('models') or {}
        items = []
        for mid, model in list(models.items())[:MAX_MODELS_PER_PROVIDER]:
            if whitelist is not None and mid not in whitelist:
                continue
            extra = meta.get('%s/%s' % (pid, mid)) or {}
            items.append({
                'id': mid,
                'name': (model or {}).get('name') or mid,
                'source': 'local' if mid in local_models else 'global',
                'vision': _vision_flag(model, extra),
                'temperature': extra.get('temperature'),
                'maxTokens': extra.get('maxTokens'),
            })
        if whitelist is not None:
            # 白名单里可能有全局没有的模型（用户自己补的），也要列出来。
            for mid in whitelist:
                if mid in models:
                    continue
                items.append({'id': mid, 'name': mid, 'source': 'local',
                              'vision': False, 'temperature': None,
                              'maxTokens': None})
        src = 'local' if (l or pid in base_providers) else 'global'
        providers.append({
            'id': pid,
            'source': src,
            'npm': merged.get('npm') or '',
            'base_url': (merged.get('options') or {}).get('baseURL') or '',
            'has_key': bool((merged.get('options') or {}).get('apiKey')),
            'key_masked': mask_key((merged.get('options') or {}).get('apiKey')),
            'whitelist': whitelist,
            'disabled': pid in disabled_providers,
            'models': items,
        })

    default_model = local.get('model') or base.get('model') or ''
    return {
        'default': default_model,
        'providers': providers,
        'file': str(local_path()),
        'from_global': str(global_path()),
        'disabled_providers': disabled_providers,
    }


def flat_models(include_hidden=False):
    """扁平模型列表，给「选模型」的下拉用。id 就是 `provider/model`。"""
    view = merged_view()
    out = []
    for provider in view['providers']:
        if provider.get('disabled') and not include_hidden:
            continue
        for model in provider['models']:
            out.append({
                'id': '%s/%s' % (provider['id'], model['id']),
                'provider': provider['id'],
                'model': model['id'],
                'label': model['name'] or model['id'],
                'vision': model.get('vision', True),
                'temperature': model.get('temperature'),
                'max_tokens': model.get('maxTokens'),
                'api_base': provider.get('base_url') or '',
                'source': model.get('source'),
            })
    return out


# ---------------------------------------------------------------- 写操作

def _require_local_provider(data, pid, allow_global_shadow=False):
    providers = data.setdefault('provider', {})
    if pid not in providers:
        if not allow_global_shadow:
            raise ModelConfigError('服务「%s」不在本地配置里，请先新增' % pid)
        providers[pid] = {}
    return providers[pid]


def upsert_provider(pid, npm='', base_url='', api_key=None, name=None):
    """新增或修改一个 provider。已存在时只改传进来的字段。"""
    pid = (pid or '').strip()
    if not pid or '/' in pid or len(pid) > 64:
        raise ModelConfigError('服务名不能为空、不能带 /，最长 64 字符')
    with _LOCK:
        data = load_local()
        providers = data.setdefault('provider', {})
        current = providers.get(pid) or {}
        if not isinstance(current, dict):
            current = {}
        if name:
            current['name'] = name
        if npm:
            current['npm'] = npm
        elif not current.get('npm'):
            current.setdefault('npm', '@ai-sdk/openai')
        options = dict(current.get('options') or {})
        if base_url:
            options['baseURL'] = base_url.strip()
        if api_key:
            options['apiKey'] = api_key.strip()
        if options:
            current['options'] = options
        current.setdefault('models', {})
        providers[pid] = current
        # 新加的 provider 如果之前在隐藏名单里，顺手放出来。
        disabled = [p for p in (data.get('disabled_providers') or []) if p != pid]
        if disabled:
            data['disabled_providers'] = disabled
        else:
            data.pop('disabled_providers', None)
        save_local(data)
        return merged_view()


def delete_provider(pid):
    """删本地 provider。全局来的只移除本地覆盖，等于「还原成全局的样子」。"""
    with _LOCK:
        data = load_local()
        providers = data.setdefault('provider', {})
        providers.pop(pid, None)
        meta = (data.get('autocase') or {}).get('models') or {}
        for key in [k for k in meta if k.split('/', 1)[0] == pid]:
            meta.pop(key, None)
        default = data.get('model') or ''
        if default.startswith(pid + '/'):
            data.pop('model', None)
        save_local(data)
        return merged_view()


def add_model(pid, model_id, name=None, temperature=None, max_tokens=None,
              vision=True):
    model_id = (model_id or '').strip()
    if not model_id or '/' in model_id or len(model_id) > 128:
        raise ModelConfigError('模型 ID 不能为空、不能带 /，最长 128 字符')
    with _LOCK:
        data = load_local()
        provider = _require_local_provider(data, pid, allow_global_shadow=True)
        models = provider.setdefault('models', {})
        if len(models) >= MAX_MODELS_PER_PROVIDER:
            raise ModelConfigError('单个服务最多 %d 个模型' % MAX_MODELS_PER_PROVIDER)
        models[model_id] = {'name': (name or model_id).strip()}
        # 如果之前用 whitelist 裁过，新模型要一起放进去，否则会被过滤掉。
        if isinstance(provider.get('whitelist'), list):
            if model_id not in provider['whitelist']:
                provider['whitelist'].append(model_id)
        meta = data.setdefault('autocase', {}).setdefault('models', {})
        meta['%s/%s' % (pid, model_id)] = {
            'temperature': temperature,
            'maxTokens': max_tokens,
            'vision': bool(vision),
        }
        save_local(data)
        return merged_view()


def update_model(pid, model_id, name=None, temperature=None, max_tokens=None,
                 vision=None):
    """改展示名 / 采样参数。模型 ID 本身不可改——那等于换了个模型。"""
    with _LOCK:
        data = load_local()
        provider = _require_local_provider(data, pid, allow_global_shadow=True)
        model = (provider.get('models') or {}).get(model_id)
        if isinstance(model, dict):
            if name is not None:
                model['name'] = name or model_id
        elif name is not None:
            provider.setdefault('models', {})[model_id] = {'name': name or model_id}
        meta = data.setdefault('autocase', {}).setdefault('models', {})
        entry = meta.setdefault('%s/%s' % (pid, model_id), {})
        if temperature is not None:
            entry['temperature'] = temperature
        if max_tokens is not None:
            entry['maxTokens'] = max_tokens
        if vision is not None:
            entry['vision'] = bool(vision)
        save_local(data)
        return merged_view()


def _global_model_ids(pid):
    """全局配置里这个服务带了哪些模型 ID。用来判断「删掉本地键会不会被合并回来」。"""
    try:
        glob = _read_json(global_path())
    except ModelConfigError:
        return set()
    prov = ((glob.get('provider') or {}).get(pid) or {})
    return set((prov.get('models') or {}).keys())


def rename_model(pid, model_id, new_id, name=None, temperature=None,
                 max_tokens=None, vision=None):
    """把模型改成另一个 ID，并把引用一起搬过去。

    `provider/model` 这个字符串不只存在于 models 的键上，还被默认模型、healer、
    滑块模型三处引用。只改键会留下三个指向废墟的引用，opencode 那边直接报
    「模型不存在」，而且要等下一次生成才暴露。所以改名和搬引用在同一把锁里做完。

    返回被一起改写的引用名（给界面提示用），没改到任何引用就是空列表。
    """
    new_id = (new_id or '').strip()
    old_id = (model_id or '').strip()
    if not new_id or '/' in new_id or len(new_id) > 128:
        raise ModelConfigError('模型 ID 不能为空、不能带 /，最长 128 字符')
    if new_id == old_id:
        update_model(pid, old_id, name=name, temperature=temperature,
                     max_tokens=max_tokens, vision=vision)
        return []
    with _LOCK:
        data = load_local()
        provider = _require_local_provider(data, pid, allow_global_shadow=True)
        models = provider.setdefault('models', {})
        if old_id not in models:
            raise ModelConfigError('模型「%s」不在本项目配置里，无法改名' % old_id)
        if new_id in models:
            raise ModelConfigError('这个服务下已经有模型「%s」了' % new_id)

        entry = models.pop(old_id)
        if isinstance(entry, dict):
            # 显示名还是旧 ID 时跟着改；用户自己起过名字就别动，那是他写的。
            current = str(entry.get('name') or '').strip()
            if name is not None:
                entry['name'] = (name or new_id).strip()
            elif not current or current == old_id:
                entry['name'] = new_id
        else:
            entry = {'name': (name or new_id).strip()}
        models[new_id] = entry

        # 全局配置里也有同名模型时，删掉本地键它马上会被深合并回来，旧 ID 还留在
        # 列表里。这种情况只能改用 whitelist 裁剪（opencode 只认名单里的）：把当前
        # 全部模型列进去、把旧 ID 换掉。没写 whitelist 就不动，免得平白收窄可用集合。
        glob_ids = _global_model_ids(pid)
        legacy = provider.get('whitelist')
        if old_id in glob_ids:
            current = [m['id'] for p in merged_view()['providers'] if p['id'] == pid
                       for m in p['models']]
            keep = [mid for mid in current if mid != old_id]
            if new_id not in keep:
                keep.append(new_id)
            provider['whitelist'] = keep
        elif isinstance(legacy, list):
            if old_id in legacy:
                legacy[legacy.index(old_id)] = new_id
            elif new_id not in legacy:
                legacy.append(new_id)

        old_key = '%s/%s' % (pid, old_id)
        new_key = '%s/%s' % (pid, new_id)
        meta = data.setdefault('autocase', {}).setdefault('models', {})
        row = meta.pop(old_key, None)
        if not isinstance(row, dict):
            row = {}
        if temperature is not None:
            row['temperature'] = temperature
        if max_tokens is not None:
            row['maxTokens'] = max_tokens
        if vision is not None:
            row['vision'] = bool(vision)
        row.setdefault('vision', True)
        meta[new_key] = row

        moved = []
        if str(data.get('model') or '').strip() == old_key:
            data['model'] = new_key
            moved.append('默认模型')
        autocase = data.setdefault('autocase', {})
        if str(autocase.get('healer_model') or '').strip() == old_key:
            autocase['healer_model'] = new_key
            moved.append('自愈模型')
        if str(autocase.get('slider_model') or '').strip() == old_key:
            autocase['slider_model'] = new_key
            moved.append('滑块模型')
        save_local(data)
        return moved


def remove_model(pid, model_id):
    """删模型。

    全局带的模型删不掉（深合并会合并回来），只能写 whitelist 把它排除；本地定义的
    直接删。两种都做了，调用方不用关心来源。
    """
    with _LOCK:
        data = load_local()
        glob = _read_json(global_path())
        in_global = model_id in (((glob.get('provider') or {}).get(pid) or {})
                                 .get('models') or {})
        provider = _require_local_provider(data, pid, allow_global_shadow=True)
        models = provider.setdefault('models', {})
        models.pop(model_id, None)

        if in_global:
            # 用白名单表达「这个服务只要剩下的这些」。
            keep = [m for m in ((glob.get('provider') or {}).get(pid) or {}).get('models', {})
                    if m != model_id]
            current = provider.get('whitelist')
            if isinstance(current, list):
                keep = [m for m in current if m != model_id]
            keep += [m for m in models if m not in keep]
            provider['whitelist'] = keep
        elif isinstance(provider.get('whitelist'), list):
            provider['whitelist'] = [m for m in provider['whitelist'] if m != model_id]

        meta = data.setdefault('autocase', {}).setdefault('models', {})
        meta.pop('%s/%s' % (pid, model_id), None)
        default = data.get('model') or ''
        if default == '%s/%s' % (pid, model_id):
            data.pop('model', None)
        if not models and not provider.get('whitelist') and not in_global:
            data['provider'].pop(pid, None)
        save_local(data)
        return merged_view()


def set_provider_hidden(pid, hidden):
    """整个 provider 隐藏/恢复，用 opencode 的 disabled_providers。"""
    with _LOCK:
        data = load_local()
        names = [p for p in (data.get('disabled_providers') or []) if p != pid]
        if hidden:
            names.append(pid)
        if names:
            data['disabled_providers'] = names
        else:
            data.pop('disabled_providers', None)
        save_local(data)
        return merged_view()


def set_default(value):
    """设默认模型，值形如 `provider/model`。"""
    with _LOCK:
        data = load_local()
        if value:
            provider, _, model = value.partition('/')
            exists = any(p['id'] == provider and any(m['id'] == model for m in p['models'])
                         for p in merged_view()['providers'])
            if not exists:
                raise ModelConfigError('模型「%s」不存在' % value)
            data['model'] = value
        else:
            data.pop('model', None)
        save_local(data)
        return merged_view()


# ---------------------------------------------------------------- 解析

class ResolvedModel(object):
    """给 case_generator / oc_text 用的轻量对象。

    保持和原来 AIConfig 一样的属性名，调用方按属性取模型信息即可。
    """

    def __init__(self, provider, model, api_key, api_base, temperature,
                 max_tokens, supports_vision, ref):
        self.id = ref
        self.ref = ref
        self.provider = provider
        self.model = model
        self.api_key = api_key
        self.api_base = api_base
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.supports_vision = supports_vision

    def to_dict(self):
        return {'id': self.id, 'provider': self.provider, 'model': self.model,
                'api_base': self.api_base, 'has_key': bool(self.api_key),
                'temperature': self.temperature, 'max_tokens': self.max_tokens,
                'supports_vision': self.supports_vision}


def resolve(ref=None):
    """把 `provider/model`（或只给 provider）解析成可直接发请求的模型。

    不传 ref 时用配置里的默认模型。找不到返回 None，由调用方给出可读的报错。
    """
    view = merged_view()
    local = load_local(create=False)
    meta = (local.get('autocase') or {}).get('models') or {}
    target = ref or view.get('default') or ''
    provider_id, _, model_id = str(target).partition('/')

    by_id = {p['id']: p for p in view['providers'] if not p.get('disabled')}
    provider = by_id.get(provider_id)
    if provider is None:
        # 只给了 provider 名（旧数据里 config_id 可能就是这么存的）
        provider = next((p for p in by_id.values()
                         if p['id'] == str(target) and p['models']), None)
    if provider is None or not provider['models']:
        return None

    model = next((m for m in provider['models'] if m['id'] == model_id), None)
    if model is None:
        model = provider['models'][0]

    # key / baseURL 要读原始值，不能读掩码后的视图。
    raw = _raw_provider(provider_id)
    extra = meta.get('%s/%s' % (provider_id, model['id'])) or {}
    return ResolvedModel(
        provider=provider_id,
        model=model['id'],
        api_key=(raw.get('options') or {}).get('apiKey'),
        api_base=(raw.get('options') or {}).get('baseURL'),
        temperature=extra.get('temperature'),
        max_tokens=extra.get('maxTokens'),
        supports_vision=model.get('vision', False),
        ref='%s/%s' % (provider_id, model['id']),
    )


def _raw_provider(pid):
    glob = _read_json(global_path())
    local = load_local(create=False)
    return _deep_merge((glob.get('provider') or {}).get(pid) or {},
                       (local.get('provider') or {}).get(pid) or {})


# ---------------------------------------------------------------- 测试连通

# 探针固定一句招呼：模型必然有话可回，输入又能压到个位数 token。实测一次
# 20 token 上下（输入 7、输出 13），按最贵的价位算也只要几厘钱。
_PROBE_TEXT = 'hi'
_PROBE_MAX_TOKENS = 16
# (连接, 读) 两段超时。读超时按两帧间隔算；给到 30s 是因为部分模型冷启动
# 就要十几秒，但再长用户会以为页面卡死——他等的是一条提示，不是一次生成。
_CONNECT_TIMEOUT = (10, 30)


def _connect_hint(status, code):
    """把状态码翻成一句排查方向。

    界面只丢一个 400 或 401，用户没有下手的地方。这里补的是「往哪查」，
    不替服务端复述错误——服务端自己的 code / message 会原样带出去。
    """
    if not status:
        return '请求未到达服务端：检查主机名是否可达、代理与 TLS 设置。'
    if status in (401, 403):
        # 403 不一定是鉴权：DashScope 把「免费额度用完 / 仅免费额度模式」也报成 403
        # （AllocationQuota.FreeTierOnly）。说成「密钥失效」会让人去重填一个本来就对的 Key。
        code_text = str(code or '').lower()
        if 'quota' in code_text or 'freetier' in code_text or 'balance' in code_text:
            return '额度不足：这个模型不在免费额度内或额度已用完，需在服务商控制台充值，或关掉「仅免费额度」。'
        return '密钥未通过鉴权：可能已失效、被撤销，或与服务所在区域不匹配。'
    if status == 404:
        # 404 有两种，含义完全不同：
        #   1) 路径不对 —— Base URL 少了 /v1 或指到了别的端点；
        #   2) 路径对、但没有这个模型 —— DashScope 这类网管把模型名错误报成
        #      404 + model_not_found。
        # 以前一律按「路径不存在」提示，实测填产品名（Qwen2.5-VL）时会被引去改
        # 一个本来就对的 Base URL，越改越远。
        if 'model' in str(code or '').lower():
            return '模型名不存在：要填服务商接口里的 model ID（如 qwen-vl-plus），不是产品名。'
        return '接口路径不存在：Base URL 应指向 OpenAI 兼容接口的根路径，通常以 /v1 结尾。'
    if status == 429:
        return '请求被限流：稍后重试；持续出现时检查账号配额。'
    if status == 400:
        if str(code or '') == 'InvalidSubscription':
            return '账号订阅无效或已过期，需在服务商控制台续订后再试。'
        return '请求未被接受：常见原因为模型名不受该端点支持，或账号订阅状态异常。'
    if status and status >= 500:
        return '服务端内部错误：与本地配置无关，可稍后重试。'
    return ''


def _tokens_of(usage):
    """把服务商的 usage 归一成三档；缺失的档位留 None，不要拿 0 冒充。"""
    if not isinstance(usage, dict):
        return None
    prompt = usage.get('prompt_tokens')
    completion = usage.get('completion_tokens')
    total = usage.get('total_tokens')
    if total is None and (prompt is not None or completion is not None):
        total = (prompt or 0) + (completion or 0)
    if prompt is None and completion is None and total is None:
        return None
    return {'prompt': prompt, 'completion': completion, 'total': total}


def _split_error(resp):
    """取服务端自己给的 code / message，拿不到再退回截断的原文。

    网关报错常常是一整段 JSON，原文直接丢给用户等于什么都没说。
    """
    try:
        body = (resp.text or '').strip()
    except Exception:  # noqa: BLE001 - 响应体读不出来时不应再抛
        body = ''
    code = ''
    message = ''
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if isinstance(data, dict):
        err = data.get('error')
        if isinstance(err, dict):
            code = str(err.get('code') or '')
            message = str(err.get('message') or '')
        elif isinstance(err, str):
            message = err
        if not message:
            message = str(data.get('message') or data.get('msg') or '')
        if not code:
            code = str(data.get('code') or '')
    return {
        'status': resp.status_code,
        'code': code[:80],
        'error': (message or body or '服务端未返回可读信息')[:500],
        'detail': body[:500],
    }


def _stream_once(url, key, model, with_usage):
    """发一次流式请求，量首字与总耗时。

    返回键固定：ok / ttft_ms / total_ms / usage / reply / streamed /
    status / code / error / detail。
    """
    payload = {
        'model': model,
        'messages': [{'role': 'user', 'content': _PROBE_TEXT}],
        'max_tokens': _PROBE_MAX_TOKENS,
        'stream': True,
    }
    if with_usage:
        payload['stream_options'] = {'include_usage': True}
    started = time.perf_counter()
    try:
        resp = requests.post(
            url,
            headers={'Authorization': 'Bearer %s' % key,
                     'Content-Type': 'application/json',
                     'Accept': 'text/event-stream'},
            json=payload, timeout=_CONNECT_TIMEOUT, stream=True,
        )
    except requests.RequestException as exc:
        return {'ok': False, 'ttft_ms': None,
                'total_ms': int((time.perf_counter() - started) * 1000),
                'usage': None, 'reply': '', 'streamed': False,
                'status': 0, 'code': '',
                'error': '%s：%s' % (type(exc).__name__, str(exc)[:300]),
                'detail': ''}

    try:
        if resp.status_code != 200:
            out = _split_error(resp)
            out.update({'ok': False, 'ttft_ms': None,
                        'total_ms': int((time.perf_counter() - started) * 1000),
                        'usage': None, 'reply': '', 'streamed': False})
            return out

        ttft = None
        usage = None
        parts = []
        frames = 0
        raw = []
        try:
            for line in resp.iter_lines(decode_unicode=True):
                if not line:
                    continue
                line = line.strip()
                if not line.startswith('data:'):
                    raw.append(line)
                    continue
                body = line[5:].strip()
                if body == '[DONE]':
                    break
                try:
                    chunk = json.loads(body)
                except ValueError:
                    continue
                if not isinstance(chunk, dict):
                    continue
                frames += 1
                err = chunk.get('error')
                if err:
                    code = err.get('code') if isinstance(err, dict) else ''
                    message = err.get('message') if isinstance(err, dict) else str(err)
                    return {'ok': False, 'ttft_ms': ttft,
                            'total_ms': int((time.perf_counter() - started) * 1000),
                            'usage': None, 'reply': ''.join(parts), 'streamed': True,
                            'status': 200, 'code': str(code or ''),
                            'error': str(message or '')[:500],
                            'detail': json.dumps(chunk, ensure_ascii=False)[:500]}
                for choice in (chunk.get('choices') or []):
                    if not isinstance(choice, dict):
                        continue
                    delta = choice.get('delta') or {}
                    # 推理模型首帧可能只有 reasoning_content，同样算「已开始输出」。
                    piece = delta.get('content') or delta.get('reasoning_content')
                    if not piece:
                        continue
                    if ttft is None:
                        ttft = int((time.perf_counter() - started) * 1000)
                    parts.append(str(piece))
                if isinstance(chunk.get('usage'), dict):
                    usage = chunk['usage']
        finally:
            resp.close()

        total_ms = int((time.perf_counter() - started) * 1000)
        # 少数网关无视 stream 参数、直接回一整个 JSON：按非流式处理，不算失败。
        if frames == 0 and raw:
            try:
                whole = json.loads('\n'.join(raw))
            except ValueError:
                whole = None
            if isinstance(whole, dict):
                for choice in (whole.get('choices') or []):
                    message = (choice or {}).get('message') or {}
                    piece = message.get('content')
                    if piece:
                        parts.append(str(piece))
                if isinstance(whole.get('usage'), dict):
                    usage = whole['usage']
                if parts and ttft is None:
                    ttft = total_ms

        reply = ''.join(parts).strip()
        if not reply and frames == 0 and not raw:
            return {'ok': False, 'ttft_ms': None, 'total_ms': total_ms,
                    'usage': None, 'reply': '', 'streamed': False,
                    'status': 200, 'code': '',
                    'error': '服务端返回 200，但响应体为空。',
                    'detail': ''}
        return {'ok': True, 'ttft_ms': ttft, 'total_ms': total_ms,
                'usage': usage, 'reply': reply[:120], 'streamed': frames > 0,
                'status': 200, 'code': '', 'error': '', 'detail': ''}
    finally:
        try:
            resp.close()
        except Exception:  # noqa: BLE001 - 已关闭或底层连接已断
            pass


def _connect_result(ok, provider, model, url, out, note=''):
    status = out.get('status') or 0
    code = out.get('code') or ''
    return {
        'success': bool(ok),
        'provider': provider,
        'model': model,
        'url': url,
        'status': status,
        'code': code,
        'error': out.get('error') or '',
        'detail': out.get('detail') or '',
        'hint': _connect_hint(status, code) if not ok else '',
        'ttft_ms': out.get('ttft_ms'),
        'total_ms': out.get('total_ms') or 0,
        'tokens': _tokens_of(out.get('usage')),
        'reply': out.get('reply') or '',
        'streamed': bool(out.get('streamed')),
        'note': note,
    }


def test_connection(provider_id, model_id=None, api_key=None, base_url=None):
    """发一次最小流式请求，测连通并量首字 / 总耗时 / token 用量。

    为什么走流式：真实生成时用户感知的是「多久出现第一个字」，长输出下这个值
    与总耗时能差一个数量级。顺带还能让服务端在末帧回 usage。
    key 与 baseURL 以合并配置为准，允许弹窗里临时覆盖（还没保存时也能测）。
    """
    raw = _raw_provider(provider_id) if provider_id else {}
    options = raw.get('options') or {}
    key = api_key or options.get('apiKey')
    base = (base_url or options.get('baseURL') or '').rstrip('/')
    model = model_id
    if not model:
        models = list((raw.get('models') or {}).keys())
        model = models[0] if models else ''

    def bail(message):
        return {'success': False, 'provider': provider_id or '', 'model': model or '',
                'url': '', 'status': 0, 'code': '', 'error': message, 'detail': '',
                'hint': '', 'ttft_ms': None, 'total_ms': 0, 'tokens': None,
                'reply': '', 'streamed': False, 'note': ''}

    # opencode 自带的免费模型（如 opencode/beam-free）不出现在任何一份配置里，
    # 它们由 opencode 自己的网关托管。这里必须单独说清：否则会报「尚未填写
    # API Key」，让人去翻一个根本没有 Key 字段的服务。
    #
    # 但「还没保存的新服务」是另一回事：弹窗里把 baseURL / Key 一起带过来时，
    # 就该按临时配置发一次请求。以前这里一律按「配置里查不到」拒绝，等于把
    # 新增服务的测试堵死——而新增时恰恰最需要先测一次。
    if not raw and not (base and key):
        return bail('该服务不在本地或全局配置中，可能由 opencode 内置托管，无法直接测试。')
    if not key:
        return bail('尚未填写 API Key。')
    if not base:
        return bail('尚未填写 Base URL。')
    if not model:
        return bail('请填写要测试的模型名，例如 qwen-vl-plus。')

    url = base if base.endswith('/chat/completions') else base + '/chat/completions'
    out = _stream_once(url, key, model, with_usage=True)
    note = ''
    if (not out.get('ok') and out.get('status') == 400
            and 'stream_options' in (out.get('detail') or '').lower()):
        # 只在这一个参数被点名时重试：它只影响能否取回 usage，不该让一次
        # 本来连通的测试判成失败。
        out = _stream_once(url, key, model, with_usage=False)
        if out.get('ok'):
            note = '服务端未接受 stream_options，已省略该参数重试；本次无 token 用量。'
    return _connect_result(out.get('ok'), provider_id or '', model, url, out, note)


# 模型名里的这些词几乎总意味着「能读图」。只用来给下拉列表打个标、
# 勾选加模型时预置「多模态」开关，判错了用户自己改一下就行，不参与任何校验。
_VISION_WORDS = ('vl', 'vision', 'omni', 'image', 'multimodal')


def _guess_vision(model_id):
    parts = [p for p in model_id.lower().replace('_', '-').replace('.', '-').split('-') if p]
    return any(word in parts for word in _VISION_WORDS)


def list_remote_models(provider_id, api_key=None, base_url=None):
    """拉服务商的 `GET {base}/models` 目录。

    纯只读，不产生 token 消耗。存在的意义是：OpenAI 兼容网关的模型名无法靠猜
    （同一家的 `Qwen2.5-VL` 是产品名、`qwen3.5-omni-flash` 才是请求名），
    而不带模型的请求一律 400/404。把目录拉回来让人选，比反复试错便宜得多。
    """
    raw = _raw_provider(provider_id) if provider_id else {}
    options = raw.get('options') or {}
    key = api_key or options.get('apiKey')
    base = (base_url or options.get('baseURL') or '').rstrip('/')

    def bail(message, status=0, code='', hint=''):
        return {'success': False, 'models': [], 'count': 0, 'status': status,
                'code': code, 'error': message, 'hint': hint}

    if not key:
        return bail('尚未填写 API Key。')
    if not base:
        return bail('尚未填写 Base URL。')

    url = base if base.endswith('/models') else base + '/models'
    try:
        resp = requests.get(url, headers={'Authorization': 'Bearer %s' % key,
                                          'Accept': 'application/json'},
                            timeout=_CONNECT_TIMEOUT)
    except requests.RequestException as exc:
        return bail('%s：%s' % (type(exc).__name__, str(exc)[:300]),
                    hint=_connect_hint(0, ''))

    if resp.status_code != 200:
        out = _split_error(resp)
        return bail(out['error'], out['status'], out['code'],
                    _connect_hint(out['status'], out['code']))

    try:
        data = resp.json()
    except ValueError:
        return bail('服务端返回的不是 JSON，可能不是 OpenAI 兼容接口。')

    items = data.get('data') if isinstance(data, dict) else data
    if not isinstance(items, list):
        items = []
    seen = set()
    models = []
    for item in items:
        if isinstance(item, dict):
            mid = item.get('id') or item.get('model') or ''
        elif isinstance(item, str):
            mid = item
        else:
            mid = ''
        mid = str(mid).strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        models.append({'id': mid, 'vision': _guess_vision(mid)})
    # 能读图的排前面：滑块/验证码这类场景要的就是它们，195 条里翻找太费劲。
    models.sort(key=lambda m: (not m['vision'], m['id']))
    return {'success': True, 'models': models, 'count': len(models),
            'status': 200, 'code': '', 'error': '', 'hint': ''}


# ---------------------------------------------------------------- 运行时配置

def _sync_modalities(providers, local):
    """把「支持图片」开关翻译成 opencode 认的 `modalities`。

    设置页只存 `autocase.models['provider/model'].vision`，但 opencode 判断能不能
    收图看的是模型条目的 `modalities.input` 里有没有 `image`——没有就直接回
    「当前模型不支持图像输入」，连请求都不发。所以写 runtime 时补这一层，
    不要求用户手改 JSON。

    只对「用户显式设置过 vision」的模型生效：没设置过的保持 opencode 自己的判断，
    免得把人家本来就支持的模型误标成纯文本。
    """
    meta = (local.get('autocase') or {}).get('models') or {}
    for ref, entry in meta.items():
        vision = (entry or {}).get('vision')
        if vision is None:
            continue
        provider_id, _, model_id = str(ref).partition('/')
        model = ((providers.get(provider_id) or {}).get('models') or {}).get(model_id)
        if not isinstance(model, dict):
            continue
        modalities = dict(model.get('modalities') or {})
        inputs = [item for item in (modalities.get('input') or ['text'])]
        if vision:
            if 'image' not in inputs:
                inputs.append('image')
        else:
            inputs = [item for item in inputs if item != 'image'] or ['text']
        modalities['input'] = inputs
        modalities.setdefault('output', ['text'])
        model['modalities'] = modalities


def _sync_generation_params(providers, local):
    """把生成参数写进 opencode 的模型条目。

    写的是 `options.reasoningEffort` 和 `limit.output`，不是模型级的顶层键：
    opencode 的配置 schema 会把模型条目的未知顶层键丢掉（实测 `reasoningEffort`
    写在模型级会被吃），`options` 是自由字段，会原样交给 provider。

    深度思考关 = `reasoning_effort: none`。没有这个档位的模型，前端不会显示开关，
    所以这里不用再兜底。
    """
    meta = (local.get('autocase') or {}).get('models') or {}
    for ref, entry in meta.items():
        if not isinstance(entry, dict):
            continue
        reasoning = str(entry.get('reasoning') or '').strip()
        thinking = entry.get('thinking')
        max_output = entry.get('maxOutput')
        if not reasoning and thinking is None and not max_output:
            continue
        provider_id, _, model_id = str(ref).partition('/')
        model = ((providers.get(provider_id) or {}).get('models') or {}).get(model_id)
        if not isinstance(model, dict):
            continue
        level = 'none' if thinking is False else (reasoning or None)
        if level:
            options = dict(model.get('options') or {})
            options['reasoningEffort'] = level
            model['options'] = options
        if max_output:
            try:
                limit = dict(model.get('limit') or {})
                limit['output'] = int(max_output)
                model['limit'] = limit
            except (TypeError, ValueError):
                pass



def runtime_config(include_debug_mcp=False):
    """把 opencode.json 和本地模型配置合成一份，给 OPENCODE_CONFIG 用。

    为什么不直接把 provider 写进 opencode.json：那份文件进仓库，密钥会跟着进去。
    为什么不在 /tmp 生成：配置里的 `{file:.opencode/prompts/...}` 是相对配置文件
    所在目录解析的，挪走会让 agent 提示词全部加载失败。

    ``include_debug_mcp=True`` 只给 ``TextWorker`` 的常驻 serve 用：额外挂上调试页面
    查询 MCP。其他生成/录制链路仍写普通 runtime，避免无谓拉起这个子进程。
    """
    with _LOCK:
        base = _read_json(base_path())
        if not base:
            # 没有基础配置时不要把 agent/mcp 弄没：直接退回原文件，provider
            # 由全局配置兜底。宁可模型少一个，也不能让生成链路起不来。
            return base_path()
        local = load_local()
        merged = dict(base)
        merged['provider'] = _deep_merge(base.get('provider') or {},
                                         local.get('provider') or {})
        _sync_modalities(merged['provider'], local)
        _sync_generation_params(merged['provider'], local)
        if local.get('model'):
            merged['model'] = local['model']
        if local.get('disabled_providers'):
            merged['disabled_providers'] = list(local['disabled_providers'])
        if include_debug_mcp:
            from app.services import debug_mcp_bridge
            mcp = dict(merged.get('mcp') or {})
            mcp[debug_mcp_bridge.SERVER_NAME] = debug_mcp_bridge.config_entry(project_root())
            merged['mcp'] = mcp
        path = debug_runtime_path() if include_debug_mcp else runtime_path()
        _write_json(path, merged)
        return path


def model_refs():
    """所有 `provider/model` 形式的可选值，给前端下拉和校验用。"""
    return [m['id'] for m in flat_models()]


def vision_refs():
    """能读图的模型，给滑块 / 验证码的模型下拉用。

    这两个步骤都要把截图交给模型，选到纯文本模型只会得到一句「看不懂这张图」，
    而这个错要等 40 秒超时之后才暴露 —— 从下拉里点错一个，排查成本极高。
    所以只列明确标了 `vision: true` 的（`vision` 缺省按 true 处理，老配置不会被误杀）。
    """
    return [m['id'] for m in flat_models() if m.get('vision')]
