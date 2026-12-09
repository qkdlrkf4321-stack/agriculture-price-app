-- Run once in Supabase Dashboard > SQL Editor.
-- Adds safe send-state tracking and an audit log for NHN Cloud AlimTalk requests.

alter table public.quote_requests
  add column if not exists alimtalk_send_status text,
  add column if not exists alimtalk_message_id text,
  add column if not exists alimtalk_send_requested_at timestamptz,
  add column if not exists alimtalk_last_error text,
  add column if not exists alimtalk_template_id text;

create table if not exists public.quote_message_logs (
  id uuid primary key default gen_random_uuid(),
  quote_request_id uuid not null references public.quote_requests(id) on delete restrict,
  provider text not null default 'NHN Cloud Notification Hub',
  channel text not null default 'ALIMTALK',
  template_id text not null,
  status text not null check (status in ('sending', 'accepted', 'failed', 'unknown')),
  provider_message_id text,
  response_code text,
  response_message text,
  error_detail text,
  requested_at timestamptz not null default now(),
  completed_at timestamptz
);

create index if not exists quote_message_logs_request_idx
  on public.quote_message_logs (quote_request_id, requested_at desc);
create index if not exists quote_message_logs_status_idx
  on public.quote_message_logs (status, requested_at desc);

alter table public.quote_message_logs enable row level security;
revoke all on table public.quote_message_logs from public, anon, authenticated;
grant all on table public.quote_message_logs to service_role;
