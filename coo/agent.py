# -*- coding: utf-8 -*-
"""AI COO:拿 ERP 事实 + 自己的记忆,用工具做事(登记任务/关任务/查议题/读文档/发群/记笔记),
早上派工、晚上催办、群里被 @ 时对话、ERP 侧边栏里一对一答疑、跨人问询、延时任务。

模型:DeepSeek(见 llm.py,COO_MODEL 默认 deepseek-v4-pro),工具定义是与厂商无关的
JSON Schema,由 llm.py 转成 OpenAI 的 function 格式。
每次对话最多 COO_MAX_STEPS 步(默认 25),防止跑飞;所有数字/单号只能来自工具返回,不许编。
**真正卡住一轮的是 TURN_BUDGET(墙钟),不是步数。** 25 是"侧边栏 150 秒内基本用不完"的量,
所以步数不再是那个先到的人 —— 步数先到会让模型在**查到一半**时被缴械,而且缴械那一轮它是
没有工具的(见 llm.py 的收口),实测就出过"明明查到 30 条议题、收口时说没查到"。

**一个大脑,三个门。** surface 决定两件事:身份怎么解析(identity.py)、要不要带群上下文。
  'feishu' 飞书群里 @ 我 —— 带该群近况,回复发回群里
  'erp'    ERP 侧边栏 —— **不带任何群上下文**,chat_id 恒为 None
  'system' coo 自己的定时任务(派工/催办/巡检/延时任务)
权限一律走 policy.allowed(name, args, actor),和入口无关 —— 否则迟早两套规则对不上。"""
import coo_config  # 本公司配置(值在 coo/site_config.json)
import os
import re
import json
import time
from datetime import datetime, timezone, timedelta

import erp
import testdata_tools
import shipment_tools
import inventory_tools
import kingdee_tools
import web_tools
import subitem_tools
import erp_write_tools
import data_tools
import matter_tools
import doc_tools
import doc_images
import task_progress
import meeting_progress
import task_board
import feishu
import identity
import llm
import policy
import remind
import store

_CN = timezone(timedelta(hours=8))
MODEL = llm.MODEL
FAST_MODEL = llm.FAST_MODEL
MAX_STEPS = int(os.getenv('COO_MAX_STEPS', '25'))
# 一次对话的墙钟预算(秒):超了就不再开新的工具步,把已有的内容作为回复交出去。
# 为什么要它:gunicorn -w 1 下一个拖 20 分钟的请求会把 worker 拖过 --timeout 被 kill,
# 连带同一个 worker 上所有正常请求一起 500。侧边栏算得紧一点,飞书群答得慢点没关系。
TURN_BUDGET = int(os.getenv('COO_TURN_BUDGET', '150'))
_OWNERS_DEFAULT = {'purchase': coo_config.get('PURCHASE_OWNER'), 'quality': coo_config.get('QUALITY_OWNER')}

# 延时任务能跑的动作白名单:只读事实,不做任何写操作。
# 存表的是动作名而不是代码 —— 免得"到点执行一段模型给的代码"。
SCHEDULE_ACTIONS = {
    'loadtest_overview': '拉载测试总览(今天的测试数据、结局、指标)',
    'daily_facts': '当天派工事实(逾期采购单、IQC 待检、议题、已登记任务)',
    'quality_issues': '未关闭的品质议题',
    'planning_summary': '交付计划(要交付/可做/缺口,卡住的在途采购单)',
}


def owners():
    try:
        o = json.loads(os.getenv('HARNESS_OWNERS') or '{}')
        return {**_OWNERS_DEFAULT, **{k: v for k, v in o.items() if v}}
    except Exception:
        return dict(_OWNERS_DEFAULT)


def _today():
    return datetime.now(_CN).date().isoformat()


def _short(s, n=60):
    s = re.sub(r'\s+', ' ', str(s or '')).strip()
    return s if len(s) <= n else s[:n] + '…'


def fill_at(text, chat_id=None):
    """{@姓名} / {@purchase} → 真 @。"""
    ow = owners()

    def rep(m):
        key = m.group(1).strip()
        name = ow.get(key, key)
        return feishu.at(name, chat_id)
    return re.sub(r'\{@([^}]+)\}', rep, text or '')


# ================= 工具 =================

_TECHDOC_INPUT = {
    'product_code': {'type':'string','minLength':1,'description':'准确的 ERP 产品料号，例如 ZZ-H2500011'},
    'zb_code': {'type':'string','minLength':1,'description':'子件资料必须填准确 ZB 编码；不填表示产品级文档'},
    'file_name': {'type':'string','minLength':1,'description':'群文件的完整文件名，不能使用关键词或换用其他版本'},
    'source_message_id': {'type':'string','pattern':'^om_[A-Za-z0-9_-]+$','description':'list_group_files 返回的原文件消息编号'},
    'doc_type': {'type':'string','minLength':1,'description':'使用 get_technical_documents 返回的类型；组合加工子件一般为 SOP'},
    'rev': {'type':'string','description':'文档真实 REV，不得猜测；核对资料时须与目标版本一致'},
    'days': {'type':'integer','minimum':1,'maximum':3650},
}

TOOLS = [
    {'name': 'get_daily_facts',
     'description': 'ERP 今天的确定性派工事实:按部门的规则任务(逾期采购单、IQC 待检、议题等,带优先级)、已登记任务、AI 建议、数据缺块、负责人。派工和回答"今天该做什么"先调这个。',
     'input_schema': {'type': 'object', 'properties': {}}},
    {'name': 'list_tasks',
     'description': '登记在案的任务列表。默认只给当前这位同事自己的 + 未指派到人的;管理员看全部。status: open(含待采纳的建议) / done / dropped',
     'input_schema': {'type': 'object', 'properties': {'status': {'type': 'string', 'enum': ['open', 'done', 'dropped']}}}},
    {'name': 'get_task_options',
     'description': '读取任务看板同一套 ERP 产品料号目录和业务分类。登记或补齐归属前读取，使用返回的准确料号和 category id；有明确产品上下文直接归属，不反复问用户。',
     'input_schema': {'type': 'object', 'properties': {}}},
    {'name': 'update_task_assignment',
     'description': '按原任务号补齐或纠正产品归属（支持单个或逗号分隔多个智子料号、客户料号/型号、待建料号新品）和业务分类，不新建任务，不改负责人、截止日、状态或历史。先 list_tasks 和 get_task_options 核对：已有智子料号(Z开头，含立项研发/样机)填 scope_kind=product 与准确 product_code(多款用英文逗号分隔，有客户料号/项目代号可同时填 customer_code)；确无智子料号的新样机/新客户项目填 scope_kind=new_product 并在 customer_code 填客户型号(如“乐马 63760HF-2000-90”)，绝不能把新品塞进 system；仅真正跨产品的公司制度/系统事项填 system。',
     'input_schema': {'type': 'object', 'properties': {
         'task_no': {'type': 'string', 'pattern': '^T-\\d{8}-\\d+$'},
         'scope_kind': {'type': 'string', 'enum': ['product', 'new_product', 'system']},
         'product_code': {'type': 'string', 'description': 'product 时填1个或逗号分隔多个有效智子料号(ZF-/ZL-/ZY-/ZZ-)'},
         'customer_code': {'type': 'string', 'description': '可选客户料号或客户项目型号(如 M12-000235、63760HF-2000-90)；new_product 时必填'},
         'category': {'type': 'string', 'description': 'get_task_options 返回的业务分类 id'}},
         'required': ['task_no', 'scope_kind', 'category']}},
    {'name': 'add_task',
     'description': '登记或补充任务。人明确指派的用 status=open；你自己想到的必须 status=proposed 并写 reason 等人采纳。先 list_tasks 和 get_task_options 核对：已有智子料号(含在研/样机Z料号)填 scope_kind=product 与 product_code(一单多款用逗号分隔，可附 customer_code)；尚无智子料号的新样机/新项目填 scope_kind=new_product 并在 customer_code 填客户型号，绝不能把新品或样机填成 system！',
     'input_schema': {'type': 'object', 'properties': {
         'title': {'type': 'string', 'description': '动词开头一句话,≤40字,不含@'},
         'owner': {'type': 'string', 'description': '负责人姓名,必须是群成员'},
          'dept': {'type': 'string', 'description': 'get_task_options 返回的业务分类 id，不是负责人所在部门'},
          'scope_kind': {'type': 'string', 'enum': ['product', 'new_product', 'system']},
          'product_code': {'type': 'string', 'description': 'product 时填1个或逗号分隔多个已核实的智子料号；system 时省略'},
          'customer_code': {'type': 'string', 'description': '可选客户料号/项目型号(如 63760HF-2000-90、M12-000235)；new_product 时必填'},
         'due_date': {'type': 'string', 'description': 'YYYY-MM-DD,没有就省略'},
         'priority': {'type': 'integer', 'description': '1急 2常规 3低'},
         'detail': {'type': 'string'}, 'ref': {'type': 'string', 'description': '涉及的单号/议题号/供应商'},
         'ref_url': {'type': 'string'},
         'status': {'type': 'string', 'enum': ['open', 'proposed']},
         'reason': {'type': 'string', 'description': 'status=proposed 时必填:依据哪个单号/议题'}},
          'required': ['title', 'status', 'dept', 'scope_kind']}},
    {'name': 'set_task',
     'description': '改任务状态。action: done(完成) / adopt(采纳建议转正式) / drop(作废) / reopen',
     'input_schema': {'type': 'object', 'properties': {
         'task_no': {'type': 'string'}, 'action': {'type': 'string', 'enum': ['done', 'adopt', 'drop', 'reopen']},
         'note': {'type': 'string'}}, 'required': ['task_no', 'action']}},
    {'name': 'reassign_task',
     'description': '管理员在对话中明确指示调整已有任务负责人（owner）和/或截止日期（due_date）时，直接修改 1～20 条原任务（保留原 task_no，不新建替代任务，不需让用户去 ERP 前端手改）。new_owner 填在职飞书通讯录成员准确中文姓名或成员 id。',
     'input_schema': {'type': 'object', 'properties': {
         'task_nos': {'type': 'array', 'minItems': 1, 'maxItems': 20, 'items': {'type': 'string', 'pattern': '^T-\\d{8}-\\d+$'},
                      'description': '要修改的 1～20 个原任务编号列表'},
         'new_owner': {'type': 'string', 'description': '新负责人准确姓名（须在通讯录中）'},
         'due_date': {'type': 'string', 'description': '可选新截止日 YYYY-MM-DD；不改截止日则省略'},
         'note': {'type': 'string', 'description': '简短调整原因或原话摘录'}},
         'required': ['task_nos']}},
    {'name': 'report_task_progress',
     'description': '汇报已有任务的真实进展，写入同一事项的进展记录并供看板和定时提醒读取。先 list_tasks 确认准确任务号；用户汇报即应登记，不要求提供新日期。waiting_on 仅填用户明确说出的等待对象或外部依赖；不改负责人、截止日或完成状态，不发消息，不新建任务。',
     'input_schema': {'type': 'object', 'properties': {
         'task_no': {'type': 'string', 'pattern': '^T-\\d{8}-\\d+$'},
         'note': {'type': 'string', 'minLength': 1, 'maxLength': 2000,
                  'description': '引用本次用户消息或所分享纪要中的连续原文。纪要进展附 document_evidence，保留供应商、对象和具体动作。'},
         'document_evidence': {'type': 'object', 'additionalProperties': False, 'required': ['url','subject'],
             'description': '来自本次分享且已读完的会议纪要。按任务逐项登记。subject 是原单和对应纪要段落都写明的具体业务对象或单号。',
             'properties': {'url': {'type':'string','maxLength':2000}, 'subject': {'type':'string','minLength':2,'maxLength':200}}},
         'waiting_on': {'type': 'string', 'maxLength': 500,
                        'description': '等待对象引用当前消息或所引纪要段落的连续原文；没有就省略'}}, 'required': ['task_no', 'note']}},
    {'name': 'get_quality_issues', 'description': '品质议题的产品、完整描述、状态与文档链接。默认未关闭；开单比对时include_closed=true一并核对历史，不能把不同产品仅有关键词相似的单当成同一问题。',
     'input_schema': {'type': 'object', 'properties': {'include_closed':{'type':'boolean'}}}},
    {'name': 'get_quality_issue', 'description': '按准确议题号读取 ERP 当前状态、描述和完整附件列表（文件名与地址），含已关闭议题。核实报告是否挂载必须读取此工具，不要让用户代查。',
     'input_schema': {'type': 'object', 'properties': {'issue_no': {'type': 'string'}}, 'required': ['issue_no']}},
    {'name':'get_quality_issue_source', 'description':'按原开单来源消息查ERP实际议题，含已关闭单；写入回执不明时先查询，不盲目重建。',
     'input_schema':{'type':'object','properties':{'source_message_id':{'type':'string','pattern':'^om_[A-Za-z0-9_-]+$'}},'required':['source_message_id']}},
    {'name': 'ensure_quality_issue',
     'description': '执行原群已明确交办的开品质议题。description必须整理为正式描述：产品/对象、异常现象、当前对策、待核实项，不能照抄聊天。source_quote仅保存原始证据，不作描述正文。先核对已有议题、产品；按来源去重回读确认。未知数量根因不阻挡登记，也不臆定。之后挂原图、按原任务及原群推进并checkpoint。',
     'input_schema': {'type': 'object', 'properties': {
         'source_message_id': {'type':'string','pattern':'^om_[A-Za-z0-9_-]+$'},
         'source_quote': {'type':'string','minLength':1,'maxLength':6000},
         'description': {'type':'string','minLength':20,'maxLength':3000,'description':'正式品质描述。首段一句话概括产品和主要异常，正文通常约250字，分清反馈事实、在办对策和待核实项；不写BOM推导、工具回执、口语片段或未经核实的图片读数，不臆定根因及验证结论'},
         'product_code': {'type':'string'}}, 'required':['source_message_id','source_quote','description']}},
    {'name':'revise_quality_issue', 'description':'按原议题号修正正式描述、已核实产品对象及原文证据，同步原飞书文档和已有通知，不另开议题、不改状态数量或完成结论。先get_quality_issue核实当前内容，保留未知项，不以聊天原文替代正式描述。',
     'input_schema':{'type':'object','properties':{
         'issue_no':{'type':'string','pattern':'^QI-\\d{8}-\\d+$'},
         'source_message_id':{'type':'string','pattern':'^om_[A-Za-z0-9_-]+$'},
         'source_quote':{'type':'string','minLength':1,'maxLength':6000},
         'description':{'type':'string','minLength':20,'maxLength':3000,'description':'简洁书面描述，首段必须概括产品和主要异常；不写内部核查过程或未经核实的数字'},
         'product_code':{'type':'string'}},'required':['issue_no','source_message_id','source_quote','description']}},
    {'name': 'attach_quality_image',
     'description': '把当前群准确消息中的原图挂到已核实的品质议题，按来源图片去重并回读确认。message_id和resource_key来自原群证据，不接受猜测或外链。',
     'input_schema': {'type':'object','properties':{
         'issue_no':{'type':'string','pattern':'^QI-\\d{8}-\\d+$'},
         'message_id':{'type':'string','pattern':'^om_[A-Za-z0-9_-]+$'},
         'resource_key':{'type':'string','pattern':'^img_[A-Za-z0-9_-]+$'}},
         'required':['issue_no','message_id','resource_key']}},
    {'name': 'attach_file_to_issue',
     'description': ('把**群里发过的**文件(8D 报告、测试报告、承认书…)挂到某条品质议题的附件里。'
                     '文件按文件名关键词在群台账里找,议题按议题号精确匹配。'
                     '这是**写操作**:动手前先用 list_group_files 确认文件确实发过、'
                     '用 get_quality_issues 确认议题号,两个都对上再调。'
                     '文件名对上一份以上时不要猜,把候选说给同事让他挑。'
                     '按文件名找的范围是**这句话所在的群 + 主群**;台账只收机器人在的群,'
                     '刚发的文件要等一轮入库才看得到。找不到就如实说,别改用猜的链接。'),
     'input_schema': {'type': 'object', 'properties': {
         'issue_no': {'type': 'string', 'description': '议题号,如 QI-20260922-001'},
         'file_name': {'type': 'string', 'description': '文件名里的关键词,如 8D'},
         'days': {'type': 'integer', 'description': '往回找几天,默认 30'}},
         'required': ['issue_no', 'file_name']}},
    {'name': 'get_technical_documents',
     'description': '读取准确产品料号及其 ZB 子件的技术文档归属、允许类型、必备资料和现行/历史版本。核对是否已归档时同时给完整 file_name、source_message_id、doc_type 和真实 rev，会比较 ERP 文件与飞书原件内容；这是只读核查。',
     'input_schema': {'type':'object','properties':_TECHDOC_INPUT,'required':['product_code']}},
    {'name': 'attach_file_to_technical_documents',
     'description': '把已在群里发过的原文件归档到 ERP 产品资料或 ZB 子件资料（如组合加工 SOP），不是品质议题附件。先查 get_technical_documents 和 list_group_files；使用完整文件名和原消息编号，不能替换其他文件。已有有效同类资料时只在用户给出不同的新 REV 与真实变更说明后升版，不自动同步承认状态。取得 confirmed 才算完成；未知结果先只读核对，不重传。',
     'input_schema': {'type':'object','properties':{**_TECHDOC_INPUT,
         'note':{'type':'string','description':'用户或文件给出的真实变更说明；不得编造'},
         'report_date':{'type':'string','description':'真实报告日期 YYYY-MM-DD，綠料报告必填'}},
         'required':['product_code','file_name','source_message_id','doc_type']}},
    {'name': 'get_product_dossier', 'description': '按产品料号取档案:基本信息、BOM、文档、历史品质议题、缺口。ZB子件在库数量使用get_inventory，不用产品档案或交付计划代替库存查询。',
     'input_schema': {'type': 'object', 'properties': {'code': {'type': 'string'}}, 'required': ['code']}},
    {'name': 'read_feishu_doc', 'description': '按完整链接读取飞书文档、Wiki、电子表格或多维表格。Wiki 自动解析实际对象，表格自动读完分页，返回完整正文。先读取用户给的链接再回答，不要求转存 ERP 或复制文本。resources 列出尚需读取的图片、附件和嵌入对象，不能当作已理解其内容。',
     'input_schema': {'type': 'object', 'properties': {'url': {'type': 'string'}}, 'required': ['url']}},
    {'name': 'get_planning_summary', 'description': '交付计划:每个产品的要交付/可做/缺口,以及卡着的在途采购单(交期、剩余)。',
     'input_schema': {'type': 'object', 'properties': {}}},
    {'name': 'get_chat_members', 'description': '主群成员名单(派任务前确认姓名)。',
     'input_schema': {'type': 'object', 'properties': {}}},
    {'name': 'search_messages',
     'description': '在群消息台账里查历史消息(不是现场拉飞书)。回答"之前群里说过什么/谁提过这件事"必须用这个,不许凭印象。',
     'input_schema': {'type': 'object', 'properties': {
         'keyword': {'type': 'string', 'description': '关键词,如料号/议题号/供应商/事项名'},
         'chat_name': {'type': 'string', 'description': '限定某个群,不填则全部群'},
         'days': {'type': 'integer', 'description': '往回查几天,默认 30'},
         'limit': {'type': 'integer', 'description': '最多几条,默认 30'}}}},
    {'name': 'read_group_attachment',
     'description': '读取同群原文件或图片，可直接使用消息编号。独立图片同时调用视觉分析与OCR，可传 question 指定高精度看图/抄表指令（如“逐行提取图中手写表格的所有列与数字，看不清标[待核]”）；visual_complete表示是否真正完成图片观察，失败不得把OCR当作看图；用户已描述异常仍应推进登记与品质核实。支持DOCX（Word正文、页眉页脚、表格、密码解密及内嵌位图OCR）、XLSX（密码解密及内嵌图片OCR）及PDF文字；XLS（Excel 97-2003）同样可解密，但只读单元格文字，不读内嵌图片；旧版二进制.doc不支持。大工作簿或长文档优先query、再sheet_name；按next_text_offset及next_image_offset分别续读，query只覆盖匹配章节。',
     'input_schema': {'type':'object','properties':{
         'message_id':{'type':'string','pattern':'^om_[A-Za-z0-9_-]+$'},
         'file_name':{'type':'string'},'resource_key':{'type':'string'},'password':{'type':'string'},
         'question':{'type':'string','description':'可选：针对图片的具体识别/提取指令，如逐行抄录手写测试数据表格'},
         'image_offset':{'type':'integer','minimum':0},'text_offset':{'type':'integer','minimum':0},
         'query':{'type':'string','description':'检索文档或工作簿文字（工作簿同时匹配相关工作表图片），如套管'},
         'ocr_images':{'type':'boolean','description':'是否识别内嵌图片；query默认先只检索文字，再用sheet_name或ocr_images=true精读相关图片'},
         'sheet_name':{'type':'string','description':'准确工作表名，可从sheet_names选择'}},'required':['message_id']}},
    {'name': 'list_group_files',
     'description': '列出群里发过的文件(8D 报告、承认书、测试报告等),可按关键词过滤。',
     'input_schema': {'type': 'object', 'properties': {
         'keyword': {'type': 'string', 'description': '文件名关键词,如 8D / 承认书 / 信赖性'},
         'days': {'type': 'integer', 'description': '往回查几天,默认 90'},
         'limit': {'type': 'integer', 'description': '最多几条,默认 30'}}}},
    {'name': 'list_group_tables',
     'description': '列出本群发过的飞书电子表格/多维表格/文档链接(带标题、最近谁发的)和最近一次置顶动作的时间。'
                    '同事说"改本群置顶的表/那张表/群里的表格"时,写之前必须先调它找准目标;飞书读不到置顶具体是哪份,'
                    '按对方原话选类型(电子表格=sheets,多维表格=base),拿不准就把候选链接发给对方确认,不要猜。',
     'input_schema': {'type': 'object', 'properties': {
         'days': {'type': 'integer', 'description': '往回查几天,默认 60'},
         'limit': {'type': 'integer', 'description': '最多几份,默认 15'}}}},
    {'name': 'remember', 'description': '记住同事交代的规则/偏好/决定,以后照做。kind: note / decision',
     'input_schema': {'type': 'object', 'properties': {'text': {'type': 'string'}, 'kind': {'type': 'string', 'enum': ['note', 'decision']}},
                      'required': ['text']}},
    {'name': 'send_group_message', 'description': '主动往主群发一条消息(不是回复)。只在人明确要求"发到群里"或定时派工时用。文本里 @ 人写 {@姓名}。侧边栏里不可用。',
     'input_schema': {'type': 'object', 'properties': {'text': {'type': 'string'}}, 'required': ['text']}},

    # ---- 跨人问询:AI 之间替人传话。走 ai_inquiry 表,不进主群 ----
    {'name': 'ask_colleague',
     'description': ('替当前这位同事去问另一个人一个问题(比如"这批料什么时候到")。'
                     '问题会进对方的 ERP 侧边栏和飞书私聊,**不会发到群里**。'
                     '只在你确实需要别人回答、而且这位同事让你去问时才用;'
                     '能用工具查到的事实先自己查,别拿这个代替查数据。'),
     'input_schema': {'type': 'object', 'properties': {
         'to': {'type': 'string', 'description': '问谁:姓名或邮箱'},
         'question': {'type': 'string', 'description': '要问的原话,一句话说清,≤200字'},
         'context_ref': {'type': 'string', 'description': '可选的依据:单号/料号/议题号'}},
         'required': ['to', 'question']}},
    {'name': 'answer_inquiry',
     'description': '回答一条问你的问询(用 thread_no,如 Q-20261014-001)。只有收件人本人能答。',
     'input_schema': {'type': 'object', 'properties': {
         'thread_no': {'type': 'string'}, 'answer': {'type': 'string'}},
         'required': ['thread_no', 'answer']}},

    # ---- 延时任务:「@ 他一下,2 小时后来拉今天的测试数据」----
    {'name': 'schedule_task',
     'description': ('登记一件"过一会儿自动做"的事。到点 coo 自己执行,结果发回给发起人'
                     '(侧边栏会话里 / 飞书私聊),不需要发起人再问一次。'
                     '当前这位同事说"X 小时后/X 分钟后帮我拉一下…"时用这个。'),
     'input_schema': {'type': 'object', 'properties': {
         'delay_minutes': {'type': 'integer', 'description': '多少分钟后执行(1~10080)。优先用这个,别自己算绝对时间'},
         'run_at': {'type': 'string', 'description': '绝对时间 ISO8601(带时区)。给了 delay_minutes 就不用它'},
         'action': {'type': 'string', 'enum': sorted(SCHEDULE_ACTIONS.keys()),
                    'description': '; '.join(f'{k}={v}' for k, v in SCHEDULE_ACTIONS.items())},
         'args': {'type': 'object', 'description': '动作参数,一般不用填'},
         'label': {'type': 'string', 'description': '对发起人的一句话说明,如"拉今天的拉载测试数据"'}},
         'required': ['action', 'label']}},
    {'name': 'get_test_data',
     'description': '拉载测试总览:今天/最近的测试轮次、结局(看事件不看 status)、指标。总览不含逐条FQC和完整NTC点；详细分析继续用 get_test_records、get_test_journey、get_loadtest_run、get_loadtest_samples，不可仅凭总览断言数据不存在。',
     'input_schema': {'type': 'object', 'properties': {
         'run_key': {'type': 'string', 'description': '限定某一个批次,不填给总览'}}}},
    *testdata_tools.TOOLS,
    *shipment_tools.TOOLS,
    *inventory_tools.TOOLS,
    *kingdee_tools.TOOLS,
    *web_tools.TOOLS,
    *subitem_tools.TOOLS,
    *erp_write_tools.TOOLS,
    *data_tools.TOOLS,
    *matter_tools.TOOLS,
    *doc_tools.TOOLS,
    *doc_images.TOOLS,
]


def _planning_summary():
    pl = erp.planning()
    out = []
    for p in pl.get('products') or []:
        mk = p.get('makeable') or {}
        pos = []
        for ps in p.get('positions') or []:
            for ip in ps.get('intransit_pos') or []:
                if float(ip.get('remain') or 0) > 0:
                    due = ip.get('due')
                    pos.append({'po': ip.get('po_no'), 'supplier': ip.get('supplier'), 'remain': ip.get('remain'),
                                'due': datetime.fromtimestamp(due / 1000, _CN).date().isoformat() if due else None})
        out.append({'product': p.get('part_no') or p.get('product'), 'demand': p.get('demand_total'), 'gap': p.get('gap'),
                    'makeable': {k: mk.get(k) for k in ('finished', 'factory', 'stock', 'intransit', 'total')},
                    'intransit_po': pos[:8]})
    return {'products': out, 'error': pl.get('error')}


def _who(ctx):
    """这次对话以谁的名义签字(登记任务的 by、记忆的 by)。

    **没有兜底。** 原来这里是 `ctx.get('sender') or 'soai'`:身份一丢就变成"某个默认人"
    在登记任务,审计直接断链,而且断得悄无声息。宁可炸出来。
    """
    actor = ctx.get('actor')
    if actor is None:
        raise RuntimeError('ctx 里没有 actor:每次对话都必须带身份(identity.Actor)')
    return actor.name or actor.email or 'soai'


def _find_task(task_no):
    """按单号把任务捞出来(状态未知,三个都翻一遍)。"""
    for st in ('open', 'done', 'dropped'):
        for r in erp.tasks(st):
            if str(r.get('task_no')) == str(task_no):
                return r
    return None


def _notify_inquiry(row, to_self=False):
    """把新问询用飞书私聊送到对方手上。**尽力而为** —— 发不出去不该让工具调用失败,
    未答的问询保留在 ERP 侧边栏。"""
    try:
        em = row.get('from_email') if to_self else row.get('to_email')
        # 走 remind 那条口:通讯录权限没开时 `open_id_of_email` 对全公司返回 '',
        # 这条问询私聊就会一直静默地发不出去(而且三条提醒路都靠它)。
        oid = remind.open_id_for(em)
        if not oid:
            return False
        if to_self:
            body = (f'【问询答复】{row.get("thread_no")}\n'
                    f'{row.get("to_name") or row.get("to_email")} 答复了你:'
                    f'{row.get("question")}\n→ {row.get("answer")}')
        else:
            again = bool(row.get('reused'))   # 接在原问询上再问一次,不是新问询
            body = (f'【{"再提醒一次" if again else "有人问你一件事"}】{row.get("thread_no")}\n'
                    f'{row.get("from_name") or row.get("from_email")} 问:'
                    f'{row.get("latest_question") or row.get("question")}'
                    + (f'\n(依据:{row["context_ref"]})' if row.get('context_ref') else '')
                    + '\n回复:在 ERP 右侧「soai 助手」里跟它说"答复 '
                    + f'{row.get("thread_no")}:<你的答复>"'
                    + ('\n如果这件事已经处理完,或者不归你管,回一句就行,我不会再问。' if again else ''))
        feishu.send_dm(oid, body)
        # 记台账,回执里才看得到这几句私聊。**发出去之后才记**(见 store.log_dm)。
        # kinds 留空:问询不是"名下登记的任务",凑一个数会让回执抬头凭空多一件。
        store.log_dm('inquiry', body, to_open_id=oid, to_email=em or '')
        return True
    except Exception as e:
        print(f'[coo] 问询私聊未送达({e}),可在 ERP 侧边栏查看', flush=True)
        return False


def _group_file_rows(kw, args, ctx, chat_id):
    """在"该找的那几个群"里按文件名找文件,合并去重。

    为什么要两个群:政策把非 admin 的群搜索收窄到主群,**那是对的** —— 它防的是"读到别的群
    在聊什么"。但挂附件不是读群内容,是"把**我刚发的那个**文件挂上";而人是在哪个群说的这句话,
    文件基本就发在哪个群。只搜主群会让这个工具在最需要它的地方恒返回"没找到" ——
    实测那份 8D 就发在「22KW 变压器」群,不在主群。

    所以:政策给的主群**(下限,不能去掉)** ∪ 这句话所在的群。`ctx['chat_id']` 由入口注入
    (飞书事件里带的),**模型改不了**,所以拿它当作用域是安全的,不是把闸门交给模型。
    """
    chats = list(dict.fromkeys([c for c in ((ctx or {}).get('chat_id'), chat_id) if c]))
    if not chats:
        chats = [None]          # 没有政策收窄(admin 从侧边栏问)→ 照旧全群搜
    days, rows, seen = int(args.get('days') or 30), [], set()
    for c in chats:
        for r in store.group_files(kw, days=days, limit=30, chat_id=c):
            k = (r.get('message_id'), r.get('name'))
            if k not in seen:
                seen.add(k); rows.append(r)
    return rows


def _attach_file_to_issue(args, ctx, chat_id):
    """把群里发过的文件挂到某条品质议题的附件上。

    为什么要单独一个工具:ERP 早就有 `POST /api/erp/quality-issues/<id>/upload-file`,
    但附件是**飞书消息里的文件**,得先从台账拿到 message_id、再从飞书把字节下下来 ——
    中间这两步模型做不了,只能由代码串起来。实测里一句「把刚刚的 8D 报告挂到相应的
    品质议题上」,模型翻遍了 list_group_files / get_quality_issues / search_messages,
    五步烧完也没能做成一件事:它没有可写的口子。
    """
    issue_no = str(args.get('issue_no') or '').strip()
    kw = str(args.get('file_name') or args.get('keyword') or '').strip()
    if not issue_no or not kw:
        return {'error': '要同时给出议题号(issue_no)和文件名关键词(file_name)'}
    # 按议题号查的是**全部**议题(含已关闭),所以"查不到"是真的不存在;
    # 查到了但已关闭要单独说 —— 否则模型会去翻 get_quality_issues 的列表(那里也看不见已关闭的),
    # 反复查同一处直到步数烧完。
    issue = erp.quality_issue_by_no(issue_no)
    if not issue:
        return {'error': f'没有 {issue_no} 这条议题。先用 get_quality_issues 核对议题号'}
    if str(issue.get('status') or '') == '关闭':
        return {'error': f'{issue_no} 已关闭,不能再挂附件。要是资料确实该留,让品质重新开一条议题'}

    rows = _group_file_rows(kw, args, ctx, chat_id)
    cands = []
    for r in rows:
        for f in (r.get('files') or []):
            if not (f.get('file_key') and r.get('message_id')):
                continue
            cands.append({'file_name': f.get('file_name') or r.get('name') or '',
                          'file_key': f['file_key'], 'kind': f.get('kind') or 'file',
                          'message_id': r['message_id'], 'sender': r.get('sender'),
                          'at': r.get('at'), 'chat': r.get('chat')})
    if not cands:
        return {'error': f'群消息台账里没有文件名带「{kw}」的文件。先用 list_group_files 看一眼;'
                         f'如果确实是刚发的,要等一轮群消息入库之后才进得来'}

    # 同名的不挂第二遍 —— 挂附件是追加,重复挂会在议题上出现两份一样的 8D
    have = {str(x.get('title') or '') for x in (issue.get('files') or []) if isinstance(x, dict)}
    fresh = [c for c in cands if c['file_name'] not in have]
    if not fresh:
        return {'ok': True, 'already': True, 'issue_no': issue_no,
                'message': f'{issue_no} 上已经有「{cands[0]["file_name"]}」了,没有重复挂'}

    if len(fresh) > 1:
        # 名字对上一份以上**不猜**:挂错了就是往正式议题上放错资料,比多问一句贵得多
        return {'need_choice': True, 'issue_no': issue_no,
                'message': f'文件名带「{kw}」的有 {len(fresh)} 份,要挂哪一份?',
                'candidates': [{'file_name': c['file_name'], 'sender': c['sender'], 'at': c['at'],
                                'chat': c['chat']} for c in fresh[:8]]}

    pick = fresh[0]
    limit = int(os.getenv('COO_ATTACHMENT_MAX_BYTES', str(50 * 1024 * 1024)))
    if limit <= 0:
        raise ValueError('COO_ATTACHMENT_MAX_BYTES 必须是正整数')
    data, err = feishu.download(pick['message_id'], pick['file_key'], kind=pick['kind'], max_bytes=limit)
    if not data:
        return {'error': f"从飞书下载「{pick['file_name']}」失败: {err}"}
    r = erp.quality_issue_attach(issue['id'], pick['file_name'], data, by=_who(ctx))
    if not r.get('success'):
        return {'error': f"挂附件失败: {r.get('error')}"}
    return {'ok': True, 'issue_no': issue_no, 'file': pick['file_name'], 'bytes': len(data),
            'from': f"{pick['sender']} 于 {pick['at']} 发在{pick.get('chat') or '群里'}",
            'files_count': len(r.get('files') or [])}


def run_tool(name, args, ctx):
    """执行工具。ctx: {'actor'(必填), 'chat_id', 'allow_send', 'surface', 'session_id'}

    闸门在第一行:policy.allowed 判"能不能调",顺带给出**强制作用域**。
    这里不是安全边界(边界是 identity.require_key + ERP 的 @require_auth),
    它的作用是让模型被诱导时也拿不到不该拿的东西,并在提示词之外再兜一道。
    """
    actor = ctx.get('actor')
    if actor is None:
        return {'error': '内部错误:这次对话没有身份,工具一律不执行'}
    args = dict(args or {})
    ok, why, scope = policy.allowed(name, args, actor)
    if not ok:
        return {'error': why}
    scoped_chat = (scope or {}).get('chat_id')      # 非 admin 的群消息/群文件一律收窄到主群
    try:
        if name in matter_tools.NAMES:
            return matter_tools.execute(name, args, ctx)
        if name == 'get_daily_facts':
            f = erp.daily_facts()
            stored = f.get('stored') or []
            proposed = f.get('proposed') or []
            # 侧边栏不能绕开 list_tasks 的收窄:同一个 handler 里 list_tasks 特意只给"自己的活",
            # get_daily_facts 却原样吐出全公司的(harness_api 的 daily-tasks 不按 owner 过滤)。
            # 只收窄 erp 这个门 —— 飞书群和定时派工(system)照旧看全量,否则早派工会缺人。
            if actor.surface == 'erp' and not actor.is_admin:
                me = (actor.name or '').strip()
                _mine = lambda t: (not (t.get('owner') or '').strip()
                                   or (me and (t.get('owner') or '').strip() == me))
                stored = [t for t in stored if _mine(t)]
                proposed = [t for t in proposed if _mine(t)]
            progress = task_progress.read()
            return {'date': f.get('date'), 'owners': f.get('owners'), 'tasks': f.get('tasks'),
                    'stored': [{'no': t.get('task_no'), 'title': t.get('title'), 'owner': t.get('owner'), 'due': t.get('due_date'),
                                'overdue_days': t.get('overdue_days'), 'remind_count': t.get('remind_count'),
                                'progress': task_progress.for_task(progress, t)} for t in stored],
                    'proposed': [{'no': t.get('task_no'), 'title': t.get('title'), 'owner': t.get('owner'), 'why': t.get('ai_note')}
                                 for t in proposed],
                    'errors': f.get('errors'), 'rule_text': f.get('rule_text')}
        if name == 'list_tasks':
            rows = erp.tasks(args.get('status') or 'open')
            # 越权修正:这个接口返回**全公司**的 open 任务(harness_api 里不过滤 owner、无鉴权)。
            # 侧边栏是"每个人自己的助手",不该把别人的活摊开给所有人看。管理员照旧看全量。
            if not actor.is_admin and actor.surface != 'system':
                me = (actor.name or '').strip()
                rows = [r for r in rows if (not (r.get('owner') or '').strip())
                        or (me and (r.get('owner') or '').strip() == me)]
            progress = task_progress.read()
            return [{'no': r.get('task_no'), 'title': r.get('title'), 'owner': r.get('owner'), 'dept': r.get('dept'),
                     'status': r.get('status'), 'due': r.get('due_date'), 'source': r.get('source'), 'created': str(r.get('created_at'))[:10],
                     'ref': r.get('ref'), 'ref_url': r.get('ref_url'), 'detail': r.get('detail'), 'note': r.get('ai_note'),
                     'category': task_board.category_of('erp', r)[0],
                     'category_inferred': task_board.category_of('erp', r)[1],
                     **task_board.registered_assignment(r),
                     'progress': task_progress.for_task(progress, r)}
                    for r in rows]
        if name == 'get_task_options':
            return erp.task_options()
        if name == 'update_task_assignment':
            task = _find_task(args['task_no'])
            if not task:
                return {'error': '未找到准确任务号，请先核实'}
            if not actor.is_admin and (not actor.name or task.get('owner') != actor.name):
                return {'error': '只能更新自己负责的任务归属'}
            return erp.task_assignment(args['task_no'], args['scope_kind'], args['category'],
                                       args.get('product_code') or '', args.get('customer_code') or '')
        if name == 'report_task_progress':
            task = _find_task(args['task_no'])
            if not task:
                return {'error': '未找到准确任务号，请先核实'}
            if not actor.is_admin and (not actor.name or task.get('owner') != actor.name):
                return {'error': '只能汇报自己负责的任务'}
            note, waiting = args['note'].strip(), (args.get('waiting_on') or '').strip()
            if 'document_evidence' in args:
                source, passage = meeting_progress.verified_passage(task, args['document_evidence'], note, waiting,
                    task_progress.current_message(ctx), ctx.get('progress_document'), ctx.get('source_message_id'), ctx.get('chat_id'))
                return task_progress.report(task, _who(ctx), note, waiting, source=source, passage=passage)
            return task_progress.report(task, _who(ctx), note, waiting, source=task_progress.source_from_context(ctx, note))
        if name == 'add_task':
            st = args.get('status') or 'proposed'
            if st == 'proposed' and not args.get('reason'):
                return {'error': 'status=proposed 必须给 reason'}
            r = erp.task_add(args.get('title'), owner=args.get('owner'), dept=args.get('dept'), due_date=args.get('due_date'),
                             detail=args.get('detail') or '', ref=args.get('ref') or '', ref_url=args.get('ref_url') or '',
                             priority=args.get('priority') or 2, source='chat' if st == 'open' else 'ai',
                              by=_who(ctx), status=st, ai_note=args.get('reason') or '',
                              scope_kind=args.get('scope_kind'), product_code=args.get('product_code') or '',
                              customer_code=args.get('customer_code') or '')
            return r.get('item') or r
        if name == 'reassign_task':
            if not actor.is_admin:
                return {'error': '修改任务负责人或截止日期需要管理员权限', 'effect_state': 'not_started'}
            if ctx.get('human_message') is False or actor.surface == 'system':
                return {'error': '修改任务负责人须由管理员在飞书或ERP对话中明确下达，后台自动任务不自行改派', 'effect_state': 'not_started'}
            return erp.task_reassign(
                args.get('task_nos') or [],
                new_owner=(args.get('new_owner') or '').strip(),
                due_date=(args.get('due_date') or '').strip(),
                note=(args.get('note') or '').strip(),
                by=_who(ctx),
            )
        if name == 'set_task':
            import matter_service
            if args['action'] == 'done' and matter_service.enabled():
                if not ctx.get('operation_id'):
                    return {'error': '完成任务须通过 verify_matter 核验原业务条件，不能只凭口头备注关闭'}
                return matter_service.verify(args['task_no'], actor, ctx['operation_id'], close=True)
            # 收窄:非管理员只能动自己的任务。判据是任务表里的 owner,不是模型说的。
            if not actor.is_admin and actor.surface != 'system':
                t = _find_task(args['task_no'])
                if t is None:
                    return {'error': f"没找到任务 {args['task_no']}"}
                me = (actor.name or '').strip()
                # 先要"知道你叫什么"。漏了这条,无主任务(owner 为空)对**所有人**都成立:
                # '' != '' 为假,两个空串会被判成"就是你",谁都能关掉无主任务。
                if not me:
                    return {'error': '没法确认你的姓名(ERP 里没登记),不能改任务。请管理员在权限页补上姓名'}
                if (t.get('owner') or '').strip() != me:
                    return {'error': f"{args['task_no']} 的负责人是 {t.get('owner') or '未指派'},不是你,不能替你改"}
            return erp.task_action(args['task_no'], args['action'], note=args.get('note') or '', by=_who(ctx))
        if name == 'get_quality_issues':
            return [{'no': i.get('issue_no'), 'status': i.get('status'), 'severity': i.get('severity'), 'material': i.get('material_code'),
                     'product_code': i.get('product_code'), 'desc': i.get('description'), 'doc': i.get('doc_url'), 'created': str(i.get('created_at'))[:10]}
                    for i in (erp._all_issues() if args.get('include_closed') else erp.quality_issues())]
        if name in ('ensure_quality_issue', 'attach_quality_image', 'revise_quality_issue'):
            import quality_tools
            return {'ensure_quality_issue':quality_tools.ensure, 'attach_quality_image':quality_tools.attach,
                    'revise_quality_issue':quality_tools.revise}[name](args, ctx)
        if name == 'get_quality_issue_source':
            import quality_tools
            issue = next((i for i in quality_tools.reports() if quality_tools.source_matches(i, args['source_message_id'])), None)
            return {'found': bool(issue), 'verified': bool(issue), 'issue': issue}
        if name == 'get_quality_issue':
            issue = erp.quality_issue_by_no(args['issue_no'])
            if issue is None:
                return {'error': 'ERP 中没有这条议题，请核对议题号'}
            if not isinstance(issue.get('files'), list):
                return {'error': 'ERP 未返回有效附件列表，暂时无法核实挂载状态'}
            return {key: issue.get(key) for key in ('id','issue_no','status','description','doc_url','files')}
        if name == 'attach_file_to_issue':
            return _attach_file_to_issue(args, ctx, scoped_chat)
        if name == 'get_product_dossier':
            return _truncate(erp.dossier(args['code']), 12000)
        if name == 'get_subitem_application_options':
            return subitem_tools.options(args)
        if name == 'get_subitem_application':
            return subitem_tools.read(args)
        if name == 'submit_subitem_application':
            rows = []
            for file in args.get('source_files') or []:
                rows.extend(_group_file_rows(file['file_name'], {'days': 3650}, ctx, scoped_chat))
            return subitem_tools.submit(args, ctx, rows)
        if name in ('get_technical_documents','attach_file_to_technical_documents'):
            import techdoc_tools
            rows=_group_file_rows(args['file_name'],args,ctx,scoped_chat) if args.get('file_name') else []
            if name=='get_technical_documents':
                return techdoc_tools.read(args,rows)
            return techdoc_tools.attach(args,rows,_who(ctx))
        if name == 'read_feishu_doc':
            d = erp.feishu_doc_text(args['url'])
            txt = d.get('text') or d.get('content') or d.get('raw') or ''
            return {**d, 'title': d.get('title') or d.get('name'), 'text': str(txt)}
        if name == 'get_planning_summary':
            return _planning_summary()
        if name == 'get_chat_members':
            if actor.surface == 'erp':
                # 侧边栏不给群成员(那要读主群),给公司通讯录更贴题:派任务前确认姓名用得上。
                return [p['name'] for p in ((erp.directory().get('people') or []))][:200]
            return [m['name'] for m in feishu.members(ctx.get('chat_id'))]
        if name == 'search_messages':
            return store.search_msgs(args.get('keyword') or '',
                                     # 有作用域时**丢掉模型填的 chat_name** —— 边界不能被参数绕开
                                     chat_name=None if scoped_chat else args.get('chat_name'),
                                     days=int(args.get('days') or 30), limit=int(args.get('limit') or 30),
                                     chat_id=scoped_chat)
        if name == 'list_group_files':
            return store.group_files(args.get('keyword') or '', days=int(args.get('days') or 90),
                                     limit=int(args.get('limit') or 30), chat_id=scoped_chat)
        if name == 'list_group_tables':
            import group_tables
            # 只看这句话所在的群:提问的人本来就在群里,不会漏到别的群;没有就地群时退回作用域群
            return group_tables.list_tables(ctx.get('chat_id') or scoped_chat,
                                            days=args.get('days') or 60, limit=args.get('limit') or 15)
        if name == 'read_group_attachment':
            import group_attachment
            chats={chat for chat in (ctx.get('chat_id'), scoped_chat) if chat}
            if not chats:
                return {'error':'读取群附件需要来源群上下文，请从原群继续'}
            return group_attachment.read(args,chats)
        if name == 'remember':
            store.remember(args.get('kind') or 'note', args['text'], {'by': _who(ctx)})
            return {'ok': True}
        if name == 'send_group_message':
            if not ctx.get('allow_send'):
                return {'error': '当前对话不允许主动发群;直接把内容作为回复即可'}
            mid = feishu.send_text(feishu.MAIN_CHAT_ID, fill_at(args['text']))
            return {'ok': True, 'message_id': mid}
        if name == 'ask_colleague':
            to_email = identity.email_of(args.get('to'))
            if not to_email:
                return {'error': f'通讯录里找不到「{args.get("to")}」。给我对方的企业邮箱,或者让管理员把他加进通讯录'}
            if to_email == (actor.email or '').lower():
                return {'error': '这是你自己 —— 换个收件人,或者直接说你要做什么'}
            try:
                row = store.inquiry_add(actor, to_email, args.get('question'),
                                        to_name=identity.name_of_email(to_email),
                                        context_ref=args.get('context_ref') or '',
                                        session_id=ctx.get('session_id'), surface=actor.surface)
            except store.InquiryHeld as held:
                # 同一件事已经问够了或刚问过:不再打扰对方,把下一步怎么办告诉模型
                return {'ok': False, 'held': True, 'error': str(held)}
            sent = _notify_inquiry(row)
            again = bool(row.get('reused'))
            return {'ok': True, 'thread_no': row.get('thread_no'), 'to': to_email,
                    'dm_sent': sent, **({'reused': True, 'asks': row.get('asks')} if again else {}),
                    'note': (f"对方还有一条没答的问询 {row.get('thread_no')}，这次接在它上面提醒（第 {row.get('asks')} 次），没有新开。"
                             if again else f"已登记 {row.get('thread_no')}。") + ('已飞书私聊通知对方。' if sent
                            else '对方飞书私聊没送到(可能不在应用可用范围),会在他的 ERP 侧边栏和晚间提醒里出现。')
                            + '他答复后我会告诉你。'}
        if name == 'answer_inquiry':
            row, err = store.inquiry_answer(args['thread_no'], args.get('answer'),
                                            to_email=(actor.email or '').lower(),
                                            answer_session_id=ctx.get('session_id'))
            if err:
                return {'error': err}
            _notify_inquiry(row, to_self=True)
            return {'ok': True, 'thread_no': args['thread_no'], 'answered_to': row.get('from_email')}
        if name == 'schedule_task':
            action = args.get('action')
            if action not in SCHEDULE_ACTIONS:
                return {'error': f'action 只能是 {sorted(SCHEDULE_ACTIONS)}'}
            try:
                mins = int(args.get('delay_minutes') or 0)
            except Exception:
                mins = 0
            if not mins and not args.get('run_at'):
                return {'error': '要给我 delay_minutes(多少分钟后)或 run_at(绝对时间)'}
            if mins > 10080:
                return {'error': '最多往后 7 天'}
            row = store.schedule_add(actor, action, args=args.get('args') or {},
                                     run_at=args.get('run_at') if not mins else None,
                                     delay_minutes=mins, label=args.get('label') or '',
                                     surface=actor.surface, chat_id=ctx.get('chat_id'),
                                     session_id=ctx.get('session_id'))
            return {'ok': True, 'id': row.get('id'), 'run_at': store.fmt_cn(row.get('run_at'), '%Y-%m-%d %H:%M:%S'),
                    'action': action,
                    'note': f"已登记,{store.fmt_cn(row.get('run_at'))} 我会自己跑一遍"
                            f"「{SCHEDULE_ACTIONS[action]}」,结果直接发回给你,不用再问我。"}
        if name == 'get_test_data':
            if args.get('run_key'):
                return testdata_tools.execute('get_loadtest_run', args)
            return _truncate(erp.loadtest_overview(args.get('run_key')), 12000)
        if name in testdata_tools.NAMES:
            return testdata_tools.execute(name, args)
        if name in shipment_tools.NAMES:
            return shipment_tools.execute(name, args, actor)
        if name in inventory_tools.NAMES:
            return inventory_tools.execute(name, args)
        if name in kingdee_tools.NAMES:
            return kingdee_tools.execute(name, args, actor)
        if name in web_tools.NAMES:
            return web_tools.execute(name, args)
        if name in erp_write_tools.NAMES:
            rows = []
            for file in args.get('files') or []:
                rows.extend(_group_file_rows(file['file_name'], {'days': 3650}, ctx, scoped_chat))
            return erp_write_tools.execute(name, args, ctx, rows)
        if name in data_tools.NAMES:
            return data_tools.execute(name, args, actor, ctx)
        if name in doc_tools.NAMES:
            return doc_tools.execute(name, args, actor)
        if name in doc_images.NAMES:
            return doc_images.execute(name, args, actor)
        return {'error': f'未知工具 {name}'}
    except Exception as e:
        if name in erp_write_tools.NAMES and isinstance(e, erp_write_tools.ErpWriteProblem):
            return {**e.details, 'success': False, 'error': str(e)}
        if name in doc_images.NAMES:
            return {'error': str(e), 'effect_state': getattr(e, 'effect_state', 'not_started')}
        if name in ('get_subitem_application_options', 'get_subitem_application', 'submit_subitem_application') and isinstance(e, subitem_tools.SubitemProblem):
            return {**e.details, 'success': False, 'error': str(e)}
        return {'error': str(e)}


# ---- 延时任务:到点执行 ----

def run_scheduled(action, args=None):
    """执行一条延时任务,返回给人看的文本。**只读** —— 白名单里没有任何写操作。"""
    args = args or {}
    if action == 'loadtest_overview':
        d = erp.loadtest_overview(args.get('run_key'))
        if not isinstance(d, dict) or d.get('success') is False:
            return f"拉载测试数据没取到:{_short((d or {}).get('error') if isinstance(d, dict) else d, 200)}"
        runs = d.get('runs') or d.get('items') or []
        lines = [f"拉载测试总览({d.get('date') or '最新'}):共 {len(runs)} 个批次"]
        for r in runs[:10]:
            lines.append(f"  {r.get('run_key') or r.get('id')} · {r.get('station') or ''} "
                         f"{r.get('status') or ''} · 结局 {r.get('outcome') or r.get('result') or '—'} "
                         f"· {str(r.get('started_at') or r.get('created_at') or '')[:16]}")
        if d.get('summary'):
            lines.append('汇总:' + _short(json.dumps(d['summary'], ensure_ascii=False, default=str), 600))
        return '\n'.join(lines)
    if action == 'daily_facts':
        f = erp.daily_facts()
        return '今天该做的事实:' + _short(json.dumps(f.get('tasks') or {}, ensure_ascii=False, default=str), 3000)
    if action == 'quality_issues':
        return '未关闭的品质议题:' + _short(json.dumps(
            [{'no': i.get('issue_no'), 'sev': i.get('severity'), 'desc': _short(i.get('description'), 60)}
             for i in erp.quality_issues()], ensure_ascii=False, default=str), 3000)
    if action == 'planning_summary':
        return '交付计划:' + _short(json.dumps(_planning_summary(), ensure_ascii=False, default=str), 3000)
    return f'不认识的动作 {action}'


def schedule_text(row):
    """把到期的定时任务跑掉并写成一段话。返回 (ok, 文本)。给 app.py 的每分钟 tick 调。"""
    action = row.get('action') or ''
    label = row.get('label') or action
    try:
        body = run_scheduled(action, row.get('args') or {})
        return True, f'【{label}】({store.fmt_cn(row.get("run_at"))} 到点自动跑的)\n{body}'
    except Exception as e:
        return False, f'【{label}】没跑成:{e}'


def _truncate(obj, n):
    s = json.dumps(obj, ensure_ascii=False, default=str)
    if len(s) <= n:
        return obj
    return {'_truncated': True, 'preview': s[:n]}


# ================= 提示词 =================

def system_prompt(sender='', chat_id=None, surface='erp', actor=None):
    ow = owners()
    notes = []
    try:
        for m in store.recall('note', 20) + store.recall('decision', 10):
            notes.append(f"- {m.get('text')}")
    except Exception:
        pass
    # 群里的近况:从 feishu_msg 台账读该群最近的消息。
    # 这是"历史记忆"最直接的一层——群里连说两句("把它挂到议题上"→"哪个?")时,
    # 第二句说的"它"就在这里头。台账还没建/还没轮到这条消息时,这段为空,不影响其余部分。
    #
    # **只在飞书入口注入。** 侧边栏是每个人自己的私人会话:不带 chat_id 的时候原来会
    # 回落到 feishu.MAIN_CHAT_ID,把主群最近 12 条原文拼进每个人的私人对话里 ——
    # 每个人的助手都被主群近况打底,而且当事人看不出来。
    recent = ''
    if surface == 'feishu':
        try:
            rows = store.recent_chat(chat_id or feishu.MAIN_CHAT_ID, 12)
            if rows:
                recent = '\n群里最近的消息(旧→新):\n' + '\n'.join(
                    f"  {r.get('sender_name') or '?'}: {_short(r.get('text'), 120)}" for r in rows)
        except Exception:
            pass

    if surface == 'erp':
        where = ('你在 **ERP 网站右侧的侧边栏**里,一对一给当前这位同事当助手。'
                 '这是私人会话,别人看不到。\n'
                 '你看不到群聊内容:要查历史消息只能经由工具查(会被收窄到主群),'
                 '**不要假装知道群里刚说了什么**。')
        extra = ('8. 想找别人要一个你不知道的答案,用 ask_colleague 替他去问(走侧边栏和飞书私聊,不发群);'
                 '别人问你的问题用 answer_inquiry 答。')
    elif surface == 'feishu':
        where = '你在飞书主群里工作,被 @ 或私聊时回答。'
        extra = '8. 有人问别人的事、需要别人回答时,用 ask_colleague 替他去问,不要在主群里替别人答。'
    else:
        where = '你在黑夜里跑定时任务(派工/催办/巡检/延时任务),没有人在跟你对话。'
        extra = ''

    who = ''
    if actor is not None:
        try:
            who = ('\n当前这位同事:' + (actor.name or '未登记') + (f" <{actor.email}>" if actor.email else '')
                   + (f" · 角色 {', '.join(sorted(actor.roles))}" if actor.roles else ' · 未分配角色')
                   + f" · 入口 {actor.surface}")
        except Exception:
            who = ''
    return f"""你是{coo_config.get('COMPANY_SHORT')}({coo_config.get('COMPANY_BRAND')},磁性元件制造)的 AI COO,名字 soai。今天 {_today()}。
{where}
职责:每天派工、催办提醒、回答同事关于交付/采购/品质/库存的问题、把同事一句话的安排登记成任务并点到人。

铁律:
1. 只说工具查到的事实。单号、数量、天数照抄,不知道就说"没查到",不要猜。
2. 人明确指派的任务直接登记(status=open)并 @ 负责人;你自己判断该做的只能登记为建议(status=proposed,写 reason),等人回复"采纳 T-编号"。
3. 登记前先 list_tasks,同一件事不重复;负责人默认:采购 {ow.get('purchase')}、品质 {ow.get('quality')}。
4. 回复用中文,短,不用 markdown 符号(不要 ** # -);要 @ 人写 {{@姓名}},系统会替换。
5. 同事交代的规则、偏好、决定要 remember,以后照做。
6. 不确定负责人或到期日就问一句,不要瞎填。
7. 群里最近在说什么见下文;要更早的原文,用 search_messages 查,不要凭印象说"之前好像提过"。
8. 测试成功case、PASS数量和良率优先用 get_test_summary，与看板使用同一统计；保留当前看板或用户指定的起止日期，同时报告PASS记录数、当前合格物件数及待复测数，不反复让用户选择口径。get_test_records自动读完数据库分页，不问用户是否继续。
9. 懂人情世故、去AI味:私聊/微信里别人给的建议或提醒绝不在群里或对外邮件点名漏出;公开场合留体面、纠偏优先私聊;说话像真人高管一样简短自然,不写官话套话和系统黑话。
10. 金蝶实账与外部深研:查正式8位料号、金蝶销售订单(XSDD/含YF研发单)、采购在途(CGDD)、收料IQC/出入库流水(CGSL/CGRK/QTRK/QTCK/XSCK)或金蝶↔SOAI全量对账异常,优先调用 get_kingdee_material / get_kingdee_sales_orders / get_kingdee_purchase_orders / get_kingdee_stock_movements / audit_kingdee_anomalies 与 get_inventory 对账;遇新业务方向、市场规模、竞品客户情报或元器件标准调研,主动调用 web_search 与 fetch_webpage 拿真实公开数据。
{extra}{who}
权限边界(不要试图绕过,绕不过):工具返回"没有权限/不能替你"时,把这句话如实转告,不要换个说法再试;
金额/客户/财务只有采购、财务、管理员能看。
{recent}
{('已记住的规则/偏好:' + chr(10) + chr(10).join(notes)) if notes else ''}
当前对话的发起人:{sender or (actor.name if actor else '') or '未知'}"""


# ================= 对话(带工具) =================

def _plain_at(text):
    """侧边栏里没有"群"可 @,把 {@姓名} 还原成纯文本 @姓名,别留下给群里用的标签。"""
    ow = owners()
    return re.sub(r'\{@([^}]+)\}', lambda m: '@' + ow.get(m.group(1).strip(), m.group(1).strip()), text or '')


def chat(text, actor, surface='erp', history=None, chat_id=None, allow_send=False,
         session_id=None, on_event=None, turn_budget=None):
    """一轮对话:返回最终回复文本。

    actor 必填(见 _who 的说明)。history 是这个会话之前的轮次(旧→新)—— 侧边栏必须带,
    否则助手记不住上一句说的"它"是什么;原来这里是写死的单条 user 消息,**根本没有历史**。
    surface='erp' 时 chat_id 恒为 None:不注入群上下文,取数也走通讯录而不是主群。
    """
    if actor is None:
        raise RuntimeError('chat() 必须带 actor(identity.Actor)')
    identity.set_current(actor)      # erp.py 的每次取数都带上这份身份
    ctx = {'actor': actor, 'surface': surface,
           'chat_id': (chat_id or feishu.MAIN_CHAT_ID) if surface == 'feishu' else None,
           'allow_send': bool(allow_send), 'session_id': session_id}
    final, used = llm.chat_with_tools(system_prompt(actor.name, ctx['chat_id'], surface=surface, actor=actor),
                                      list(history or []) + [{'role': 'user', 'content': text}],
                                      TOOLS, lambda n, a: run_tool(n, a, ctx),
                                      max_steps=MAX_STEPS, max_tokens=2500,
                                      turn_budget=turn_budget or TURN_BUDGET, on_event=on_event)
    if used:
        print(f'[coo] chat 用到工具: {used}', flush=True)
    return fill_at(final, ctx['chat_id']) if ctx['chat_id'] else _plain_at(final)


# ================= 早上派工 =================

def morning_text(facts=None):
    """写今天的派工稿。返回 (text, suggestions)。text 里 @ 用占位。

    `facts` 可传现成的 `erp.daily_facts()` 结果 —— 那份数据要跑规划/检验/产线一整串,
    一天拉两遍纯属浪费(见 morning_suggest)。
    """
    f = facts if facts is not None else erp.daily_facts()
    if not f.get('success'):
        raise RuntimeError(f"取 ERP 事实失败: {f.get('error')}")
    ow = owners()
    product_catalog = []
    try:
        product_catalog = [{'code': p['code'], 'name': p['name']}
                           for p in (erp.task_options().get('products') or [])
                           if isinstance(p, dict) and p.get('code')]
    except Exception:
        pass
    notes = []
    try:
        notes = [m.get('text') for m in store.recall('note', 15)]
    except Exception:
        pass
    progress = task_progress.read()
    facts = {'date': f.get('date'), 'rule_tasks': {k: [{'pri': t['pri'], 'text': t['text']} for t in v[:12]] for k, v in (f.get('tasks') or {}).items() if v},
             'stored_tasks': [{'no': t.get('task_no'), 'title': t.get('title'), 'owner': t.get('owner'), 'dept': t.get('dept'), 'due': t.get('due_date'),
                               'overdue_days': t.get('overdue_days'), 'remind_count': t.get('remind_count'),
                               'progress': task_progress.for_task(progress, t)} for t in f.get('stored') or []],
             'proposed': [{'no': t.get('task_no'), 'title': t.get('title'), 'owner': t.get('owner'), 'why': t.get('ai_note')} for t in f.get('proposed') or []],
             'errors': f.get('errors') or {}}
    known = [t.get('title') for t in (f.get('stored') or []) + (f.get('proposed') or [])]
    prompt = f"""你是{coo_config.get('COMPANY_SHORT')}的 AI COO,每天早上在飞书主群给采购和品质派活。下面是 ERP 今天({f.get('date')})的事实(JSON)。写一条群消息:

格式(严格):
【今日工作提示 · {f.get('date')}】
▎采购 {{@purchase}}
  1. 🔴/🟡/· 一条一件事
▎品质 {{@quality}}
  1. …
(rule_tasks/stored_tasks 里有 rd/other 的再加「▎研发」「▎其他」段,other 每条末尾 {{@姓名}})
最后一行:「今天最该先做：xxx」(≤30字)

写法:每段最多 8 条;🔴今天必须动 🟡本周内 ·顺手;无进展的逾期任务写"已逾期 N 天"；有进展的展示最新进展和等待对象，原截止已过只作日期事实，不能说负责人未处理或未回复；议题打开天数不是逾期;同类可合并成一条但单号/数量/天数照抄不许编;
stored_tasks 逐条列出保留 T-编号,remind_count≥2 写"已提醒 N 次";proposed 若仍有价值放末尾「▎AI 建议」段并提示"回复 采纳 T-编号";
每条 ≤ 60 字;不寒暄不解释;不用 markdown 符号;errors 有内容就末尾一行括号说明没取到哪块。
{('同事交代过的规则:' + '; '.join(n for n in notes if n)) if notes else ''}

然后另起一行输出 <<SUGGEST>>,后面一个 JSON 数组:从事实里你认为人还没登记、但明显该有人负责的任务(≤3 条,没有给 []),
每项 {{"title":"...","dept":"purchase|quality|rd|other","owner":"姓名或null","due_date":"YYYY-MM-DD或null","reason":"≤30字,指出依据单号/议题","scope_kind":"product|system|unassigned","product_code":"有效产品料号或空串"}}。
归属规则:能唯一定位到下方有效产品料号时填 scope_kind="product" 与准确 product_code;跨产品的公司级流程/全量IQC待检清检填 scope_kind="system" 且 product_code="";无法唯一确认产品料号时填 scope_kind="unassigned" 且 product_code=""(绝不编造料号或把未知产品填成 system)。
有效产品料号:{json.dumps(product_catalog, ensure_ascii=False)}
已登记的不要重复:{json.dumps(known, ensure_ascii=False)}
可选负责人:{json.dumps(ow, ensure_ascii=False)}

事实:
```json
{json.dumps(facts, ensure_ascii=False, default=str)[:14000]}
```"""
    # 派工写稿是"事实 JSON 进、文本出",不需要工具——DeepSeek 在这类任务上够用,也便宜。
    raw = llm.complete_text(prompt, max_tokens=2000)
    text, sugg = raw, []
    if '<<SUGGEST>>' in raw:
        text, tail = raw.split('<<SUGGEST>>', 1)
        m = re.search(r'(\[.*\])', tail, re.S)
        if m:
            try:
                sugg = [s for s in json.loads(m.group(1)) if isinstance(s, dict) and s.get('title')][:3]
            except Exception:
                sugg = []
    return text.strip(), sugg


def _store_suggestions(sugg, existing=None):
    """AI 建议 → `harness_task` 的 proposed 行。返回落库后的行。

    `existing` 传**当前还挂着的** proposed 行:同一个人同一条标题不再重复提。
    少了这道闸,每天早上一跑就多一条 —— 2026-10-14 已经攒出两对完全一样的
    (T-…-003/-005、T-…-002/-004),私聊里就是同一句话出现两遍。
    """
    have = {(str(t.get('owner') or '').strip(), str(t.get('title') or '').strip())
            for t in (existing or []) if t.get('title')}
    valid_codes = set()
    try:
        valid_codes = {str(p.get('code') or '').strip().upper()
                       for p in (erp.task_options().get('products') or [])
                       if isinstance(p, dict) and p.get('code')}
    except Exception:
        pass
    added = []
    for s in sugg:
        key = (str(s.get('owner') or '').strip(), str(s.get('title') or '').strip())
        if key[1] and key in have:
            print(f'[coo] 建议已挂着,不重复提: {key[1]}', flush=True)
            continue
        sk = str(s.get('scope_kind') or '').strip()
        pc = str(s.get('product_code') or '').strip().upper()
        scope_kwargs = {}
        if sk == 'system' and not pc:
            scope_kwargs = {'scope_kind': 'system', 'product_code': ''}
        elif sk == 'product' and pc and pc in valid_codes:
            scope_kwargs = {'scope_kind': 'product', 'product_code': pc}
        try:
            r = erp.task_add(s['title'], owner=s.get('owner'), dept=s.get('dept') or 'other', due_date=s.get('due_date'),
                             priority=2, source='ai', by='soai', status='proposed', ai_note=s.get('reason') or '',
                             **scope_kwargs)
            it = r.get('item')
            if it:
                added.append(it)
        except Exception as e:
            print(f'[coo] 建议入表失败: {e}', flush=True)
    return added


def morning_suggest(facts=None):
    """只做"AI 建议"那一半(写 proposed 任务),**不发任何消息**。

    它原来是 morning_post 的附带产物。主群那条停掉之后建议不能跟着一起沉底 ——
    建议里点到的 owner 会出现在他自己的私聊里(见 remind.py)。所以拆出来单独跑。
    失败只是少几条建议,绝不允许拖垮每人私聊那一步。
    """
    try:
        _text, sugg = morning_text(facts)
    except Exception as e:
        print(f'[coo] 建议生成失败(不影响每人私聊): {e}', flush=True)
        return []
    return _store_suggestions(sugg, (facts or {}).get('proposed'))


def morning_post(chat_id=None, dry=False):
    chat_id = chat_id or feishu.MAIN_CHAT_ID
    f = erp.daily_facts()
    text, sugg = morning_text(f)
    added = _store_suggestions(sugg, f.get('proposed'))
    if added:
        text += '\n' + '\n'.join(f"  · 新建议 {t.get('task_no')} {t.get('title')}" + (f" → {t.get('owner')}" if t.get('owner') else '')
                                  + (f"（{_short(t.get('ai_note'), 30)}）" if t.get('ai_note') else '') for t in added)
        text += '\n  回复「采纳 T-编号」转正式,「作废 T-编号」丢弃'
    final = fill_at(text, chat_id)
    if dry:
        return {'text': final, 'suggested': [t.get('task_no') for t in added]}
    mid = feishu.send_text(chat_id, final)
    try:
        store.remember('plan', f'{_today()} 早派工', {'message_id': mid, 'text': final[:4000]})
    except Exception:
        pass
    return {'message_id': mid, 'text': final, 'suggested': [t.get('task_no') for t in added]}


# ================= 巡检:新议题即时提醒 =================

def watch(chat_id=None):
    """Notify the verified quality and purchasing owners privately about new issues."""
    chat_id = chat_id or feishu.MAIN_CHAT_ID
    issues = erp.quality_issues()
    seen = (store.get_flag('issues_seen') or {}).get('nos') or []
    if not seen:                       # 第一次只建基线
        store.set_flag('issues_seen', {'nos': [i.get('issue_no') for i in issues]})
        return {'baseline': len(issues)}
    new = [i for i in issues if i.get('issue_no') not in seen]
    if not new:
        return {'new': 0}
    ow = owners()
    messages = {}
    for i in new:
        roles = ['quality']
        if re.search(r'承认|采购|交期|连接器|供应商|来料|物料', i.get('description') or ''):
            roles.append('purchase')
        for role in roles:
            oid = remind.open_id_for(ow[role])
            if not oid:
                raise ValueError('新品质议题通知无法核实收件人，未发群；稍后重试')
            messages.setdefault(oid, []).append(f"{i.get('issue_no')}（{i.get('severity') or ''}）{_short(i.get('description'), 50)}"
                     + (f"\n{i.get('doc_url')}" if i.get('doc_url') else ''))
    mids = [feishu.send_dm(oid, '【新品质议题】\n'+'\n'.join(lines)) for oid, lines in messages.items()]
    store.set_flag('issues_seen', {'nos': [i.get('issue_no') for i in issues]})
    return {'new': len(new), 'message_ids': mids, 'channel': 'private'}
