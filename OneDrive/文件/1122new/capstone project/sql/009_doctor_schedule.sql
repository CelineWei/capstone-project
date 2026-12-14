-- ============================================================
-- 醫師班表：讓診所在後台「診所設定 → 醫師班表」自己調整，不用改程式
-- 使用方式：在 Supabase 專案的 SQL Editor 貼上並執行這份檔案（重複執行也不會出錯）
-- 沒有執行這份檔案時，系統會照常使用程式內建的預設班表（schedule.py 的 DOCTORS）。
-- ============================================================

-- ---------- 每週固定班表：後台改過的醫師才會有資料，沒改過的醫師用預設班表 ----------
create table if not exists doctor_weekly_schedule (
    doctor text primary key,               -- 醫師姓名（對應 schedule.py 的 DOCTORS）
    weekly jsonb not null default '{}',    -- {"0": ["早上","下午"], "2": ["晚上"]}，key 是星期幾（0=一 … 6=日）
    updated_at timestamptz not null default now()
);

comment on table doctor_weekly_schedule is '診所在後台調整過的每週固定班表';

-- ---------- 單日調整：請假、臨時加開。優先於每週固定班表 ----------
create table if not exists doctor_schedule_overrides (
    doctor text not null,
    date date not null,
    sessions jsonb not null default '[]',  -- 當天實際看診的時段，例如 ["早上"]；空陣列 [] 代表整天請假
    note text default '',                  -- 備註，例如「出國開會」
    updated_at timestamptz not null default now(),
    primary key (doctor, date)
);

comment on table doctor_schedule_overrides is '醫師單日班表調整（請假／加開）';

-- 跟其他資料表一樣：只允許後端（service_role）存取
alter table doctor_weekly_schedule enable row level security;
alter table doctor_schedule_overrides enable row level security;
