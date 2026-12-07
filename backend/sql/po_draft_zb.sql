-- 请购草稿存子件编码:一键请购时 ZB 本来就是已知的,以前没地方放,
-- 落单时只好拿物料名反查 ZB,而子件里有同名不同 ZB 的(实测 17 组),会挂错子件。
-- 加上这一列后,ZB 从请购一路带到采购单行,不用再猜。
-- 代码侧 _write_drop_missing 容忍列缺失,所以这句什么时候跑都行,跑了才开始生效。
alter table po_draft add column if not exists zb_code text;

-- 已经落错的那张(切换 PO_TARGET 后的首张自建单):请购的是 ZB-000060「环氧板」,
-- 被反查成了同名的 ZB-000316。确认要订正再跑:
-- update erp_po_item set zb_code = 'ZB-000060'
--  where po_id = (select id from erp_po where order_no = '00000452-PO');
