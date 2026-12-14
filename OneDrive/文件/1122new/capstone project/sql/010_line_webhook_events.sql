-- ============================================================
-- LINE Webhook 事件紀錄：記下已經處理成功的事件編號，LINE 重送同一則時不會重複處理
-- 使用方式：在 Supabase 專案的 SQL Editor 貼上並執行這份檔案（重複執行也不會出錯）
-- 沒有執行這份檔案時，系統照常運作，只是去重紀錄放在記憶體，後端重啟後就不記得。
-- ============================================================

create table if not exists line_webhook_events (
    event_id text primary key,                       -- LINE 的 webhookEventId
    processed_at timestamptz not null default now()
);

comment on table line_webhook_events is '已處理成功的 LINE Webhook 事件（避免重送時重複處理）';

-- 跟其他資料表一樣：只允許後端（service_role）存取
alter table line_webhook_events enable row level security;
