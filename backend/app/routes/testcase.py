import json
import os
import re
from flask import Blueprint, request, jsonify, current_app
from datetime import datetime
from app.models import (
    db, TestCase, Image, Project, Sprint, PendingModule,
    AutomationConfig, AutomationGeneration
)
from app.services import models_config
from app.services.case_generator import CaseGenerator
from app.services.oc_text import TextError

testcase_bp = Blueprint('testcase', __name__)

@testcase_bp.route('/projects', methods=['GET'])
def get_projects():
    projects = Project.query.order_by(Project.created_at.desc()).all()
    return jsonify({'projects': [p.to_dict() for p in projects]}), 200

@testcase_bp.route('/projects', methods=['POST'])
def create_project():
    data = request.get_json()
    name = data.get('name')
    description = data.get('description', '')
    
    if not name:
        return jsonify({'error': 'Project name required'}), 400

    name = name.strip()
    existing = Project.query.filter_by(name=name).first()
    if existing:
        return jsonify({'error': 'Project name already exists'}), 409

    project = Project(name=name, description=description)
    db.session.add(project)
    db.session.commit()
    
    return jsonify({'success': True, 'project': project.to_dict()}), 201

@testcase_bp.route('/projects/<project_id>', methods=['GET'])
def get_project(project_id):
    project = Project.query.get(project_id)
    if not project:
        return jsonify({'error': 'Project not found'}), 404
    
    return jsonify({'project': project.to_dict()}), 200

@testcase_bp.route('/projects/<project_id>', methods=['PUT'])
def update_project(project_id):
    project = Project.query.get(project_id)
    if not project:
        return jsonify({'error': 'Project not found'}), 404
    data = request.get_json()
    name = data.get('name', '').strip()
    if name and name != project.name:
        existing = Project.query.filter_by(name=name).first()
        if existing:
            return jsonify({'error': 'Project name already exists'}), 409
        project.name = name
    if 'description' in data:
        project.description = data.get('description', '')
    db.session.commit()
    return jsonify({'project': project.to_dict()}), 200

@testcase_bp.route('/projects/<project_id>', methods=['DELETE'])
def delete_project(project_id):
    project = Project.query.get(project_id)
    if not project:
        return jsonify({'error': 'Project not found'}), 404
    try:
        archive_paths = []
        sprints = Sprint.query.filter_by(project_id=project_id).all()
        for sprint in sprints:
            TestCase.query.filter_by(sprint_id=sprint.id).delete()
            Image.query.filter_by(sprint_id=sprint.id).delete()
            db.session.delete(sprint)
        TestCase.query.filter_by(project_id=project_id).delete()
        Image.query.filter_by(project_id=project_id).delete()
        PendingModule.query.filter_by(project_id=project_id).delete()
        AutomationConfig.query.filter_by(project_id=project_id).delete()
        generations = AutomationGeneration.query.filter_by(project_id=project_id).all()
        for generation in generations:
            archive_paths.append(os.path.join(current_app.config['EXPORT_FOLDER'], f'automation_{generation.id}.zip'))
            db.session.delete(generation)
        db.session.delete(project)
        db.session.commit()
        for archive in archive_paths:
            if os.path.exists(archive):
                os.remove(archive)
        return jsonify({'success': True}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 500

@testcase_bp.route('/analyze-image', methods=['POST'])
def analyze_image():
    data = request.get_json()
    image_id = data.get('image_id')
    image_ids = data.get('image_ids')
    config_id = data.get('config_id') or data.get('provider')
    provider = data.get('provider', 'kimi')
    description = data.get('description', '')
    
    if not image_id and not image_ids:
        return jsonify({'error': 'image_id or image_ids required'}), 400
    
    # 模型来自「设置 → 模型服务」里的 opencode 配置。config_id 现在就是
    # `provider/model`；老调用方只传 provider 时退一步按服务名解析。
    resolved = models_config.resolve(config_id) or models_config.resolve(provider)
    if not resolved:
        return jsonify({'error': '没有可用的模型，请先在「设置 → 模型服务」里配置'}), 404

    try:
        generator = CaseGenerator(resolved, project_id=data.get('project_id'))
        if image_ids and len(image_ids) > 1:
            paths = []
            for iid in image_ids:
                img = Image.query.get(iid)
                if not img:
                    return jsonify({'error': f'Image {iid} not found'}), 404
                paths.append(img.file_path)
            modules = generator.analyze_images(paths, description)
        else:
            iid = image_id or (image_ids[0] if image_ids else None)
            if not iid:
                return jsonify({'error': 'No image provided'}), 400
            image = Image.query.get(iid)
            if not image:
                return jsonify({'error': 'Image not found'}), 404
            modules = generator.analyze_image(image.file_path, description)
        return jsonify({'success': True, 'modules': modules}), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@testcase_bp.route('/generate', methods=['POST'])
def generate_testcases():
    data = request.get_json()
    image_id = data.get('image_id')
    image_ids = data.get('image_ids')
    project_id = data.get('project_id')
    provider = data.get('provider', 'deepseek')
    config_id = data.get('config_id')
    case_types = data.get('case_types', ['functional', 'ui', 'boundary', 'exception'])
    case_count = data.get('case_count', 10)
    description = data.get('description', '')
    modules = data.get('modules', None)
    smart_mode = data.get('smart_mode', False)
    sprint_id = data.get('sprint_id', '')
    use_vision = data.get('use_vision', False)
    generated_at = data.get('generated_at')
    
    if not project_id:
        return jsonify({'error': 'project_id required'}), 400
    if not image_id and not modules and not image_ids:
        return jsonify({'error': 'image_id, image_ids or modules required'}), 400
    
    image_paths = []
    first_image = None
    if image_id:
        first_image = Image.query.get(image_id)
        if first_image:
            image_paths.append(first_image.file_path)
    if image_ids:
        for iid in image_ids:
            img = Image.query.get(iid)
            if img:
                image_paths.append(img.file_path)
                if not first_image:
                    first_image = img
    
    resolved = models_config.resolve(config_id) or models_config.resolve(provider)
    if not resolved:
        return jsonify({'error': '没有可用的模型，请先在「设置 → 模型服务」里配置'}), 404

    try:
        generator = CaseGenerator(resolved, project_id=project_id)
        is_smart = smart_mode or not case_types or len(case_types) == 0
        actual_vision = use_vision and bool(image_paths) and generator.supports_vision
        if modules:
            testcases = generator.generate_from_modules(modules, case_types, case_count, description, is_smart, image_paths if actual_vision else None)
        else:
            if not image_paths:
                return jsonify({'error': 'No valid image found'}), 400
            testcases = generator.generate(image_paths[0], case_types, case_count, description)
        
        image_source_val = ''
        image_id_val = ''
        if modules and len(modules) > 0:
            mid = modules[0].get('image_id')
            if mid:
                img = Image.query.get(mid)
                if img:
                    image_source_val = img.filename
                    image_id_val = mid
        if not image_source_val and image_paths:
            img = Image.query.filter_by(file_path=image_paths[0]).first()
            if img:
                image_source_val = img.filename
                image_id_val = img.id
        
        ts = None
        if generated_at:
            try:
                ts = datetime.fromisoformat(generated_at)
            except Exception:
                ts = datetime.utcnow()
        else:
            ts = datetime.utcnow()
        
        for case_data in testcases:
            testcase = TestCase(
                project_id=project_id,
                module=case_data.get('module', ''),
                test_point=case_data.get('test_point', ''),
                title=case_data.get('title', ''),
                priority=case_data.get('priority', 'P2'),
                preconditions=case_data.get('preconditions', ''),
                steps=json.dumps(case_data.get('steps', []), ensure_ascii=False),
                expected=case_data.get('expected', ''),
                case_type=case_data.get('case_type', 'functional'),
                image_source=image_source_val,
                image_id=image_id_val,
                ai_provider=provider,
                status='pending',
                sprint_id=sprint_id,
                created_at=ts
            )
            db.session.add(testcase)
        
        db.session.commit()
        
        return jsonify({
            'success': True,
            'count': len(testcases)
        }), 201
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500

def _resolve_images(image_id=None, image_ids=None):
    """把 image_id / image_ids 解析成本地路径，返回 (paths, 第一张 Image 记录)。"""
    paths, first = [], None
    if image_id:
        first = Image.query.get(image_id)
        if first:
            paths.append(first.file_path)
    for iid in (image_ids or []):
        img = Image.query.get(iid)
        if img:
            paths.append(img.file_path)
            if not first:
                first = img
    return paths, first


def _save_cases(project_id, sprint_id, cases, first_image, provider, generated_at=None):
    """把用例写库。两段式链路用这一份，字段和老 /generate 保持一致。"""
    image_source_val = first_image.filename if first_image else ''
    image_id_val = first_image.id if first_image else ''
    ts = datetime.utcnow()
    if generated_at:
        try:
            ts = datetime.fromisoformat(generated_at)
        except Exception:
            ts = datetime.utcnow()

    for case_data in cases:
        db.session.add(TestCase(
            project_id=project_id,
            module=case_data.get('module', ''),
            test_point=case_data.get('test_point', ''),
            title=case_data.get('title', ''),
            priority=case_data.get('priority', 'P2'),
            preconditions=case_data.get('preconditions', ''),
            steps=json.dumps(case_data.get('steps', []), ensure_ascii=False),
            expected=case_data.get('expected', ''),
            case_type=case_data.get('case_type', 'functional'),
            image_source=image_source_val,
            image_id=image_id_val,
            ai_provider=provider,
            status='pending',
            sprint_id=sprint_id,
            created_at=ts,
        ))
    db.session.commit()
    return len(cases)


def _save_modules(project_id, sprint_id, image_id, modules):
    """按用户确认的模块清单写模块库。

    老流程靠「模块审批」把模块写进 pending_modules；新流程里弹窗确认本身就是审批，
    所以这里直接落 approved，否则「查看模块列表」那张表会空掉。
    """
    seen = {}
    for module in modules:
        name = str(module.get('module') or '').replace('模块：', '').strip()
        if not name:
            continue
        seen[name] = module

    for name, module in seen.items():
        query = PendingModule.query.filter_by(project_id=project_id, module=name)
        if sprint_id:
            query = query.filter_by(sprint_id=sprint_id)
        existing = query.first()
        fields = {
            'ui_elements': _join(module.get('ui_elements')),
            'function_description': str(module.get('function_description') or ''),
            'interaction_flow': str(module.get('interaction_flow') or ''),
            'test_focus': _join(module.get('test_focus')),
            'case_types': ','.join(module.get('case_types') or []),
            'case_count': module.get('case_count') or 10,
            'smart_mode': bool(module.get('smart_mode')),
            'status': 'approved',
        }
        if existing:
            for key, value in fields.items():
                setattr(existing, key, value)
            existing.updated_at = datetime.utcnow()
            continue
        db.session.add(PendingModule(
            project_id=project_id,
            sprint_id=sprint_id or '',
            image_id=image_id or '',
            module=name,
            **fields
        ))
    db.session.commit()


def _join(value):
    if isinstance(value, (list, tuple)):
        return ', '.join(str(v) for v in value if str(v).strip())
    return str(value or '')


@testcase_bp.route('/analyze-session', methods=['POST'])
def analyze_session():
    """分析原型并挂起会话：返回模块和令牌，用户改完再调 /generate-session。

    会话留着是为了第二轮不用重传图片、模型也记得自己刚拆过什么。
    令牌丢了或会话过期都不要紧，生成接口会自己降级成「新开会话 + 重发图」。
    """
    data = request.get_json() or {}
    image_id = data.get('image_id')
    image_ids = data.get('image_ids')
    config_id = data.get('config_id')
    description = data.get('description', '')

    if not image_id and not image_ids:
        return jsonify({'error': 'image_id or image_ids required'}), 400

    image_paths, _ = _resolve_images(image_id, image_ids)
    if not image_paths:
        return jsonify({'error': 'Image not found'}), 404

    resolved = models_config.resolve(config_id)
    if not resolved:
        return jsonify({'error': '没有可用的模型，请先在「设置 → 模型服务」里配置'}), 404

    try:
        generator = CaseGenerator(resolved, project_id=data.get('project_id'))
        modules, token = generator.analyze_in_session(image_paths, description)
        return jsonify({'success': True, 'modules': modules, 'token': token}), 200
    except TextError as exc:
        return jsonify({'error': str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        return jsonify({'error': '分析失败：%s' % str(exc)}), 500


@testcase_bp.route('/generate-session', methods=['POST'])
def generate_session():
    """接续挂起的会话，按用户确认的模块清单生成并落库。"""
    data = request.get_json() or {}
    project_id = data.get('project_id')
    sprint_id = data.get('sprint_id', '')
    token = data.get('token')
    modules = data.get('modules') or []
    config_id = data.get('config_id')
    description = data.get('description', '')
    generated_at = data.get('generated_at')

    if not project_id:
        return jsonify({'error': 'project_id required'}), 400
    if not modules:
        return jsonify({'error': 'modules required'}), 400

    image_paths, first_image = _resolve_images(data.get('image_id'), data.get('image_ids'))
    resolved = models_config.resolve(config_id)
    if not resolved:
        return jsonify({'error': '没有可用的模型，请先在「设置 → 模型服务」里配置'}), 404

    generator = CaseGenerator(resolved, project_id=project_id)
    try:
        cases, meta = generator.generate_in_session(token, modules, description, image_paths)
    except TextError as exc:
        return jsonify({'error': str(exc)}), 400

    count = _save_cases(project_id, sprint_id, cases, first_image, resolved.ref, generated_at)
    _save_modules(project_id, sprint_id, first_image.id if first_image else '', modules)
    return jsonify(dict(success=True, count=count, **meta)), 201


@testcase_bp.route('/cases', methods=['GET'])
def get_testcases():
    project_id = request.args.get('project_id')
    case_type = request.args.get('case_type')
    status = request.args.get('status')
    sprint_id = request.args.get('sprint_id')
    image_id = request.args.get('image_id')

    query = TestCase.query

    if project_id:
        query = query.filter_by(project_id=project_id)
    if case_type:
        query = query.filter_by(case_type=case_type)
    if status:
        query = query.filter_by(status=status)
    if sprint_id:
        query = query.filter_by(sprint_id=sprint_id)
    if image_id:
        query = query.filter_by(image_id=image_id)

    testcases = query.order_by(TestCase.created_at.desc()).all()
    
    pending_count = 0
    if project_id:
        pq = TestCase.query.filter_by(project_id=project_id, status='pending')
        if sprint_id:
            pq = pq.filter_by(sprint_id=sprint_id)
        pending_count = pq.count()
    
    image_options = []
    if project_id:
        images_with_cases = db.session.query(TestCase.image_id).filter(
            TestCase.project_id == project_id,
            TestCase.image_id.isnot(None),
            TestCase.image_id != ''
        ).distinct().all()
        image_ids = [r[0] for r in images_with_cases if r[0]]
        if image_ids:
            imgs = Image.query.filter(Image.id.in_(image_ids)).all()
            for img in imgs:
                first_case = TestCase.query.filter_by(image_id=img.id).order_by(TestCase.created_at.asc()).first()
                tc_time = None
                if first_case and first_case.created_at:
                    from app.models.testcase import _beijing_time
                    bt = _beijing_time(first_case.created_at)
                    if bt:
                        tc_time = bt.isoformat()
                image_options.append({
                    'image_id': img.id,
                    'name': img.original_name or img.filename,
                    'time': tc_time
                })
        image_options.sort(key=lambda x: x.get('time') or '', reverse=True)
    
    return jsonify({
        'testcases': [tc.to_dict() for tc in testcases],
        'pending_count': pending_count,
        'image_options': image_options
    }), 200

def _manual_steps(raw):
    """把手动填写的步骤统一成字符串列表；兼容列表、JSON 数组和多行文本。"""
    items = []
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str) and raw.strip():
        text = raw.strip()
        if text.startswith('['):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    items = parsed
            except ValueError:
                pass
        if not items:
            items = text.splitlines()
    cleaned = []
    for item in items:
        line = str(item or '').strip()
        line = re.sub(r'^步骤\d*[：:]\s*', '', line)
        line = re.sub(r'^\d+\s*[.、)）]\s*', '', line).strip()
        if line:
            cleaned.append(line)
    return cleaned


@testcase_bp.route('/cases', methods=['POST'])
def create_testcase():
    """手动创建一条用例（例如 AI 执行用例里的「保存为用例」）。直接落为已通过。"""
    data = request.get_json(silent=True) or {}
    project_id = str(data.get('project_id') or '').strip()
    sprint_id = str(data.get('sprint_id') or '').strip()
    title = str(data.get('title') or '').strip()
    if not project_id:
        return jsonify({'error': '请选择项目'}), 400
    if not Project.query.get(project_id):
        return jsonify({'error': '项目不存在'}), 404
    if not sprint_id:
        return jsonify({'error': '请选择迭代'}), 400
    sprint = Sprint.query.get(sprint_id)
    if not sprint or sprint.project_id != project_id:
        return jsonify({'error': '迭代不存在或不属于该项目'}), 400
    if not title:
        return jsonify({'error': '用例标题不能为空'}), 400
    steps = _manual_steps(data.get('steps'))
    if not steps:
        return jsonify({'error': '测试步骤不能为空'}), 400
    testcase = TestCase(
        project_id=project_id,
        sprint_id=sprint_id,
        module=str(data.get('module') or '').strip(),
        test_point=str(data.get('test_point') or '').strip(),
        title=title,
        priority=str(data.get('priority') or 'P2').strip() or 'P2',
        preconditions=str(data.get('preconditions') or '').strip(),
        steps=json.dumps(steps, ensure_ascii=False),
        expected=str(data.get('expected') or '').strip(),
        case_type=str(data.get('case_type') or 'functional').strip() or 'functional',
        status='approved',
    )
    db.session.add(testcase)
    db.session.commit()
    return jsonify({'success': True, 'testcase': testcase.to_dict()}), 201


@testcase_bp.route('/cases/<case_id>', methods=['GET'])
def get_testcase(case_id):
    testcase = TestCase.query.get(case_id)
    if not testcase:
        return jsonify({'error': 'Testcase not found'}), 404
    
    return jsonify({'testcase': testcase.to_dict()}), 200

@testcase_bp.route('/cases/<case_id>', methods=['PUT'])
def update_testcase(case_id):
    testcase = TestCase.query.get(case_id)
    if not testcase:
        return jsonify({'error': 'Testcase not found'}), 404
    
    data = request.get_json()
    
    for key, value in data.items():
        if hasattr(testcase, key):
            setattr(testcase, key, value)
    
    db.session.commit()
    
    return jsonify({'success': True, 'testcase': testcase.to_dict()}), 200


@testcase_bp.route('/pending-modules/approved', methods=['GET'])
def get_approved_modules():
    project_id = request.args.get('project_id')
    sprint_id = request.args.get('sprint_id')
    image_id = request.args.get('image_id')
    
    query = PendingModule.query.filter_by(status='approved')
    if project_id:
        query = query.filter_by(project_id=project_id)
    if sprint_id:
        query = query.filter_by(sprint_id=sprint_id)
    if image_id:
        query = query.filter_by(image_id=image_id)
    
    modules = query.order_by(PendingModule.created_at.desc()).all()
    result = []
    for m in modules:
        d = m.to_dict()
        if m.image_id:
            img = Image.query.get(m.image_id)
            d['image_filename'] = img.filename if img else None
        else:
            d['image_filename'] = None
        result.append(d)
    
    image_options = []
    if project_id:
        from app.models.testcase import _beijing_time
        id_rows = db.session.query(PendingModule.image_id).filter(
            PendingModule.project_id == project_id,
            PendingModule.status == 'approved',
            PendingModule.image_id.isnot(None),
            PendingModule.image_id != ''
        ).distinct().all()
        im_ids = [r[0] for r in id_rows if r[0]]
        if im_ids:
            imgs = Image.query.filter(Image.id.in_(im_ids)).all()
            for img in imgs:
                first_mod = PendingModule.query.filter_by(image_id=img.id, status='approved').order_by(PendingModule.created_at.asc()).first()
                mod_time = None
                if first_mod and first_mod.created_at:
                    bt = _beijing_time(first_mod.created_at)
                    if bt:
                        mod_time = bt.isoformat()
                image_options.append({
                    'image_id': img.id,
                    'name': img.original_name or img.filename,
                    'time': mod_time
                })
            image_options.sort(key=lambda x: x.get('time') or '', reverse=True)
    
    return jsonify({'modules': result, 'image_options': image_options}), 200


@testcase_bp.route('/pending-modules', methods=['GET'])
def get_pending_modules():
    project_id = request.args.get('project_id')
    sprint_id = request.args.get('sprint_id')
    
    query = PendingModule.query.filter_by(status='pending')
    if project_id:
        query = query.filter_by(project_id=project_id)
    if sprint_id:
        query = query.filter_by(sprint_id=sprint_id)
    
    modules = query.order_by(PendingModule.created_at.asc()).all()
    result = []
    for m in modules:
        d = m.to_dict()
        if m.image_id:
            img = Image.query.get(m.image_id)
            d['image_filename'] = img.filename if img else None
        else:
            d['image_filename'] = None
        result.append(d)
    return jsonify({'modules': result}), 200


@testcase_bp.route('/pending-modules/<module_id>/approve', methods=['POST'])
def approve_pending_module(module_id):
    mod = PendingModule.query.get(module_id)
    if not mod:
        return jsonify({'error': 'Module not found'}), 404
    
    data = request.get_json()
    if data:
        for key in ['module', 'ui_elements', 'function_description', 'interaction_flow', 'test_focus', 'case_types', 'case_count', 'smart_mode']:
            if key in data:
                setattr(mod, key, data[key])
    
    mod.status = 'approved'
    mod.updated_at = datetime.utcnow()
    db.session.commit()
    
    return jsonify({'success': True, 'module': mod.to_dict()}), 200


@testcase_bp.route('/pending-modules/<module_id>/fail', methods=['POST'])
def fail_pending_module(module_id):
    mod = PendingModule.query.get(module_id)
    if not mod:
        return jsonify({'error': 'Module not found'}), 404
    
    mod.status = 'failed'
    mod.updated_at = datetime.utcnow()
    db.session.commit()
    
    return jsonify({'success': True, 'module': mod.to_dict()}), 200


@testcase_bp.route('/pending-modules', methods=['POST'])
def save_pending_modules():
    data_list = request.get_json()
    if not data_list or not isinstance(data_list, list):
        return jsonify({'error': 'Array of modules required'}), 400
    
    saved = []
    for d in data_list:
        mod = PendingModule(
            project_id=d.get('project_id', ''),
            sprint_id=d.get('sprint_id', ''),
            image_id=d.get('image_id', ''),
            module=d.get('module', ''),
            ui_elements=d.get('ui_elements', ''),
            function_description=d.get('function_description', ''),
            interaction_flow=d.get('interaction_flow', ''),
            test_focus=d.get('test_focus', ''),
            case_types=d.get('case_types', ''),
            case_count=d.get('case_count', 10),
            smart_mode=d.get('smart_mode', False),
            status='pending'
        )
        db.session.add(mod)
        saved.append(mod)
    
    db.session.commit()
    return jsonify({'success': True, 'count': len(saved)}), 201

@testcase_bp.route('/cases/<case_id>', methods=['DELETE'])
def delete_testcase(case_id):
    testcase = TestCase.query.get(case_id)
    if not testcase:
        return jsonify({'error': 'Testcase not found'}), 404
    
    db.session.delete(testcase)
    db.session.commit()
    
    return jsonify({'success': True}), 200

@testcase_bp.route('/cases/batch-delete', methods=['POST'])
def batch_delete_testcases():
    data = request.get_json()
    ids = data.get('ids', [])
    
    if not ids:
        return jsonify({'error': 'No testcase ids provided'}), 400
    
    try:
        count = 0
        for id in ids:
            testcase = TestCase.query.get(id)
            if testcase:
                db.session.delete(testcase)
                count += 1
        
        db.session.commit()
        
        return jsonify({
            'success': True,
            'deleted_count': count,
            'message': f'Successfully deleted {count} testcases'
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 500


@testcase_bp.route('/pending-modules/batch-delete', methods=['POST'])
def batch_delete_pending_modules():
    data = request.get_json()
    ids = data.get('ids', [])
    if not ids:
        return jsonify({'error': 'No module ids provided'}), 400
    try:
        count = 0
        for mid in ids:
            mod = PendingModule.query.get(mid)
            if mod:
                db.session.delete(mod)
                count += 1
        db.session.commit()
        return jsonify({'success': True, 'deleted_count': count}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': str(e)}), 500


@testcase_bp.route('/cases/pending', methods=['GET'])
def get_pending_testcases():
    project_id = request.args.get('project_id')
    sprint_id = request.args.get('sprint_id')

    query = TestCase.query.filter_by(status='pending')

    if project_id:
        query = query.filter_by(project_id=project_id)
    if sprint_id:
        query = query.filter_by(sprint_id=sprint_id)

    testcases = query.order_by(TestCase.created_at.desc()).all()

    images = []
    if project_id and testcases:
        filenames = list(set(tc.image_source for tc in testcases if tc.image_source))
        if filenames:
            project_images = Image.query.filter(
                Image.project_id == project_id,
                Image.filename.in_(filenames)
            ).all()
            images = [img.to_dict() for img in project_images]

    stats_query = TestCase.query
    if project_id:
        stats_query = stats_query.filter_by(project_id=project_id)
    if sprint_id:
        stats_query = stats_query.filter_by(sprint_id=sprint_id)

    pending_count = stats_query.filter_by(status='pending').count() if project_id else 0
    failed_count = stats_query.filter_by(status='failed').count() if project_id else 0
    total_gen_count = stats_query.filter(TestCase.ai_provider.isnot(None)).count() if project_id else 0

    return jsonify({
        'testcases': [tc.to_dict() for tc in testcases],
        'images': images,
        'counts': {
            'pending': pending_count,
            'failed': failed_count,
            'total_generated': total_gen_count
        }
    }), 200


@testcase_bp.route('/cases/<case_id>/approve', methods=['POST'])
def approve_testcase(case_id):
    testcase = TestCase.query.get(case_id)
    if not testcase:
        return jsonify({'error': 'Testcase not found'}), 404

    data = request.get_json()

    editable_fields = ['module', 'test_point', 'title', 'priority',
                       'preconditions', 'steps', 'expected', 'case_type']
    for field in editable_fields:
        if field in data:
            setattr(testcase, field, data[field])

    testcase.status = 'approved'
    testcase.updated_at = datetime.utcnow()

    db.session.commit()

    return jsonify({'success': True, 'testcase': testcase.to_dict()}), 200


@testcase_bp.route('/cases/<case_id>/fail', methods=['POST'])
def fail_testcase(case_id):
    testcase = TestCase.query.get(case_id)
    if not testcase:
        return jsonify({'error': 'Testcase not found'}), 404

    testcase.status = 'failed'
    testcase.updated_at = datetime.utcnow()

    db.session.commit()

    return jsonify({'success': True, 'testcase': testcase.to_dict()}), 200
