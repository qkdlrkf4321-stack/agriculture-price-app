-- Run once in Supabase Dashboard > SQL Editor.
-- 단골 식당 계정: 관리자가 등록하고, 식당은 전화번호 + 비밀번호(PIN)로 로그인합니다.
-- RLS를 켜고 정책을 만들지 않으므로 브라우저(anon/authenticated)에서는 접근할 수 없고,
-- Streamlit 서버의 Secret Key로만 읽고 씁니다. PIN은 원문이 아니라 해시로만 저장합니다.
create table if not exists public.regular_customers (
  id uuid primary key default gen_random_uuid(),
  company_name text not null check (char_length(company_name) between 1 and 100),
  contact_name text not null default '' check (char_length(contact_name) <= 50),
  phone text not null unique check (char_length(phone) between 9 and 20),
  delivery_address text not null default '' check (char_length(delivery_address) <= 300),
  pin_salt text not null,
  pin_hash text not null,
  failed_attempts integer not null default 0,
  locked_until timestamptz,
  active boolean not null default true,
  last_login_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

alter table public.regular_customers enable row level security;
