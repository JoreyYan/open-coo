-- 返修回货(原厂把我方退回的不良修好后发回智子仓)
-- 复用 supplier_asn(发货申报)走同一条 到货→IQC→入库 的路,只是:
--   · kind='返修回货',不挂采购单(po_record_id 为空)
--   · 挂的是退回预告 subcontract_return(return_id / return_no),累计回货不能超过退回数量
--   · 入库批次不连采购单 → 采购单「已到货」不动,供应商结算单(只算连了采购单的批次)自动排除,不产生应付
alter table supplier_asn alter column po_record_id drop not null;
alter table supplier_asn alter column po_no drop not null;
alter table supplier_asn add column if not exists kind      text not null default '采购发货';  -- 采购发货 / 返修回货
alter table supplier_asn add column if not exists return_id uuid;
alter table supplier_asn add column if not exists return_no text;
create index if not exists idx_asn_return on supplier_asn (return_id);

notify pgrst, 'reload schema';
