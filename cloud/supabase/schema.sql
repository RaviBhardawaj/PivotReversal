-- Pivot Reversal cloud dashboard: Supabase schema (free plan).
-- Who can sign in: only emails in allowed_users. Owner = can add users and press buttons; viewer = view only.
-- The engine (your PC or a server) writes with ENGINE_TOKEN through the engine_* functions below,
-- so no Supabase secret key is needed on the computer.

create extension if not exists pgcrypto with schema extensions;

create table if not exists public.allowed_users (
  email text primary key check (email = lower(email)),
  role text not null default 'viewer' check (role in ('owner', 'viewer')),
  added_at timestamptz not null default now()
);

create table if not exists public.snapshots (          -- latest page data per market (gzip + base64 JSON)
  market text not null,
  kind text not null,
  data text not null,
  updated_at timestamptz not null default now(),
  primary key (market, kind)
);

create table if not exists public.trades (              -- every order-engine trade, TEST and LIVE kept apart
  market text not null,
  mode text not null check (mode in ('TEST', 'LIVE')),
  trade_id text not null,
  day date not null,
  contract text, symbol text, strike numeric, opt_type text, expiry text,
  source text, side text, qty numeric, lots numeric,
  entry numeric, exit numeric, pnl numeric, state text, reason text,
  updated_at timestamptz not null default now(),
  primary key (market, mode, trade_id)
);
create index if not exists trades_day on public.trades (day desc);

create table if not exists public.commands (            -- button presses from the web page, run by the engine
  id bigserial primary key,
  market text not null,
  path text not null,
  body jsonb not null default '{}'::jsonb,
  status text not null default 'new' check (status in ('new', 'running', 'done', 'expired')),
  result jsonb,
  created_by text default lower(auth.jwt() ->> 'email'),
  created_at timestamptz not null default now(),
  done_at timestamptz
);
create index if not exists commands_new on public.commands (market, status, created_at);

create table if not exists public.engine_tokens (       -- sha256 of each ENGINE_TOKEN
  token_hash text primary key,
  label text,
  created_at timestamptz not null default now()
);

-- ── who is signed in ──
create or replace function public.my_role() returns text
language sql stable security definer set search_path = public as $$
  select role from public.allowed_users where email = lower(auth.jwt() ->> 'email')
$$;
create or replace function public.is_allowed() returns boolean
language sql stable security definer set search_path = public as $$ select public.my_role() is not null $$;
create or replace function public.is_owner() returns boolean
language sql stable security definer set search_path = public as $$ select coalesce(public.my_role() = 'owner', false) $$;   -- never NULL: 'if not is_owner()' must refuse

-- Only listed emails can create a login at all.
create or replace function public.block_unlisted_signup() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if not exists (select 1 from public.allowed_users where email = lower(new.email)) then
    raise exception 'This email is not allowed to sign in';
  end if;
  return new;
end $$;
drop trigger if exists block_unlisted_signup on auth.users;
create trigger block_unlisted_signup before insert on auth.users
  for each row execute function public.block_unlisted_signup();

-- ── row level security ──
alter table public.allowed_users enable row level security;
alter table public.snapshots enable row level security;
alter table public.trades enable row level security;
alter table public.commands enable row level security;
alter table public.engine_tokens enable row level security;   -- no policies: nobody reads it through the API

drop policy if exists au_read on public.allowed_users;
create policy au_read on public.allowed_users for select to authenticated using (public.is_allowed());
drop policy if exists au_add on public.allowed_users;
create policy au_add on public.allowed_users for insert to authenticated with check (public.is_owner() and role = 'viewer');
drop policy if exists au_del on public.allowed_users;
create policy au_del on public.allowed_users for delete to authenticated using (public.is_owner() and role = 'viewer');

drop policy if exists snap_read on public.snapshots;
create policy snap_read on public.snapshots for select to authenticated using (public.is_allowed());
drop policy if exists trades_read on public.trades;
create policy trades_read on public.trades for select to authenticated using (public.is_allowed());

drop policy if exists cmd_add on public.commands;
create policy cmd_add on public.commands for insert to authenticated   -- owner only; never keys, never LIVE mode
  with check (public.is_owner() and status = 'new'
              and path not in ('/api/settings/keys', '/api/settings/use', '/api/settings/test', '/api/ai/key')
              and not (path = '/api/orders/mode' and lower(coalesce(body->>'test', 'true')) in ('false', '0')));
drop policy if exists cmd_read on public.commands;
create policy cmd_read on public.commands for select to authenticated using (public.is_owner());

revoke all on public.engine_tokens from anon, authenticated;
revoke all on public.allowed_users, public.snapshots, public.trades, public.commands from anon;
grant select on public.allowed_users, public.snapshots, public.trades, public.commands to authenticated;
grant insert, delete on public.allowed_users to authenticated;
grant insert on public.commands to authenticated;
grant usage on sequence public.commands_id_seq to authenticated;

-- ── engine functions (called with the publishable key + ENGINE_TOKEN) ──
create or replace function public._engine_ok(p_token text) returns void
language plpgsql security definer set search_path = public, extensions as $$
begin
  if p_token is null or not exists (select 1 from public.engine_tokens
      where token_hash = encode(extensions.digest(p_token, 'sha256'), 'hex')) then
    raise exception 'Bad engine token';
  end if;
end $$;

create or replace function public.engine_push(p_token text, p_market text, p_kind text, p_data text) returns void
language plpgsql security definer set search_path = public as $$
begin
  perform public._engine_ok(p_token);
  insert into public.snapshots (market, kind, data, updated_at) values (upper(p_market), p_kind, p_data, now())
  on conflict (market, kind) do update set data = excluded.data, updated_at = now();
end $$;

create or replace function public.engine_trades(p_token text, p_rows jsonb) returns int
language plpgsql security definer set search_path = public as $$
declare n int;
begin
  perform public._engine_ok(p_token);
  insert into public.trades (market, mode, trade_id, day, contract, symbol, strike, opt_type, expiry, source,
                             side, qty, lots, entry, exit, pnl, state, reason, updated_at)
  select upper(r->>'market'), upper(r->>'mode'), r->>'trade_id', (r->>'day')::date, r->>'contract', r->>'symbol',
         nullif(r->>'strike', '')::numeric, r->>'opt_type', r->>'expiry', r->>'source', r->>'side',
         nullif(r->>'qty', '')::numeric, nullif(r->>'lots', '')::numeric, nullif(r->>'entry', '')::numeric,
         nullif(r->>'exit', '')::numeric, nullif(r->>'pnl', '')::numeric, r->>'state', r->>'reason', now()
  from jsonb_array_elements(p_rows) r
  on conflict (market, mode, trade_id) do update set
    day = excluded.day, contract = excluded.contract, symbol = excluded.symbol, strike = excluded.strike,
    opt_type = excluded.opt_type, expiry = excluded.expiry, source = excluded.source, side = excluded.side,
    qty = excluded.qty, lots = excluded.lots, entry = excluded.entry, exit = excluded.exit, pnl = excluded.pnl,
    state = excluded.state, reason = excluded.reason, updated_at = now();
  get diagnostics n = row_count;
  return n;
end $$;

-- New button presses for this market. A press older than 60 seconds is never run (marked expired).
create or replace function public.engine_take_commands(p_token text, p_market text)
returns setof public.commands
language plpgsql security definer set search_path = public as $$
begin
  perform public._engine_ok(p_token);
  update public.commands set status = 'expired', done_at = now()
   where market = upper(p_market) and status = 'new' and created_at < now() - interval '60 seconds';
  return query
    update public.commands set status = 'running'
     where id in (select c.id from public.commands c where c.market = upper(p_market) and c.status = 'new'
                  order by c.id for update skip locked)
    returning *;
end $$;

create or replace function public.engine_command_done(p_token text, p_id bigint, p_result jsonb) returns void
language plpgsql security definer set search_path = public as $$
begin
  perform public._engine_ok(p_token);
  update public.commands set status = 'done', result = p_result, done_at = now() where id = p_id;
  delete from public.commands where created_at < now() - interval '7 days';
end $$;

revoke all on function public._engine_ok(text) from public, anon, authenticated;
revoke all on function public.engine_push(text, text, text, text) from public, authenticated;
revoke all on function public.engine_trades(text, jsonb) from public, authenticated;
revoke all on function public.engine_take_commands(text, text) from public, authenticated;
revoke all on function public.engine_command_done(text, bigint, jsonb) from public, authenticated;
grant execute on function public.engine_push(text, text, text, text) to anon;
grant execute on function public.engine_trades(text, jsonb) to anon;
grant execute on function public.engine_take_commands(text, text) to anon;
grant execute on function public.engine_command_done(text, bigint, jsonb) to anon;
revoke all on function public.block_unlisted_signup() from public, anon, authenticated;

-- ── logins: email + password, made by the owner on the Report page (no emails are sent) ──
create or replace function public.owner_add_user(p_email text, p_password text)
returns text language plpgsql security definer set search_path = public, extensions, auth as $$
declare e text := lower(trim(p_email)); uid uuid;
begin
  if not public.is_owner() then raise exception 'Only the owner can add users'; end if;
  if e !~ '^[^@\s]+@[^@\s]+\.[^@\s]+$' then raise exception 'Not an email address'; end if;
  if length(coalesce(p_password, '')) < 8 then raise exception 'Password needs at least 8 characters'; end if;
  insert into public.allowed_users (email, role) values (e, 'viewer') on conflict (email) do nothing;
  select id into uid from auth.users where lower(email) = e;
  if uid is null then
    uid := gen_random_uuid();
    insert into auth.users (instance_id, id, aud, role, email, encrypted_password, email_confirmed_at,
                            raw_app_meta_data, raw_user_meta_data, created_at, updated_at,
                            confirmation_token, recovery_token, email_change_token_new, email_change,
                            email_change_token_current, phone_change, phone_change_token, reauthentication_token)
    values ('00000000-0000-0000-0000-000000000000', uid, 'authenticated', 'authenticated', e,
            extensions.crypt(p_password, extensions.gen_salt('bf')), now(),
            '{"provider":"email","providers":["email"]}', '{}', now(), now(), '', '', '', '', '', '', '', '');
    insert into auth.identities (id, user_id, provider_id, identity_data, provider, last_sign_in_at, created_at, updated_at)
    values (gen_random_uuid(), uid, uid::text,
            jsonb_build_object('sub', uid::text, 'email', e, 'email_verified', true), 'email', now(), now(), now());
    return 'added';
  end if;
  if e = lower(auth.jwt() ->> 'email') or exists (select 1 from public.allowed_users where email = e and role = 'viewer') then
    update auth.users set encrypted_password = extensions.crypt(p_password, extensions.gen_salt('bf')),
                          email_confirmed_at = coalesce(email_confirmed_at, now()), updated_at = now()
     where id = uid;
    return 'password changed';
  end if;
  raise exception 'That login belongs to an owner';
end $$;

create or replace function public.owner_remove_user(p_email text)
returns text language plpgsql security definer set search_path = public, auth as $$
declare e text := lower(trim(p_email));
begin
  if not public.is_owner() then raise exception 'Only the owner can remove users'; end if;
  if not exists (select 1 from public.allowed_users where email = e and role = 'viewer') then
    raise exception 'Only view-only users can be removed';
  end if;
  delete from public.allowed_users where email = e;
  delete from auth.users where lower(email) = e;
  return 'removed';
end $$;

revoke all on function public.owner_add_user(text, text) from public, anon;
revoke all on function public.owner_remove_user(text) from public, anon;
grant execute on function public.owner_add_user(text, text) to authenticated;
grant execute on function public.owner_remove_user(text) to authenticated;

-- The owner: insert into public.allowed_users (email, role) values ('<owner email>', 'owner');
-- The engine's password: insert into public.engine_tokens (token_hash, label)
--   values (encode(extensions.digest('<PIVOT_ENGINE_TOKEN>', 'sha256'), 'hex'), 'engine');

-- When each engine and the cloud runner last sent anything (timestamps only, no data): the Mac's
-- launcher and auto mode use it to see that the cloud copy runs, so only one copy logs in to Dhan.
create or replace function public.engine_status()
returns table (market text, updated_at timestamptz)
language sql stable security definer set search_path = public as $$
  select market, updated_at from public.snapshots where kind = 'state' or market = 'RUNNER'
$$;
revoke all on function public.engine_status() from public;
grant execute on function public.engine_status() to anon, authenticated;

-- ── Autopilot: the owner's ON/OFF switch for the cloud engine's daily run (TEST orders only) ──
create table if not exists public.app_settings (
  key text primary key,
  value jsonb not null,
  updated_at timestamptz not null default now(),
  updated_by text
);
alter table public.app_settings enable row level security;
revoke all on public.app_settings from anon, authenticated;
grant select on public.app_settings to authenticated;
drop policy if exists settings_read on public.app_settings;
create policy settings_read on public.app_settings for select to authenticated using (public.is_allowed());
insert into public.app_settings (key, value, updated_by) values ('autopilot', '{"on": true}', 'setup')
  on conflict (key) do nothing;

-- Owner flips Autopilot. It only starts/stops the daily run: orders stay TEST whatever it says.
create or replace function public.owner_set_autopilot(p_on boolean) returns jsonb
language plpgsql security definer set search_path = public as $$
declare v jsonb;
begin
  if not public.is_owner() then raise exception 'Only the owner can change Autopilot'; end if;
  v := jsonb_build_object('on', p_on);
  insert into public.app_settings (key, value, updated_at, updated_by)
    values ('autopilot', v, now(), coalesce(auth.jwt()->>'email', ''))
    on conflict (key) do update set value = excluded.value, updated_at = now(), updated_by = excluded.updated_by;
  return v;
end $$;
revoke all on function public.owner_set_autopilot(boolean) from public, anon;
grant execute on function public.owner_set_autopilot(boolean) to authenticated;

-- The engine reads the switch (engine token checked).
create or replace function public.engine_setting(p_token text, p_key text) returns jsonb
language plpgsql security definer set search_path = public as $$
begin
  perform public._engine_ok(p_token);
  return (select value from public.app_settings where key = p_key);
end $$;
revoke all on function public.engine_setting(text, text) from public, authenticated;
grant execute on function public.engine_setting(text, text) to anon;

-- Owner: "start the engine now" while the market is closed (map strikes, next-day plan). The cloud
-- runner keeps the app up for 30 minutes after the last press; START is not pressed outside market hours.
create or replace function public.owner_wake() returns jsonb
language plpgsql security definer set search_path = public as $$
declare v jsonb;
begin
  if not public.is_owner() then raise exception 'Only the owner can start the engine'; end if;
  v := jsonb_build_object('at', extract(epoch from now()));
  insert into public.app_settings (key, value, updated_at, updated_by)
    values ('wake', v, now(), coalesce(auth.jwt()->>'email', ''))
    on conflict (key) do update set value = excluded.value, updated_at = now(), updated_by = excluded.updated_by;
  return v;
end $$;
revoke all on function public.owner_wake() from public, anon;
grant execute on function public.owner_wake() to authenticated;

-- The engine's broker session (the Dhan access token it generated), kept here so a restart or
-- deploy of the cloud server reuses it instead of logging in again (Dhan blocks repeated
-- PIN + TOTP logins: "Too many attempts", 28 Dec). No policies: nobody reads it from the
-- web, only the engine through these functions (engine token checked).
create table if not exists public.engine_secrets (
  key text primary key,
  value text not null,
  updated_at timestamptz not null default now()
);
alter table public.engine_secrets enable row level security;
revoke all on public.engine_secrets from anon, authenticated;

create or replace function public.engine_secret_get(p_token text, p_key text) returns text
language plpgsql security definer set search_path = public as $$
begin
  perform public._engine_ok(p_token);
  return (select value from public.engine_secrets where key = p_key);
end $$;
revoke all on function public.engine_secret_get(text, text) from public, authenticated;
grant execute on function public.engine_secret_get(text, text) to anon;

create or replace function public.engine_secret_put(p_token text, p_key text, p_value text) returns void
language plpgsql security definer set search_path = public as $$
begin
  perform public._engine_ok(p_token);
  insert into public.engine_secrets (key, value, updated_at) values (p_key, p_value, now())
    on conflict (key) do update set value = excluded.value, updated_at = now();
end $$;
revoke all on function public.engine_secret_put(text, text, text) from public, authenticated;
grant execute on function public.engine_secret_put(text, text, text) to anon;
