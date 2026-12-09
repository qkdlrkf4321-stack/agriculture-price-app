-- Run once in Supabase Dashboard > SQL Editor after quote_requests.sql.
-- Adds saved quote details and the generated KakaoTalk message to existing requests.
alter table public.quote_requests
  add column if not exists quote_total bigint,
  add column if not exists quote_message text,
  add column if not exists quote_prepared_at timestamptz;

create index if not exists quote_requests_prepared_idx
  on public.quote_requests (quote_prepared_at desc)
  where quote_prepared_at is not null;
