-- ============================================================
-- 健保卡卡號登入：在 patients 表新增「卡號雜湊」欄位
-- 使用方式：到 Supabase 專案的 SQL Editor 貼上整個檔案並執行（可重複執行，不會出錯）。
-- 卡號本身不會存進資料庫，只存加了密鑰的雜湊值（HMAC-SHA256），資料庫外洩也看不到卡號。
-- 還沒執行這個檔案時，系統仍可用「身分證字號＋出生日期」拍卡登入，只是不能只靠卡號。
-- ============================================================

alter table patients add column if not exists card_hash text;

comment on column patients.card_hash is
    '健保卡號的 HMAC-SHA256 雜湊（base64url）；第一次拍卡並通過身分證＋生日驗證後綁定，之後只拍卡號即可登入。換新卡後會重新綁定。';

create unique index if not exists idx_patients_card_hash on patients(card_hash) where card_hash is not null;

-- 第一次只用卡號建立的帳號，身分證字號先空著，等第一次掛號時才補上。
-- （欄位仍然不能重複；PostgreSQL 的唯一限制允許多筆空值）
alter table patients alter column id_number drop not null;
