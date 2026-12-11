-- Customer portal: Kakao-authenticated customer profiles and private 1:1 conversations.
-- Apply once to the production Supabase project.

create table if not exists public.customer_profiles (
  id uuid primary key references auth.users(id) on delete cascade,
  company_name text not null default '',
  contact_name text not null default '',
  phone text not null default '',
  kakao_nickname text not null default '',
  delivery_address text not null default '',
  business_number text not null default '',
  email text not null default '',
  notification_kakao_enabled boolean not null default false,
  notification_consent_at timestamptz,
  notification_notice_version text not null default '',
  privacy_consent boolean not null default false,
  privacy_consent_at timestamptz,
  privacy_notice_version text not null default '',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint customer_profiles_company_length check (char_length(company_name) <= 120),
  constraint customer_profiles_contact_length check (char_length(contact_name) <= 80),
  constraint customer_profiles_phone_length check (char_length(phone) <= 20),
  constraint customer_profiles_address_length check (char_length(delivery_address) <= 500),
  constraint customer_profiles_business_number_length check (char_length(business_number) <= 30)
);

create table if not exists public.customer_conversations (
  id uuid primary key default gen_random_uuid(),
  customer_id uuid not null references auth.users(id) on delete cascade,
  subject text not null default '1:1 문의',
  status text not null default 'open' check (status in ('open','waiting_customer','waiting_admin','closed')),
  last_message_at timestamptz not null default now(),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint customer_conversations_subject_length check (char_length(subject) between 1 and 120)
);

create table if not exists public.customer_messages (
  id uuid primary key default gen_random_uuid(),
  conversation_id uuid not null references public.customer_conversations(id) on delete cascade,
  sender_id uuid references auth.users(id) on delete set null,
  sender_type text not null check (sender_type in ('customer','admin','system')),
  body text not null default '',
  attachment_path text,
  read_at timestamptz,
  notification_status text not null default 'not_requested'
    check (notification_status in ('not_requested','pending','accepted','failed','unknown')),
  notification_message_id text,
  notification_error text,
  notification_sent_at timestamptz,
  created_at timestamptz not null default now(),
  constraint customer_messages_body_length check (char_length(body) <= 5000),
  constraint customer_messages_content check (char_length(trim(body)) > 0 or attachment_path is not null)
);

create index if not exists customer_conversations_customer_last_idx
  on public.customer_conversations(customer_id, last_message_at desc);
create index if not exists customer_messages_conversation_created_idx
  on public.customer_messages(conversation_id, created_at asc);
create index if not exists customer_messages_unread_idx
  on public.customer_messages(conversation_id, read_at) where read_at is null;

alter table public.customer_profiles enable row level security;
alter table public.customer_conversations enable row level security;
alter table public.customer_messages enable row level security;

drop policy if exists "Customers read own profile" on public.customer_profiles;
create policy "Customers read own profile" on public.customer_profiles
  for select to authenticated using ((select auth.uid()) = id);
drop policy if exists "Customers create own profile" on public.customer_profiles;
create policy "Customers create own profile" on public.customer_profiles
  for insert to authenticated with check ((select auth.uid()) = id and privacy_consent = true);
drop policy if exists "Customers update own profile" on public.customer_profiles;
create policy "Customers update own profile" on public.customer_profiles
  for update to authenticated using ((select auth.uid()) = id)
  with check ((select auth.uid()) = id and privacy_consent = true);

drop policy if exists "Customers read own conversations" on public.customer_conversations;
create policy "Customers read own conversations" on public.customer_conversations
  for select to authenticated using ((select auth.uid()) = customer_id);
drop policy if exists "Customers create own conversations" on public.customer_conversations;
create policy "Customers create own conversations" on public.customer_conversations
  for insert to authenticated with check ((select auth.uid()) = customer_id);

drop policy if exists "Customers read messages in own conversations" on public.customer_messages;
create policy "Customers read messages in own conversations" on public.customer_messages
  for select to authenticated using (
    exists (
      select 1 from public.customer_conversations c
      where c.id = conversation_id and c.customer_id = (select auth.uid())
    )
  );
drop policy if exists "Customers send messages in own conversations" on public.customer_messages;
create policy "Customers send messages in own conversations" on public.customer_messages
  for insert to authenticated with check (
    sender_type = 'customer'
    and sender_id = (select auth.uid())
    and exists (
      select 1 from public.customer_conversations c
      where c.id = conversation_id and c.customer_id = (select auth.uid())
    )
  );

revoke all on table public.customer_profiles, public.customer_conversations, public.customer_messages from anon, authenticated, public;
grant select, insert, update on public.customer_profiles to authenticated;
grant select, insert on public.customer_conversations to authenticated;
grant select, insert, update (last_message_at) on public.customer_conversations to authenticated;
grant select, insert on public.customer_messages to authenticated;

drop policy if exists "Customers update own conversation activity" on public.customer_conversations;
create policy "Customers update own conversation activity" on public.customer_conversations
  for update to authenticated using ((select auth.uid()) = customer_id)
  with check ((select auth.uid()) = customer_id);

do $$
begin
  if exists (select 1 from pg_publication where pubname = 'supabase_realtime') then
    if not exists (
      select 1 from pg_publication_tables
      where pubname = 'supabase_realtime' and schemaname = 'public' and tablename = 'customer_messages'
    ) then
      alter publication supabase_realtime add table public.customer_messages;
    end if;
  end if;
end $$;
