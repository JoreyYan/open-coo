-- coo 私聊出站台账 + 私聊会话映射。回执(「我私下跟你说了什么,你回了没有、做了没有」)
-- 的唯一事实来源。
--
-- 为什么要它:发出去的私聊**现在一个字都没留**。remind._deliver 是早/晚两份逐人私聊的
-- 唯一漏斗,它 send_dm 拿到 message_id 后只塞进返回的 dict,没有任何一处写库;
-- app.job_morning 只把**条数**写进 coo_memory。于是"我到底跟他说了什么"在数据上无法回答,
-- 回复再全也对不上"在回哪一条"。
--
-- 为什么不复用 feishu_msg:那张表是**入站**(别人说的话),这张是**出站**(我们发的话)。
-- 方向不同、写的人不同、保留策略也不同,混在一张表里 sender_id/chat_id 的语义会互相打架。
--
-- 由仓库负责人在 Supabase 执行,不要由脚本自动跑。

create table if not exists coo_dm_log (
  id          bigserial primary key,
  dedup_key   text not null unique,     -- sha1(kind|biz_date|to_open_id|text):重跑不写两遍
  biz_date    date not null,            -- 业务日(北京时间)
  kind        text not null,            -- morning / evening / inquiry / schedule / receipt
  to_email    text,                     -- 可能是空:没有企业邮箱的同事按姓名开格子
  to_name     text,
  to_open_id  text,                     -- 收件人 open_id —— **回复按它关联**(feishu_msg.sender_id)
  text        text not null,            -- 原样发出去的那段话
  message_id  text,                     -- 飞书返回的 message_id;发送失败时为空
  error       text,                     -- 发送失败原因(为空=发出去了)
  task_nos    jsonb not null default '[]'::jsonb,  -- 正文里真出现过的 T-编号
  kinds       jsonb not null default '{}'::jsonb,  -- {task:n, proposed:n, rule:n, issue:n}
  judge       jsonb,                    -- 模型读回复的结果(**缓存**,不是事实)
  judge_key   text,                     -- judge 对应的输入指纹,变了才重跑
  judged_at   timestamptz,
  created_at  timestamptz not null default now()
);
create index if not exists idx_coo_dm_log_date on coo_dm_log (biz_date desc, kind);
create index if not exists idx_coo_dm_log_to   on coo_dm_log (to_open_id, created_at desc);

-- message_id 故意**不加 unique**:发送失败的行要留痕(message_id 为空),
-- 多行空值不该互相打架。幂等靠上面的 dedup_key。

-- 私聊会话映射:open_id → 该人和机器人的 p2p chat_id。
--
-- 为什么需要:feishu_msg **没有 chat_type 列**,群聊和私聊在表里长得一模一样;
-- 而飞书发私聊的接口**不返回 chat_id**(coo/feishu.py 的 send_dm 只给 message_id)。
-- 唯一知道"这是一条私聊"的地方是事件回调里的 msg.chat_type == 'p2p'
-- (coo/app.py 的 _handle_message),在那里顺手把 (open_id, chat_id) 记下来。
--
-- **不给 feishu_msg 加 chat_type 列**是刻意的:store.upsert_msgs 没有 _write_drop_missing
-- 那种"列还没加就跳过这列"的保护,列不存在时 PostgREST 会拒掉**整批**入库 ——
-- 而入库是派工/抽取的地基。另开一张表则读写都能降级:读走 _soft(缺表=空)、
-- 写 best-effort,DDL 和部署谁先谁后都不炸。
--
-- 代价:在任何人回过一次私聊之前,这张表是空的,历史私聊一条都认不出来
-- (回执上降级成"暂无记录",不是"没回复")。群那半不受影响 —— feishu_msg.sender_id
-- 本来就是发送人的 open_id。
create table if not exists coo_p2p (
  open_id    text primary key,
  chat_id    text not null,
  name       text,
  first_seen timestamptz not null default now(),
  last_seen  timestamptz not null default now()
);

notify pgrst, 'reload schema';
