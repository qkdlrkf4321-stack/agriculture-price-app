-- Run this migration once in Supabase Dashboard > SQL Editor.
-- Customer quote data is accessible only to the Streamlit server's service_role.
create table if not exists public.quote_requests (
  id uuid primary key default gen_random_uuid(),
  quote_code text not null unique,
  company_name text not null check (char_length(company_name) between 1 and 100),
  contact_name text not null default '',
  phone text not null check (char_length(phone) between 9 and 20),
  delivery_date date,
  delivery_address text not null default '',
  request_note text not null default '',
  items jsonb not null check (jsonb_typeof(items) = 'array' and jsonb_array_length(items) > 0),

  privacy_consent boolean not null default false check (privacy_consent = true),
  privacy_notice_version text not null,
  privacy_notice_text text not null,
  privacy_consent_at timestamptz not null,

  marketing_kakao_consent boolean not null default false,
  marketing_kakao_consent_at timestamptz,
  marketing_sms_consent boolean not null default false,
  marketing_sms_consent_at timestamptz,
  marketing_notice_version text not null,
  marketing_notice_text text not null,

  status text not null default 'new'
    check (status in ('new', 'reviewing', 'quoted', 'completed', 'cancelled')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),

  check (marketing_kakao_consent = (marketing_kakao_consent_at is not null)),
  check (marketing_sms_consent = (marketing_sms_consent_at is not null))
);

create index if not exists quote_requests_created_at_idx
  on public.quote_requests (created_at desc);
create index if not exists quote_requests_status_idx
  on public.quote_requests (status, created_at desc);
create index if not exists quote_requests_phone_idx
  on public.quote_requests (phone);

alter table public.quote_requests enable row level security;
revoke all on table public.quote_requests from public, anon, authenticated;
grant all on table public.quote_requests to service_role;
