from infrastructure.supabase_client import SupabaseManager

manager = SupabaseManager()

# 查询所有活跃的prompt模块
result = manager.client.table('ai_prompt_modules').select('category, title, priority, content').eq('is_active', True).order('priority').execute()

if result.data:
    print(f'找到 {len(result.data)} 个活跃模块:\n')
    for module in result.data:
        print('='*80)
        print(f"Priority: {module['priority']} | Category: {module['category']} | Title: {module['title']}")
        print('-'*80)
        # 只显示前400个字符
        content_preview = module['content'][:400] if len(module['content']) > 400 else module['content']
        print(content_preview)
        if len(module['content']) > 400:
            print(f"\n... (内容总长度: {len(module['content'])} 字符)")
        print()
else:
    print('未找到任何prompt模块')
