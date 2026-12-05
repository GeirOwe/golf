import os
import tempfile
from pathlib import Path

from sqlalchemy import create_engine

os.environ["FLASK_ENV"] = "production"
os.environ["FLASK_SKIP_DOTENV"] = "1"
os.environ["ORGANIZER_SECRET"] = "verify-secret"
os.environ["FLASK_SECRET_KEY"] = "verify-flask-secret"
_DB_PATH = Path(tempfile.mkdtemp(prefix="golf-shell-")) / "golf.db"
os.environ["DATABASE_URL"] = "sqlite:///" + _DB_PATH.resolve().as_posix()

from app import app, db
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


def test_token_lookup_hides_the_other_group(tmp_path):
    client = _client(tmp_path)
    opened = client.post("/start", data={"secret": "verify-secret"})
    assert opened.status_code == 200
    assert "Fjord" not in opened.get_data(as_text=True)

    first = client.post("/start/groups", data={"name": "Fjord", "password": "gruppa"})
    second = client.post("/start/groups", data={"name": "Algarve", "password": "gruppa"})
    assert first.status_code == 302
    assert first.headers["Location"] == "/g/fjord"
    assert second.headers["Location"] == "/g/algarve"

    enter_group(client, first.headers["Location"])
    fjord = client.get(first.headers["Location"])
    enter_group(client, second.headers["Location"])
    algarve = client.get(second.headers["Location"])
    fjord_body = fjord.get_data(as_text=True)
    algarve_body = algarve.get_data(as_text=True)
    assert fjord.status_code == 200
    assert "<title>Fjord</title>" in fjord_body
    assert '<a class="brand" href="/">Fjord</a>' in fjord_body
    assert "<p>Golf - et Owen Labs produkt</p>" in fjord_body
    assert "Algarve" not in fjord_body
    assert "Ingen turer ennå." in fjord_body
    assert 'href="/g/fjord/players">Ny spiller</a>' in fjord_body
    assert 'href="/baner">Baner</a>' in fjord_body
    assert 'href="/baner/ny"' not in fjord_body
    assert fjord_body.index("Ny spiller") < fjord_body.index(">Baner</a>")
    assert "Lisboa Høst" not in fjord_body
    assert algarve.status_code == 200
    assert "<title>Algarve</title>" in algarve_body
    assert '<a class="brand" href="/">Algarve</a>' in algarve_body
    assert "Fjord" not in algarve_body
    assert "Lisboa Høst" not in algarve_body

    missing = client.get("/g/not-a-real-token")
    missing_body = missing.get_data(as_text=True)
    assert missing.status_code == 404
    assert "Fjord" not in missing_body
    assert "Algarve" not in missing_body


def test_wrong_secret_hides_group_names(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    client.post("/start/groups", data={"name": "Fjord", "password": "gruppa"})

    other = app.test_client()
    missed = other.post("/start", data={"secret": "wrong-secret"})
    missed_body = missed.get_data(as_text=True)
    assert missed.status_code == 200
    assert "Fjord" not in missed_body
    assert "Lisboa Høst" not in missed_body
    assert '<a class="brand" href="/">Fore</a>' in missed_body
    assert "Feil kode." in missed_body

    kept = client.get("/start")
    assert "Fjord" in kept.get_data(as_text=True)

    blocked = other.post("/start/groups", data={"name": "Algarve", "password": "gruppa"})
    assert "Algarve" not in blocked.get_data(as_text=True)
    assert "Algarve" not in client.get("/start").get_data(as_text=True)


def test_home_is_the_login_form(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    client.post("/start/groups", data={"name": "Fjord", "password": "gruppa"})
    home = client.get("/")
    body = home.get_data(as_text=True)
    assert home.status_code == 200
    assert "Innlogging" in body
    assert "Lenken til gruppen" not in body
    assert "Out of bounds" not in body
    assert "<title>Innlogging</title>" in body
    assert "Fjord" not in body
    assert "Lisboa Høst" not in body


def test_rename_keeps_the_link_and_the_other_group(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    created = client.post("/start/groups", data={"name": "Fjord", "password": "gruppa"})
    path = created.headers["Location"]
    enter_group(client, path)
    algarve = client.post(
        "/start/groups", data={"name": "Algarve", "password": "gruppa"}
    ).headers["Location"]

    form = client.get(path + "/navn")
    form_body = form.get_data(as_text=True)
    assert form.status_code == 200
    assert "<h1>Endre navn</h1>" in form_body
    assert 'value="Fjord"' in form_body

    blank = client.post(path + "/navn", data={"name": "   "})
    assert "Skriv et gruppenavn." in blank.get_data(as_text=True)
    assert "<title>Fjord</title>" in client.get(path).get_data(as_text=True)

    renamed = client.post(path + "/navn", data={"name": "  Kyst  "})
    assert renamed.status_code == 302
    assert renamed.headers["Location"] == "/g/kyst"
    old = client.get(path)
    assert old.status_code == 302
    assert old.headers["Location"] == "/g/kyst"
    followed = client.get(path, follow_redirects=True)
    assert "<title>Kyst</title>" in followed.get_data(as_text=True)
    assert "<h1>Endre navn</h1>" in client.get(path + "/navn").get_data(as_text=True)
    body = client.get("/g/kyst").get_data(as_text=True)
    assert "<title>Kyst</title>" in body
    assert '<a class="brand" href="/">Kyst</a>' in body
    assert "Fjord" not in body
    start = client.get("/start").get_data(as_text=True)
    assert "Kyst" in start
    assert "Fjord" not in start
    enter_group(client, algarve)
    assert "Kyst" not in client.get(algarve).get_data(as_text=True)
    assert client.get("/g/not-a-real-token/navn").status_code == 404
    with app.app_context():
        from database import Group
        token = Group.query.filter_by(name="Kyst").one().token
    kept = client.get("/g/" + token)
    assert kept.status_code == 302
    assert kept.headers["Location"].startswith("/?gruppe=kyst")
    assert "<title>Kyst</title>" not in kept.get_data(as_text=True)


def test_group_create_retries_when_the_slug_insert_collides(tmp_path, monkeypatch):
    from sqlalchemy.exc import IntegrityError

    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    original = db.session.commit
    state = {"hits": 0}

    def commit():
        state["hits"] += 1
        if state["hits"] == 1:
            raise IntegrityError("INSERT", {}, Exception("slug"))
        return original()

    monkeypatch.setattr(db.session, "commit", commit)
    created = client.post("/start/groups", data={"name": "Fjord", "password": "gruppa"})
    assert created.status_code == 302
    assert created.headers["Location"] == "/g/fjord"
    assert state["hits"] == 2
    enter_group(client, "/g/fjord")
    assert "<title>Fjord</title>" in client.get("/g/fjord").get_data(as_text=True)


def test_secure_cookie_follows_the_database_not_flask_env():
    from app import _session_cookie_secure

    assert app.config["SESSION_COOKIE_SECURE"] is False
    assert _session_cookie_secure("postgresql://db.example/golf") is True
    assert _session_cookie_secure("postgres://db.example/golf") is True
    assert _session_cookie_secure("sqlite:///golf.db") is False


def test_missing_password_hash_column_is_added(tmp_path):
    from sqlalchemy import inspect, text

    client = _client(tmp_path)
    client.get("/start")
    with app.app_context():
        bind = db.session.get_bind()
        columns = {column["name"] for column in inspect(bind).get_columns("groups")}
        tables = set(inspect(bind).get_table_names())
    assert "password_hash" in columns
    assert "login_attempts" in tables
    with app.app_context():
        db.session.execute(text("ALTER TABLE groups DROP COLUMN password_hash"))
        db.session.commit()
        app._schema_ready = False
    assert client.get("/start").status_code == 200
    with app.app_context():
        columns = {
            column["name"]
            for column in inspect(db.session.get_bind()).get_columns("groups")
        }
    assert "password_hash" in columns


def test_missing_finale_bonus_column_is_added(tmp_path):
    from sqlalchemy import inspect, text

    client = _client(tmp_path)
    client.get("/start")
    with app.app_context():
        db.session.execute(text("ALTER TABLE trip_players DROP COLUMN finale_bonus"))
        db.session.commit()
        app._schema_ready = False
    assert client.get("/start").status_code == 200
    with app.app_context():
        columns = {
            column["name"]
            for column in inspect(db.session.get_bind()).get_columns("trip_players")
        }
    assert "finale_bonus" in columns


def test_long_group_name_is_rejected(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    rejected = client.post(
        "/start/groups", data={"name": "A" * 121, "password": "gruppa"}
    )
    assert rejected.status_code == 200
    assert "Navnet er for langt." in rejected.get_data(as_text=True)
    assert "A" * 121 not in client.get("/start").get_data(as_text=True)


def test_strokes_stay_inside_the_group(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    path = client.post(
        "/start/groups", data={"name": "Fjord", "password": "gruppa"}
    ).headers["Location"]
    other = client.post(
        "/start/groups", data={"name": "Algarve", "password": "gruppa"}
    ).headers["Location"]
    enter_group(client, path)
    client.post(path + "/players", data={"name": "Ada", "handicap": "12.4"})
    enter_group(client, other)
    client.post(other + "/players", data={"name": "Bo", "handicap": "8"})
    with app.app_context():
        from database import CourseTee, GolfCourse
        course = GolfCourse(name="Verify Hills", facility="Lisboa")
        course.tees.append(CourseTee(
            name="Blå", gender="Herre", par=72, course_rating=71.2, slope_rating=125,
        ))
        db.session.add(course)
        db.session.commit()
        course_id = course.id
        tee_id = course.tees[0].id
    query = f"?course_id={course_id}&tee_id={tee_id}"
    public = client.get("/baner/mottatte-slag" + query).get_data(as_text=True)
    assert "Ada" not in public
    assert "Bo" not in public
    assert "Åpne gruppen for å se spillerne." in public
    enter_group(client, path)
    own = client.get(path + "/mottatte-slag" + query).get_data(as_text=True)
    assert "Ada" in own
    assert "13" in own
    assert "Bo" not in own


def test_removed_routes_are_gone(tmp_path):
    client = _client(tmp_path)
    for path in ("/players", "/ai-story", "/flights", "/finale", "/admin"):
        assert client.get(path).status_code == 404


def _group_id(name):
    from database import Group

    with app.app_context():
        return Group.query.filter_by(name=name).one().id


def test_organizer_deletes_the_group_and_keeps_the_course(tmp_path):
    from datetime import date

    from database import CourseTee, GolfCourse, Group, GroupAlias, Player, Round, RoundScore, Trip

    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    created = client.post("/start/groups", data={"name": "Fjord", "password": "gruppa"})
    assert created.status_code == 302
    path = created.headers["Location"]
    kept = client.post("/start/groups", data={"name": "Algarve", "password": "gruppa"})
    assert kept.status_code == 302
    enter_group(client, path)
    added = client.post(path + "/players", data={"name": "Ada", "handicap": "12.4"})
    assert added.status_code == 302
    with app.app_context():
        player_id = Player.query.filter_by(name="Ada").one().id
    trip = client.post(
        path + "/trips",
        data={
            "name": "Høsttur",
            "destination_name": "Larvik",
            "player_ids": [player_id],
        },
    )
    assert trip.status_code == 302
    trip_path = trip.headers["Location"]
    with app.app_context():
        course = GolfCourse(name="Verify Hills", facility="Lisboa")
        course.tees.append(CourseTee(
            name="Blå",
            gender="Herre",
            par=72,
            course_rating=71.2,
            slope_rating=125,
        ))
        db.session.add(course)
        db.session.commit()
        course_id = course.id
        tee_id = course.tees[0].id
    saved = client.post(
        trip_path + "/rounds",
        data={
            "course_id": course_id,
            "tee_id": tee_id,
            "play_date": date.today().isoformat(),
            "tee_time": "09:30",
        },
    )
    assert saved.status_code == 302
    with app.app_context():
        round_id = Round.query.one().id
    scored = client.post(
        f"{trip_path}/rounds/{round_id}/scores",
        data={f"score_{player_id}": "36"},
    )
    assert scored.status_code == 302
    renamed = client.post(path + "/navn", data={"name": "Kyst"})
    assert renamed.status_code == 302
    assert renamed.headers["Location"] == "/g/kyst"
    group_id = _group_id("Kyst")
    from sqlalchemy import event

    def _enforce_foreign_keys(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    with app.app_context():
        engine = db.session.get_bind()
        event.listen(engine, "connect", _enforce_foreign_keys)
        db.session.remove()
        engine.dispose()
    start = client.get("/start")
    assert "Slett gruppe" in start.get_data(as_text=True)
    deleted = client.post(f"/start/groups/{group_id}/delete", data={"name": "Kyst"})
    assert deleted.status_code == 302
    assert deleted.headers["Location"] == "/start"
    page = client.get(deleted.headers["Location"])
    body = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "Kyst" not in body
    assert "Fjord" not in body
    assert "Algarve" in body
    assert client.get("/g/kyst").status_code == 404
    assert client.get("/g/fjord").status_code == 404
    courses = client.get("/baner")
    assert courses.status_code == 200
    assert "Verify Hills" in courses.get_data(as_text=True)
    assert "1 tee" in courses.get_data(as_text=True)
    with app.app_context():
        assert Player.query.count() == 0
        assert Trip.query.count() == 0
        assert Round.query.count() == 0
        assert RoundScore.query.count() == 0
        assert GroupAlias.query.count() == 0
        assert Group.query.filter_by(name="Kyst").count() == 0
        assert Group.query.filter_by(name="Algarve").count() == 1
        assert GolfCourse.query.filter_by(name="Verify Hills").count() == 1
        assert CourseTee.query.count() == 1


def test_wrong_delete_name_keeps_the_group(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    created = client.post("/start/groups", data={"name": "Fjord", "password": "gruppa"})
    assert created.status_code == 302
    rejected = client.post(
        f"/start/groups/{_group_id('Fjord')}/delete",
        data={"name": "fjord"},
    )
    assert rejected.status_code == 200
    body = rejected.get_data(as_text=True)
    assert "Skriv gruppenavnet." in body
    assert "Fjord" in body
    assert "Slett gruppe" in body
    assert client.get("/g/fjord").status_code == 302


def test_a_visitor_cannot_delete_a_group(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    client.post("/start/groups", data={"name": "Fjord", "password": "gruppa"})
    visitor = app.test_client()
    denied = visitor.post(
        f"/start/groups/{_group_id('Fjord')}/delete",
        data={"name": "Fjord"},
    )
    assert denied.status_code == 200
    body = denied.get_data(as_text=True)
    assert "Kode" in body
    assert "Fjord" not in body
    assert "Slett gruppe" not in body
    kept = client.get("/start")
    assert kept.status_code == 200
    assert "Fjord" in kept.get_data(as_text=True)


def test_delete_without_csrf_keeps_the_group(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    client.post("/start/groups", data={"name": "Fjord", "password": "gruppa"})
    posted = client.post(
        f"/start/groups/{_group_id('Fjord')}/delete",
        data={"name": "Fjord"},
        csrf=False,
    )
    assert posted.status_code == 400
    kept = client.get("/start")
    assert kept.status_code == 200
    assert "Fjord" in kept.get_data(as_text=True)


def test_delete_of_a_missing_group_is_not_found(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    missing = client.post("/start/groups/999999/delete", data={"name": "Fjord"})
    assert missing.status_code == 404
