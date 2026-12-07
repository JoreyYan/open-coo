-- 委外单改为拆「组合加工单」:我们发给代工厂(组合加工厂)的组合加工采购单,
-- 不是客户给我们的订单。上线时第一版误绑了客户订单,表里当时 0 行,直接改列名即可,无需迁移数据。
-- 改列名会保留原有约束:unique(year, gen)、unique(request_key, line_no)、qty 检查都不受影响。
alter table ww_order rename column order_record_id to po_ref;         -- 采购单来源 id:飞书 record_id 或 erp_po.id
alter table ww_order rename column order_no        to po_no;          -- 组合加工单号,如 00000446-PO
alter table ww_order rename column customer        to supplier_name;  -- 代工厂全称
alter table ww_order rename column product         to item_name;      -- 组合加工标的,如 HVCMC组合加工（客供铁芯PCB)
alter table ww_order rename column part_no         to zb_code;        -- 组合加工子件 ZB,如 ZB-000063

alter table ww_order add column if not exists po_source       text;   -- feishu(历史单) / erp(自建单)
alter table ww_order add column if not exists po_line_no      int;    -- 采购单行号(一张单可挂多个组合加工标的)
alter table ww_order add column if not exists service_project text;   -- 项目/产品,如 HVCMC、CMCDMC

alter index if exists idx_ww_order_order rename to idx_ww_order_po;
