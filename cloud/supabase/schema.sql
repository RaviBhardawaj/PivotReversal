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
language sql stable security definer set search_path = public as $$ select public.my_role() = 'owner' $$;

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
create policy cmd_add on public.commands for insert to authenticated
  with check (public.is_owner() and status = 'new' and path not in
              ('/api/settings/keys', '/api/settings/use', '/api/settings/test', '/api/ai/key'));
drop policy if exists cmd_read on public.commands;
create policy cmd_read on public.commands for select to authenticated using (public.is_owner());

revoke all on public.engine_tokens from anon, authenticated;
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
     where id in (select id from public.commands where market = upper(p_market) and status = 'new'
                  order by id for update skip locked)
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
revoke all on function public.engine_push(text, text, text, text) from public;
revoke all on function public.engine_trades(text, jsonb) from public;
revoke all on function public.engine_take_commands(text, text) from public;
revoke all on function public.engine_command_done(text, bigint, jsonb) from public;
grant execute on function public.engine_push(text, text, text, text) to anon;
grant execute on function public.engine_trades(text, jsonb) to anon;
grant execute on function public.engine_take_commands(text, text) to anon;
grant execute on function public.engine_command_done(text, bigint, jsonb) to anon;
revoke all on function public.block_unlisted_signup() from public, anon, authenticated;
grant execute on function public.my_role() to authenticated;
