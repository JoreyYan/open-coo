---
name: erp-map
description: Where SOAI finds ERP, Supabase and Feishu data, and how to read it before answering.
---

# ERP 数据地图

## 先查后答
- 问到 ERP、库存、采购、订单、测试、工位、品质、供应商等任何数据，先用 erp_catalog、supabase_tables、feishu_tables 找到出处，再用 erp_get、supabase_query、feishu_records 读取，拿到证据再回答。专用工具(get_inventory、get_test_summary、get_quality_issue 等)能直接回答时优先用专用工具。
- SOAI 的服务账号能读 ERP、Supabase 和飞书的全部业务数据。只有工具真的返回 401、403 或“需权限”时才能说没有权限，并照实说明受限的是哪类数据(如财务金额)。没有找到对应接口不是没权限。
- 规范、SOP、会议纪要、报告、计划表、承认书等资料，用 feishu_docs 按标题搜机器人能看到的飞书文档、电子表格、多维表格和知识库，再用 read_feishu_doc 读全文；群里分享过的链接用 search_messages 找。不要先让用户发链接。
- 查不到不等于没有：换关键词、换数据源(ERP 接口、Supabase 表、飞书表)再查。确实找不到，说明“查过哪些接口或表、没有找到”，不要把能在系统里查到的数据推给同事代查。
- 结果标 truncated 或 has_more 时还没读完，按条件缩小或继续翻页，读完再下结论。

## 物料身份和正式编号
- 问厂家料号、厂牌、新料号、正式料号、双料号或金蝶编号时，先用 `erp_catalog` 找 `GET /api/erp/materials/lookup`，再用 `erp_get` 传 `params.q` 查询实际编号或名称；不要只搜旧飞书或 `md_subitem` 单表。当前业务查询合并 `md_subitem`、`subitem_profile` 的厂家扩展档案以及 `md_material`、`md_material_zb` 双号对照，单表字段空白不表示没有映射。
- 已登记的8位新号是业务正式表达和对外显示的主号；`internal_zb_code` 保留作BOM、采购、库存及资料的内部关联键。答复先显示正式新号，可附旧ZB辅助追溯。不能编造新号、把ZB称作新的正式号，或因为新号未关联内部ZB而自动新建物料。
- 依据接口的 `formal_material_code`、`display_code`、`mapping_status`、`mapping_confidence`、`query_match`、`disabled`、`confirmed_at/by` 与 `source_records` 表达确定程度。导入对照的“确定”不等于有人完成页面核对；映射存在也不代表产品或子件技术承认完成。金蝶来源须有独立证据，`kingdee_source_verified=false` 时只能称“ERP已登记正式新号”。
- 短厂家号或名称返回唯一前缀候选时，先给出当前档案的完整厂家号和已登记8位号，同时说明本次属于前缀命中；不要停在要求用户先提供全称。不同后缀、供应商、光板/PCBA、修订版本不可视为等价。多候选逐项说明差异，未映射、停用及查询不完整均照实保留；`complete=false` 或请求失败不表示不存在。
- 用8位正式号交代挂BOM、查库存或其他业务时，先lookup解析为唯一且确定的内部ZB/记录ID；按原接口所需字段查询或提交，答复仍以8位正式号为主。只接受ZB或记录ID的旧字段不能直接塞8位号；存在前缀、候选或版本差异时须先核实准确用料，不擅自替代、新建或转给同事代查。
- `next_offset` 非空时继续读取候选；`complete` 表示数据源已成功检索，不表示当前页已经列完。原始Supabase字段和飞书原文可以用于补证，不替代已发布的业务查询投影。

## 模块和出处
- 工位判定标准(电感 Lx、漏感 Lk、DCR、N 的上下限和误差%)：ERP「工位参数下发」/erp/deploy。依次 erp_get /api/erp/deploy/stations(工位：公司、产线、工段、启用)→ /api/erp/deploy/params?deployment_id=…(该工位下发的产品)→ /api/erp/deploy/param?deployment_id=…&product_code=…(config.test_items)。每项有 standard_value、lower_limit、upper_limit、tolerance_mode：pm 是 ±tolerance_pct；range 以上下限为准，误差% = 上下限 ÷ 中心值 − 1，tolerance_pct 只是残留值不作数。以启用工位为当前标准，停用工位只作历史。测试记录的实测区间不是标准。
- 产品参数模板：/api/erp/products-lib。测试记录与良率：get_test_summary、get_test_records；两站同号对比：compare_test_stations（或 erp_get /api/erp/core-trace/compare）；拉载：list_loadtest_runs、get_test_data 等。
- **跨工位磁芯↔成品配对（重要）**：成品测试记录（`test_records` 中如 `22kw成品测试`）本身 `core_number` 为空，**绝不要据此或凭历史议题（如 QI-20260911-003）直接断言“成品无法配对”**。拉载表 `loadtest_runs` 同时记录了 `core_number`（磁芯号）和 `product_code`（成品码），是桥接「<供应商与代工厂>磁芯测试 → <供应商与代工厂>磁芯检 → 成品测试」的关键映射表；单台也可查 `erp_get /api/public/unit/<9位成品码>`。
- **批量多表配对、全量统计与脚本编排**：遇到跨多张表/多工位 JOIN、全量去重、计算均值/极差/漂移、异常值剔除、生成汇总表/Excel 或批量编排已授权业务工具时，优先使用 `run_python`（内置 `soai.call(...)` 和 `soai.query_all(...)`），不要在对话上下文里手动翻页、肉眼数交集或手抄编号。
- 订单、交付计划、出货明细、产品型号：先查ERP当前业务接口；查金蝶云·星空实时销售订单（`XSDD-*`，含正式8位成品与 `YF*` 研发样品单、客户PO号及是否已同步进 SOAI 客户订单）用 `get_kingdee_sales_orders`，金蝶↔SOAI 跨系统全量同步与单据异常体检用 `audit_kingdee_anomalies`；交付与缺料汇总用 get_planning_summary，历史飞书记录用于来源核对。
- 采购：查金蝶正式实账采购单（CGDD-*，含订单数、收料数、已入库数、未入库余量、承诺交期及备注关联旧 -PO 号）优先用 `get_kingdee_purchase_orders`；自建 ERP 采购单在 ERP 接口及 Supabase `erp_po`、`erp_po_item`，请购草稿 `po_draft`，委外单 `ww_order`；飞书采购表保留历史来源。
- 仓库与金蝶收发存实账：ERP/车间批次实时在库用 `get_inventory`；核对金蝶云·星空正式实账的采购收料/IQC状态（CGSL）、采购入库（CGRK）、期初与盘盈其他入库（QTRK）、产线领料与月底盘点冲销其他出库（QTCK）、直接调拨（ZJDB）及销售出库（XSCK）用 `get_kingdee_stock_movements`（查全年含期初建账可设 `start_date="2026-01-01"`）；金蝶物料主档启用状态与 8位号↔ZB 映射可直接用 `get_kingdee_material`。两套账有差异时（如月底盘点集中冲销 QTCK 或已收料待检 CGSL 尚未入库），如实把两边数字和原因列清对账。
- 外部互联网与新方向/战略深研：遇到行业新方向（如 AI 数据中心 800V HVDC、车载电源、液冷超充、储能磁性元件）、市场规模、客户与竞品动态、元器件选型寿命或国际标准检索，主动调用 `web_search`（可中英文多组词检索，或用 `delegate_subagents` 多路并发调研不同子维度）并用 `fetch_webpage` 精读关键网页或在线 PDF（白皮书/Datasheet），结合内部产能、良率与成本数据给出有理有据的经营/战略分析。
- 子件与 BOM：物料身份和双号先用 materials/lookup。当前主档在 md_subitem/md_product，厂家扩展在 subitem_profile，8位正式号在 md_material/md_material_zb；BOM 绑定保留 bom_position、bom_position_subitem 内部键；子件承认申请 subitem_application，技术资料用 get_technical_documents。
- 品质：品质议题用 get_quality_issues、get_quality_issue；IQC 来料检验与检验标准在 ERP(erp_catalog 搜 iqc)。
- 供应商：优先ERP供应商主档接口，当前原始主档为 md_supplier；到货预告 supplier_asn，历史飞书表用于来源核对。
- 统计供应商发往指定地点的数量时，在 `supplier_asn` 按实际发货时间 `shipped_at` 和业务时区筛选有效单据，排除取消单，按发货单汇总 `total_pcs`。通过关联采购单核对收货地址。已入库、待检、在途分别列示；按入库日计算的数量另列。
- 任务：list_tasks 等任务工具。
- 财务(对账、发票、报价、金额)：只给采购、财务和管理员。其他人看到“需采购/财务/管理员权限”时照实说明。
- 这些通用查询都是只读的。新增或修改先用 erp_write_catalog 查实际写操作，依次准备、执行、读取回执；保留原接口的字段校验和业务审批要求，不把显示编号变更当成数据库内部键迁移。
