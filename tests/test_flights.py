"""Acceptance tests for flight numbering, sizing, and optimization."""

import os
import tempfile
import time
from pathlib import Path

os.environ["FLASK_ENV"] = "production"
os.environ["FLASK_SKIP_DOTENV"] = "1"
os.environ["ORGANIZER_SECRET"] = "verify-secret"
os.environ["FLASK_SECRET_KEY"] = "verify-flask-secret"
_DB_PATH = Path(tempfile.mkdtemp(prefix="golf-flights-")) / "golf.db"
os.environ["DATABASE_URL"] = "sqlite:///" + _DB_PATH.resolve().as_posix()

from flights import (  # noqa: E402
    annotate_schedule,
    flight_sizes,
    generate_seed,
    meet_stats,
    number_players,
    optimize_schedule,
    roster_matches_schedule,
    score_schedule,
)


def _players(*rows):
    return [
        {"id": index, "name": name, "handicap": hcp}
        for index, (name, hcp) in enumerate(rows, start=1)
    ]


def test_roster_match_and_annotate_skip_unknown_ids():
    numbered = number_players(_players(("Ada", 12.4), ("Bo", 8.0)))
    ids = [row["id"] for row in numbered]
    assert roster_matches_schedule(ids, [[ids]])
    assert not roster_matches_schedule(ids, [[[ids[0], 999]]])
    annotated = annotate_schedule([[[ids[0], 999]]], numbered)
    assert [row["id"] for row in annotated[0][0]] == [ids[0]]


def test_numbering_lowest_hcp_is_one_ties_by_name():
    numbered = number_players(
        _players(("Dag", 8.0), ("Ada", 8.0), ("Bo", 3.2), ("Cia", 12.4))
    )
    assert [row["name"] for row in numbered] == ["Bo", "Ada", "Dag", "Cia"]
    assert [row["number"] for row in numbered] == [1, 2, 3, 4]


def test_default_sizes_split_evenly():
    assert flight_sizes(9) == [3, 3, 3]
    assert flight_sizes(5) == [3, 2]
    assert flight_sizes(10) == [4, 3, 3]
    assert flight_sizes(4) == [4]
    assert flight_sizes(2) == [2]
    assert flight_sizes(8) == [4, 4]


def test_fixed_size_never_leaves_a_singleton():
    assert flight_sizes(5, fixed=4) == [3, 2]
    assert flight_sizes(7, fixed=4) == [4, 3]
    assert flight_sizes(9, fixed=4) == [3, 3, 3]
    assert flight_sizes(11, fixed=4) == [4, 4, 3]
    assert flight_sizes(10, fixed=2) == [2, 2, 2, 2, 2]
    assert all(2 <= size <= 4 for size in flight_sizes(40, fixed=3))


def test_eight_players_four_days_size_four_covers_all_pairs():
    ids = list(range(8))
    schedule = optimize_schedule(ids, days=4, fixed_size=4, seed=42, time_budget_s=1.0)
    assert len(schedule) == 4
    for day in schedule:
        flat = [pid for flight in day for pid in flight]
        assert sorted(flat) == ids
        assert sorted(len(flight) for flight in day) == [4, 4]
    stats = meet_stats(schedule, ids)
    assert stats["never_meet"] == 0
    assert stats["max_meets"] == 3
    assert stats["pairs_at_max"] == 4
    assert score_schedule(schedule, ids)[0] == 0


def test_nine_and_five_default_partition_and_no_duplicates():
    for n, expected in ((9, [3, 3, 3]), (5, [3, 2])):
        ids = list(range(n))
        schedule = optimize_schedule(ids, days=3, seed=7, time_budget_s=0.4)
        assert flight_sizes(n) == expected
        for day in schedule:
            sizes = sorted(len(flight) for flight in day)
            assert sizes == sorted(expected)
            flat = [pid for flight in day for pid in flight]
            assert sorted(flat) == ids
            assert len(flat) == len(set(flat))


def test_locked_days_stay_put_when_regenerating():
    ids = list(range(8))
    first = optimize_schedule(ids, days=4, fixed_size=4, seed=1, time_budget_s=0.3)
    locked = [first[0], first[1], None, None]
    second = optimize_schedule(
        ids,
        days=4,
        fixed_size=4,
        seed=99,
        locked=locked,
        time_budget_s=0.3,
    )
    assert second[0] == first[0]
    assert second[1] == first[1]
    assert second[2] != first[2] or second[3] != first[3]


def test_seed_changes_on_regenerate_salt():
    assert generate_seed(12, 0) != generate_seed(12, 1)
    assert generate_seed(12, 0) == generate_seed(12, 0)


def test_forty_players_six_days_under_two_seconds():
    ids = list(range(40))
    started = time.perf_counter()
    schedule = optimize_schedule(ids, days=6, seed=3, time_budget_s=1.0)
    elapsed = time.perf_counter() - started
    assert elapsed < 2.0
    assert len(schedule) == 6
    for day in schedule:
        flat = [pid for flight in day for pid in flight]
        assert sorted(flat) == ids
        assert all(2 <= len(flight) <= 4 for flight in day)
        assert len(flat) == len(set(flat))
