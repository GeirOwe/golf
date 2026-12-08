import os
import tempfile
from datetime import date
from pathlib import Path

from sqlalchemy import create_engine

os.environ["FLASK_ENV"] = "production"
os.environ["FLASK_SKIP_DOTENV"] = "1"
os.environ["ORGANIZER_SECRET"] = "verify-secret"
os.environ["FLASK_SECRET_KEY"] = "verify-flask-secret"
_DB_PATH = Path(tempfile.mkdtemp(prefix="golf-finale-")) / "golf.db"
os.environ["DATABASE_URL"] = "sqlite:///" + _DB_PATH.resolve().as_posix()

from app import app, db
from database import CourseTee, GolfCourse, Player, Round, TripPlayer
from group_session import enter_group
from scoring import finale_table


def _use_database(path):
    uri = "sqlite:///" + path.resolve().as_posix()
    app.config["SQLALCHEMY_DATABASE_URI"] = uri
    app.config["SECRET_KEY"] = "verify-flask-secret"
    app._schema_ready = False
    with app.app_context():
        db.session.remove()
        engines = db._app_engines[app]
        current = engines.get(None)
        if current is not None:
            current.dispose()
        engines[None] = create_engine(uri)


def _client(tmp_path):
    _use_database(tmp_path / "golf.db")
    return app.test_client()


def _open_group(client, name):
    opened = client.post("/start/groups", data={"name": name, "password": "gruppa"})
    assert opened.status_code == 302
    path = opened.headers["Location"]
    enter_group(client, path)
    return path


def _course():
    with app.app_context():
        course = GolfCourse(name="Verify Hills", facility="Lisboa")
        db.session.add(course)
        db.session.flush()
        tee = CourseTee(
            course_id=course.id,
            name="Blå",
            gender="Herre",
            par=72,
            course_rating=71.2,
            slope_rating=125,
        )
        db.session.add(tee)
        db.session.commit()
        return course.id, tee.id


def _round_fields(course_id, tee_id, kind):
    return {
        "course_id": course_id,
        "tee_id": tee_id,
        "play_date": date.today().isoformat(),
        "tee_time": "09:30",
        "pick_up": "Sandvika",
        "kind": kind,
    }


def test_finale_table_breaks_ties_by_handicap_and_adds_the_bonus():
    table = finale_table([
        {"name": "Cia", "handicap": 3, "score": 20, "bonus": 0},
        {"name": "Bo", "handicap": 8, "score": 30, "bonus": 4},
        {"name": "Ada", "handicap": 12.4, "score": 30, "bonus": 4},
        {"name": "Dag", "handicap": 5, "score": None, "bonus": 2},
    ])
    assert [(row["name"], row["total"], row["place"]) for row in table] == [
        ("Bo", 34, 1),
        ("Ada", 34, 2),
        ("Cia", 20, 3),
        ("Dag", 2, None),
    ]
    shared = finale_table([
        {"name": "Cia", "handicap": 8, "score": 30, "bonus": 4},
        {"name": "Bo", "handicap": 8, "score": 30, "bonus": 4},
    ])
    assert [(row["name"], row["place"]) for row in shared] == [("Bo", 1), ("Cia", 1)]


def test_finale_bonus_locks_and_the_finale_round_stays_out_of_oom(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    lisboa = _open_group(client, "Lisboa")
    algarve = _open_group(client, "Algarve")
    enter_group(client, lisboa)
    for name, handicap in (("Ada", "12.4"), ("Bo", "8"), ("Cia", "3"), ("Dag", "5")):
        assert client.post(
            lisboa + "/players",
            data={"name": name, "handicap": handicap},
        ).status_code == 302
    with app.app_context():
        players = {player.name: player.id for player in Player.query.all()}
    created = client.post(
        lisboa + "/trips",
        data={
            "name": "Høst 2026",
            "destination_name": "Lisboa",
            "player_ids": [players["Ada"], players["Bo"], players["Cia"]],
        },
    )
    trip = created.headers["Location"]
    course_id, tee_id = _course()
    played = client.post(trip + "/rounds", data=_round_fields(course_id, tee_id, "oom"))
    assert played.status_code == 302
    with app.app_context():
        first = Round.query.one().id
    client.post(
        f"{trip}/rounds/{first}/scores",
        data={
            f"score_{players['Ada']}": "36",
            f"score_{players['Bo']}": "",
            f"score_{players['Cia']}": "",
        },
    )
    assert "36" in client.get(trip + "/oom").get_data(as_text=True)

    client.post(f"{trip}/rounds/{first}", data=_round_fields(course_id, tee_id, "finale"))
    excluded = client.get(trip + "/oom").get_data(as_text=True)
    assert "36" not in excluded
    assert "Ingen scorer registrert ennå." in excluded
    client.post(f"{trip}/rounds/{first}", data=_round_fields(course_id, tee_id, "oom"))
    assert "36" in client.get(trip + "/oom").get_data(as_text=True)

    finale = client.post(trip + "/rounds", data=_round_fields(course_id, tee_id, "finale"))
    assert finale.status_code == 302
    rejected = client.post(trip + "/rounds", data=_round_fields(course_id, tee_id, "finale"))
    assert "Turen har allerede en finale." in rejected.get_data(as_text=True)
    with app.app_context():
        assert Round.query.filter_by(kind="finale").count() == 1

    empty = client.post(
        lisboa + "/trips",
        data={"name": "Høst 2027", "destination_name": "Lisboa", "player_ids": [players["Ada"]]},
    )
    quiet = client.get(empty.headers["Location"] + "/finale").get_data(as_text=True)
    assert "Ingen finale ennå." in quiet
    assert "Total" not in quiet

    live = client.get(trip + "/finale").get_data(as_text=True)
    ada_at = live.index(">Ada</label>")
    bo_at = live.index(">Bo</label>")
    assert "Bonus 4" in live[ada_at:bo_at]
    client.post(
        f"{trip}/rounds/{first}/scores",
        data={
            f"score_{players['Ada']}": "36",
            f"score_{players['Bo']}": "40",
            f"score_{players['Cia']}": "",
        },
    )
    changed = client.get(trip + "/finale").get_data(as_text=True)
    ada_at = changed.index(">Ada</label>")
    bo_at = changed.index(">Bo</label>")
    cia_at = changed.index(">Cia</label>")
    assert "Bonus 3" in changed[ada_at:bo_at]
    assert "Bonus 4" in changed[bo_at:cia_at]
    client.post(
        f"{trip}/rounds/{first}/scores",
        data={
            f"score_{players['Ada']}": "36",
            f"score_{players['Bo']}": "",
            f"score_{players['Cia']}": "",
        },
    )

    before = client.get(trip).get_data(as_text=True)
    assert ">Finale</a>" in before
    assert "Finaleresultat" not in before

    saved = client.post(
        trip + "/finale",
        data={
            f"score_{players['Ada']}": "30",
            f"score_{players['Bo']}": "",
            f"score_{players['Cia']}": "",
        },
        follow_redirects=True,
    )
    saved_body = saved.get_data(as_text=True)
    assert "<h1>Finaleresultat</h1>" in saved_body
    ada_total = (
        "<td class=\"num\">4</td>\n"
        "        <td class=\"num\">30</td>\n"
        "        <td class=\"num\">34</td>"
    )
    assert "<td></td>\n        <td>Bo</td>" in saved_body
    assert ada_total in saved_body
    trip_id = int(trip.rsplit("/", 1)[-1])
    with app.app_context():
        rows = TripPlayer.query.filter_by(trip_id=trip_id).all()
        stored = {row.player.name: row.finale_bonus for row in rows}
    assert stored["Ada"] == 4
    assert stored["Bo"] == 0
    assert stored["Cia"] == 0
    after = client.get(trip).get_data(as_text=True)
    assert ">Finaleresultat</a>" in after
    assert ">Finale</a>" not in after

    client.post(
        f"{trip}/rounds/{first}/scores",
        data={
            f"score_{players['Ada']}": "10",
            f"score_{players['Bo']}": "50",
            f"score_{players['Cia']}": "",
        },
    )
    locked = client.get(trip + "/finale/resultat").get_data(as_text=True)
    assert ada_total in locked
    oom = client.get(trip + "/oom").get_data(as_text=True)
    assert "10.0" in oom
    assert "50.0" in oom
    assert "20.0" not in oom

    client.post(
        trip + "/finale",
        data={
            f"score_{players['Ada']}": "30",
            f"score_{players['Bo']}": "34",
            f"score_{players['Cia']}": "20",
        },
    )
    placed = client.get(trip + "/finale/resultat").get_data(as_text=True)
    # Ada 12.4 + bonus 4 = 34, Bo 8 + score 34 = 34 → Bo wins on lower HCP
    assert placed.index("Bo") < placed.index("Ada")
    assert placed.count('aria-label="1. plass"') == 1
    assert 'aria-label="2. plass"' in placed
    assert 'aria-label="3. plass"' in placed
    assert "🥇" in placed
    assert "🥈" in placed
    assert "🥉" in placed

    joined = client.post(f"{trip}/players/{players['Dag']}")
    assert joined.status_code == 302
    with app.app_context():
        dag = TripPlayer.query.filter_by(player_id=players["Dag"]).one()
        assert dag.finale_bonus == 0

    enter_group(client, algarve)
    other = f"{algarve}/trips/{trip.rsplit('/', 1)[-1]}/finale"
    assert client.post(other, data={f"score_{players['Ada']}": "30"}).status_code == 404


def test_finale_lock_follows_kind_changes_and_cleared_scores(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    lisboa = _open_group(client, "Lisboa")
    for name, handicap in (("Ada", "12.4"), ("Bo", "8")):
        assert client.post(
            lisboa + "/players",
            data={"name": name, "handicap": handicap},
        ).status_code == 302
    with app.app_context():
        players = {player.name: player.id for player in Player.query.all()}
    trip = client.post(
        lisboa + "/trips",
        data={
            "name": "Høst 2026",
            "destination_name": "Lisboa",
            "player_ids": [players["Ada"], players["Bo"]],
        },
    ).headers["Location"]
    course_id, tee_id = _course()
    assert client.post(trip + "/rounds", data=_round_fields(course_id, tee_id, "oom")).status_code == 302
    with app.app_context():
        round_id = Round.query.one().id
    scores = {f"score_{players['Ada']}": "36", f"score_{players['Bo']}": "10"}
    client.post(f"{trip}/rounds/{round_id}/scores", data=scores)
    client.post(f"{trip}/rounds/{round_id}", data=_round_fields(course_id, tee_id, "finale"))
    with app.app_context():
        locked = {row.player.name: row.finale_bonus for row in TripPlayer.query.all()}
    assert locked == {"Ada": 0, "Bo": 0}

    client.post(f"{trip}/rounds/{round_id}", data=_round_fields(course_id, tee_id, "oom"))
    with app.app_context():
        assert all(row.finale_bonus is None for row in TripPlayer.query.all())

    finale = client.post(trip + "/rounds", data=_round_fields(course_id, tee_id, "finale"))
    assert finale.status_code == 302
    client.post(
        trip + "/finale",
        data={f"score_{players['Ada']}": "30", f"score_{players['Bo']}": ""},
    )
    with app.app_context():
        held = {row.player.name: row.finale_bonus for row in TripPlayer.query.all()}
    assert held["Ada"] == 4
    client.post(
        f"{trip}/rounds/{round_id}/scores",
        data={f"score_{players['Ada']}": "10", f"score_{players['Bo']}": "40"},
    )
    client.post(
        trip + "/finale",
        data={f"score_{players['Ada']}": "", f"score_{players['Bo']}": ""},
    )
    with app.app_context():
        assert all(row.finale_bonus is None for row in TripPlayer.query.all())
    live = client.get(trip + "/finale").get_data(as_text=True)
    ada_at = live.index(">Ada</label>")
    bo_at = live.index(">Bo</label>")
    assert "Bonus 3" in live[ada_at:bo_at]
    assert "Bonus 4" in live[bo_at:]
    assert ">Finale</a>" in client.get(trip).get_data(as_text=True)


def test_live_bonus_follows_player_id_when_names_match(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    lisboa = _open_group(client, "Lisboa")
    for handicap in ("12.4", "8"):
        assert client.post(
            lisboa + "/players",
            data={"name": "Ada", "handicap": handicap},
        ).status_code == 302
    with app.app_context():
        players = Player.query.order_by(Player.id.asc()).all()
        low_id, high_id = players[0].id, players[1].id
    trip = client.post(
        lisboa + "/trips",
        data={
            "name": "Høst 2026",
            "destination_name": "Lisboa",
            "player_ids": [low_id, high_id],
        },
    ).headers["Location"]
    course_id, tee_id = _course()
    client.post(trip + "/rounds", data=_round_fields(course_id, tee_id, "oom"))
    with app.app_context():
        round_id = Round.query.one().id
    client.post(
        f"{trip}/rounds/{round_id}/scores",
        data={f"score_{low_id}": "10", f"score_{high_id}": "40"},
    )
    with app.app_context():
        from app import _live_bonus
        from database import Trip
        bonuses = _live_bonus(Trip.query.one())
    assert bonuses[high_id] == 4
    assert bonuses[low_id] == 3


def test_training_round_stays_out_of_oom_and_finale(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    group = _open_group(client, "Fjord")
    assert client.post(
        group + "/players",
        data={"name": "Ada", "handicap": "12.4"},
    ).status_code == 302
    with app.app_context():
        player_id = Player.query.one().id
    trip = client.post(
        group + "/trips",
        data={
            "name": "Høst",
            "destination_name": "Larvik",
            "player_ids": [player_id],
        },
    ).headers["Location"]
    course_id, tee_id = _course()
    form = client.get(trip + "/rounds").get_data(as_text=True)
    assert 'value="trening"' in form
    assert ">Trening</option>" in form

    saved = client.post(trip + "/rounds", data=_round_fields(course_id, tee_id, "trening"))
    assert saved.status_code == 302
    with app.app_context():
        golf_round = Round.query.one()
        assert golf_round.kind == "trening"
        round_id = golf_round.id

    listed = client.get(trip).get_data(as_text=True)
    assert "· Trening" in listed
    assert "· OOM" not in listed
    edit = client.get(f"{trip}/rounds/{round_id}").get_data(as_text=True)
    assert 'value="trening" selected' in edit
    scores = client.get(f"{trip}/rounds/{round_id}/scores").get_data(as_text=True)
    assert "· Trening" in scores

    client.post(f"{trip}/rounds/{round_id}/scores", data={f"score_{player_id}": "40"})
    oom = client.get(trip + "/oom").get_data(as_text=True)
    assert "Ingen scorer registrert ennå." in oom
    assert 'class="num">40' not in oom
    finale = client.get(trip + "/finale").get_data(as_text=True)
    assert "Ingen finale ennå." in finale

    counted = client.post(trip + "/rounds", data=_round_fields(course_id, tee_id, "oom"))
    assert counted.status_code == 302
    with app.app_context():
        oom_id = Round.query.filter_by(kind="oom").one().id
    listed_with_oom = client.get(trip).get_data(as_text=True)
    assert "· OOM" in listed_with_oom
    assert "· Trening" in listed_with_oom
    client.post(f"{trip}/rounds/{oom_id}/scores", data={f"score_{player_id}": "22"})
    table = client.get(trip + "/oom").get_data(as_text=True)
    assert 'class="num">22' in table
    assert 'class="num">40' not in table

    client.post(f"{trip}/rounds/{round_id}", data=_round_fields(course_id, tee_id, "oom"))
    brought_in = client.get(trip + "/oom").get_data(as_text=True)
    assert 'class="num">62' in brought_in

    rejected = client.post(trip + "/rounds", data=_round_fields(course_id, tee_id, "practice"))
    assert "Velg OOM, trening eller finale." in rejected.get_data(as_text=True)
