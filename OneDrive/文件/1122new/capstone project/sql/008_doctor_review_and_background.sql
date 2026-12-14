-- 增量更新：依醫師訪談（2026-11-01）新增
--   1. 醫師可修改 AI 整理的問診內容、保留病患原話、加醫師備註
--   2. 病患健康背景（職業、運動習慣、慢性病、骨折／手術史、跌倒、骨質疏鬆）
-- 只新增欄位，不刪除或改動既有資料。到 Supabase → SQL Editor → New query 貼上全文按 Run。

alter table triage_records add column if not exists doctor_edits jsonb;        -- 醫師修改後的內容：{題目代碼: 修改後文字}，原始回答仍保留在 qa_answers
alter table triage_records add column if not exists doctor_note text;          -- 醫師備註
alter table triage_records add column if not exists doctor_edited_by text;     -- 修改者帳號
alter table triage_records add column if not exists doctor_edited_at timestamptz;

comment on column triage_records.doctor_edits is '醫師修改後的問診內容（不覆蓋病患原始回答 qa_answers）';
comment on column triage_records.doctor_note is '醫師看診前／看診中備註';

alter table patients add column if not exists health_background jsonb;         -- 病患自填的健康背景，看診前提供醫師參考
comment on column patients.health_background is '病患自填健康背景：職業、運動習慣、慢性病、骨折手術史、跌倒、骨質疏鬆等（非診斷）';
