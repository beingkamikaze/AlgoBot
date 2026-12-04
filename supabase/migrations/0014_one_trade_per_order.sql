-- One gold trade per entry order (4 Dec 2026). The autopilot (its own process) and the main backend's paper loop could both
-- fill the same working order; the app now claims the order first (working -> filled, only one caller can win). This index is
-- the backstop: the database refuses a second trade for the same order.
-- Run in the Supabase SQL editor after 0013. Safe to run again. It fails only if a duplicate already exists (none on 4 Dec).

create unique index if not exists global_trades_one_per_order
  on public.global_trades ((entry_context ->> 'order_id'))
  where entry_context ->> 'order_id' is not null;
