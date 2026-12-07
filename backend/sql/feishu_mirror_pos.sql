-- 飞书镜像记下每条记录在飞书列表里的位置(切 Supabase 第 1 步 · 1-2)
-- 飞书的默认顺序既不是创建时间也不是记录 id(实测),有的页面直接按这个顺序显示。
-- 读镜像时按 feishu_pos 排,页面顺序才和读飞书时一样。
-- 执行前:代码照常同步、读取照旧走飞书;执行后下一轮同步把位置写进去,MASTER_READ=supabase 才会真正读镜像。
alter table public.feishu_mirror add column if not exists feishu_pos integer;
create index if not exists feishu_mirror_pos_idx on public.feishu_mirror(table_id, feishu_pos);
notify pgrst, 'reload schema';
