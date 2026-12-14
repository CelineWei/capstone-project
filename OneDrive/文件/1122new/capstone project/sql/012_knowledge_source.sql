-- ============================================================
-- 診所知識加上出處欄位（管理頁「出處名稱」「出處網址」）
-- 使用方式：在 Supabase 專案的 SQL Editor 貼上並執行這份檔案（重複執行也不會出錯）
-- 沒有執行時，管理頁儲存知識會提示先執行這份檔案。
-- ============================================================

alter table clinic_knowledge add column if not exists source_name text;  -- 出處名稱，例如「中國醫藥大學附設醫院衛教單張《認識退化性膝關節炎》」或「本院骨科醫師」
alter table clinic_knowledge add column if not exists source_url text;   -- 出處網址，多個網址用分號隔開

comment on column clinic_knowledge.source_name is '知識出處名稱（衛教單張、指引或院內醫師）';
comment on column clinic_knowledge.source_url is '知識出處網址，多個以分號隔開';
