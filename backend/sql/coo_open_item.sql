-- 事项台账:一条**长期挂着**的账,不是每天一份派工单。
--
-- 为什么要有这张表:派工每天从 ERP 事实重新算一遍,算完就散,于是系统里**没有**
-- "我 10-14 跟采购要过 IQC 报告、他 09:12 说下午给、到现在没有"这个东西 ——
-- 而"盯事情、盯进度"要盯的正是它。日期是这条账上的一条时间戳,不是它的身份。
--
-- **这张表不复制任何业务数据**:ERP 里有号的(T-… / QI-… / PO-…)存的是"这件事被交代
-- 出去了、交代给谁、催过几次、什么时候关的",事实仍然只有 ERP 一个来源。出站轨迹也不
-- 在这里 —— 我发给谁什么,`coo_dm_log` 已经在记了,这里靠 `ref` 去 join 它。
-- 这里独有的,是 ERP 里根本没有的那部分:催促节奏、闭环记录、挂了多久。
--
-- 设计约束(每一条都是踩出来的形状,细节见 coo/items.py 的文件头):
--   * 闭环尽量机械判;只能靠人话判的一律不自动关。
--   * 催的频率挂在事项上(指数退避),不是"每天一遍" —— 被屏蔽是不可逆的。
--   * ERP 取数失败时一个字都不改,所以这些列必须能容忍空值。

create table if not exists coo_open_item (
  id            bigserial primary key,
  -- 事项的稳定身份 = 谁 + 什么事。一个人欠一件事就是一条 open loop;
  -- 同一件事两个人欠(议题的开单人和处理人)是两条,各自催各自。
  item_key      text not null unique,
  -- 同上,单独存一份是为了按人查(不用去 split item_key)
  owner_key     text not null,
  source        text not null,              -- task / issue / proposed / rule / promise
  ref           text,                       -- ERP 里的号;没有就是 null(那种认不稳,不自动闭环)
  title         text not null default '',   -- 最近一次给他看的说法(逾期天数会变,所以每次派工刷新)
  owner_email   text,                       -- 没有企业邮箱的同事这里是空的,看 owner_name
  owner_name    text,
  state         text not null default 'open',  -- open / promised / waiting / closed / dropped
  due_at        timestamptz,                -- 对方自己给的时间(「下午给」)
  nudge_count   int  not null default 0,    -- 提过几次 —— 退避和升级都看它
  last_nudge_at timestamptz,
  next_nudge_at timestamptz,                -- 最早什么时候可以再提。**防骚扰的唯一闸门**
  opened_at     timestamptz not null default now(),
  closed_at     timestamptz,
  close_reason  text,                       -- 照抄事实,不加工(见 items.reconcile)
  history       jsonb not null default '[]'::jsonb,  -- 状态变迁。封顶 50 条,长了再拆表
  updated_at    timestamptz not null default now()
);

-- 扫的时候按"还开着的 + 到点该催的"捞,这两个索引就是给 scan() 用的。
create index if not exists idx_coo_open_item_due   on coo_open_item (state, next_nudge_at);
create index if not exists idx_coo_open_item_owner on coo_open_item (owner_key, state);
create index if not exists idx_coo_open_item_ref   on coo_open_item (ref) where ref is not null;

notify pgrst, 'reload schema';
