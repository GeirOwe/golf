"""Flight schedule generation for a trip.

Pure functions. Handicap numbers and meeting counts come from player list
data, never from stored copies on the schedule.
"""

from __future__ import annotations

import math
import random
import time
from typing import Sequence


Player = dict  # id, name, handicap


def number_players(players: Sequence[Player]) -> list[dict]:
    """Assign 1..n by handicap ascending, then name. Lowest hcp is 1."""
    ordered = sorted(
        players,
        key=lambda p: (float(p["handicap"]), str(p["name"]).casefold(), p["id"]),
    )
    return [
        {
            "id": p["id"],
            "name": p["name"],
            "handicap": float(p["handicap"]),
            "number": index,
        }
        for index, p in enumerate(ordered, start=1)
    ]


def flight_sizes(n: int, fixed: int | None = None) -> list[int]:
    """Even flight sizes in [2, 4]. Default k = ceil(n/4). Fixed prefers that size."""
    if n < 2:
        return [n] if n else []
    k_min = max(1, math.ceil(n / 4))
    k_max = n // 2
    if fixed is None:
        k = k_min
    else:
        if fixed not in (2, 3, 4):
            raise ValueError("Flightstørrelse må være 2, 3 eller 4.")
        k = min(max(math.ceil(n / fixed), k_min), k_max)
    while k > 1 and n // k < 2:
        k -= 1
    while k < k_max and math.ceil(n / k) > 4:
        k += 1
    base, rem = divmod(n, k)
    sizes = [base + 1] * rem + [base] * (k - rem)
    if any(size < 2 or size > 4 for size in sizes):
        raise ValueError("Kan ikke fordele spillere i flights på 2–4.")
    return sizes


def _pair_key(a: int, b: int) -> tuple[int, int]:
    return (a, b) if a < b else (b, a)


def meet_counts(schedule: Sequence[Sequence[Sequence[int]]]) -> dict[tuple[int, int], int]:
    """How often each unordered player-id pair shares a flight."""
    counts: dict[tuple[int, int], int] = {}
    for day in schedule:
        for flight in day:
            for i, left in enumerate(flight):
                for right in flight[i + 1:]:
                    key = _pair_key(left, right)
                    counts[key] = counts.get(key, 0) + 1
    return counts


def meet_stats(
    schedule: Sequence[Sequence[Sequence[int]]],
    player_ids: Sequence[int],
) -> dict:
    """Pairs that never meet, max meetings, and the full meet matrix."""
    ids = list(player_ids)
    counts = meet_counts(schedule)
    never = 0
    max_meets = 0
    at_max = 0
    sum_sq = 0
    matrix = [[0 for _ in ids] for _ in ids]
    index = {pid: i for i, pid in enumerate(ids)}
    for i, left in enumerate(ids):
        for right in ids[i + 1:]:
            meets = counts.get(_pair_key(left, right), 0)
            matrix[index[left]][index[right]] = meets
            matrix[index[right]][index[left]] = meets
            sum_sq += meets * meets
            if meets == 0:
                never += 1
            if meets > max_meets:
                max_meets = meets
                at_max = 1
            elif meets == max_meets and meets > 0:
                at_max += 1
    if max_meets == 0 and len(ids) > 1:
        never = len(ids) * (len(ids) - 1) // 2
    return {
        "never_meet": never,
        "max_meets": max_meets,
        "pairs_at_max": at_max if max_meets else 0,
        "sum_squared": sum_sq,
        "matrix": matrix,
        "counts": counts,
    }


def score_schedule(
    schedule: Sequence[Sequence[Sequence[int]]],
    player_ids: Sequence[int],
) -> tuple:
    """Lower is better. Lexicographic goals from the product brief."""
    stats = meet_stats(schedule, player_ids)
    return (
        stats["never_meet"],
        stats["max_meets"],
        stats["pairs_at_max"],
        stats["sum_squared"],
    )


def _split_ids(ids: list[int], sizes: list[int], rng: random.Random) -> list[list[int]]:
    shuffled = list(ids)
    rng.shuffle(shuffled)
    flights = []
    offset = 0
    for size in sizes:
        flights.append(shuffled[offset:offset + size])
        offset += size
    return flights


def _day_cost(
    flights: Sequence[Sequence[int]],
    prior: dict[tuple[int, int], int],
) -> tuple:
    """Prefer new pairs, then avoid pairs already at high counts."""
    new_pairs = 0
    repeat_penalty = 0
    max_after = 0
    for flight in flights:
        for i, left in enumerate(flight):
            for right in flight[i + 1:]:
                key = _pair_key(left, right)
                before = prior.get(key, 0)
                if before == 0:
                    new_pairs += 1
                repeat_penalty += before
                max_after = max(max_after, before + 1)
    return (-new_pairs, max_after, repeat_penalty)


def _best_day(
    ids: list[int],
    sizes: list[int],
    prior: dict[tuple[int, int], int],
    rng: random.Random,
    tries: int = 80,
) -> list[list[int]]:
    best = None
    best_cost = None
    for _ in range(tries):
        candidate = _split_ids(ids, sizes, rng)
        cost = _day_cost(candidate, prior)
        if best_cost is None or cost < best_cost:
            best = candidate
            best_cost = cost
    return [list(flight) for flight in best]


def _greedy_schedule(
    player_ids: list[int],
    days: int,
    sizes: list[int],
    rng: random.Random,
    locked: Sequence[Sequence[Sequence[int]]] | None = None,
) -> list[list[list[int]]]:
    schedule: list[list[list[int]]] = []
    prior: dict[tuple[int, int], int] = {}
    for day_index in range(days):
        if locked is not None and day_index < len(locked) and locked[day_index] is not None:
            day = [list(flight) for flight in locked[day_index]]
        else:
            day = _best_day(player_ids, sizes, prior, rng)
        for flight in day:
            for i, left in enumerate(flight):
                for right in flight[i + 1:]:
                    key = _pair_key(left, right)
                    prior[key] = prior.get(key, 0) + 1
        schedule.append(day)
    return schedule


def _swap_neighbors(
    schedule: list[list[list[int]]],
    locked_flags: Sequence[bool],
    rng: random.Random,
) -> list[list[list[int]]] | None:
    unlocked = [i for i, locked in enumerate(locked_flags) if not locked]
    if not unlocked:
        return None
    day_index = rng.choice(unlocked)
    day = schedule[day_index]
    if len(day) < 2:
        return None
    a, b = rng.sample(range(len(day)), 2)
    if not day[a] or not day[b]:
        return None
    i = rng.randrange(len(day[a]))
    j = rng.randrange(len(day[b]))
    trial = [list(flight) for flight in schedule]
    trial_day = [list(flight) for flight in day]
    trial_day[a] = list(day[a])
    trial_day[b] = list(day[b])
    trial_day[a][i], trial_day[b][j] = trial_day[b][j], trial_day[a][i]
    trial[day_index] = trial_day
    return trial


def _validate_day(day: Sequence[Sequence[int]], player_ids: Sequence[int]) -> None:
    flat = [pid for flight in day for pid in flight]
    if sorted(flat) != sorted(player_ids):
        raise ValueError("Hver dag må inneholde hver spiller nøyaktig én gang.")
    if any(len(flight) < 2 or len(flight) > 4 for flight in day):
        raise ValueError("Flightstørrelse må være mellom 2 og 4.")


def optimize_schedule(
    player_ids: Sequence[int],
    days: int,
    *,
    fixed_size: int | None = None,
    seed: int = 0,
    locked: Sequence[Sequence[Sequence[int]] | None] | None = None,
    time_budget_s: float = 1.0,
) -> list[list[list[int]]]:
    """Greedy start, then local swaps with simulated annealing. ~1s budget."""
    ids = list(player_ids)
    if days < 1:
        raise ValueError("Antall dager må være minst 1.")
    if len(ids) < 2:
        raise ValueError("Trenger minst to spillere.")
    sizes = flight_sizes(len(ids), fixed_size)
    locked_days: list[list[list[int]] | None] = [None] * days
    locked_flags = [False] * days
    if locked:
        for index, day in enumerate(locked):
            if index >= days or day is None:
                continue
            _validate_day(day, ids)
            locked_days[index] = [list(flight) for flight in day]
            locked_flags[index] = True

    rng = random.Random(seed)
    current = _greedy_schedule(ids, days, sizes, rng, locked_days)
    best = [list(map(list, day)) for day in current]
    best_score = score_schedule(best, ids)
    current_score = best_score

    deadline = time.monotonic() + max(0.05, time_budget_s)
    temperature = 3.0
    while time.monotonic() < deadline:
        neighbor = _swap_neighbors(current, locked_flags, rng)
        if neighbor is None:
            break
        neighbor_score = score_schedule(neighbor, ids)
        delta = _score_delta(neighbor_score, current_score)
        if delta < 0 or rng.random() < math.exp(-delta / max(temperature, 1e-6)):
            current = neighbor
            current_score = neighbor_score
            if current_score < best_score:
                best = [list(map(list, day)) for day in current]
                best_score = current_score
                if best_score[0] == 0 and best_score[1] <= 3:
                    # Good enough for the 8x4 acceptance shape; keep polishing briefly.
                    pass
        temperature *= 0.995
    return best


def _score_delta(new: tuple, old: tuple) -> float:
    """Scalar gap for annealing. Earlier tuple slots weigh more."""
    weights = (1000.0, 100.0, 10.0, 1.0)
    total = 0.0
    for weight, left, right in zip(weights, new, old):
        total += weight * (left - right)
    return total


def generate_seed(trip_id: int, salt: int = 0) -> int:
    """Stable seed from trip id; salt changes on regenerate."""
    return (int(trip_id) * 1_000_003 + int(salt)) & 0x7FFFFFFF


def schedule_player_ids(schedule: Sequence[Sequence[Sequence[int]]]) -> set[int]:
    """Every player id that appears in a saved schedule."""
    return {pid for day in schedule for flight in day for pid in flight}


def roster_matches_schedule(
    player_ids: Sequence[int],
    schedule: Sequence[Sequence[Sequence[int]]],
) -> bool:
    """True when the schedule uses exactly the current trip roster."""
    return schedule_player_ids(schedule) == set(player_ids)


def annotate_schedule(
    schedule: Sequence[Sequence[Sequence[int]]],
    numbered: Sequence[dict],
) -> list[list[list[dict]]]:
    """Attach number and name for display.

    Callers must pass a schedule that matches the numbered roster.
    Unknown ids are skipped so a stale plan cannot 500 the page.
    """
    by_id = {row["id"]: row for row in numbered}
    annotated = []
    for day in schedule:
        day_rows = []
        for flight in day:
            members = sorted(
                (by_id[pid] for pid in flight if pid in by_id),
                key=lambda row: row["number"],
            )
            day_rows.append(
                [
                    {
                        "id": row["id"],
                        "name": row["name"],
                        "number": row["number"],
                        "handicap": row["handicap"],
                    }
                    for row in members
                ]
            )
        annotated.append(day_rows)
    return annotated
