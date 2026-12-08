_BONUS = (4, 3, 2, 1)


def _handicap(entry):
    value = entry.get("handicap")
    if value is None:
        return float("inf")
    return float(value)


def oom_table(entries):
    """Rank players from names and Stableford scores.

    Each entry has a name, a handicap, and a list of scores. None and 0 are
    left out of the total. A player with no positive score is absent and has
    bonus 0. Snitt is the total divided by the number of counted scores, to
    one decimal. Sort is total descending, then handicap ascending, then name
    ascending. Rank starts at 1. Tied totals do not share a rank. Bonus for
    ranks 1 to 4 is 4, 3, 2, and 1.
    """
    ranked = []
    for entry in entries:
        counted = [score for score in entry["scores"] if score]
        if not counted:
            continue
        total = sum(counted)
        ranked.append({
            "name": entry["name"],
            "player_id": entry.get("player_id"),
            "handicap": _handicap(entry),
            "scores": list(entry["scores"]),
            "total": total,
            "snitt": round(total / len(counted), 1),
        })
    ranked.sort(key=lambda row: (-row["total"], row["handicap"], row["name"]))
    for index, row in enumerate(ranked, start=1):
        row["rank"] = index
        row["bonus"] = _BONUS[index - 1] if index <= 4 else 0
    return ranked


def finale_table(entries):
    """Place players from a finale score and a bonus.

    Each entry has a name, a handicap, a finale score, and a bonus. A missing
    score counts as 0 in the total and has no place. Total is the score plus
    the bonus. Players with a score come first, then total descending, then
    handicap ascending, then name ascending. Place starts at 0 and increases
    by 1 when the total or handicap changes, so equal totals with equal
    handicaps share a place.
    """
    rows = []
    for entry in entries:
        score = entry["score"]
        bonus = entry["bonus"]
        rows.append({
            "name": entry["name"],
            "handicap": _handicap(entry),
            "score": score,
            "bonus": bonus,
            "total": (score if score is not None else 0) + bonus,
        })
    rows.sort(
        key=lambda row: (row["score"] is None, -row["total"], row["handicap"], row["name"])
    )
    place = 0
    previous = None
    for row in rows:
        if row["score"] is None:
            row["place"] = None
            continue
        key = (row["total"], row["handicap"])
        if key != previous:
            place += 1
            previous = key
        row["place"] = place
    return rows
