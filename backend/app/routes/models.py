# -*- coding: utf-8 -*-
"""模型服务配置接口。

前端只跟这里打交道，不直接读写 JSON。所有写操作都走 models_config 的原子写，
成功后统一返回最新的合并视图，省得前端再请求一次。
"""
from flask import Blueprint, jsonify, request

from app.services import models_config
from app.services.models_config import ModelConfigError

models_bp = Blueprint('models', __name__)


def _fail(exc):
    return jsonify({'error': str(exc)}), 400


def _view(extra=None):
    view = models_config.merged_view()
    view['models'] = models_config.flat_models()
    view['refs'] = models_config.model_refs()
    if extra:
        view.update(extra)
    return jsonify(view), 200


@models_bp.route('/models', methods=['GET'])
def list_models():
    """合并视图：全局 + 本地的 provider，带 source 和掩码后的 key。"""
    try:
        return _view()
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/providers', methods=['POST'])
def create_provider():
    data = request.get_json(silent=True) or {}
    provider = (data.get('provider') or '').strip()
    if not provider:
        return jsonify({'error': '请填写服务名'}), 400
    try:
        models_config.upsert_provider(
            provider,
            npm=(data.get('npm') or '').strip(),
            base_url=(data.get('base_url') or '').strip(),
            api_key=(data.get('api_key') or '').strip() or None,
            name=(data.get('name') or '').strip() or None,
        )
        return _view()
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/providers/<provider>', methods=['PUT'])
def update_provider(provider):
    data = request.get_json(silent=True) or {}
    try:
        models_config.upsert_provider(
            provider,
            npm=(data.get('npm') or '').strip(),
            base_url=(data.get('base_url') or '').strip(),
            # 留空表示不改，和旧页面的习惯一致。
            api_key=(data.get('api_key') or '').strip() or None,
            name=(data.get('name') or '').strip() or None,
        )
        return _view()
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/providers/<provider>', methods=['DELETE'])
def drop_provider(provider):
    """删本地定义。全局带的 provider 会「还原」成全局原样，不会真的消失。"""
    try:
        models_config.delete_provider(provider)
        return _view()
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/providers/<provider>/hidden', methods=['POST'])
def hide_provider(provider):
    data = request.get_json(silent=True) or {}
    try:
        models_config.set_provider_hidden(provider, bool(data.get('hidden')))
        return _view()
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/providers/<provider>/models', methods=['POST'])
def create_model(provider):
    data = request.get_json(silent=True) or {}
    try:
        models_config.add_model(
            provider,
            data.get('model') or '',
            name=data.get('name'),
            temperature=data.get('temperature'),
            max_tokens=data.get('max_tokens'),
            vision=bool(data.get('vision', True)),
        )
        return _view()
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/providers/<provider>/models/<path:model>', methods=['PATCH'])
def update_model(provider, model):
    data = request.get_json(silent=True) or {}
    try:
        models_config.update_model(
            provider, model,
            name=data.get('name'),
            temperature=data.get('temperature'),
            max_tokens=data.get('max_tokens'),
            vision=data.get('vision'),
        )
        return _view()
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/providers/<provider>/models/<path:model>/rename', methods=['POST'])
def rename_model(provider, model):
    """改模型 ID，连带默认模型 / 自愈 / 滑块三处引用一起搬。"""
    data = request.get_json(silent=True) or {}
    try:
        moved = models_config.rename_model(
            provider, model,
            data.get('model') or '',
            name=data.get('name'),
            temperature=data.get('temperature'),
            max_tokens=data.get('max_tokens'),
            vision=data.get('vision'),
        )
        return _view({'renamed_refs': moved})
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/providers/<provider>/models/<path:model>', methods=['DELETE'])
def drop_model(provider, model):
    try:
        models_config.remove_model(provider, model)
        return _view()
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/default', methods=['PUT'])
def set_default_model():
    data = request.get_json(silent=True) or {}
    try:
        models_config.set_default((data.get('model') or '').strip())
        return _view()
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/healer', methods=['GET'])
def get_healer_model():
    """录制回放里「AI 自愈」用的模型。

    和全局默认模型分开：healer 是长链路（跑测试、改文件、重跑），
    实测有些模型单轮能跑、多轮工具调用却返回空，换一个不该把整条生成链路也换掉。
    """
    try:
        explicit = models_config.healer_model_explicit()
        return jsonify({
            'model': models_config.healer_model(),
            'explicit': explicit,
            'default': models_config.default_model(),
            'refs': models_config.model_refs(),
        }), 200
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/healer', methods=['PUT'])
def set_healer_model():
    data = request.get_json(silent=True) or {}
    try:
        models_config.set_healer_model((data.get('model') or '').strip())
        return jsonify({
            'model': models_config.healer_model(),
            'explicit': models_config.healer_model_explicit(),
            'default': models_config.default_model(),
            'refs': models_config.model_refs(),
        }), 200
    except ModelConfigError as exc:
        return _fail(exc)


def _slider_view():
    """滑块 / 验证码的模型视图。

    `refs` 只给能读图的模型：这两步都要把截图交给模型，下拉里混进纯文本模型
    会让人选到一个「看不懂这张图」的，而这个错要等 40 秒超时之后才暴露。
    但当前值如果就是手工配的纯文本模型，也要原样带上 —— 否则下拉显示空白，
    看起来像「没配置」，反而更难查。
    """
    current = models_config.slider_model()
    refs = models_config.vision_refs()
    if current and current not in refs:
        refs = refs + [current]
    return {
        'model': current,
        'explicit': models_config.slider_model_explicit(),
        'builtin': models_config.SLIDER_DEFAULT_REF,
        'refs': refs,
    }


@models_bp.route('/models/slider', methods=['GET'])
def get_slider_model():
    """滑块 / 验证码用的视觉模型。

    和 healer 分开：这个必须能读图，所以不跟随全局默认（全局默认可能是纯文本模型）。
    `builtin` 里给的是内置的豆包视觉引用，前端据此提示「没配就是它」。
    """
    try:
        return jsonify(_slider_view()), 200
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/slider', methods=['PUT'])
def set_slider_model():
    data = request.get_json(silent=True) or {}
    try:
        models_config.set_slider_model((data.get('model') or '').strip())
        return jsonify(_slider_view()), 200
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/params', methods=['GET'])
def get_model_params():
    """某个模型的生成参数 + 端点声明的可配档位。

    只给「录制生成 / AI 分组」这条链路用；滑块那一套是直连请求，不受这里影响。
    端点没有声明能力（中转多数如此）时 available=False，前端只显示默认值。
    """
    ref = (request.args.get('ref') or '').strip()
    try:
        caps = models_config.model_capabilities(ref)
        return jsonify({
            'ref': ref,
            'params': models_config.model_params(ref),
            'capabilities': caps.get('capabilities'),
            'available': bool(caps.get('available')),
            'reason': caps.get('reason') or '',
        }), 200
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/params', methods=['PUT'])
def save_model_params():
    data = request.get_json(silent=True) or {}
    ref = (data.get('ref') or '').strip()
    try:
        params = models_config.set_model_params(
            ref,
            reasoning=data.get('reasoning'),
            thinking=data.get('thinking'),
            max_output=data.get('maxOutput'),
        )
        # 重建运行时配置：下一次生成会起新的 serve，正在跑的那次不受影响。
        try:
            models_config.runtime_config()
        except ModelConfigError:
            pass
        return jsonify({'ref': ref, 'params': params,
                        'hint': '下次生成生效'}), 200
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/test', methods=['POST'])
def test_model():
    data = request.get_json(silent=True) or {}
    provider = (data.get('provider') or '').strip()
    try:
        result = models_config.test_connection(
            provider,
            model_id=(data.get('model') or '').strip() or None,
            api_key=(data.get('api_key') or '').strip() or None,
            base_url=(data.get('base_url') or '').strip() or None,
        )
        return jsonify(result), 200
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/remote', methods=['POST'])
def remote_models():
    """拉服务商的模型目录（只读，不消耗 token）。

    和 /models/test 一样接受 `base_url` / `api_key` 临时覆盖，所以新增服务
    在保存之前就能先看看这个网关到底挂了哪些模型。
    """
    data = request.get_json(silent=True) or {}
    provider = (data.get('provider') or '').strip()
    try:
        result = models_config.list_remote_models(
            provider,
            api_key=(data.get('api_key') or '').strip() or None,
            base_url=(data.get('base_url') or '').strip() or None,
        )
        return jsonify(result), 200
    except ModelConfigError as exc:
        return _fail(exc)


@models_bp.route('/models/apply', methods=['POST'])
def apply_models():
    """重建运行时配置。

    正在跑的 opencode serve 不会热加载，这里只负责把合并文件重新写好并清掉旧的，
    serve 的重启交给下一次生成（每次生成都会重新起）。前端据此提示用户。
    """
    try:
        path = models_config.runtime_config()
        return jsonify({'success': True, 'runtime': str(path),
                        'hint': '正在运行的会话需要重新开始才会用新模型'}), 200
    except ModelConfigError as exc:
        return _fail(exc)
