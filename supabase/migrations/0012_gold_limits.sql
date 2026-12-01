-- Gold limits from the user's ChatGPT plan (1 Dec 2026): a weekly loss limit, no entries around high-level US releases,
-- no entries in the first minutes after the 18:00 New York reopen, and stricter defaults (2 losses in a row, 3 trades a day).
-- Safe to run more than once.

alter table public.global_limits add column if not exists max_weekly_loss numeric not null default 120;
alter table public.global_limits add column if not exists news_block_minutes integer not null default 15;
alter table public.global_limits add column if not exists reopen_quiet_minutes integer not null default 15;

alter table public.global_limits drop constraint if exists global_limits_news_block_minutes_check;
alter table public.global_limits add constraint global_limits_news_block_minutes_check check (news_block_minutes between 0 and 120);
alter table public.global_limits drop constraint if exists global_limits_reopen_quiet_minutes_check;
alter table public.global_limits add constraint global_limits_reopen_quiet_minutes_check check (reopen_quiet_minutes between 0 and 120);

-- new accounts start with the stricter limits; existing accounts keep what they chose
alter table public.global_limits alter column max_trades_per_day set default 3;
alter table public.global_limits alter column max_consecutive_losses set default 2;
