import os
import tempfile
from pathlib import Path

from sqlalchemy import create_engine

os.environ["FLASK_ENV"] = "production"
os.environ["FLASK_SKIP_DOTENV"] = "1"
os.environ["ORGANIZER_SECRET"] = "verify-secret"
os.environ["FLASK_SECRET_KEY"] = "verify-flask-secret"
_DB_PATH = Path(tempfile.mkdtemp(prefix="golf-auth-")) / "golf.db"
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


def test_slug_without_a_session_stays_on_the_login_page(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    client.post("/start/groups", data={"name": "Fjord", "password": "hemmelig"})
    client.post("/start/groups", data={"name": "Algarve", "password": "annen"})
    assert client.post(
        "/inn", data={"group": "Fjord", "password": "hemmelig"}
    ).status_code == 302
    client.post("/g/fjord/players", data={"name": "Ada", "handicap": "12.4"})

    fresh = app.test_client()
    denied = fresh.get("/g/algarve")
    assert denied.status_code == 302
    assert denied.headers["Location"].startswith("/?gruppe=algarve")
    denied_body = denied.get_data(as_text=True)
    assert "Fjord" not in denied_body
    assert "Ada" not in denied_body
    login = fresh.get(denied.headers["Location"])
    login_body = login.get_data(as_text=True)
    assert login.status_code == 200
    assert "<title>Innlogging</title>" in login_body
    assert "Lenken til gruppen" not in login_body
    assert 'value="algarve"' in login_body
    assert "Fjord" not in login_body
    assert "Ada" not in login_body
    assert "Algarve" not in login_body


def test_right_password_opens_only_that_group(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    client.post("/start/groups", data={"name": "Fjord", "password": "hemmelig"})
    client.post("/start/groups", data={"name": "Algarve", "password": "annen"})
    opened = client.post("/inn", data={"group": "Fjord", "password": "hemmelig"})
    assert opened.status_code == 302
    assert opened.headers["Location"] == "/g/fjord"
    assert client.post(
        "/g/fjord/players", data={"name": "Ada", "handicap": "12.4"}
    ).status_code == 302
    created = client.post(
        "/g/fjord/trips",
        data={"name": "Høsttur", "destination_name": "Larvik"},
    )
    assert created.status_code == 302
    page = client.get("/g/fjord")
    assert page.status_code == 200
    assert "Ada" in page.get_data(as_text=True)
    assert "Høsttur" in page.get_data(as_text=True)

    other = client.get("/g/algarve")
    assert other.status_code == 302
    body = other.get_data(as_text=True)
    assert "Ada" not in body
    assert "Høsttur" not in body
    assert "Fjord" not in body

    switched = client.post("/inn", data={"group": "algarve", "password": "annen"})
    assert switched.status_code == 302
    assert switched.headers["Location"] == "/g/algarve"
    assert client.get("/g/algarve").status_code == 200
    closed = client.get("/g/fjord")
    assert closed.status_code == 302
    assert "Ada" not in closed.get_data(as_text=True)
    assert "Høsttur" not in closed.get_data(as_text=True)


def test_wrong_password_leaves_the_slug_closed(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    client.post("/start/groups", data={"name": "Fjord", "password": "hemmelig"})
    client.post("/start/groups", data={"name": "Algarve", "password": "annen"})
    client.post("/start/groups", data={"name": "Uten", "password": "gruppa"})
    with app.app_context():
        from database import Group

        group = Group.query.filter_by(slug="uten").one()
        group.password_hash = None
        db.session.commit()
    bad = client.post("/inn", data={"group": "fjord", "password": "feil"})
    assert bad.status_code == 200
    bad_body = bad.get_data(as_text=True)
    assert "Feil gruppenavn eller passord." in bad_body
    assert 'value="fjord"' in bad_body
    assert "Algarve" not in bad_body
    assert "Fjord" not in bad_body
    assert client.get("/g/fjord").status_code == 302

    unknown = client.post("/inn", data={"group": "finnes-ikke", "password": "feil"})
    assert unknown.status_code == 200
    unknown_body = unknown.get_data(as_text=True)
    assert "Feil gruppenavn eller passord." in unknown_body
    assert "Algarve" not in unknown_body
    assert "Fjord" not in unknown_body
    assert 'value="finnes-ikke"' in unknown_body

    open_group = client.post("/inn", data={"group": "Uten", "password": "hemmelig"})
    assert open_group.status_code == 200
    assert "Feil gruppenavn eller passord." in open_group.get_data(as_text=True)
    assert client.get("/g/uten").status_code == 302


def test_token_opens_the_group_until_a_password_is_set(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    created = client.post("/start/groups", data={"name": "Fjord", "password": "gruppa"})
    assert created.status_code == 302
    assert created.headers["Location"] == "/g/fjord"
    with app.app_context():
        from database import Group

        group = Group.query.filter_by(slug="fjord").one()
        token = group.token
        group.password_hash = None
        db.session.commit()
    assert client.get("/g/fjord").status_code == 302

    start = client.get("/start").get_data(as_text=True)
    assert "/g/" + token not in start
    opened = client.get("/g/" + token)
    assert opened.status_code == 200
    assert "<title>Fjord</title>" in opened.get_data(as_text=True)
    assert client.get("/g/fjord").status_code == 200

    saved = client.post("/g/fjord/passord", data={"password": "hemmelig"})
    assert saved.status_code == 302
    assert saved.headers["Location"] == "/g/fjord"
    later = client.get("/start").get_data(as_text=True)
    assert "Passord satt" in later
    assert "/g/" + token not in later
    assert client.get("/g/fjord").status_code == 200

    fresh = app.test_client()
    denied = fresh.get("/g/" + token)
    assert denied.status_code == 302
    assert "<title>Fjord</title>" not in denied.get_data(as_text=True)


def test_missing_password_does_not_save_the_group(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    rejected = client.post("/start/groups", data={"name": "Fjord"})
    assert rejected.status_code == 200
    assert "Skriv et passord." in rejected.get_data(as_text=True)
    assert client.get("/g/fjord").status_code == 404
    assert "Fjord" not in client.get("/start").get_data(as_text=True)


def test_start_does_not_show_the_group_token(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    created = client.post(
        "/start/groups", data={"name": "Fjord", "password": "gruppa"}
    )
    assert created.status_code == 302
    assert created.headers["Location"] == "/g/fjord"
    with app.app_context():
        from database import Group

        token = Group.query.filter_by(slug="fjord").one().token
    body = client.get("/start").get_data(as_text=True)
    assert "/g/" + token not in body
    assert token not in body


def test_group_page_offers_to_change_the_password(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    client.post("/start/groups", data={"name": "Fjord", "password": "gruppa"})
    enter_group(client, "/g/fjord")
    page = client.get("/g/fjord")
    assert page.status_code == 200
    assert "Bytt passord" in page.get_data(as_text=True)


def test_short_password_does_not_save_the_group(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    rejected = client.post("/start/groups", data={"name": "Fjord", "password": "ab"})
    assert rejected.status_code == 200
    assert "Skriv et passord." in rejected.get_data(as_text=True)
    assert client.get("/g/fjord").status_code == 404
    assert "Fjord" not in client.get("/start").get_data(as_text=True)


def test_old_alias_needs_a_session(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    created = client.post("/start/groups", data={"name": "Fjord", "password": "gruppa"})
    path = created.headers["Location"]
    enter_group(client, path)
    renamed = client.post(path + "/navn", data={"name": "Kyst"})
    assert renamed.status_code == 302
    assert renamed.headers["Location"] == "/g/kyst"

    fresh = app.test_client()
    denied = fresh.get(path)
    assert denied.status_code == 302
    assert denied.headers["Location"].startswith("/?gruppe=kyst")
    denied_body = denied.get_data(as_text=True)
    assert "<title>Kyst</title>" not in denied_body
    assert "Kyst" not in denied_body


def test_group_write_without_a_session_redirects(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    client.post("/start/groups", data={"name": "Fjord", "password": "gruppa"})
    fresh = app.test_client()
    posted = fresh.post(
        "/g/fjord/players",
        data={"name": "Ada", "handicap": "12.4"},
        csrf=False,
    )
    assert posted.status_code == 302
    assert "Ada" not in posted.get_data(as_text=True)
    assert fresh.get("/g/fjord").status_code == 302


def test_post_without_csrf_is_rejected(tmp_path):
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    client.post("/start/groups", data={"name": "Fjord", "password": "gruppa"})
    enter_group(client, "/g/fjord")
    posted = client.post(
        "/g/fjord/players",
        data={"name": "Ada", "handicap": "12.4"},
        csrf=False,
    )
    assert posted.status_code == 400
    body = posted.get_data(as_text=True)
    assert "Skjemaet er utløpt. Last siden på nytt." in body
    assert "Ada" not in body
    assert "Fjord" not in body


def test_repeated_login_and_start_tries_are_rejected(tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "RATE_LIMIT_LOGIN", 5)
    monkeypatch.setitem(app.config, "RATE_LIMIT_START", 5)
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    client.post("/start/groups", data={"name": "Fjord", "password": "hemmelig"})
    for _ in range(5):
        bad = client.post("/inn", data={"group": "fjord", "password": "feil"})
        assert bad.status_code == 200
    blocked = client.post("/inn", data={"group": "fjord", "password": "feil"})
    assert blocked.status_code == 429
    blocked_body = blocked.get_data(as_text=True)
    assert "For mange forsøk. Vent og prøv igjen." in blocked_body
    assert "Fjord" not in blocked_body
    correct = client.post("/inn", data={"group": "fjord", "password": "hemmelig"})
    assert correct.status_code == 429
    assert client.get("/g/fjord").status_code != 200

    other = app.test_client()
    for _ in range(5):
        missed = other.post("/start", data={"secret": "feil"})
        assert missed.status_code == 200
        assert "Fjord" not in missed.get_data(as_text=True)
    sixth = other.post("/start", data={"secret": "feil"})
    assert sixth.status_code == 429
    sixth_body = sixth.get_data(as_text=True)
    assert "For mange forsøk. Vent og prøv igjen." in sixth_body
    assert "Fjord" not in sixth_body
    still = other.post("/start", data={"secret": "verify-secret"})
    assert still.status_code == 429
    assert "Fjord" not in still.get_data(as_text=True)


def test_login_limit_follows_the_client_and_the_last_forwarded_address(tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "RATE_LIMIT_LOGIN", 5)
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    client.post("/start/groups", data={"name": "Fjord", "password": "hemmelig"})
    locked = {"X-Forwarded-For": "203.0.113.5"}
    for _ in range(5):
        bad = client.post(
            "/inn",
            data={"group": "Fjord", "password": "feil"},
            headers=locked,
        )
        assert bad.status_code == 200
    blocked = client.post(
        "/inn",
        data={"group": "Fjord", "password": "feil"},
        headers=locked,
    )
    assert blocked.status_code == 429
    assert "For mange forsøk. Vent og prøv igjen." in blocked.get_data(as_text=True)

    other = client.post(
        "/inn",
        data={"group": "Fjord", "password": "feil"},
        headers={"X-Forwarded-For": "203.0.113.9"},
    )
    assert other.status_code == 200
    assert "Feil gruppenavn eller passord." in other.get_data(as_text=True)

    shared = client.post(
        "/inn",
        data={"group": "Fjord", "password": "feil"},
        headers={"X-Forwarded-For": "198.51.100.1, 203.0.113.5"},
    )
    assert shared.status_code == 429
    assert "For mange forsøk. Vent og prøv igjen." in shared.get_data(as_text=True)


def test_start_limit_follows_the_client_address(tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "RATE_LIMIT_START", 5)
    client = _client(tmp_path)
    opened = client.post(
        "/start",
        data={"secret": "verify-secret"},
        headers={"X-Forwarded-For": "203.0.113.9"},
    )
    assert opened.status_code == 200
    created = client.post(
        "/start/groups",
        data={"name": "Fjord", "password": "hemmelig"},
        headers={"X-Forwarded-For": "203.0.113.9"},
    )
    assert created.status_code == 302
    locked = {"X-Forwarded-For": "203.0.113.5"}
    for _ in range(5):
        missed = client.post("/start", data={"secret": "feil"}, headers=locked)
        assert missed.status_code == 200
        assert "Feil kode." in missed.get_data(as_text=True)
    blocked = client.post("/start", data={"secret": "feil"}, headers=locked)
    assert blocked.status_code == 429
    blocked_body = blocked.get_data(as_text=True)
    assert "For mange forsøk. Vent og prøv igjen." in blocked_body
    assert "Fjord" not in blocked_body
    still = client.post(
        "/start",
        data={"secret": "feil"},
        headers={"X-Forwarded-For": "203.0.113.9"},
    )
    assert still.status_code == 200
    still_body = still.get_data(as_text=True)
    assert "Feil kode." in still_body
    assert "Fjord" not in still_body


def test_course_post_limit_follows_the_client_address(tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "RATE_LIMIT_BANER", 2)
    client = _client(tmp_path)
    assert client.get("/baner", headers={"X-Forwarded-For": "203.0.113.5"}).status_code == 200
    locked = {"X-Forwarded-For": "203.0.113.5"}
    first = client.post("/baner", headers=locked)
    second = client.post("/baner", headers=locked)
    assert first.status_code != 429
    assert second.status_code != 429
    third = client.post("/baner", headers=locked)
    assert third.status_code == 429
    assert "For mange forsøk. Vent og prøv igjen." in third.get_data(as_text=True)
    other = client.post("/baner", headers={"X-Forwarded-For": "203.0.113.9"})
    assert other.status_code != 429
    assert client.get("/baner", headers={"X-Forwarded-For": "203.0.113.5"}).status_code == 200


def test_login_limit_is_per_group(tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "RATE_LIMIT_LOGIN", 5)
    client = _client(tmp_path)
    client.post("/start", data={"secret": "verify-secret"})
    client.post("/start/groups", data={"name": "Fjord", "password": "hemmelig"})
    client.post("/start/groups", data={"name": "Algarve", "password": "annen"})
    forwarded = {"X-Forwarded-For": "203.0.113.5"}
    for _ in range(4):
        fjord = client.post(
            "/inn",
            data={"group": "Fjord", "password": "feil"},
            headers=forwarded,
        )
        algarve = client.post(
            "/inn",
            data={"group": "Algarve", "password": "feil"},
            headers=forwarded,
        )
        assert fjord.status_code == 200
        assert algarve.status_code == 200
    opened = client.post(
        "/inn",
        data={"group": "Fjord", "password": "hemmelig"},
        headers=forwarded,
    )
    assert opened.status_code == 302
    assert opened.headers["Location"] == "/g/fjord"
    fifth = client.post(
        "/inn",
        data={"group": "Algarve", "password": "feil"},
        headers=forwarded,
    )
    assert fifth.status_code == 200
    assert "Feil gruppenavn eller passord." in fifth.get_data(as_text=True)
    sixth = client.post(
        "/inn",
        data={"group": "Algarve", "password": "feil"},
        headers=forwarded,
    )
    assert sixth.status_code == 429
    assert "For mange forsøk. Vent og prøv igjen." in sixth.get_data(as_text=True)
    again = client.post(
        "/inn",
        data={"group": "Fjord", "password": "feil"},
        headers=forwarded,
    )
    assert again.status_code == 200
    assert "Feil gruppenavn eller passord." in again.get_data(as_text=True)


def test_course_posts_stop_after_the_limit(tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "RATE_LIMIT_BANER", 2)
    client = _client(tmp_path)
    assert client.get("/baner").status_code == 200
    with app.app_context():
        from database import GolfCourse

        db.session.add(GolfCourse(name="Verify Hills", facility="Lisboa"))
        db.session.commit()
    first = client.post("/baner/ny", data={"name": "", "facility": ""})
    second = client.post("/baner/ny", data={"name": "", "facility": ""})
    assert first.status_code != 429
    assert second.status_code != 429
    third = client.post("/baner/ny", data={"name": "", "facility": ""})
    assert third.status_code == 429
    body = third.get_data(as_text=True)
    assert "For mange forsøk. Vent og prøv igjen." in body
    assert "Verify Hills" not in body
    fresh = app.test_client()
    assert fresh.get("/baner").status_code == 200


def test_organizer_still_uses_the_secret(tmp_path):
    client = _client(tmp_path)
    opened = client.post("/start", data={"secret": "verify-secret"})
    body = opened.get_data(as_text=True)
    assert "Opprett gruppe" in body
    assert "Passord" in body
    created = client.post("/start/groups", data={"name": "Fjord", "password": "gruppa"})
    assert created.status_code == 302
    assert created.headers["Location"] == "/g/fjord"
    missed = app.test_client().post("/start", data={"secret": "wrong-secret"})
    missed_body = missed.get_data(as_text=True)
    assert missed.status_code == 200
    assert "Feil kode." in missed_body
    assert "Fjord" not in missed_body
    assert "Opprett gruppe" not in missed_body
