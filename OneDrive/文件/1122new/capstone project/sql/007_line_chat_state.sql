-- LINE 聊天（查詢／取消／改期）的對話狀態；30 分鐘沒動作就視為過期（由程式判斷）。
-- 不存身分證、生日、手機；只存「聊到哪一步」與已查到的掛號清單（日期、時段、醫師）。
CREATE TABLE IF NOT EXISTS public.line_chat_state (
  line_user_id text PRIMARY KEY,
  state jsonb NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE public.line_chat_state ENABLE ROW LEVEL SECURITY;
