"""
AI Prompts API - 管理和组装 AI System Prompt
"""
from flask import Blueprint, jsonify, request
from infrastructure.supabase_client import SupabaseManager
from typing import List, Dict, Any

# 创建 Blueprint
ai_prompts_bp = Blueprint('ai_prompts', __name__)

# 缓存
_prompt_cache = {
    'version': None,
    'assembled_prompt': None,
    'modules': None
}


def get_prompt_version() -> str:
    """获取当前 prompt 版本（基于最新更新时间）"""
    try:
        manager = SupabaseManager()
        result = manager.client.table('ai_prompt_modules')\
            .select('updated_at')\
            .eq('is_active', True)\
            .order('updated_at', desc=True)\
            .limit(1)\
            .execute()

        if result.data:
            return result.data[0]['updated_at']
        return 'v1.0.0'
    except:
        return 'v1.0.0'


def load_materials_dynamic() -> str:
    """从数据库动态加载材料信息"""
    try:
        manager = SupabaseManager()
        result = manager.client.table('core_materials')\
            .select('material_name, saturation_flux_density, manufacturer, description')\
            .eq('is_active', True)\
            .order('is_default', desc=True)\
            .order('material_name')\
            .execute()

        if not result.data:
            return ""

        # 生成材料表格
        materials_table = "### 可用材料及参数\n\n"
        materials_table += "| 材料名称 | 饱和磁通密度 Bs (T) | 推荐 Bmax 范围 (T) | 说明 |\n"
        materials_table += "|---------|-------------------|------------------|------|\n"

        for mat in result.data:
            name = mat['material_name']
            bs = mat.get('saturation_flux_density') or 0.48
            bmax_min = round(bs * 0.4, 2)
            bmax_max = round(bs * 0.75, 2)
            desc = mat.get('description', '')

            materials_table += f"| {name} | {bs} | {bmax_min} - {bmax_max} | {desc} |\n"

        return materials_table

    except Exception as e:
        print(f"[ERROR] Failed to load materials: {e}")
        return ""


def assemble_system_prompt() -> str:
    """组装完整的 System Prompt"""
    try:
        manager = SupabaseManager()

        # 读取所有激活的模块，按 priority 排序
        result = manager.client.table('ai_prompt_modules')\
            .select('category, title, content, priority')\
            .eq('is_active', True)\
            .order('priority')\
            .execute()

        if not result.data:
            return "# System prompt not configured"

        prompt_parts = []

        for module in result.data:
            content = module['content']

            # 如果是材料模块，动态生成内容
            if module['category'] == 'materials':
                materials_content = load_materials_dynamic()
                if materials_content:
                    # 替换占位符
                    content = content.replace(
                        '<!-- 此部分由后端从 core_materials 表动态生成 -->',
                        ''
                    )
                    # 替换材料表格
                    if '### 可用材料及参数' in content:
                        # 只保留表格之后的部分
                        parts = content.split('### 可用材料及参数')
                        after_table_idx = parts[1].find('\n\n###') if len(parts) > 1 else -1
                        if after_table_idx > 0:
                            after_table = parts[1][after_table_idx:]
                        else:
                            after_table = ''
                        content = materials_content + after_table
                    else:
                        content = materials_content + '\n\n' + content

            prompt_parts.append(content)

        # 组装完整 prompt
        full_prompt = '\n\n---\n\n'.join(prompt_parts)

        return full_prompt

    except Exception as e:
        print(f"[ERROR] Failed to assemble prompt: {e}")
        import traceback
        traceback.print_exc()
        return "# Error assembling prompt"


@ai_prompts_bp.route('/api/ai-prompts', methods=['GET'])
def get_ai_prompts():
    """获取完整的 AI System Prompt

    返回：
    {
        "success": true,
        "version": "2025-01-20T10:00:00",
        "assembled_prompt": "完整组装后的 prompt",
        "modules": [...],  // 可选，用于调试
        "cache_status": "hit" | "miss"
    }
    """
    global _prompt_cache

    try:
        # 检查缓存
        current_version = get_prompt_version()
        cache_hit = False

        if _prompt_cache['version'] == current_version and _prompt_cache['assembled_prompt']:
            assembled_prompt = _prompt_cache['assembled_prompt']
            cache_hit = True
            print(f"[OK] Using cached prompt (version: {current_version})")
        else:
            # 重新组装
            assembled_prompt = assemble_system_prompt()
            _prompt_cache['version'] = current_version
            _prompt_cache['assembled_prompt'] = assembled_prompt
            print(f"[INFO] Reassembling prompt (version: {current_version})")

        # 可选：返回模块列表（用于调试）
        manager = SupabaseManager()
        modules_result = manager.client.table('ai_prompt_modules')\
            .select('id, category, title, priority, is_active')\
            .eq('is_active', True)\
            .order('priority')\
            .execute()

        return jsonify({
            'success': True,
            'version': current_version,
            'assembled_prompt': assembled_prompt,
            'modules': modules_result.data if modules_result.data else [],
            'cache_status': 'hit' if cache_hit else 'miss'
        }), 200

    except Exception as e:
        print(f"[ERROR] Failed to get AI prompts: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@ai_prompts_bp.route('/api/ai-prompts/refresh', methods=['POST'])
def refresh_prompt_cache():
    """强制刷新 prompt 缓存"""
    global _prompt_cache

    _prompt_cache = {
        'version': None,
        'assembled_prompt': None,
        'modules': None
    }

    print("[INFO] Prompt cache cleared")

    return jsonify({
        'success': True,
        'message': 'Prompt cache cleared'
    }), 200


@ai_prompts_bp.route('/api/ai-prompts/modules', methods=['GET'])
def list_prompt_modules():
    """列出所有 prompt 模块（管理用）"""
    try:
        manager = SupabaseManager()
        result = manager.client.table('ai_prompt_modules')\
            .select('*')\
            .order('priority')\
            .execute()

        return jsonify({
            'success': True,
            'modules': result.data if result.data else []
        }), 200

    except Exception as e:
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@ai_prompts_bp.route('/api/ai-prompts/modules/<module_id>', methods=['PATCH'])
def update_prompt_module(module_id: str):
    """更新单个 prompt 模块"""
    try:
        data = request.get_json()

        manager = SupabaseManager()
        result = manager.client.table('ai_prompt_modules')\
            .update(data)\
            .eq('id', module_id)\
            .execute()

        # 清空缓存
        global _prompt_cache
        _prompt_cache['version'] = None

        return jsonify({
            'success': True,
            'module': result.data[0] if result.data else None
        }), 200

    except Exception as e:
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


# 导出函数供其他模块使用
def get_cached_system_prompt() -> str:
    """获取缓存的 system prompt（供 /api/chat 使用）"""
    global _prompt_cache

    current_version = get_prompt_version()

    if _prompt_cache['version'] == current_version and _prompt_cache['assembled_prompt']:
        return _prompt_cache['assembled_prompt']
    else:
        assembled_prompt = assemble_system_prompt()
        _prompt_cache['version'] = current_version
        _prompt_cache['assembled_prompt'] = assembled_prompt
        return assembled_prompt
