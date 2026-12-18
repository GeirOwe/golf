#!/usr/bin/env python3
"""Check the flight-plan promise in flights.py.

Every returned day is a partition of the roster into flights of 2 to 4
players. A locked day is returned unchanged. flight_sizes for 0..24
players either matches that rule or, below 2 players, returns the short
roster as the code documents.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

from flights import flight_sizes, optimize_schedule  # noqa: E402


def fail(message: str) -> None:
    print(f"FAIL {message}")
    raise SystemExit(1)


def check_sizes() -> int:
    checked = 0
    for n in range(0, 25):
        for fixed in (None, 2, 3, 4):
            try:
                sizes = flight_sizes(n, fixed)
            except ValueError as error:
                fail(f"flight_sizes({n}, fixed={fixed}) raised {error}")
            if sum(sizes) != n:
                fail(
                    f"flight_sizes({n}, fixed={fixed}) sums to {sum(sizes)}, "
                    f"sizes={sizes}"
                )
            if n < 2:
                expect = [n] if n else []
                if sizes != expect:
                    fail(
                        f"flight_sizes({n}, fixed={fixed}) returned {sizes}, "
                        f"expected {expect}"
                    )
            elif any(size < 2 or size > 4 for size in sizes):
                fail(
                    f"flight_sizes({n}, fixed={fixed}) has a flight outside "
                    f"2..4: {sizes}"
                )
            checked += 1
    return checked


def _partition_error(day, ids) -> str | None:
    flat = [player for flight in day for player in flight]
    if sorted(flat) != sorted(ids):
        got = sorted(flat)
        missing = [player for player in ids if player not in got]
        extra = [player for player in got if got.count(player) > 1 or player not in ids]
        return f"players {flat}, missing {missing}, repeated or unknown {extra}"
    bad = [len(flight) for flight in day if len(flight) < 2 or len(flight) > 4]
    if bad:
        return f"flight lengths outside 2..4: {bad}"
    return None


def check_schedules() -> int:
    checked = 0
    cases = []
    for count in (4, 5, 6, 8, 9):
        for seed in (0, 1):
            cases.append((count, 2, None, seed, None))
    ids4 = [0, 1, 2, 3]
    cases.append((4, 2, None, 0, [[ids4]]))
    for count, days, fixed, seed, locked in cases:
        ids = list(range(count))
        schedule = optimize_schedule(
            ids,
            days,
            fixed_size=fixed,
            seed=seed,
            locked=locked,
            time_budget_s=0.05,
        )
        if len(schedule) != days:
            fail(f"{count} players, {days} days, seed {seed} returned {len(schedule)} days")
        for index, day in enumerate(schedule):
            error = _partition_error(day, ids)
            if error:
                fail(
                    f"day {index} for {count} players, seed {seed}, "
                    f"fixed={fixed}: {error}"
                )
        if locked and locked[0] is not None and schedule[0] != locked[0]:
            fail(
                f"locked day for {count} players changed from {locked[0]} "
                f"to {schedule[0]}"
            )
        checked += 1
    return checked


def main() -> None:
    sizes = check_sizes()
    schedules = check_schedules()
    print(f"ok flight_sizes={sizes} schedules={schedules}")


if __name__ == "__main__":
    main()
