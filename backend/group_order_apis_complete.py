# ==================== 拼单功能 API ====================
# 将此文件的内容复制并插入到 api.py 的第 3218 行之后（duplicate_result 函数之后）

# ============ 辅助函数：从定价策略中获取指定人数的价格 ============

def get_price_for_participants(tiers_json, participant_count):
    """
    从定价策略的tiers中查找对应参与人数的价格

    Args:
        tiers_json: JSONB格式的定价阶梯数据
        participant_count: 参与人数

    Returns:
        price (float): 单价
    """
    tiers = tiers_json.get('tiers', [])

    # 首先尝试精确匹配
    for tier in tiers:
        participants_str = str(tier.get('participants', ''))
        if participants_str == str(participant_count):
            return float(tier.get('price_per_unit', 0))

    # 如果没有精确匹配，查找"10+"规则
    for tier in tiers:
        if tier.get('participants') == '10+':
            return float(tier.get('price_per_unit', 0))

    # 如果还没找到，返回最后一个阶梯的价格
    if tiers:
        return float(tiers[-1].get('price_per_unit', 0))

    return 0


# ============ API 1: 获取定价策略列表 ============

@app.route('/api/pricing-strategies', methods=['GET'])
def get_pricing_strategies():
    """获取所有定价策略

    Query Parameters:
        active: 'true' 只返回启用的策略

    Response:
        {
            "success": true,
            "strategies": [...]
        }
    """
    try:
        manager = SupabaseManager()

        # 构建查询
        query = manager.client.table('pricing_strategies').select('*')

        # 筛选启用的策略
        if request.args.get('active') == 'true':
            query = query.eq('is_active', True)

        result = query.order('created_at', desc=True).execute()

        return jsonify({
            'success': True,
            'strategies': result.data
        }), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ API 2: 计算价格（预览） ============

@app.route('/api/group-orders/calculate-price', methods=['GET'])
def calculate_group_order_price():
    """计算指定人数的拼单价格（预览功能）

    Query Parameters:
        participants: 参与人数
        strategy_id: 定价策略ID（可选，默认使用第一个启用的策略）

    Response:
        {
            "success": true,
            "participants": 5,
            "price_per_unit": 1900,
            "total_revenue": 9500,
            "profit": 4500,
            "profit_margin": 47.4,
            "savings_vs_single": 3100
        }
    """
    try:
        participants = int(request.args.get('participants', 1))
        strategy_id = request.args.get('strategy_id')

        manager = SupabaseManager()

        # 获取定价策略
        if strategy_id:
            strategy_result = manager.client.table('pricing_strategies').select('*').eq('id', strategy_id).limit(1).execute()
        else:
            # 使用第一个启用的策略
            strategy_result = manager.client.table('pricing_strategies').select('*').eq('is_active', True).limit(1).execute()

        if not strategy_result.data:
            return jsonify({
                'success': False,
                'error': 'Pricing strategy not found'
            }), 404

        strategy = strategy_result.data[0]
        base_cost = float(strategy['base_cost'])
        tiers = strategy['tiers']

        # 获取单价
        price_per_unit = get_price_for_participants(tiers, participants)

        # 计算总收入和利润
        total_revenue = price_per_unit * participants
        profit = total_revenue - base_cost
        profit_margin = (profit / total_revenue * 100) if total_revenue > 0 else 0

        # 计算相比单人的节省
        single_price = get_price_for_participants(tiers, 1)
        savings_vs_single = single_price - price_per_unit

        return jsonify({
            'success': True,
            'participants': participants,
            'price_per_unit': price_per_unit,
            'total_revenue': total_revenue,
            'profit': profit,
            'profit_margin': round(profit_margin, 1),
            'savings_vs_single': savings_vs_single
        }), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ API 3: 创建拼单 ============

@app.route('/api/group-orders/create', methods=['POST'])
@require_auth
def create_group_order():
    """创建拼单

    Request Body:
        {
            "design_id": "uuid",
            "pricing_strategy_id": "uuid",  // 可选
            "target_participants": 10,
            "min_participants": 5,          // 可选
            "title": "...",                  // 可选
            "description": "...",            // 可选
            "expires_at": "2025-02-01T00:00:00Z"  // 可选
        }

    Response:
        {
            "success": true,
            "group_order_id": "uuid",
            "current_price": 5000,
            "share_url": "..."
        }
    """
    try:
        user_id = request.user_id
        data = request.get_json()

        if not data or 'design_id' not in data or 'target_participants' not in data:
            return jsonify({
                'success': False,
                'error': 'Missing required fields: design_id, target_participants'
            }), 400

        design_id = data['design_id']
        target_participants = data['target_participants']
        min_participants = data.get('min_participants', 1)
        pricing_strategy_id = data.get('pricing_strategy_id')

        manager = SupabaseManager()

        # 验证设计是否存在
        design_result = manager.client.table('design_candidates').select('id').eq('id', design_id).limit(1).execute()
        if not design_result.data:
            return jsonify({
                'success': False,
                'error': 'Design not found'
            }), 404

        # 获取定价策略（如果未指定，使用默认策略）
        if not pricing_strategy_id:
            strategy_result = manager.client.table('pricing_strategies').select('id').eq('is_active', True).limit(1).execute()
            if not strategy_result.data:
                return jsonify({
                    'success': False,
                    'error': 'No active pricing strategy available'
                }), 400
            pricing_strategy_id = strategy_result.data[0]['id']

        # 创建拼单记录
        group_order_data = {
            'design_id': design_id,
            'creator_id': user_id,
            'pricing_strategy_id': pricing_strategy_id,
            'target_participants': target_participants,
            'min_participants': min_participants,
            'title': data.get('title'),
            'description': data.get('description'),
            'expires_at': data.get('expires_at'),
            'status': 'active'
        }

        insert_result = manager.client.table('group_orders').insert(group_order_data).execute()

        if not insert_result.data:
            return jsonify({
                'success': False,
                'error': 'Failed to create group order'
            }), 500

        group_order = insert_result.data[0]
        group_order_id = group_order['id']

        # 构建分享URL
        frontend_url = os.environ.get('FRONTEND_URL', 'http://localhost:3000')
        share_url = f"{frontend_url}/group-orders/{group_order_id}"

        # 获取当前价格（1人起步价）
        strategy_result = manager.client.table('pricing_strategies').select('tiers').eq('id', pricing_strategy_id).limit(1).execute()
        current_price = 0
        if strategy_result.data:
            current_price = get_price_for_participants(strategy_result.data[0]['tiers'], 1)

        return jsonify({
            'success': True,
            'group_order_id': group_order_id,
            'current_price': current_price,
            'share_url': share_url
        }), 201

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ API 4: 加入拼单 ============

@app.route('/api/group-orders/<group_order_id>/join', methods=['POST'])
@require_auth
def join_group_order(group_order_id):
    """加入拼单

    Request Body:
        {
            "quantity": 1,           // 可选，默认1
            "contact_info": {...}    // 可选
        }

    Response:
        {
            "success": true,
            "participant_id": "uuid",
            "locked_price": 3200,
            "new_participant_count": 2,
            "new_price_for_next": 2500
        }
    """
    try:
        user_id = request.user_id
        data = request.get_json() or {}

        manager = SupabaseManager()

        # 检查拼单是否存在且状态为active
        go_result = manager.client.table('group_orders').select('*').eq('id', group_order_id).limit(1).execute()

        if not go_result.data:
            return jsonify({
                'success': False,
                'error': 'Group order not found'
            }), 404

        group_order = go_result.data[0]

        if group_order['status'] != 'active':
            return jsonify({
                'success': False,
                'error': f"Group order is {group_order['status']}, cannot join"
            }), 400

        # 检查用户是否已经参与
        existing_result = manager.client.table('group_order_participants').select('id').eq('group_order_id', group_order_id).eq('user_id', user_id).execute()

        if existing_result.data:
            return jsonify({
                'success': False,
                'error': 'You have already joined this group order'
            }), 400

        # 获取定价策略
        strategy_result = manager.client.table('pricing_strategies').select('*').eq('id', group_order['pricing_strategy_id']).limit(1).execute()

        if not strategy_result.data:
            return jsonify({
                'success': False,
                'error': 'Pricing strategy not found'
            }), 404

        strategy = strategy_result.data[0]

        # 计算当前价格（基于当前参与人数+1）
        current_count = group_order.get('current_participants', 0)
        new_count = current_count + 1
        locked_price = get_price_for_participants(strategy['tiers'], new_count)

        # 插入参与记录（触发器会自动更新group_orders）
        participant_data = {
            'group_order_id': group_order_id,
            'user_id': user_id,
            'price_at_join': locked_price,
            'quantity': data.get('quantity', 1),
            'contact_info': data.get('contact_info')
        }

        participant_result = manager.client.table('group_order_participants').insert(participant_data).execute()

        if not participant_result.data:
            return jsonify({
                'success': False,
                'error': 'Failed to join group order'
            }), 500

        participant = participant_result.data[0]

        # 计算下一个人加入的价格
        next_price = get_price_for_participants(strategy['tiers'], new_count + 1)

        return jsonify({
            'success': True,
            'participant_id': participant['id'],
            'locked_price': locked_price,
            'new_participant_count': new_count,
            'new_price_for_next': next_price
        }), 201

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ API 5: 获取拼单详情 ============

@app.route('/api/group-orders/<group_order_id>', methods=['GET'])
def get_group_order_details(group_order_id):
    """获取拼单详情（包含参与者列表）

    Response:
        {
            "success": true,
            "group_order": {
                "id": "...",
                "design": {...},
                "creator": {...},
                "pricing_strategy": {...},
                "current_participants": 3,
                "target_participants": 10,
                "current_price_per_unit": 2500,
                "status": "active",
                ...
            },
            "participants": [
                {
                    "user": {...},
                    "price_at_join": 3200,
                    "joined_at": "...",
                    ...
                }
            ]
        }
    """
    try:
        manager = SupabaseManager()

        # 获取拼单基本信息（包含关联的设计、创建者、定价策略）
        go_result = manager.client.table('group_orders').select(
            '*, '
            'design:design_candidates(*), '
            'creator:creator_id(*), '
            'pricing_strategy:pricing_strategies(*)'
        ).eq('id', group_order_id).limit(1).execute()

        if not go_result.data:
            return jsonify({
                'success': False,
                'error': 'Group order not found'
            }), 404

        group_order = go_result.data[0]

        # 获取参与者列表（包含用户信息）
        participants_result = manager.client.table('group_order_participants').select(
            '*, user:user_id(*)'
        ).eq('group_order_id', group_order_id).order('joined_at', desc=False).execute()

        return jsonify({
            'success': True,
            'group_order': group_order,
            'participants': participants_result.data or []
        }), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ API 6: 获取拼单列表（市场） ============

@app.route('/api/group-orders', methods=['GET'])
def get_group_orders_list():
    """获取拼单列表（市场页面）

    Query Parameters:
        status: 'active' | 'completed' | 'cancelled'
        design_id: 筛选特定设计的拼单
        limit: 返回数量限制
        offset: 分页偏移

    Response:
        {
            "success": true,
            "group_orders": [...],
            "total": 25
        }
    """
    try:
        manager = SupabaseManager()

        # 构建查询
        query = manager.client.table('group_orders').select(
            '*, '
            'design:design_candidates(*), '
            'creator:creator_id(*), '
            'pricing_strategy:pricing_strategies(*)',
            count='exact'
        )

        # 筛选条件
        status = request.args.get('status')
        if status:
            query = query.eq('status', status)
        else:
            # 默认只显示active状态
            query = query.eq('status', 'active')

        design_id = request.args.get('design_id')
        if design_id:
            query = query.eq('design_id', design_id)

        # 分页
        limit = int(request.args.get('limit', 20))
        offset = int(request.args.get('offset', 0))

        result = query.order('created_at', desc=True).limit(limit).offset(offset).execute()

        return jsonify({
            'success': True,
            'group_orders': result.data or [],
            'total': result.count or 0
        }), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500


# ============ API 7: 获取我的拼单 ============

@app.route('/api/group-orders/my', methods=['GET'])
@require_auth
def get_my_group_orders():
    """获取我创建的和参与的拼单

    Query Parameters:
        type: 'created' | 'joined' | 'all' (默认all)

    Response:
        {
            "success": true,
            "created": [...],      // 我创建的
            "joined": [...]        // 我参与的
        }
    """
    try:
        user_id = request.user_id
        query_type = request.args.get('type', 'all')

        manager = SupabaseManager()

        result_data = {}

        # 获取我创建的拼单
        if query_type in ['created', 'all']:
            created_result = manager.client.table('group_orders').select(
                '*, '
                'design:design_candidates(*), '
                'pricing_strategy:pricing_strategies(*)'
            ).eq('creator_id', user_id).order('created_at', desc=True).execute()

            result_data['created'] = created_result.data or []

        # 获取我参与的拼单
        if query_type in ['joined', 'all']:
            # 先获取我参与的记录
            my_participants = manager.client.table('group_order_participants').select(
                'group_order_id, price_at_join, joined_at'
            ).eq('user_id', user_id).execute()

            if my_participants.data:
                group_order_ids = [p['group_order_id'] for p in my_participants.data]

                # 获取这些拼单的详细信息
                joined_result = manager.client.table('group_orders').select(
                    '*, '
                    'design:design_candidates(*), '
                    'pricing_strategy:pricing_strategies(*)'
                ).in_('id', group_order_ids).order('created_at', desc=True).execute()

                # 合并参与信息
                joined_data = joined_result.data or []
                for go in joined_data:
                    # 添加我的参与信息
                    my_participant = next((p for p in my_participants.data if p['group_order_id'] == go['id']), None)
                    if my_participant:
                        go['my_price_at_join'] = my_participant['price_at_join']
                        go['my_joined_at'] = my_participant['joined_at']

                result_data['joined'] = joined_data
            else:
                result_data['joined'] = []

        return jsonify({
            'success': True,
            **result_data
        }), 200

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
