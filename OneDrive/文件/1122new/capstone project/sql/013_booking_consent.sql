-- 013：記錄病患掛號時同意的「使用前說明」（個資蒐集與 AI 問診說明）版本與時間
-- 執行方式：Supabase → SQL Editor 貼上執行。可重複執行。
-- 還沒執行前：後端照樣要求病患先同意才能掛號，只是同意紀錄不會寫進資料庫（後端主控台會出現提醒）。

alter table public.appointments
  add column if not exists consent_version text,
  add column if not exists consent_at timestamptz;

comment on column public.appointments.consent_version is '病患同意的使用前說明版本（consent.py 的 CONSENT_VERSION）';
comment on column public.appointments.consent_at is '病患同意的時間（後端寫入掛號時記錄）';
