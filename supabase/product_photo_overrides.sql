-- 관리자가 품목별로 직접 지정한 썸네일 사진. 서버(Secret Key) 전용 테이블입니다.
create table if not exists public.product_photo_overrides (
  item_name text primary key check (char_length(item_name) between 1 and 200),
  photo_file text not null check (char_length(photo_file) between 1 and 200),
  updated_at timestamptz not null default now()
);
alter table public.product_photo_overrides enable row level security;
