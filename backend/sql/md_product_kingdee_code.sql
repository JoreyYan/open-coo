-- 成品的金蝶 8 位料号。INV / 箱单在客户料号旁边并列印它(backend/kingdee_codes.py)。
-- 由仓库负责人在 Supabase 执行;可重复执行。只加一列并给 4 个在出货的成品填值,不改其他数据。
-- 回退:alter table public.md_product drop column kingdee_code;(代码读不到这一列时 INV 照旧只印客户料号)
--
-- 对照依据:金蝶正式环境物料主档(2026-12-09 只读核对)和 11 月以来金蝶销售出库实际用的料号。
--   ZZ-H2500011 切换式谐振电源半成品(22kW,客户料号 M12-000235) → 50010001
--   ZZ-H2500031 CMCDMC(M22-000394)                              → 50030001  金蝶里还有第二版 50030005,换版时改这里
--   ZZ-L2500031 HVCMC(M22-000395)                               → 50030002
--   ZZ-T250014A 乐马15KW变压器(450D)                              → 50020003

alter table public.md_product add column if not exists kingdee_code text;
do $$ begin
  if not exists (select 1 from pg_constraint where conname = 'md_product_kingdee_code_fmt') then
    alter table public.md_product add constraint md_product_kingdee_code_fmt
      check (kingdee_code is null or kingdee_code ~ '^[0-9]{8}$');
  end if;
end $$;

-- ZZ-H2500011 有两条建档(普通版、代工厂专版),2026-12-09 定以普通版为准,只填普通版
update public.md_product set kingdee_code = '50010001' where part_no = 'ZZ-H2500011' and name = '切换式谐振电源半成品' and kingdee_code is null;
update public.md_product set kingdee_code = '50030001' where part_no = 'ZZ-H2500031' and kingdee_code is null;
update public.md_product set kingdee_code = '50030002' where part_no = 'ZZ-L2500031' and kingdee_code is null;
-- 2026-12-09 改挂:金蝶 0300063880 用的 50020003,在 SOAI 是「乐马15KW变压器」ZZ-T250014A,不是 450D-15kw 那条 ZZ-T260048A
update public.md_product set kingdee_code = null where part_no = 'ZZ-T260048A' and kingdee_code = '50020003';
update public.md_product set kingdee_code = '50020003' where part_no = 'ZZ-T250014A' and kingdee_code is null;

notify pgrst, 'reload schema';
