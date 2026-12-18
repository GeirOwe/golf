---
name: verify-flight-schedule
description: "Prove a generated golf flight plan puts each player in exactly one flight per day, in groups of 2 to 4. Use when editing flights.py, flight_sizes, optimize_schedule, or a trip's flight plan."
---

# Verify the flight plan

A generated day is a partition of that trip's players. Each player appears once, and each flight has 2, 3, or 4 players. A day the caller locked comes back unchanged.

If this fails, someone is missing, plays twice the same day, or a locked group was reshuffled. The groups on the course are then wrong.

## When a change touches this

Run the check when a change edits any of these in `flights.py`:

- `flight_sizes`
- `optimize_schedule`
- `_split_ids`
- `_greedy_schedule`
- `_swap_neighbors`
- `_validate_day`

A change that only edits `number_players`, `annotate_schedule`, `generate_seed`, or the meet-count score does not need this check.

## Run

From the golf repo root:

```sh
python3 .cursor/skills/verify-flight-schedule/scripts/check-flight-schedule.py
```

Python 3 is enough. The script imports `flights.py` from the repo root. A pass prints `ok flight_sizes=100 schedules=11`. Anything else is a failure, and the process exits 1.

The run checks every `flight_sizes` call for 0 through 24 players and fixed sizes none, 2, 3, and 4. It then builds schedules for 4, 5, 6, 8, and 9 distinct player ids, 2 days, seeds 0 and 1, plus one 4-player schedule whose first day is locked. The search budget is 0.05 seconds, which is the floor inside `optimize_schedule`.

## How to read a failure

The line names the call and the day. `missing` lists players who were left out. `repeated or unknown` lists a player who appears twice or an id that was not in the roster. A locked-day line means day 0 is no longer the flights that were passed in.

That is a product bug when the roster was distinct ids of at least 2 players and the locked day, if any, was itself a legal partition. A `ValueError` for fewer than 2 players is the function's own refusal. This script never sends that input. A failure on the inputs above is not a modeling error.

## Coverage

Checked against commit `3ad91765ecce7c8a79a027cbb1b0b592bbda6015`.

The check calls `flight_sizes` and `optimize_schedule` only. Inside `optimize_schedule` those calls reach `_split_ids`, `_greedy_schedule`, `_swap_neighbors`, and `_validate_day` for the locked day.

Move the commit above forward only after you read the functions at the new commit and confirm this description still matches them. A change to the covered functions without that confirmation means the check needs another look.

## What this does not cover

Meet counts, the annealing score, player numbers, names, and `annotate_schedule` are out of scope. So are more than 24 players in `flight_sizes`, player counts other than the ones listed, more than 2 days, and a locked day that was already illegal. `optimize_schedule` raises on an illegal locked day before it returns, and this script does not pass one. Two calls are not run concurrently. A pass is these bounds, not every trip the app can store.
