"""Supabase 客户端管理

提供与 Supabase 数据库交互的接口。
"""
import os
from pathlib import Path
from typing import Dict, List, Any, Optional
from dotenv import load_dotenv
from supabase import create_client, Client
import numpy as np

# 加载环境变量（仅在本地开发时使用 .env.supabase）
# 在生产环境（如 Railway），优先使用系统环境变量
env_path = Path(__file__).parent.parent.parent / '.env.supabase'
if env_path.exists():
    load_dotenv(env_path)

class SupabaseManager:
    """Supabase 数据库管理器

    提供配置的增删改查操作。
    """

    def __init__(self):
        """初始化 Supabase 客户端"""
        url = os.getenv('SUPABASE_URL')
        # 优先使用 SERVICE_ROLE_KEY（绕过 RLS），后端管理操作需要完全权限
        key = os.getenv('SUPABASE_SERVICE_ROLE_KEY') or os.getenv('SUPABASE_ANON_KEY')

        if not url or not key:
            raise ValueError(
                "请设置 SUPABASE_URL 和 SUPABASE_SERVICE_ROLE_KEY (或 SUPABASE_ANON_KEY) 环境变量\n"
                "请在 .env.supabase 文件中配置"
            )

        self.client: Client = create_client(url, key)

        # 检测使用的密钥类型（SERVICE_ROLE 密钥包含 "service_role" 在 JWT payload 中）
        key_type = "SERVICE_ROLE" if os.getenv('SUPABASE_SERVICE_ROLE_KEY') else "ANON"
        print(f"[Supabase] Using {key_type} key")

    # ==================== 配置管理 ====================

    def create_config(
        self,
        name: str,
        description: str = "",
        created_by: str = "system"
    ) -> str:
        """创建新的设计配置

        Args:
            name: 配置名称（唯一）
            description: 配置描述
            created_by: 创建者

        Returns:
            str: 配置 ID
        """
        result = self.client.table('design_configs').insert({
            'name': name,
            'description': description,
            'created_by': created_by,
            'is_active': True
        }).execute()

        return result.data[0]['id']

    def get_config(self, config_name: str) -> Optional[Dict[str, Any]]:
        """获取配置（通过名称）

        Args:
            config_name: 配置名称

        Returns:
            Dict: 完整配置数据，如果不存在返回 None
        """
        result = self.client.table('complete_design_configs').select('*').eq('name', config_name).execute()

        if not result.data:
            return None

        return result.data[0]

    def get_config_by_id(self, config_id: str) -> Optional[Dict[str, Any]]:
        """获取配置（通过 ID）

        Args:
            config_id: 配置 ID

        Returns:
            Dict: 完整配置数据
        """
        result = self.client.table('complete_design_configs').select('*').eq('id', config_id).execute()

        if not result.data:
            return None

        return result.data[0]

    def list_configs(self, active_only: bool = True) -> List[Dict[str, Any]]:
        """列出所有配置

        Args:
            active_only: 是否只返回激活的配置

        Returns:
            List[Dict]: 配置列表
        """
        query = self.client.table('design_configs').select('*').order('created_at', desc=True)

        if active_only:
            query = query.eq('is_active', True)

        result = query.execute()
        return result.data

    def delete_config(self, config_name: str) -> bool:
        """删除配置

        Args:
            config_name: 配置名称

        Returns:
            bool: 是否删除成功
        """
        result = self.client.table('design_configs').delete().eq('name', config_name).execute()
        return len(result.data) > 0

    # ==================== 电气参数 ====================

    def set_electrical_params(
        self,
        config_id: str,
        tplg: str = 'normal_flyback',
        fs_kHz: float = 50,
        nn_fb: float = 4.81,
        Lm_uH: float = 1000,
        Nwdg_out: int = 5,
        Vout_fb: float = 24,
        Vout_other: List[float] = None,
        Pout_fb: float = 43,
        Pout_other: List[float] = None,
        Vin_min: float = 200,
        Vin_max: float = 800,
        Np: int = None,
        Ns: int = None
    ) -> str:
        """设置电气参数

        Args:
            config_id: 配置 ID
            ... (其他参数见默认值)

        Returns:
            str: 参数记录 ID
        """
        if Vout_other is None:
            Vout_other = [12, 12, 17, 19]
        if Pout_other is None:
            Pout_other = [7.5, 7.5, 0, 30]

        # 先检查是否已存在
        existing = self.client.table('electrical_params').select('id').eq('config_id', config_id).execute()

        data = {
            'config_id': config_id,
            'tplg': tplg,
            'fs_khz': fs_kHz,  # PostgreSQL converts to lowercase
            'nn_fb': nn_fb,
            'lm_uh': Lm_uH,  # PostgreSQL converts to lowercase
            'nwdg_out': Nwdg_out,  # PostgreSQL converts to lowercase
            'vout_fb': Vout_fb,
            'vout_other': Vout_other,
            'pout_fb': Pout_fb,
            'pout_other': Pout_other,
            'vin_min': Vin_min,
            'vin_max': Vin_max,
            'np': Np,
            'ns': Ns
        }

        if existing.data:
            # 更新
            result = self.client.table('electrical_params').update(data).eq('config_id', config_id).execute()
        else:
            # 插入
            result = self.client.table('electrical_params').insert(data).execute()

        return result.data[0]['id']

    # ==================== 搜索空间参数 ====================

    def set_search_space_params(
        self,
        config_id: str,
        Bmax_vec: List[float] = None,
        coreMaterial: str = None,
        w0_min_mm: float = 19,
        w0_max_mm: float = 38,
        w0_step_mm: float = -1,
        w2_min_mm: float = 0,
        w2_max_mm: float = 16.6,
        w2_step_mm: float = -1,
        tcoz_vec: List[int] = None,
        Lm_vec_uH: List[float] = None,
        lam_vec: List[float] = None,
        nn_vec: List[float] = None,
        Ns_min: int = 1,
        Ns_max: int = 19,
        Kused_min: int = 4,
        Kused_max: int = 20,
        Kused_step: int = 2,
        Kp_ratio_min: float = 0.3,
        Kp_ratio_max: float = 0.7,
        group_num_p: int = 1
    ) -> str:
        """设置搜索空间参数

        Args:
            config_id: 配置 ID
            ... (其他参数见默认值)

        Returns:
            str: 参数记录 ID
        """
        if Bmax_vec is None:
            Bmax_vec = [0.25]
        if tcoz_vec is None:
            tcoz_vec = [1, 2, 3]
        if Lm_vec_uH is None:
            Lm_vec_uH = [1000]
        if lam_vec is None:
            lam_vec = [0.5]
        if nn_vec is None:
            nn_vec = [101/21]

        # 先检查是否已存在
        existing = self.client.table('search_space_params').select('id').eq('config_id', config_id).execute()

        data = {
            'config_id': config_id,
            'bmax_vec': Bmax_vec,  # PostgreSQL lowercase
            'core_material': coreMaterial,  # PostgreSQL lowercase
            'w0_min_mm': w0_min_mm,
            'w0_max_mm': w0_max_mm,
            'w0_step_mm': w0_step_mm,
            'w2_min_mm': w2_min_mm,
            'w2_max_mm': w2_max_mm,
            'w2_step_mm': w2_step_mm,
            'tcoz_vec': tcoz_vec,
            'lm_vec_uh': Lm_vec_uH,  # PostgreSQL lowercase
            'lam_vec': lam_vec,  # PostgreSQL lowercase
            'nn_vec': nn_vec,
            'ns_min': Ns_min,  # PostgreSQL lowercase
            'ns_max': Ns_max,  # PostgreSQL lowercase
            'kused_min': Kused_min,  # PostgreSQL lowercase
            'kused_max': Kused_max,  # PostgreSQL lowercase
            'kused_step': Kused_step,  # PostgreSQL lowercase
            'kp_ratio_min': Kp_ratio_min,
            'kp_ratio_max': Kp_ratio_max,
            'group_num_p': group_num_p
        }

        print(f"\n[DEBUG] set_search_space_params called:")
        print(f"  config_id: {config_id}")
        print(f"  lam_vec to save: {lam_vec} (type: {type(lam_vec)})")
        print(f"  Bmax_vec to save: {Bmax_vec}")

        if existing.data:
            print(f"  [UPDATE] Updating existing record")
            result = self.client.table('search_space_params').update(data).eq('config_id', config_id).execute()
        else:
            print(f"  [INSERT] Creating new record")
            result = self.client.table('search_space_params').insert(data).execute()

        print(f"  [SAVED] lam_vec in database: {result.data[0].get('lam_vec')}")

        return result.data[0]['id']

    # ==================== 约束参数 ====================

    def set_constraint_params(
        self,
        config_id: str,
        wtot_max_mm: float = None,
        htot_max_mm: float = None,
        ltot_max_mm: float = None,
        tPCB_max_mm: float = None,
        Vsemi_p_max: float = None,
        Vsemi_s_max: float = None
    ) -> str:
        """设置约束参数

        如果参数为 None，则从 frontend_defaults 表读取默认值。

        Args:
            config_id: 配置 ID
            wtot_max_mm: 最大宽度 (mm)，默认从数据库读取
            htot_max_mm: 最大高度 (mm)，默认从数据库读取
            ltot_max_mm: 最大长度 (mm)，默认从数据库读取
            tPCB_max_mm: 最大PCB厚度 (mm)，默认从数据库读取
            Vsemi_p_max: 原边半导体最大电压 (V)，默认从数据库读取
            Vsemi_s_max: 副边半导体最大电压 (V)，默认从数据库读取

        Returns:
            str: 参数记录 ID
        """
        # 如果有任何参数为 None，从数据库加载默认值
        if any(x is None for x in [wtot_max_mm, htot_max_mm, ltot_max_mm, tPCB_max_mm, Vsemi_p_max, Vsemi_s_max]):
            defaults = self.get_frontend_defaults()

            if wtot_max_mm is None:
                wtot_max_mm = defaults.get('wtot_max_mm', 38)
            if htot_max_mm is None:
                htot_max_mm = defaults.get('htot_max_mm', 28)
            if ltot_max_mm is None:
                ltot_max_mm = defaults.get('ltot_max_mm', 30)
            if tPCB_max_mm is None:
                tPCB_max_mm = 5.5  # PCB厚度没有存在 frontend_defaults
            if Vsemi_p_max is None:
                Vsemi_p_max = defaults.get('vsemi_p_max', 1e10)  # 数据库列名是小写
            if Vsemi_s_max is None:
                Vsemi_s_max = defaults.get('vsemi_s_max', 1e10)

        existing = self.client.table('constraint_params').select('id').eq('config_id', config_id).execute()

        data = {
            'config_id': config_id,
            'wtot_max_mm': wtot_max_mm,
            'htot_max_mm': htot_max_mm,
            'ltot_max_mm': ltot_max_mm,
            'tpcb_max_mm': tPCB_max_mm,  # PostgreSQL lowercase
            'vsemi_p_max': Vsemi_p_max,  # PostgreSQL lowercase
            'vsemi_s_max': Vsemi_s_max  # PostgreSQL lowercase
        }

        if existing.data:
            result = self.client.table('constraint_params').update(data).eq('config_id', config_id).execute()
        else:
            result = self.client.table('constraint_params').insert(data).execute()

        return result.data[0]['id']

    # ==================== 设计常数 ====================

    def set_design_constants(
        self,
        config_id: str,
        lam: float = 1.0,
        tFR4_mm: float = 0.15,
        err: float = 0.012,
        un_mm: float = 0.05,
        Eff: float = 0.85,
        sEdge_mm: float = 0.6,
        sCore_mm: float = 0.1,
        d_pad_mm: float = 1.6,
        d_vias_mm: float = 0.6,
        Fr: float = 2.197,
        Ffe: float = 1.6,
        Tref: float = 100,
        dl_creepage_mm: float = 5.0,
        # 端子布局参数
        Jterm_max: float = 10e6,
        dunit_mm: float = 2.54,
        spacing_3000v_units: int = 4,
        spacing_1500v_units: int = 2
    ) -> str:
        """设置设计常数

        Args:
            config_id: 配置 ID
            ... (其他参数见默认值)
            Jterm_max: 端子最大电流密度 (A/m²)
            dunit_mm: 端子间距单位 (mm)
            spacing_3000v_units: 3000V隔离间距单位数
            spacing_1500v_units: 1500V隔离间距单位数

        Returns:
            str: 参数记录 ID
        """
        existing = self.client.table('design_constants').select('id').eq('config_id', config_id).execute()

        data = {
            'config_id': config_id,
            'lam': lam,
            'tfr4_mm': tFR4_mm,  # PostgreSQL lowercase
            'err': err,
            'un_mm': un_mm,
            'eff': Eff,  # PostgreSQL lowercase
            'sedge_mm': sEdge_mm,  # PostgreSQL lowercase
            'score_mm': sCore_mm,  # PostgreSQL lowercase
            'd_pad_mm': d_pad_mm,
            'd_vias_mm': d_vias_mm,
            'fr': Fr,  # PostgreSQL lowercase
            'ffe': Ffe,  # PostgreSQL lowercase
            'tref': Tref,  # PostgreSQL lowercase
            'dl_creepage_mm': dl_creepage_mm,
            # 端子布局参数
            'jterm_max': Jterm_max,  # PostgreSQL lowercase
            'dunit_mm': dunit_mm,
            'spacing_3000v_units': spacing_3000v_units,
            'spacing_1500v_units': spacing_1500v_units
        }

        if existing.data:
            result = self.client.table('design_constants').update(data).eq('config_id', config_id).execute()
        else:
            result = self.client.table('design_constants').insert(data).execute()

        return result.data[0]['id']

    def load_constants(self, config_name: str = 'default') -> Dict[str, Any]:
        """加载设计常数

        Args:
            config_name: 配置名称，默认为 'default'

        Returns:
            Dict: 常数字典
        """
        config = self.get_config(config_name)
        if not config:
            raise ValueError(f"配置 '{config_name}' 不存在")

        constants = config.get('constants', {})
        return constants

    # ==================== 系统参数和前端默认值（独立表） ====================

    def get_system_parameters(self) -> Dict[str, Any]:
        """从 system_parameters 表加载系统参数

        这个表只有一条记录，包含所有后端算法使用的系统级参数。

        Returns:
            Dict: 系统参数字典
                - jterm_max: 端子最大电流密度
                - dunit_mm: 端子间距单位
                - spacing_3000v_units: 3000V耐压间距单位数
                - spacing_1500v_units: 1500V耐压间距单位数
                - lam: 绝缘层厚度系数
                - tfr4_mm: FR4板厚度
                - 等等...

        Raises:
            ValueError: 如果表为空或不存在
        """
        try:
            result = self.client.table('system_parameters').select('*').execute()

            if not result.data:
                raise ValueError("system_parameters 表为空，请运行初始化脚本")

            # 只应该有一条记录
            if len(result.data) > 1:
                print(f"[WARNING] system_parameters 表有 {len(result.data)} 条记录，应该只有 1 条")

            return result.data[0]

        except Exception as e:
            raise ValueError(f"加载系统参数失败: {e}")

    def get_frontend_defaults(self) -> Dict[str, Any]:
        """从 frontend_defaults 表加载前端默认值

        这个表只有一条记录，包含所有前端表单的初始值。

        Returns:
            Dict: 前端默认值字典
                - vin_min: 最小输入电压
                - vin_max: 最大输入电压
                - fs_khz: 开关频率
                - vout_fb: 主输出电压
                - pout_fb: 主输出功率
                - lm_uh: 励磁电感
                - wtot_max_mm: 最大宽度
                - htot_max_mm: 最大高度
                - ltot_max_mm: 最大长度
                - eff: 效率
                - vout_other: 其他输出电压列表
                - pout_other: 其他输出功率列表

        Raises:
            ValueError: 如果表为空或不存在
        """
        try:
            result = self.client.table('frontend_defaults').select('*').execute()

            if not result.data:
                raise ValueError("frontend_defaults 表为空，请运行初始化脚本")

            # 只应该有一条记录
            if len(result.data) > 1:
                print(f"[WARNING] frontend_defaults 表有 {len(result.data)} 条记录，应该只有 1 条")

            return result.data[0]

        except Exception as e:
            raise ValueError(f"加载前端默认值失败: {e}")

    def update_system_parameters(self, **kwargs) -> None:
        """更新系统参数

        Args:
            **kwargs: 要更新的字段和值

        Example:
            manager.update_system_parameters(
                jterm_max=12e6,
                dunit_mm=2.54
            )
        """
        try:
            # 获取第一条（也是唯一一条）记录的 ID
            result = self.client.table('system_parameters').select('id').execute()

            if not result.data:
                raise ValueError("system_parameters 表为空")

            record_id = result.data[0]['id']

            # 更新记录
            self.client.table('system_parameters').update(kwargs).eq('id', record_id).execute()

        except Exception as e:
            raise ValueError(f"更新系统参数失败: {e}")

    def update_frontend_defaults(self, **kwargs) -> None:
        """更新前端默认值

        Args:
            **kwargs: 要更新的字段和值

        Example:
            manager.update_frontend_defaults(
                vin_min=190,
                vin_max=850,
                fs_khz=60
            )
        """
        try:
            # 获取第一条（也是唯一一条）记录的 ID
            result = self.client.table('frontend_defaults').select('id').execute()

            if not result.data:
                raise ValueError("frontend_defaults 表为空")

            record_id = result.data[0]['id']

            # 更新记录
            self.client.table('frontend_defaults').update(kwargs).eq('id', record_id).execute()

        except Exception as e:
            raise ValueError(f"更新前端默认值失败: {e}")

    # ==================== 优化结果存储 ====================

    def save_optimization_result(
        self,
        config_id: str,
        total_designs: int,
        pareto_designs: int,
        execution_time_sec: float,
        best_loss_design: Dict[str, Any],
        best_price_design: Dict[str, Any],
        cache_stats: Dict[str, Any],
        pareto_stats: Dict[str, Any],
        all_designs: List[Dict[str, Any]] = None,
        pareto_indices: List[int] = None
    ) -> str:
        """保存优化结果

        Args:
            config_id: 配置 ID
            total_designs: 总设计数
            pareto_designs: Pareto 设计数
            execution_time_sec: 执行时间（秒）
            best_loss_design: 最低损耗设计
            best_price_design: 最低价格设计
            cache_stats: 缓存统计
            pareto_stats: Pareto 统计
            all_designs: 所有设计（可选，如果太大可以不存）
            pareto_indices: Pareto 设计的索引列表

        Returns:
            str: 结果记录 ID
        """
        result = self.client.table('optimization_results').insert({
            'config_id': config_id,
            'total_designs': total_designs,
            'pareto_designs': pareto_designs,
            'execution_time_sec': execution_time_sec,
            'best_loss_design': best_loss_design,
            'best_price_design': best_price_design,
            'cache_stats': cache_stats,
            'pareto_stats': pareto_stats
        }).execute()

        result_id = result.data[0]['id']

        # 如果提供了所有设计，保存到 design_candidates 表
        if all_designs:
            self.save_design_candidates(result_id, all_designs, pareto_indices)

        return result_id

    def save_design_candidates(
        self,
        result_id: str,
        designs: List[Dict[str, Any]],
        pareto_indices: List[int] = None
    ):
        """保存设计候选

        Args:
            result_id: 优化结果 ID
            designs: 设计列表
            pareto_indices: Pareto 设计的索引列表
        """
        if pareto_indices is None:
            pareto_indices = []

        candidates = []
        for i, design in enumerate(designs):
            candidates.append({
                'result_id': result_id,
                'is_pareto': i in pareto_indices,
                'ptot': float(design['Ptot']),  # PostgreSQL lowercase
                'price': float(design['price']),
                'design_data': design
            })

        # 批量插入
        self.client.table('design_candidates').insert(candidates).execute()

    def get_optimization_results(
        self,
        config_id: str,
        limit: int = 10
    ) -> List[Dict[str, Any]]:
        """获取优化结果历史

        Args:
            config_id: 配置 ID
            limit: 返回记录数

        Returns:
            List[Dict]: 优化结果列表
        """
        result = self.client.table('optimization_results')\
            .select('*')\
            .eq('config_id', config_id)\
            .order('run_timestamp', desc=True)\
            .limit(limit)\
            .execute()

        return result.data

    def truncate_design_candidates(self):
        """清空 design_candidates 表（使用 SQL TRUNCATE）

        注意：这会删除表中的所有数据，不可恢复！

        Returns:
            int: 删除的记录数（从执行前查询）
        """
        # 先查询记录数
        count_result = self.client.table('design_candidates').select('id', count='exact').limit(1).execute()
        count_before = count_result.count if hasattr(count_result, 'count') else 0

        # 使用 RPC 执行 TRUNCATE（需要在 Supabase 中创建 RPC 函数）
        # 或者直接使用批量删除
        # 由于 Supabase 不直接支持 TRUNCATE，我们使用更简单的方法：
        # 分批删除，但使用更小的批次
        batch_size = 100
        deleted_total = 0

        while True:
            # 查询一小批 ID
            response = self.client.table('design_candidates').select('id').limit(batch_size).execute()

            if not response.data or len(response.data) == 0:
                break

            # 逐个删除
            for record in response.data:
                try:
                    self.client.table('design_candidates').delete().eq('id', record['id']).execute()
                    deleted_total += 1
                except Exception as e:
                    print(f"删除记录 {record['id']} 失败: {e}")
                    continue

        return deleted_total

    # ==================== Terminal Configuration ====================

    def create_terminal_layout(
        self,
        config_id: str,
        mode: str = 'advanced',
        package_name: str = None,
        pin1_location: str = 'bottom_left',
        spacing_overrides: Dict[str, float] = None,
        winding_assignment: Dict = None,
        ai_parsed: bool = False,
        ai_confidence: float = None
    ) -> str:
        """创建端子配置

        Args:
            config_id: 配置 ID
            mode: 端子配置模式 ('auto' 或 'advanced')
            package_name: 封装名称，如 'EE19-16P'
            pin1_location: 端子1位置 ('bottom_left', 'top_left', 'bottom_right', 'top_right')
            spacing_overrides: 用户自定义间距，如 {'1-2': 4.5, '7-8': 5.0}
            winding_assignment: 绕组分配，如 {'primary': [1, 2, 3], 'secondary': [9, 10]}
            ai_parsed: 是否由AI解析
            ai_confidence: AI识别置信度 (0-100)

        Returns:
            str: 端子配置 ID

        Raises:
            ValueError: 如果package_name不存在
        """
        if spacing_overrides is None:
            spacing_overrides = {}
        if winding_assignment is None:
            winding_assignment = {}

        # 如果指定了封装名称，获取封装ID
        package_id = None
        if package_name:
            pkg_result = self.client.table('terminal_packages')\
                .select('id')\
                .eq('name', package_name)\
                .execute()

            if not pkg_result.data:
                raise ValueError(f"封装 '{package_name}' 不存在")

            package_id = pkg_result.data[0]['id']

        # 先检查是否已存在
        existing = self.client.table('terminal_layouts')\
            .select('id')\
            .eq('config_id', config_id)\
            .execute()

        data = {
            'config_id': config_id,
            'mode': mode,
            'package_id': package_id,
            'pin1_location': pin1_location,
            'spacing_overrides': spacing_overrides,
            'winding_assignment': winding_assignment,
            'ai_parsed': ai_parsed,
            'ai_confidence': ai_confidence
        }

        if existing.data:
            # 更新现有配置
            result = self.client.table('terminal_layouts')\
                .update(data)\
                .eq('config_id', config_id)\
                .execute()
        else:
            # 创建新配置
            result = self.client.table('terminal_layouts')\
                .insert(data)\
                .execute()

        return result.data[0]['id']

    def get_terminal_layout(self, config_id: str) -> Optional[Dict[str, Any]]:
        """获取端子配置

        Args:
            config_id: 配置 ID

        Returns:
            Dict: 端子配置数据，包含封装信息；如果不存在返回 None
        """
        result = self.client.table('terminal_layouts')\
            .select('*, terminal_packages(*)')\
            .eq('config_id', config_id)\
            .execute()

        if not result.data:
            return None

        return result.data[0]

    def update_terminal_layout(
        self,
        layout_id: str,
        updates: Dict[str, Any]
    ) -> bool:
        """更新端子配置

        Args:
            layout_id: 端子配置 ID
            updates: 要更新的字段，如 {'spacing_overrides': {...}, 'winding_assignment': {...}}

        Returns:
            bool: 是否更新成功
        """
        result = self.client.table('terminal_layouts')\
            .update(updates)\
            .eq('id', layout_id)\
            .execute()

        return len(result.data) > 0

    def delete_terminal_layout(self, layout_id: str) -> bool:
        """删除端子配置

        Args:
            layout_id: 端子配置 ID

        Returns:
            bool: 是否删除成功
        """
        result = self.client.table('terminal_layouts')\
            .delete()\
            .eq('id', layout_id)\
            .execute()

        return len(result.data) > 0

    # ==================== Package Library ====================

    def get_package(self, package_name: str) -> Optional[Dict[str, Any]]:
        """获取封装信息

        Args:
            package_name: 封装名称，如 'EE19-16P'

        Returns:
            Dict: 封装数据；如果不存在返回 None
        """
        result = self.client.table('terminal_packages')\
            .select('*')\
            .eq('name', package_name)\
            .execute()

        if not result.data:
            return None

        return result.data[0]

    def get_package_by_id(self, package_id: str) -> Optional[Dict[str, Any]]:
        """获取封装信息（通过ID）

        Args:
            package_id: 封装 ID

        Returns:
            Dict: 封装数据；如果不存在返回 None
        """
        result = self.client.table('terminal_packages')\
            .select('*')\
            .eq('id', package_id)\
            .execute()

        if not result.data:
            return None

        return result.data[0]

    def list_packages(
        self,
        filter_tags: List[str] = None,
        min_pins: int = None,
        max_pins: int = None
    ) -> List[Dict[str, Any]]:
        """列出封装库

        Args:
            filter_tags: 标签过滤，如 ['flyback', 'common']
            min_pins: 最小端子数
            max_pins: 最大端子数

        Returns:
            List[Dict]: 封装列表
        """
        query = self.client.table('terminal_packages').select('*')

        # 端子数过滤
        if min_pins is not None:
            query = query.gte('total_pins', min_pins)
        if max_pins is not None:
            query = query.lte('total_pins', max_pins)

        # 标签过滤（使用 PostgreSQL 数组操作）
        if filter_tags:
            # 使用 overlaps 操作符检查数组是否有交集
            for tag in filter_tags:
                query = query.contains('tags', [tag])

        # 按端子数排序
        query = query.order('total_pins')

        result = query.execute()
        return result.data

    def search_packages(self, query_str: str) -> List[Dict[str, Any]]:
        """搜索封装

        Args:
            query_str: 搜索关键词，会在名称、描述、标签、别名中搜索

        Returns:
            List[Dict]: 匹配的封装列表
        """
        # 使用 ilike 进行不区分大小写的模糊搜索
        query_pattern = f"%{query_str}%"

        # 搜索名称
        name_results = self.client.table('terminal_packages')\
            .select('*')\
            .ilike('name', query_pattern)\
            .execute()

        # 搜索描述
        desc_results = self.client.table('terminal_packages')\
            .select('*')\
            .ilike('description', query_pattern)\
            .execute()

        # 合并结果（去重）
        results_dict = {}
        for item in name_results.data + desc_results.data:
            results_dict[item['id']] = item

        # 转换为列表并按端子数排序
        results = list(results_dict.values())
        results.sort(key=lambda x: x['total_pins'])

        return results

    # ==================== Terminal Config Templates ====================

    def create_terminal_template(
        self,
        name: str,
        description: str = None,
        user_id: str = None,
        package_name: str = None,
        config_data: Dict[str, Any] = None
    ) -> str:
        """创建端子配置模板

        Args:
            name: 模板名称
            description: 模板描述
            user_id: 创建者ID，None表示系统预设模板
            package_name: 封装名称
            config_data: 端子配置数据，包含所有配置参数

        Returns:
            str: 模板 ID
        """
        if config_data is None:
            config_data = {}

        data = {
            'name': name,
            'description': description,
            'user_id': user_id,
            'package_name': package_name,
            'config_data': config_data
        }

        result = self.client.table('terminal_config_templates')\
            .insert(data)\
            .execute()

        return result.data[0]['id']

    def get_terminal_template(self, template_id: str) -> Optional[Dict[str, Any]]:
        """获取端子配置模板

        Args:
            template_id: 模板 ID

        Returns:
            Dict: 模板数据；如果不存在返回 None
        """
        result = self.client.table('terminal_config_templates')\
            .select('*')\
            .eq('id', template_id)\
            .execute()

        if not result.data:
            return None

        return result.data[0]

    def list_terminal_templates(
        self,
        user_id: str = None,
        package_name: str = None,
        include_system: bool = True
    ) -> List[Dict[str, Any]]:
        """列出端子配置模板

        Args:
            user_id: 用户ID，如果指定则只返回该用户的模板
            package_name: 封装名称，如果指定则只返回该封装的模板
            include_system: 是否包含系统预设模板（user_id为NULL的模板）

        Returns:
            List[Dict]: 模板列表
        """
        query = self.client.table('terminal_config_templates').select('*')

        # 用户过滤
        if user_id is not None:
            if include_system:
                # 返回用户自己的模板 + 系统模板
                query = query.or_(f'user_id.eq.{user_id},user_id.is.null')
            else:
                # 只返回用户自己的模板
                query = query.eq('user_id', user_id)
        elif not include_system:
            # 不包含系统模板
            query = query.not_.is_('user_id', 'null')

        # 封装名称过滤
        if package_name:
            query = query.eq('package_name', package_name)

        # 按创建时间倒序
        query = query.order('created_at', desc=True)

        result = query.execute()
        return result.data

    def update_terminal_template(
        self,
        template_id: str,
        updates: Dict[str, Any]
    ) -> bool:
        """更新端子配置模板

        Args:
            template_id: 模板 ID
            updates: 要更新的字段

        Returns:
            bool: 是否更新成功
        """
        result = self.client.table('terminal_config_templates')\
            .update(updates)\
            .eq('id', template_id)\
            .execute()

        return len(result.data) > 0

    def delete_terminal_template(self, template_id: str) -> bool:
        """删除端子配置模板

        Args:
            template_id: 模板 ID

        Returns:
            bool: 是否删除成功
        """
        result = self.client.table('terminal_config_templates')\
            .delete()\
            .eq('id', template_id)\
            .execute()

        return len(result.data) > 0

    def apply_terminal_template(
        self,
        template_id: str,
        config_id: str
    ) -> str:
        """应用端子配置模板到指定设计

        Args:
            template_id: 模板 ID
            config_id: 目标设计配置 ID

        Returns:
            str: 端子配置 ID

        Raises:
            ValueError: 如果模板不存在
        """
        # 获取模板数据
        template = self.get_terminal_template(template_id)
        if not template:
            raise ValueError(f"模板 '{template_id}' 不存在")

        config_data = template['config_data']

        # 应用到目标设计（使用 create_terminal_layout 方法）
        layout_id = self.create_terminal_layout(
            config_id=config_id,
            mode=config_data.get('mode', 'advanced'),
            package_name=config_data.get('package_name'),
            pin1_location=config_data.get('pin1_location', 'bottom_left'),
            spacing_overrides=config_data.get('spacing_overrides', {}),
            winding_assignment=config_data.get('winding_assignment', {}),
            ai_parsed=False,
            ai_confidence=None
        )

        return layout_id
