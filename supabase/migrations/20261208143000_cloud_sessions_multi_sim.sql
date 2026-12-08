-- Multi-simulator metadata columns on public.cloud_sessions (iRacing + Forza Horizon 6).
-- Additive and backward-compatible: existing Forza sessions default to sim = 'fh6'.

alter table public.cloud_sessions
  add column if not exists sim text not null default 'fh6' check (sim in ('fh6', 'iracing')),
  add column if not exists car_id integer,
  add column if not exists track_id integer,
  add column if not exists track_name text,
  add column if not exists track_config text,
  add column if not exists session_type text,
  add column if not exists telemetry_source text,
  add column if not exists incidents integer;

create index if not exists idx_cloud_sessions_sim
  on public.cloud_sessions (user_id, sim, created_epoch desc, id asc);
