-- JR & Co. wholesale portal, phase 1 tables. Safe to run more than once.
-- Row-level security is on with no policies, so only the backend (service key) can read or write.

create extension if not exists pgcrypto;

create table if not exists portal_clubs (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  name_key text not null,
  status text not null default 'pending',          -- pending | approved | declined
  email_domain text,                               -- staff with this domain join automatically
  club_type text,
  holes text,
  ship_to jsonb default '{}'::jsonb,
  logo_url text,
  colors jsonb default '[]'::jsonb,
  interests jsonb default '[]'::jsonb,
  buy_seasons jsonb default '[]'::jsonb,
  heard_from text,
  ap_email text,
  created_by uuid,
  approved_at timestamptz,
  created_at timestamptz not null default now()
);
create index if not exists portal_clubs_domain on portal_clubs (email_domain);
create index if not exists portal_clubs_key on portal_clubs (name_key);

create table if not exists portal_members (
  id uuid primary key default gen_random_uuid(),
  email text not null,
  club_id uuid references portal_clubs(id),
  status text not null default 'new',              -- new | invited | pending | active | removed
  first_name text,
  last_name text,
  role text,
  phone text,
  notify_pref text,
  prev_club text,
  terms_accepted_at timestamptz,
  session_version int not null default 1,
  last_login_at timestamptz,
  last_seen_at timestamptz,
  joined_via text,
  invited_by uuid,
  removed_at timestamptz,
  removed_by text,
  inactive_flagged_at timestamptz,
  move_checked boolean default false,
  move_from text,
  move_from_club_id uuid,
  move_alerted boolean default false,
  created_at timestamptz not null default now()
);
create index if not exists portal_members_email on portal_members (email);
create index if not exists portal_members_club on portal_members (club_id);
create index if not exists portal_members_phone on portal_members (phone);

create table if not exists portal_login_codes (
  id uuid primary key default gen_random_uuid(),
  email text not null,
  token_hash text not null,
  code_hash text not null,
  expires_at timestamptz not null,
  used_at timestamptz,
  tries int not null default 0,
  created_at timestamptz not null default now()
);
create index if not exists portal_login_codes_token on portal_login_codes (token_hash);
create index if not exists portal_login_codes_email on portal_login_codes (email);

create table if not exists portal_alerts (
  id uuid primary key default gen_random_uuid(),
  kind text not null,                              -- new_club | new_member | outside_invite | join_request | moved | inactive
  club_id uuid,
  member_id uuid,
  payload jsonb default '{}'::jsonb,
  status text not null default 'open',             -- open | done
  action text,
  decided_at timestamptz,
  created_at timestamptz not null default now()
);
create index if not exists portal_alerts_open on portal_alerts (status);

alter table portal_clubs enable row level security;
alter table portal_members enable row level security;
alter table portal_login_codes enable row level security;
alter table portal_alerts enable row level security;

-- Round 2: club location, account details (same fields as the website's wholesale form), logos.
alter table portal_clubs add column if not exists city text;
alter table portal_clubs add column if not exists state text;
alter table portal_clubs add column if not exists account jsonb default '{}'::jsonb;
alter table portal_clubs add column if not exists account_submitted_at timestamptz;
alter table portal_clubs add column if not exists logos jsonb default '[]'::jsonb;
alter table portal_clubs add column if not exists primary_logo text;

-- Private bucket for club logos (served only through the backend with signed links).
insert into storage.buckets (id, name, public)
values ('portal-logos', 'portal-logos', false)
on conflict (id) do nothing;
alter table portal_members add column if not exists claimed_club text;
alter table portal_clubs add column if not exists directory_company text;

-- Round 3: designs from the Headcover Studio. Which name the club goes by in the Studio, and reviews.
alter table portal_clubs add column if not exists studio_name text;
create table if not exists portal_design_reviews (
  id uuid primary key default gen_random_uuid(),
  club_id uuid not null,
  design_no text not null,
  version text,                                    -- the session's saved time the review was for
  status text not null,                            -- approved | changes
  note text,
  member_id uuid,
  created_at timestamptz not null default now()
);
create index if not exists portal_design_reviews_club on portal_design_reviews (club_id);
alter table portal_design_reviews enable row level security;

-- Round 4: clubs created from the Directory (existing customers)
alter table portal_clubs add column if not exists imported_at timestamptz;

-- Round 5: what a club chose on a proof (per product: keep / change / not for us, quantity, note; needed-by date)
alter table portal_design_reviews add column if not exists details jsonb;

-- Round 6: customer pictures (3D renders) served from a public bucket under unguessable names
create table if not exists portal_pictures (fid text primary key, url text not null, created_at timestamptz default now());
alter table portal_pictures enable row level security;
insert into storage.buckets (id, name, public) values ('portal-pictures', 'portal-pictures', true) on conflict (id) do update set public = true;

-- Round 7: companies with their own patterns see their flat layouts instead of 3D
alter table portal_clubs add column if not exists show_flats boolean default false;
update portal_clubs set show_flats = true where name ilike 'Ow&Co%';

-- Round 8: log each time a club opens a design sent for approval
create table if not exists portal_design_views (
  id uuid primary key default gen_random_uuid(),
  club_id uuid not null,
  member_id uuid,
  design_no text not null,
  version text,
  created_at timestamptz not null default now()
);
create index if not exists portal_design_views_club on portal_design_views(club_id);
alter table portal_design_views enable row level security;

-- Round 9: minimum per product per design, per club (empty = the new-customer minimum, 12)
alter table portal_clubs add column if not exists min_qty int;
update portal_clubs set min_qty = 6 where min_qty is null and (directory_company is not null or account_submitted_at is not null);
