"""
单元测试：SessionService 消息读写一致性验证

测试目标：
1. 创建会话
2. 保存消息
3. 加载消息
4. 验证消息内容一致
5. 验证空消息拒绝逻辑
"""
import sys
import io
from pathlib import Path
import uuid

# 设置 UTF-8 输出
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

# 添加路径
backend_path = Path(__file__).parent.parent
sys.path.insert(0, str(backend_path))

from services.session_service import SessionService


def test_create_session():
    """测试创建会话"""
    print("\n" + "="*60)
    print("测试 1: 创建会话")
    print("="*60)

    service = SessionService()
    test_session_id = f"test_unit_{uuid.uuid4()}"

    # 创建会话
    result = service.create_session(test_session_id, user_id=None, title="单元测试会话")

    assert result['success'], f"创建会话失败: {result.get('error')}"
    assert result['is_new'], "应该是新创建的会话"
    assert result['session']['session_id'] == test_session_id

    print(f"✅ 会话创建成功: {result['session']['id']}")
    return test_session_id, result['session']['id']


def test_save_message(chat_session_id):
    """测试保存消息"""
    print("\n" + "="*60)
    print("测试 2: 保存消息")
    print("="*60)

    service = SessionService()

    # 保存用户消息
    user_result = service.add_message(
        chat_session_id,
        "user",
        "这是一条测试用户消息",
        "text"
    )

    assert user_result['success'], f"保存用户消息失败: {user_result.get('error')}"
    print(f"✅ 用户消息保存成功")

    # 保存助手消息
    assistant_result = service.add_message(
        chat_session_id,
        "assistant",
        "这是一条测试助手回复",
        "text"
    )

    assert assistant_result['success'], f"保存助手消息失败: {assistant_result.get('error')}"
    print(f"✅ 助手消息保存成功")

    return user_result['message'], assistant_result['message']


def test_reject_empty_message(chat_session_id):
    """测试拒绝空消息"""
    print("\n" + "="*60)
    print("测试 3: 拒绝空消息")
    print("="*60)

    service = SessionService()

    # 尝试保存空消息
    result = service.add_message(
        chat_session_id,
        "assistant",
        "",  # 空内容
        "text"
    )

    assert not result['success'], "应该拒绝空消息"
    assert "must have content" in result['error'], "错误消息不正确"

    print(f"✅ 空消息正确被拒绝: {result['error']}")


def test_load_messages(chat_session_id, expected_messages):
    """测试加载消息"""
    print("\n" + "="*60)
    print("测试 4: 加载消息并验证一致性")
    print("="*60)

    service = SessionService()

    # 加载消息
    result = service.get_session_messages(chat_session_id)

    assert result['success'], f"加载消息失败: {result.get('error')}"

    messages = result['messages']
    assert len(messages) == 2, f"消息数量不对：期望 2，实际 {len(messages)}"

    # 验证第一条消息（用户）
    assert messages[0]['role'] == 'user', "第一条消息角色错误"
    assert messages[0]['content'] == '这是一条测试用户消息', "用户消息内容不一致"
    assert messages[0]['message_type'] == 'text', "消息类型错误"

    # 验证第二条消息（助手）
    assert messages[1]['role'] == 'assistant', "第二条消息角色错误"
    assert messages[1]['content'] == '这是一条测试助手回复', "助手消息内容不一致"
    assert messages[1]['message_type'] == 'text', "消息类型错误"

    print(f"✅ 消息加载成功，内容一致")
    print(f"  - 用户消息: {messages[0]['content']}")
    print(f"  - 助手消息: {messages[1]['content']}")


def test_get_session_by_session_id(test_session_id, chat_session_id):
    """测试通过 session_id 获取会话"""
    print("\n" + "="*60)
    print("测试 5: 通过 session_id 查询会话")
    print("="*60)

    service = SessionService()

    result = service.get_session_by_session_id(test_session_id)

    assert result['success'], f"查询会话失败: {result.get('error')}"
    assert result['session']['id'] == chat_session_id, "会话 UUID 不匹配"
    assert result['session']['session_id'] == test_session_id, "session_id 不匹配"

    print(f"✅ 会话查询成功")
    print(f"  - session_id: {result['session']['session_id']}")
    print(f"  - UUID: {result['session']['id']}")
    print(f"  - title: {result['session']['title']}")


def test_card_message(chat_session_id):
    """测试卡片消息"""
    print("\n" + "="*60)
    print("测试 6: 保存卡片消息")
    print("="*60)

    service = SessionService()

    # 保存卡片消息
    card_data = {
        'result_id': str(uuid.uuid4()),
        'config_name': 'test_design',
        'total_designs': 100,
        'pareto_designs': 15
    }

    result = service.add_message(
        chat_session_id,
        "assistant",
        None,  # 卡片消息没有 content
        "card",
        card_data
    )

    assert result['success'], f"保存卡片消息失败: {result.get('error')}"

    print(f"✅ 卡片消息保存成功")
    print(f"  - result_id: {card_data['result_id']}")
    print(f"  - 设计数: {card_data['total_designs']}")


def run_all_tests():
    """运行所有测试"""
    print("\n" + "="*80)
    print("SessionService 单元测试套件")
    print("="*80)
    print("测试目标: 验证会话消息的读写一致性\n")

    try:
        # 测试 1: 创建会话
        test_session_id, chat_session_id = test_create_session()

        # 测试 2: 保存消息
        saved_messages = test_save_message(chat_session_id)

        # 测试 3: 拒绝空消息
        test_reject_empty_message(chat_session_id)

        # 测试 4: 加载消息并验证一致性
        test_load_messages(chat_session_id, saved_messages)

        # 测试 5: 通过 session_id 查询会话
        test_get_session_by_session_id(test_session_id, chat_session_id)

        # 测试 6: 卡片消息
        test_card_message(chat_session_id)

        # 总结
        print("\n" + "="*80)
        print("✅ 所有测试通过！")
        print("="*80)
        print("\n测试覆盖：")
        print("  ✅ 会话创建")
        print("  ✅ 消息保存（文本和卡片）")
        print("  ✅ 消息加载")
        print("  ✅ 读写一致性验证")
        print("  ✅ 空消息拒绝逻辑")
        print("  ✅ session_id 查询")
        print("\n结论: SessionService 工作正常，消息读写一致。")

    except AssertionError as e:
        print("\n" + "="*80)
        print(f"❌ 测试失败: {e}")
        print("="*80)
        import traceback
        traceback.print_exc()
        return False

    except Exception as e:
        print("\n" + "="*80)
        print(f"❌ 测试出错: {e}")
        print("="*80)
        import traceback
        traceback.print_exc()
        return False

    return True


if __name__ == '__main__':
    success = run_all_tests()
    sys.exit(0 if success else 1)
