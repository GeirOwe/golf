import json
import os
import tempfile
from datetime import date, timedelta
from pathlib import Path

from sqlalchemy import create_engine

os.environ["FLASK_ENV"] = "production"
os.environ["FLASK_SKIP_DOTENV"] = "1"
os.environ["ORGANIZER_SECRET"] = "verify-secret"
os.environ["FLASK_SECRET_KEY"] = "verify-flask-secret"
_DB_PATH = Path(tempfile.mkdtemp(prefix="golf-trips-")) / "golf.db"
os.environ["DATABASE_URL"] = "sqlite:///" + _DB_PATH.resolve().as_posix()

from app import app, db
from database import CourseTee, GolfCourse, Player, Round, RoundScore, Trip, TripPlayer
from group_session import enter_group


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


def _players(names):
    with app.app_context():
        rows = Player.query.filter(Player.name.in_(names)).all()
    return {player.name: player for player in rows}


def _chrome(body, name):
    assert f"<title>{name}</title>" in body
    assert f'<a class="brand" href="/">{name}</a>' in body
    assert "<p>Golf - et Owen Labs produkt</p>" in body


def test_new_trip_keeps_unchecked_players_and_earlier_rounds(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    lisboa = _open_group(client, "Lisboa")
    algarve = _open_group(client, "Algarve")
    enter_group(client, lisboa)
    for name, handicap in (("Ada", "12.4"), ("Bo", "8"), ("Cia", "3")):
        saved = client.post(
            lisboa + "/players",
            data={"name": name, "handicap": handicap},
        )
        assert saved.status_code == 302

    players = _players(["Ada", "Bo", "Cia"])
    form = client.get(lisboa + "/trips")
    form_body = form.get_data(as_text=True)
    assert form.status_code == 200
    _chrome(form_body, "Lisboa")
    assert form_body.count('name="player_ids"') == 3
    assert form_body.count(" checked") == 3

    rejected = client.post(lisboa + "/trips", data={"name": "   ", "destination_name": "Lisboa"})
    assert "Skriv et navn." in rejected.get_data(as_text=True)
    bad_yr = client.post(
        lisboa + "/trips",
        data={"name": "Høst 2026", "destination_name": "Lisboa", "yr_location_id": "lisboa/1"},
    )
    assert "Ugyldig yr-id." in bad_yr.get_data(as_text=True)
    odd = client.post(
        lisboa + "/trips",
        data={"name": "Merkelig", "destination_name": "Lisboa", "player_ids": "²"},
    )
    assert odd.status_code == 302

    created = client.post(
        lisboa + "/trips",
        data={
            "name": "Høst 2026",
            "destination_name": "Lisboa",
            "yr_location_id": "2-2267057",
            "player_ids": [players["Ada"].id, players["Bo"].id],
        },
    )
    assert created.status_code == 302
    host = created.headers["Location"]
    page = client.get(host)
    body = page.get_data(as_text=True)
    assert page.status_code == 200
    _chrome(body, "Høst 2026")
    assert "Ada" in body
    assert "12.4" in body
    assert "Bo" in body
    assert "8.0" in body
    assert "Fjern Cia" not in body
    assert "Legg til Cia" in body
    assert "2-2267057" in body
    assert "https://www.yr.no/nb/innhold/2-2267057/meteogram.svg" in body
    assert "Ingen golfrunder registrert ennå." in body
    assert 'class="btn btn--primary" href="' + host + '/rounds">Ny runde</a>' in body
    assert 'class="btn btn--ghost" href="/baner">Baner</a>' in body
    assert 'href="/baner/ny"' not in body
    empty_round = client.get(host + "/rounds").get_data(as_text=True)
    assert "Ingen baner registrert ennå." in empty_round
    assert 'href="/baner">Baner</a>' in empty_round
    assert 'href="/baner/ny"' not in empty_round

    with app.app_context():
        cia_membership = TripPlayer.query.filter_by(player_id=players["Cia"].id).one_or_none()
        cia = db.session.get(Player, players["Cia"].id)
    assert cia_membership is None
    assert cia is not None
    assert cia.name == "Cia"

    played = date.today() + timedelta(days=10)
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
        course_id = course.id
        tee_id = tee.id

    round_form = client.get(host + "/rounds").get_data(as_text=True)
    assert 'href="/baner">Baner</a>' in round_form
    assert 'href="/baner/ny"' not in round_form

    saved_round = client.post(
        host + "/rounds",
        data={
            "course_id": course_id,
            "tee_id": tee_id,
            "play_date": played.isoformat(),
            "tee_time": "09:30",
            "pick_up": "Sandvika",
        },
        follow_redirects=True,
    )
    round_body = saved_round.get_data(as_text=True)
    assert "Verify Hills" in round_body
    assert "Blå" in round_body
    assert "09:30" in round_body
    assert "Sandvika" in round_body
    assert "· OOM" in round_body
    assert "10 dager til tee-off" in round_body
    with app.app_context():
        first_round = Round.query.one()
        assert first_round.kind == "oom"
        assert first_round.display_date in round_body
        first_round_id = first_round.id

    edited = client.post(
        f"{host}/rounds/{first_round_id}",
        data={
            "course_id": course_id,
            "tee_id": tee_id,
            "play_date": played.isoformat(),
            "tee_time": "10:00",
            "pick_up": "Sandvika",
        },
        follow_redirects=True,
    )
    assert "10:00" in edited.get_data(as_text=True)
    assert "Sandvika" in edited.get_data(as_text=True)

    ruled = client.post(
        host,
        data={
            "name": "Høst 2026",
            "destination_name": "Lisboa",
            "yr_location_id": "2-2267057",
            "local_rules": "Mulligan på hull 1.",
        },
        follow_redirects=True,
    )
    assert "Mulligan på hull 1." in ruled.get_data(as_text=True)
    assert "Ada" in ruled.get_data(as_text=True)

    second_form = client.get(lisboa + "/trips").get_data(as_text=True)
    assert "Mulligan på hull 1." in second_form
    assert second_form.count(" checked") == 3
    second = client.post(
        lisboa + "/trips",
        data={
            "name": "Høst 2027",
            "destination_name": "Lisboa",
            "yr_location_id": "2-2267057",
            "local_rules": "Mulligan på hull 1.",
            "player_ids": [players["Ada"].id, players["Bo"].id, players["Cia"].id],
        },
    )
    assert second.status_code == 302
    second_body = client.get(second.headers["Location"]).get_data(as_text=True)
    assert "Mulligan på hull 1." in second_body
    _chrome(second_body, "Høst 2027")
    with app.app_context():
        kept = db.session.get(Round, first_round_id)
        assert kept is not None
        assert kept.tee_time == "10:00"
        assert Trip.query.filter_by(name="Høst 2026").one().rounds

    group_body = client.get(lisboa).get_data(as_text=True)
    assert "Høst 2026" in group_body
    assert "Høst 2027" in group_body
    assert group_body.index("Høst 2027") < group_body.index("Høst 2026")
    assert "Ingen turer ennå." not in group_body
    _chrome(group_body, "Lisboa")
    enter_group(client, algarve)
    algarve_body = client.get(algarve).get_data(as_text=True)
    assert "Høst 2026" not in algarve_body
    assert "Høst 2027" not in algarve_body
    assert "Ingen turer ennå." in algarve_body
    assert client.get(f"{algarve}/trips/{host.rsplit('/', 1)[-1]}").status_code == 404

    enter_group(client, lisboa)
    thrown = client.post(
        lisboa + "/trips",
        data={"name": "Slett meg", "destination_name": "Lisboa", "player_ids": [players["Ada"].id]},
    )
    removed = client.post(thrown.headers["Location"] + "/delete", follow_redirects=True)
    removed_body = removed.get_data(as_text=True)
    assert "Slett meg" not in removed_body
    assert "Høst 2026" in removed_body
    with app.app_context():
        assert db.session.get(Round, first_round_id) is not None
        assert Trip.query.filter_by(name="Slett meg").one_or_none() is None


def test_trip_reads_handicap_from_player_list(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    lisboa = _open_group(client, "Lisboa")
    client.post(lisboa + "/players", data={"name": "Ada", "handicap": "12.4"})
    client.post(lisboa + "/players", data={"name": "Bo", "handicap": "8"})
    players = _players(["Ada", "Bo"])
    created = client.post(
        lisboa + "/trips",
        data={
            "name": "Høst 2026",
            "destination_name": "Lisboa",
            "player_ids": [players["Ada"].id, players["Bo"].id],
        },
    )
    trip = created.headers["Location"]
    edited = client.post(
        f"{lisboa}/players/{players['Ada'].id}",
        data={"name": "Ada", "handicap": "18.2"},
        follow_redirects=True,
    )
    assert "18.2" in edited.get_data(as_text=True)
    live = client.get(trip).get_data(as_text=True)
    assert "18.2" in live
    assert "12.4" not in live
    with app.app_context():
        membership = TripPlayer.query.filter_by(player_id=players["Ada"].id).one()
        assert not hasattr(membership, "handicap") or "handicap" not in membership.__table__.columns
        assert membership.player.handicap == 18.2

    client.post(f"{trip}/players/{players['Bo'].id}/delete")
    group_body = client.get(lisboa).get_data(as_text=True)
    assert "Bo" in group_body
    away = client.get(trip).get_data(as_text=True)
    assert "Fjern Bo" not in away
    assert "Legg til Bo" in away
    client.post(
        f"{lisboa}/players/{players['Bo'].id}",
        data={"name": "Bo", "handicap": "9.5"},
    )
    client.post(f"{trip}/players/{players['Bo'].id}")
    back = client.get(trip).get_data(as_text=True)
    assert "Fjern Bo" in back
    assert "9.5" in back
    with app.app_context():
        rejoined = TripPlayer.query.filter_by(player_id=players["Bo"].id).one()
        assert rejoined.player.handicap == 9.5
        assert db.session.get(Player, players["Bo"].id) is not None

    client.post(f"{lisboa}/players/{players['Ada'].id}/delete")
    with app.app_context():
        assert db.session.get(Player, players["Ada"].id) is None
        assert TripPlayer.query.filter_by(player_id=players["Ada"].id).one_or_none() is None
        assert Trip.query.filter_by(name="Høst 2026").one() is not None


def test_leaving_a_trip_removes_that_players_scores(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    lisboa = _open_group(client, "Lisboa")
    for name, handicap in (("Ada", "12.4"), ("Bo", "8")):
        assert client.post(
            lisboa + "/players",
            data={"name": name, "handicap": handicap},
        ).status_code == 302
    players = _players(["Ada", "Bo"])
    trip = client.post(
        lisboa + "/trips",
        data={
            "name": "Høst 2026",
            "destination_name": "Lisboa",
            "player_ids": [players["Ada"].id, players["Bo"].id],
        },
    ).headers["Location"]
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
        course_id = course.id
        tee_id = tee.id
    played = date.today().isoformat()
    assert client.post(
        trip + "/rounds",
        data={
            "course_id": course_id,
            "tee_id": tee_id,
            "play_date": played,
            "tee_time": "09:30",
            "pick_up": "Sandvika",
        },
    ).status_code == 302
    with app.app_context():
        round_id = Round.query.one().id
    client.post(
        f"{trip}/rounds/{round_id}/scores",
        data={
            f"score_{players['Ada'].id}": "36",
            f"score_{players['Bo'].id}": "30",
        },
    )
    left = client.post(f"{trip}/players/{players['Bo'].id}/delete")
    assert left.status_code == 302
    assert "30" not in client.get(trip + "/oom").get_data(as_text=True)
    assert "36" in client.get(trip + "/oom").get_data(as_text=True)
    with app.app_context():
        assert RoundScore.query.filter_by(player_id=players["Bo"].id).count() == 0
        assert RoundScore.query.filter_by(player_id=players["Ada"].id).one().score == 36
        assert db.session.get(Player, players["Bo"].id) is not None
    client.post(f"{trip}/players/{players['Bo'].id}")
    rejoined = client.get(trip + "/oom").get_data(as_text=True)
    assert "30" not in rejoined
    assert "36" in rejoined


def test_new_round_defaults_to_the_mens_tee_when_both_genders_exist(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    group = _open_group(client, "Fjord")
    trip = client.post(
        group + "/trips",
        data={"name": "Høst", "destination_name": "Larvik"},
    ).headers["Location"]
    with app.app_context():
        course = GolfCourse(name="Larvik", facility="Larvik gk")
        db.session.add(course)
        db.session.flush()
        dame = CourseTee(
            course_id=course.id, name="Gul", gender="Dame",
            par=72, course_rating=75.1, slope_rating=134,
        )
        herre = CourseTee(
            course_id=course.id, name="Gul", gender="Herre",
            par=72, course_rating=69.6, slope_rating=131,
        )
        db.session.add_all([dame, herre])
        db.session.commit()
        course_id = course.id
        herre_id = herre.id
        dame_id = dame.id

    page = client.get(trip + "/rounds").get_data(as_text=True)
    assert f'value="{herre_id}" data-course-id="{course_id}" data-gender="Herre" selected>' in page
    assert f'value="{dame_id}" data-course-id="{course_id}" data-gender="Dame">' in page
    assert "Gul (Herre)" in page


def test_round_shows_received_strokes_for_its_tee(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    lisboa = _open_group(client, "Lisboa")
    other = _open_group(client, "Algarve")
    enter_group(client, lisboa)
    for name, handicap in (("Ada", "18.2"), ("Bo", "8")):
        assert client.post(
            lisboa + "/players",
            data={"name": name, "handicap": handicap},
        ).status_code == 302
    players = _players(["Ada", "Bo"])
    trip = client.post(
        lisboa + "/trips",
        data={
            "name": "Høst 2026",
            "destination_name": "Lisboa",
            "player_ids": [players["Ada"].id],
        },
    ).headers["Location"]
    with app.app_context():
        course = GolfCourse(name="Verify Hills", facility="Lisboa")
        db.session.add(course)
        db.session.flush()
        tee = CourseTee(
            course_id=course.id,
            name="Gul",
            gender="Herre",
            par=72,
            course_rating=71.2,
            slope_rating=125,
        )
        db.session.add(tee)
        db.session.commit()
        course_id = course.id
        tee_id = tee.id
    assert client.post(
        trip + "/rounds",
        data={
            "course_id": course_id,
            "tee_id": tee_id,
            "play_date": "2026-10-20",
            "tee_time": "09:30",
            "pick_up": "Sandvika",
        },
    ).status_code == 302
    with app.app_context():
        round_id = Round.query.one().id
        Player.query.filter_by(name="Ada").one().handicap = 5
        db.session.commit()
    trip_page = client.get(trip).get_data(as_text=True)
    strokes_path = f"{trip}/rounds/{round_id}/mottatte-slag"
    assert f'href="{strokes_path}">Slag mottatt</a>' in trip_page
    page = client.get(strokes_path)
    body = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "<h1>Slag mottatt</h1>" in body
    assert "<title>Høst 2026</title>" in body
    assert "Verify Hills · Gul (Herre)" in body
    assert "Par 72, CR 71.2, slope 125" in body
    assert "Ada" in body
    assert "5.0" in body
    assert "18.2" not in body
    assert 'class="num">5' in body
    assert "Bo" not in body
    enter_group(client, other)
    strokes = f"{other}/trips/{trip.rsplit('/', 1)[-1]}/rounds/{round_id}/mottatte-slag"
    assert client.get(strokes).status_code == 404


def test_handicap_column_dropped_and_scores_stay(tmp_path):
    import sqlite3

    from sqlalchemy import inspect
    from werkzeug.security import generate_password_hash

    path = tmp_path / "legacy.db"
    password_hash = generate_password_hash("gruppa")
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE groups (
            id INTEGER PRIMARY KEY,
            name VARCHAR(120) NOT NULL,
            slug VARCHAR(64) NOT NULL UNIQUE,
            token VARCHAR(64) NOT NULL UNIQUE,
            password_hash VARCHAR(512)
        );
        CREATE TABLE players (
            id INTEGER PRIMARY KEY,
            name VARCHAR(80) NOT NULL,
            handicap FLOAT NOT NULL,
            group_id INTEGER NOT NULL
        );
        CREATE TABLE trips (
            id INTEGER PRIMARY KEY,
            group_id INTEGER NOT NULL,
            name VARCHAR(120) NOT NULL,
            destination_name VARCHAR(120) NOT NULL,
            yr_location_id VARCHAR(40),
            local_rules TEXT NOT NULL DEFAULT '',
            created_at DATETIME
        );
        CREATE TABLE trip_players (
            id INTEGER PRIMARY KEY,
            trip_id INTEGER NOT NULL,
            player_id INTEGER NOT NULL,
            handicap FLOAT NOT NULL,
            finale_bonus INTEGER
        );
        CREATE TABLE golf_courses (
            id INTEGER PRIMARY KEY,
            name VARCHAR(100) NOT NULL,
            facility VARCHAR(120) NOT NULL,
            hole_count INTEGER,
            created_at DATETIME
        );
        CREATE TABLE course_tees (
            id INTEGER PRIMARY KEY,
            course_id INTEGER NOT NULL,
            name VARCHAR(50) NOT NULL,
            gender VARCHAR(10) NOT NULL,
            par INTEGER NOT NULL,
            course_rating FLOAT NOT NULL,
            slope_rating INTEGER NOT NULL,
            created_at DATETIME
        );
        CREATE TABLE rounds (
            id INTEGER PRIMARY KEY,
            trip_id INTEGER NOT NULL,
            course_id INTEGER NOT NULL,
            tee_id INTEGER NOT NULL,
            play_date DATE NOT NULL,
            tee_time VARCHAR(5) NOT NULL,
            pick_up VARCHAR(12),
            kind VARCHAR(10) NOT NULL,
            created_at DATETIME
        );
        CREATE TABLE round_scores (
            id INTEGER PRIMARY KEY,
            round_id INTEGER NOT NULL,
            player_id INTEGER NOT NULL,
            score INTEGER,
            created_at DATETIME
        );
        INSERT INTO players (id, name, handicap, group_id)
        VALUES (1, 'Ada', 12.4, 1);
        INSERT INTO trips (id, group_id, name, destination_name, local_rules)
        VALUES (1, 1, 'Høst', 'Lisboa', '');
        INSERT INTO trip_players (id, trip_id, player_id, handicap)
        VALUES (1, 1, 1, 99.0);
        INSERT INTO golf_courses (id, name, facility) VALUES (1, 'Hills', 'Lisboa');
        INSERT INTO course_tees (
            id, course_id, name, gender, par, course_rating, slope_rating
        ) VALUES (1, 1, 'Gul', 'Herre', 72, 71.2, 125);
        INSERT INTO rounds (
            id, trip_id, course_id, tee_id, play_date, tee_time, kind
        ) VALUES (1, 1, 1, 1, '2026-10-01', '09:00', 'oom');
        INSERT INTO round_scores (id, round_id, player_id, score)
        VALUES (1, 1, 1, 36);
        """
    )
    connection.execute(
        "INSERT INTO groups (id, name, slug, token, password_hash) VALUES (?,?,?,?,?)",
        (1, "Lisboa", "lisboa", "tok", password_hash),
    )
    connection.commit()
    connection.close()
    _use_database(path)
    client = app.test_client()
    enter_group(client, "/g/lisboa")
    page = client.get("/g/lisboa/trips/1").get_data(as_text=True)
    assert "12.4" in page
    assert "99.0" not in page
    with app.app_context():
        cols = {
            column["name"]
            for column in inspect(db.session.get_bind()).get_columns("trip_players")
        }
        assert "handicap" not in cols
        assert RoundScore.query.filter_by(player_id=1).one().score == 36


def test_trip_flight_setup_generates_and_regenerates(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    lisboa = _open_group(client, "Lisboa")
    names = [
        ("Ada", "12.4"), ("Bo", "8"), ("Cia", "3"), ("Dag", "5"),
        ("Eve", "10"), ("Finn", "14"), ("Guro", "7"), ("Heidi", "9"),
    ]
    for name, handicap in names:
        assert client.post(
            lisboa + "/players",
            data={"name": name, "handicap": handicap},
        ).status_code == 302
    players = _players([name for name, _ in names])
    trip = client.post(
        lisboa + "/trips",
        data={
            "name": "Høst 2026",
            "destination_name": "Lisboa",
            "player_ids": [player.id for player in players.values()],
        },
    ).headers["Location"]
    flights = trip + "/flights"
    blank = client.get(flights)
    assert blank.status_code == 200
    assert "Flight-oppsett" in blank.get_data(as_text=True)
    created = client.post(
        flights,
        data={"days": "4", "flight_size": "4", "action": "generate"},
        follow_redirects=True,
    )
    body = created.get_data(as_text=True)
    assert created.status_code == 200
    assert "Møtematrise" in body
    assert "par møtes aldri" in body
    assert "1. Cia" in body
    again = client.post(
        flights,
        data={
            "days": "4",
            "flight_size": "4",
            "action": "regenerate",
            "locks_submitted": "1",
            "lock_0": "1",
        },
        follow_redirects=True,
    )
    assert again.status_code == 200
    assert "låst" in again.get_data(as_text=True)
    with app.app_context():
        stored = Trip.query.filter_by(name="Høst 2026").one()
        assert stored.flight_plan is not None


def _flight_trip_with_plan(client, path, names):
    for name, handicap in names:
        assert client.post(
            path + "/players",
            data={"name": name, "handicap": handicap},
        ).status_code == 302
    players = _players([name for name, _ in names])
    trip = client.post(
        path + "/trips",
        data={
            "name": "Høst 2026",
            "destination_name": "Lisboa",
            "player_ids": [player.id for player in players.values()],
        },
    ).headers["Location"]
    flights = trip + "/flights"
    created = client.post(
        flights,
        data={"days": "2", "flight_size": "4", "action": "generate"},
        follow_redirects=True,
    )
    assert created.status_code == 200
    assert "Møtematrise" in created.get_data(as_text=True)
    return trip, flights, players


def test_flights_survive_player_leaving_trip(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    path = _open_group(client, "Lisboa")
    trip, flights, players = _flight_trip_with_plan(
        client,
        path,
        (("Ada", "12.4"), ("Bo", "8"), ("Cia", "3"), ("Dag", "5")),
    )
    assert client.post(f"{trip}/players/{players['Dag'].id}/delete").status_code == 302
    page = client.get(flights)
    body = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "endret seg" in body.lower() or "utdatert" in body.lower() or "på nytt" in body
    assert "Møtematrise" not in body
    rebuilt = client.post(
        flights,
        data={"days": "2", "flight_size": "3", "action": "generate"},
        follow_redirects=True,
    )
    assert rebuilt.status_code == 200
    assert "Møtematrise" in rebuilt.get_data(as_text=True)


def test_flights_survive_player_deleted_from_group(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    path = _open_group(client, "Lisboa")
    trip, flights, players = _flight_trip_with_plan(
        client,
        path,
        (("Ada", "12.4"), ("Bo", "8"), ("Cia", "3"), ("Dag", "5")),
    )
    assert client.post(f"{path}/players/{players['Bo'].id}/delete").status_code == 302
    page = client.get(flights)
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "Bo" not in body or "endret" in body.lower() or "på nytt" in body
    assert page.status_code != 500


def test_flights_mark_stale_when_player_joins(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    path = _open_group(client, "Lisboa")
    trip, flights, players = _flight_trip_with_plan(
        client,
        path,
        (("Ada", "12.4"), ("Bo", "8"), ("Cia", "3"), ("Dag", "5")),
    )
    assert client.post(path + "/players", data={"name": "Eve", "handicap": "10"}).status_code == 302
    eve = _players(["Eve"])["Eve"]
    assert client.post(f"{trip}/players/{eve.id}").status_code == 302
    page = client.get(flights)
    body = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "Eve" in body
    assert "endret seg" in body.lower() or "utdatert" in body.lower() or "på nytt" in body
    assert "Møtematrise" not in body


def test_flights_can_unlock_all_days(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    path = _open_group(client, "Lisboa")
    trip, flights, players = _flight_trip_with_plan(
        client,
        path,
        (("Ada", "12.4"), ("Bo", "8"), ("Cia", "3"), ("Dag", "5")),
    )
    locked = client.post(
        flights,
        data={
            "days": "2",
            "flight_size": "4",
            "action": "generate",
            "locks_submitted": "1",
            "lock_0": "1",
            "lock_1": "1",
        },
        follow_redirects=True,
    )
    locked_body = locked.get_data(as_text=True)
    assert locked.status_code == 200
    assert locked_body.count("låst") >= 2
    unlocked = client.post(
        flights,
        data={
            "days": "2",
            "flight_size": "4",
            "action": "generate",
            "locks_submitted": "1",
        },
        follow_redirects=True,
    )
    unlocked_body = unlocked.get_data(as_text=True)
    assert unlocked.status_code == 200
    assert "låst" not in unlocked_body
    with app.app_context():
        plan = json.loads(Trip.query.filter_by(name="Høst 2026").one().flight_plan)
        assert plan["locked"] == [False, False]


def test_flights_stale_roster_with_locks_can_regenerate(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    path = _open_group(client, "Lisboa")
    trip, flights, players = _flight_trip_with_plan(
        client,
        path,
        (("Ada", "12.4"), ("Bo", "8"), ("Cia", "3"), ("Dag", "5")),
    )
    client.post(
        flights,
        data={
            "days": "2",
            "flight_size": "4",
            "action": "generate",
            "locks_submitted": "1",
            "lock_0": "1",
            "lock_1": "1",
        },
        follow_redirects=True,
    )
    client.post(f"{trip}/players/{players['Dag'].id}/delete")
    rebuilt = client.post(
        flights,
        data={
            "days": "2",
            "flight_size": "3",
            "action": "generate",
            "locks_submitted": "1",
            "lock_0": "1",
        },
        follow_redirects=True,
    )
    assert rebuilt.status_code == 200
    body = rebuilt.get_data(as_text=True)
    assert "Møtematrise" in body
    assert "Dag" not in body or "1. Cia" in body
