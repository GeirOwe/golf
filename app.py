import hmac
import json
import logging
import os
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

from dotenv import load_dotenv
from flask import Flask, abort, jsonify, redirect, render_template, request, session, url_for
from flask_wtf.csrf import CSRFError, CSRFProtect
from sqlalchemy import delete, inspect, select, text, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from database import (
    CourseHole,
    CourseTee,
    GolfCourse,
    Group,
    GroupAlias,
    LoginAttempt,
    Player,
    Round,
    RoundScore,
    Trip,
    TripPlayer,
    db,
)
from course_lookup import fetch_ratings, fetch_scorecard
from flights import (
    annotate_schedule,
    generate_seed,
    meet_stats,
    number_players,
    optimize_schedule,
    roster_matches_schedule,
)
from models import HandicapError, course_handicap
from scoring import finale_table, oom_table

_DUMMY_PASSWORD_HASH = generate_password_hash("not-a-group-password")
RATE_LIMIT_LOGIN = 5
RATE_LIMIT_DRIFT = 5
RATE_LIMIT_BANER = 100
RATE_LIMIT_WINDOW = 600


def ensure_course_tee_gender_column():
    """Add course_tees.gender for existing databases missing this column."""
    try:
        db.session.execute(text(
            "ALTER TABLE course_tees ADD COLUMN IF NOT EXISTS gender VARCHAR(10) DEFAULT 'Herre'"
        ))
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()


TEE_GENDERS = ("Herre", "Dame")
_YR_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,39}$")
_TEE_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _parse_tee_rows_from_form(form):
    """Parse tee rows from form lists. Returns list of dicts or error message."""
    tee_ids = form.getlist("tee_id")
    tee_names = form.getlist("tee_name")
    tee_genders = form.getlist("tee_gender")
    tee_pars = form.getlist("tee_par")
    tee_crs = form.getlist("tee_cr")
    tee_slopes = form.getlist("tee_slope")

    rows = []
    for tee_id, name, gender, par, cr, slope in zip(
        tee_ids, tee_names, tee_genders, tee_pars, tee_crs, tee_slopes
    ):
        name = (name or "").strip()
        if not name:
            continue
        gender = (gender or "").strip()
        if gender not in TEE_GENDERS:
            return None, f"Ugyldig kjønn for tee «{name}». Velg Herre eller Dame."
        try:
            rows.append({
                "tee_id": int(tee_id) if _digits((tee_id or "").strip()) else None,
                "name": name,
                "gender": gender,
                "par": int(par),
                "course_rating": float(cr),
                "slope_rating": int(slope),
            })
        except (TypeError, ValueError):
            return None, f"Ugyldige tall for tee «{name}»."
    return rows, None


def _apply_tee_rows(course, rows):
    """Create, update, or remove tees. A tee omitted from the form is deleted."""
    kept = {row["tee_id"] for row in rows if row["tee_id"]}
    for tee in list(course.tees):
        if tee.id not in kept:
            db.session.delete(tee)
    for row in rows:
        if row["tee_id"]:
            tee = CourseTee.query.filter_by(id=row["tee_id"], course_id=course.id).first()
            if not tee:
                continue
            tee.name = row["name"]
            tee.gender = row["gender"]
            tee.par = row["par"]
            tee.course_rating = row["course_rating"]
            tee.slope_rating = row["slope_rating"]
        else:
            db.session.add(CourseTee(
                course_id=course.id,
                name=row["name"],
                gender=row["gender"],
                par=row["par"],
                course_rating=row["course_rating"],
                slope_rating=row["slope_rating"],
            ))


def _tees_used_by_rounds(course, rows):
    """Saved tees missing from the form that a round still points at."""
    kept = {row["tee_id"] for row in rows if row["tee_id"]}
    removed = [tee for tee in course.tees if tee.id not in kept]
    if not removed:
        return []
    used = {
        tee_id
        for (tee_id,) in db.session.query(Round.tee_id).filter(
            Round.tee_id.in_([tee.id for tee in removed])
        )
    }
    return [tee for tee in removed if tee.id in used]


def _tee_in_use_message(tees):
    labels = [f"{tee.name} {tee.gender}" for tee in tees]
    if len(labels) == 1:
        named = labels[0]
        ending = "Tee-stedet er brukt i en runde."
    else:
        named = ", ".join(labels[:-1]) + " og " + labels[-1]
        ending = "Tee-stedene er brukt i en runde."
    return f"Kan ikke slette {named}. {ending}"


def _tee_form_row(tee):
    strokes_10, strokes_20 = _example_strokes(
        tee.par, tee.course_rating, tee.slope_rating
    )
    return {
        "tee_id": tee.id,
        "name": tee.name,
        "gender": tee.gender,
        "par": tee.par,
        "course_rating": tee.course_rating,
        "slope_rating": tee.slope_rating,
        "strokes_10": strokes_10,
        "strokes_20": strokes_20,
    }


def _restore_tees(form, tees):
    """Put tees the save refused to delete back into the redisplayed form."""
    present = {str(row.get("tee_id")) for row in form["tees"]}
    restored = [_tee_form_row(tee) for tee in tees if str(tee.id) not in present]
    if not restored:
        return
    named = []
    blanks = []
    for row in form["tees"]:
        if str(row.get("name") or "").strip() or str(row.get("tee_id") or "").strip():
            named.append(row)
        else:
            blanks.append(row)
    form["tees"] = named + restored + (blanks or [_blank_tee()])
    form["par_summary"] = _par_summary(form["holes"], form["tees"])


def _parse_hole_count(raw):
    """Require a whole number of holes between 1 and 54."""
    text_value = (raw or "").strip()
    if not text_value:
        return None, "Hent scorekortet for å sette antall hull."
    try:
        count = int(text_value)
    except ValueError:
        return None, "Skriv antall hull som et heltall."
    if count < 1 or count > 54:
        return None, "Antall hull må være mellom 1 og 54."
    return count, None


def _parse_optional_int(raw, label):
    """Parse an optional integer field. Blank means None."""
    text_value = (raw or "").strip()
    if not text_value:
        return None, None
    try:
        return int(text_value), None
    except ValueError:
        return None, f"Ugyldig {label}."


def _parse_hole_rows_from_form(form, hole_count):
    """Parse optional hole rows. Blank rows are skipped."""
    numbers = form.getlist("hole_number")
    pars = form.getlist("hole_par")
    indexes = form.getlist("hole_stroke_index")
    meters = form.getlist("hole_meters")
    if not numbers and not pars and not indexes and not meters:
        return [], None

    longest = max(len(numbers), len(pars), len(indexes), len(meters))
    numbers += [""] * (longest - len(numbers))
    pars += [""] * (longest - len(pars))
    indexes += [""] * (longest - len(indexes))
    meters += [""] * (longest - len(meters))

    rows = []
    seen = set()
    for number_raw, par_raw, index_raw, meters_raw in zip(numbers, pars, indexes, meters):
        number_text = (number_raw or "").strip()
        par_text = (par_raw or "").strip()
        index_text = (index_raw or "").strip()
        meters_text = (meters_raw or "").strip()
        # A fetched card sends every hole number. Ignore a row until something is filled in.
        if not par_text and not index_text and not meters_text:
            continue
        if not number_text:
            return None, "Hullnummer må fylles ut når du legger inn hull."
        try:
            number = int(number_text)
        except ValueError:
            return None, "Ugyldig hullnummer."
        if number < 1 or number > 54:
            return None, "Hullnummer må være mellom 1 og 54."
        if number in seen:
            return None, f"Hull {number} er oppgitt mer enn én gang."
        if hole_count is not None and number > hole_count:
            return None, f"Hull {number} er høyere enn antall hull ({hole_count})."
        par, par_error = _parse_optional_int(par_text, "par")
        if par_error:
            return None, par_error
        if par is not None and (par < 3 or par > 6):
            return None, f"Par for hull {number} må være mellom 3 og 6."
        stroke_index, index_error = _parse_optional_int(index_text, "index")
        if index_error:
            return None, index_error
        max_index = hole_count if hole_count is not None else 54
        if stroke_index is not None and (stroke_index < 1 or stroke_index > max_index):
            return None, (
                f"Index for hull {number} må være mellom 1 og {max_index}."
            )
        length, meters_error = _parse_optional_int(meters_text, "meter")
        if meters_error:
            return None, meters_error
        if length is not None and (length < 30 or length > 750):
            return None, f"Meter for hull {number} må være mellom 30 og 750."
        seen.add(number)
        rows.append({
            "number": number,
            "par": par,
            "stroke_index": stroke_index,
            "meters": length,
        })
    return rows, None


def _apply_hole_rows(course, rows):
    """Replace optional hole details on a course."""
    CourseHole.query.filter_by(course_id=course.id).delete(synchronize_session=False)
    for row in rows:
        db.session.add(CourseHole(
            course_id=course.id,
            number=row["number"],
            par=row["par"],
            stroke_index=row["stroke_index"],
            meters=row.get("meters"),
        ))


def _hole_par_sum_error(hole_rows, hole_count, tee_rows):
    """When hole pars are entered, their sum must match at least one tee par.

    Tees may differ (e.g. Herre 72 and Dame 73). Requiring every tee to match
    would block saving hole pars entirely in that case.
    """
    pars_by_number = {
        row["number"]: row["par"]
        for row in hole_rows
        if row["par"] is not None
    }
    if not pars_by_number:
        return None
    expected_numbers = set(range(1, hole_count + 1))
    if set(pars_by_number) != expected_numbers:
        return "Fyll inn par for alle hull, eller la alle stå tomme."
    total = sum(pars_by_number.values())
    tee_pars = {tee["par"] for tee in tee_rows}
    if total in tee_pars:
        return None
    listed = ", ".join(str(par) for par in sorted(tee_pars))
    return (
        f"Summen av par på hullene er {total}, "
        f"men ingen tee har det par-tallet (tees: {listed})."
    )


def _course_hole_errors(hole_rows, hole_count, tee_rows):
    """Validate optional hole pars and stroke indexes against tees."""
    par_sum_error = _hole_par_sum_error(hole_rows, hole_count, tee_rows)
    if par_sum_error:
        return par_sum_error
    return _hole_stroke_index_error(hole_rows, hole_count)


def _blank_tee():
    return {
        "tee_id": "",
        "name": "",
        "gender": "Herre",
        "par": "",
        "course_rating": "",
        "slope_rating": "",
        "strokes_10": None,
        "strokes_20": None,
    }


def _example_strokes(par, course_rating, slope):
    try:
        par_value = int(par)
        rating = float(course_rating)
        slope_value = int(slope)
    except (TypeError, ValueError):
        return None, None
    return (
        course_handicap(10, slope_value, rating, par_value),
        course_handicap(20, slope_value, rating, par_value),
    )


def _split_holes(holes):
    front = []
    back = []
    for hole in holes:
        try:
            number = int(str(hole["number"]).strip())
        except (TypeError, ValueError):
            front.append(hole)
            continue
        (front if number <= 9 else back).append(hole)
    return front, back


def _summary_text(raw):
    if raw is None:
        return ""
    return str(raw).strip()


def _tee_par_differences(differing):
    """One sentence for tee pars that do not match the hole total."""
    grouped = []
    index_by_par = {}
    for label, par in differing:
        if par not in index_by_par:
            index_by_par[par] = len(grouped)
            grouped.append((par, []))
        grouped[index_by_par[par]][1].append(label)
    pieces = []
    for par, labels in grouped:
        pieces.append(f"{', '.join(labels)} har par {par}")
    return ". ".join(pieces) + "."


def _par_summary(holes, tees):
    """Sum hole par by nine and compare the total with registered tee par."""
    groups = {"front": [], "back": [], "extra": []}
    incomplete = False
    seen = False
    for hole in holes:
        number, _ = _parse_optional_int(_summary_text(hole.get("number")), "hull")
        par, _ = _parse_optional_int(_summary_text(hole.get("par")), "par")
        if number is None and par is None:
            continue
        seen = True
        if number is None or par is None:
            incomplete = True
            continue
        if number <= 9:
            groups["front"].append(par)
        elif number <= 18:
            groups["back"].append(par)
        else:
            groups["extra"].append(par)
    if not seen or incomplete:
        return {"text": "", "ok": None}

    bits = []
    if groups["front"]:
        bits.append(f"par 1–9 er {sum(groups['front'])}")
    if groups["back"]:
        bits.append(f"par 10–18 er {sum(groups['back'])}")
    total = sum(groups["front"]) + sum(groups["back"]) + sum(groups["extra"])
    bits.append(f"totalt {total}")
    text = ", ".join(bits)
    text = text[:1].upper() + text[1:] + "."

    tee_items = []
    for tee in tees:
        par, _ = _parse_optional_int(_summary_text(tee.get("par")), "par")
        if par is None:
            continue
        name = _summary_text(tee.get("name"))
        gender = _summary_text(tee.get("gender"))
        if name and gender:
            label = f"{name} {gender}"
        elif name:
            label = name
        else:
            label = "tee"
        tee_items.append((label, par))

    ok = None
    if tee_items:
        differing = [(label, par) for label, par in tee_items if par != total]
        if any(par == total for _, par in tee_items) and not differing:
            text += f" Stemmer med tee-par {total}."
            ok = True
        elif any(par == total for _, par in tee_items):
            text += f" Stemmer med tee-par {total}. {_tee_par_differences(differing)}"
            ok = True
        else:
            listed = ", ".join(str(par) for par in sorted({par for _, par in tee_items}))
            text += f" Stemmer ikke med tee-par {listed}."
            ok = False
    return {"text": text, "ok": ok}


def _form_state(name, facility, hole_count, holes, tees):
    front, back = _split_holes(holes)
    return {
        "name": name,
        "facility": facility,
        "hole_count": "" if hole_count is None else hole_count,
        "holes": holes,
        "front_holes": front,
        "back_holes": back,
        "tees": tees,
        "par_summary": _par_summary(holes, tees),
    }


def _empty_course_form():
    return _form_state("", "", "", [], [_blank_tee() for _ in range(4)])


def _course_form_state(course, blank_tees):
    by_number = {hole.number: hole for hole in course.holes}
    holes = []
    for number in range(1, (course.hole_count or 0) + 1):
        hole = by_number.get(number)
        holes.append({
            "number": number,
            "par": "" if hole is None or hole.par is None else hole.par,
            "stroke_index": (
                "" if hole is None or hole.stroke_index is None else hole.stroke_index
            ),
            "meters": "" if hole is None or hole.meters is None else hole.meters,
        })
    tees = []
    for tee in course.tees:
        strokes_10, strokes_20 = _example_strokes(
            tee.par, tee.course_rating, tee.slope_rating
        )
        tees.append({
            "tee_id": tee.id,
            "name": tee.name,
            "gender": tee.gender,
            "par": tee.par,
            "course_rating": tee.course_rating,
            "slope_rating": tee.slope_rating,
            "strokes_10": strokes_10,
            "strokes_20": strokes_20,
        })
    tees.extend(_blank_tee() for _ in range(blank_tees))
    return _form_state(course.name, course.facility, course.hole_count or "", holes, tees)


def _posted_course_form(form):
    """Keep every posted field when saving fails, including a wrong index."""
    def values(key):
        return list(form.getlist(key))

    def at(items, index):
        if index >= len(items) or items[index] is None:
            return ""
        return items[index]

    numbers = values("hole_number")
    pars = values("hole_par")
    indexes = values("hole_stroke_index")
    meters = values("hole_meters")
    hole_count = max(len(numbers), len(pars), len(indexes), len(meters))
    holes = []
    for index in range(hole_count):
        number = at(numbers, index)
        par = at(pars, index)
        stroke_index = at(indexes, index)
        length = at(meters, index)
        if not any(str(part).strip() for part in (number, par, stroke_index, length)):
            continue
        holes.append({
            "number": number,
            "par": par,
            "stroke_index": stroke_index,
            "meters": length,
        })

    tee_ids = values("tee_id")
    tee_names = values("tee_name")
    tee_genders = values("tee_gender")
    tee_pars = values("tee_par")
    tee_crs = values("tee_cr")
    tee_slopes = values("tee_slope")
    tee_count = max(
        len(tee_ids), len(tee_names), len(tee_genders),
        len(tee_pars), len(tee_crs), len(tee_slopes),
    )
    tees = []
    for index in range(tee_count):
        par = at(tee_pars, index)
        course_rating = at(tee_crs, index)
        slope = at(tee_slopes, index)
        strokes_10, strokes_20 = _example_strokes(par, course_rating, slope)
        tees.append({
            "tee_id": at(tee_ids, index),
            "name": at(tee_names, index),
            "gender": at(tee_genders, index) or "Herre",
            "par": par,
            "course_rating": course_rating,
            "slope_rating": slope,
            "strokes_10": strokes_10,
            "strokes_20": strokes_20,
        })
    if not tees:
        tees = [_blank_tee()]
    return _form_state(
        (form.get("name") or "").strip(),
        (form.get("facility") or "").strip(),
        (form.get("hole_count") or "").strip(),
        holes,
        tees,
    )


def _hole_stroke_index_error(hole_rows, hole_count):
    """Stroke indexes must be a complete 1..N set with no duplicates or gaps."""
    indexes_by_hole = {
        row["number"]: row["stroke_index"]
        for row in hole_rows
        if row["stroke_index"] is not None
    }
    if not indexes_by_hole:
        return None
    expected_holes = set(range(1, hole_count + 1))
    if set(indexes_by_hole) != expected_holes:
        return "Fyll inn index for alle hull, eller la alle stå tomme."
    values = list(indexes_by_hole.values())
    seen = set()
    for value in values:
        if value in seen:
            return f"Index {value} er oppgitt mer enn én gang."
        seen.add(value)
    missing = expected_holes - set(values)
    if missing:
        missing_list = ", ".join(str(number) for number in sorted(missing))
        return f"Index-oversikten mangler {missing_list}."
    return None


def _database_url():
    """Normalize DATABASE_URL for SQLAlchemy (Render still uses postgres://)."""
    url = os.environ.get("DATABASE_URL") or ""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


def _engine_options(database_url):
    """Engine options that survive Neon/Render idle disconnects."""
    if (database_url or "").startswith("sqlite"):
        # SQLite is the disposable database for local verification.
        # libpq connect args and QueuePool sizing apply only to PostgreSQL.
        return {}

    connect_args = {"connect_timeout": 10}
    is_remote = database_url and not any(
        host in database_url for host in ("localhost", "127.0.0.1")
    )
    if is_remote:
        connect_args.update({
            "keepalives": 1,
            "keepalives_idle": 30,
            "keepalives_interval": 10,
            "keepalives_count": 5,
        })

    options = {
        "pool_pre_ping": True,
        "connect_args": connect_args,
    }
    if "-pooler" in database_url:
        from sqlalchemy.pool import NullPool
        options["poolclass"] = NullPool
    else:
        options["pool_recycle"] = 280
        options["pool_size"] = 5
        options["max_overflow"] = 2
    return options


def _session_cookie_secure(database_url):
    """Secure the session only when the app is on the hosted Postgres site.

    Local checks set FLASK_ENV=production and serve http://127.0.0.1. A Secure
    cookie there would drop the organizer session, so production mode alone
    does not turn it on.
    """
    return (database_url or "").startswith("postgres")


def create_app():
    app = Flask(__name__)
    if os.environ.get('FLASK_ENV') != 'production':
        load_dotenv()
    database_url = _database_url()
    app.config['SQLALCHEMY_DATABASE_URI'] = database_url or None
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = _engine_options(database_url)
    app.config["SESSION_COOKIE_SECURE"] = _session_cookie_secure(database_url)
    db.init_app(app)
    secret_key = os.environ.get("FLASK_SECRET_KEY")
    if secret_key:
        app.config["SECRET_KEY"] = secret_key
    app.config["RATE_LIMIT_LOGIN"] = RATE_LIMIT_LOGIN
    app.config["RATE_LIMIT_DRIFT"] = RATE_LIMIT_DRIFT
    app.config["RATE_LIMIT_BANER"] = RATE_LIMIT_BANER
    app.config["RATE_LIMIT_WINDOW"] = RATE_LIMIT_WINDOW
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)
    app.logger.setLevel(logging.INFO)
    return app

app = create_app()


def _slugify(name):
    text = (name or "").strip().lower()
    text = text.replace("æ", "ae").replace("ø", "o").replace("å", "a")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text[:48] or "gruppe"


def _slug_taken(candidate, group_id=None):
    existing = Group.query.filter_by(slug=candidate).one_or_none()
    if existing is not None and existing.id != group_id:
        return True
    alias = GroupAlias.query.filter_by(slug=candidate).one_or_none()
    return alias is not None and alias.group_id != group_id


def _unique_slug(name, group_id=None):
    base = _slugify(name)
    candidate = base
    number = 2
    while _slug_taken(candidate, group_id):
        candidate = f"{base}-{number}"
        number += 1
    return candidate


def _remember_slug(group, name):
    """Point the group at the new short address and keep the previous one."""
    new = _unique_slug(name, group.id)
    old = group.slug
    if old == new:
        return
    released = GroupAlias.query.filter_by(slug=new, group_id=group.id).one_or_none()
    if released is not None:
        db.session.delete(released)
        db.session.flush()
    if old:
        db.session.add(GroupAlias(slug=old, group_id=group.id))
    group.slug = new


def _commit_slug_attempt(prepare):
    """Save a slug change, and try a fresh slug if another request took it."""
    for _attempt in range(5):
        prepare()
        try:
            db.session.commit()
            return True
        except IntegrityError:
            db.session.rollback()
    return False


def ensure_group_slug_column():
    """Add groups.slug for databases created before the short group link."""
    bind = db.session.get_bind()
    columns = {column["name"] for column in inspect(bind).get_columns("groups")}
    if "slug" not in columns:
        db.session.execute(text("ALTER TABLE groups ADD COLUMN slug VARCHAR(64)"))
        db.session.commit()
    pending = Group.query.filter(Group.slug.is_(None)).all()
    for group in pending:
        group.slug = _unique_slug(group.name, group.id)
        db.session.flush()
    if pending:
        db.session.commit()
    db.session.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_groups_slug ON groups (slug)"
    ))
    db.session.commit()


def ensure_group_password_column():
    """Add groups.password_hash for databases created before the group password."""
    bind = db.session.get_bind()
    columns = {column["name"] for column in inspect(bind).get_columns("groups")}
    if "password_hash" in columns:
        return
    db.session.execute(text("ALTER TABLE groups ADD COLUMN password_hash VARCHAR(512)"))
    db.session.commit()


def ensure_finale_bonus_column():
    """Add trip_players.finale_bonus for databases created before the finale lock."""
    bind = db.session.get_bind()
    if "trip_players" not in inspect(bind).get_table_names():
        return
    columns = {column["name"] for column in inspect(bind).get_columns("trip_players")}
    if "finale_bonus" in columns:
        return
    db.session.execute(text("ALTER TABLE trip_players ADD COLUMN finale_bonus INTEGER"))
    db.session.commit()


def ensure_course_hole_meters_column():
    """Add course_holes.meters for databases created before hole lengths."""
    bind = db.session.get_bind()
    if "course_holes" not in inspect(bind).get_table_names():
        return
    columns = {column["name"] for column in inspect(bind).get_columns("course_holes")}
    if "meters" in columns:
        return
    db.session.execute(text("ALTER TABLE course_holes ADD COLUMN meters INTEGER"))
    db.session.commit()


def ensure_golf_course_hole_count_column():
    """Add golf_courses.hole_count for databases created before hole details."""
    bind = db.session.get_bind()
    if "golf_courses" not in inspect(bind).get_table_names():
        return
    columns = {column["name"] for column in inspect(bind).get_columns("golf_courses")}
    if "hole_count" in columns:
        return
    db.session.execute(text("ALTER TABLE golf_courses ADD COLUMN hole_count INTEGER"))
    db.session.commit()


def ensure_round_score_unique():
    """One score row per player per round. Drop older duplicates first."""
    bind = db.session.get_bind()
    if "round_scores" not in inspect(bind).get_table_names():
        return
    indexes = {index["name"] for index in inspect(bind).get_indexes("round_scores")}
    uniques = {
        constraint["name"]
        for constraint in inspect(bind).get_unique_constraints("round_scores")
    }
    if "uq_round_player_score" in indexes or "uq_round_player_score" in uniques:
        return
    db.session.execute(text(
        "DELETE FROM round_scores WHERE EXISTS ("
        "SELECT 1 FROM round_scores AS newer "
        "WHERE newer.round_id = round_scores.round_id "
        "AND newer.player_id = round_scores.player_id "
        "AND newer.id > round_scores.id)"
    ))
    db.session.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_round_player_score "
        "ON round_scores (round_id, player_id)"
    ))
    db.session.commit()


def ensure_trip_flight_plan_column():
    """Add trips.flight_plan for saved flight schedules."""
    bind = db.session.get_bind()
    if "trips" not in inspect(bind).get_table_names():
        return
    columns = {column["name"] for column in inspect(bind).get_columns("trips")}
    if "flight_plan" in columns:
        return
    db.session.execute(text("ALTER TABLE trips ADD COLUMN flight_plan TEXT"))
    db.session.commit()


def ensure_trip_player_handicap_dropped():
    """Handicap lives only on players. Drop any copy on trip_players."""
    bind = db.session.get_bind()
    if "trip_players" not in inspect(bind).get_table_names():
        return
    columns = {column["name"] for column in inspect(bind).get_columns("trip_players")}
    if "handicap" not in columns:
        return
    db.session.execute(text("ALTER TABLE trip_players DROP COLUMN handicap"))
    db.session.commit()


def _init_schema():
    """Create tables and apply lightweight column migrations."""
    db.create_all()
    ensure_course_tee_gender_column()
    ensure_group_password_column()
    ensure_group_slug_column()
    ensure_finale_bonus_column()
    ensure_golf_course_hole_count_column()
    ensure_course_hole_meters_column()
    ensure_round_score_unique()
    ensure_trip_flight_plan_column()
    ensure_trip_player_handicap_dropped()


@app.before_request
def ensure_schema():
    """Initialize schema on first request so worker boot is not blocked by the DB."""
    if getattr(app, "_schema_ready", False):
        return
    if request.path == "/health" or (request.path == "/" and request.method == "GET"):
        return
    try:
        _init_schema()
        app._schema_ready = True
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("Schema init failed")


@app.before_request
def require_group_session():
    """Close /g/<slug> unless this browser already entered that one group."""
    segment = _group_segment()
    if segment is None:
        return None
    return _admit_group(_find_group(segment), segment)


@app.route("/health")
def health():
    """Liveness check used by Render; must not depend on the database."""
    return {"status": "ok"}, 200


def _gate_page(group_text, login_error=None, next_path=""):
    return render_template(
        "gate.html",
        group_text=group_text,
        login_error=login_error,
        next_path=_local_next(next_path),
    )


@app.route("/")
def home():
    return _gate_page(
        request.args.get("gruppe") or "",
        next_path=request.args.get("next") or "",
    )


def _local_next(raw):
    text = (raw or "").strip()
    if not text.startswith("/g/") or text.startswith("//") or "\\" in text or "://" in text:
        return ""
    if ".." in text.split("/"):
        return ""
    return text


def _next_for(raw, slug):
    text = _local_next(raw)
    prefix = "/g/" + slug
    if text == prefix or text.startswith(prefix + "/"):
        return text
    return ""


def _group_for_login(text):
    typed = (text or "").strip()
    if not typed:
        return None
    found = Group.query.filter_by(slug=typed).one_or_none()
    if found is not None:
        return found
    folded = _slugify(typed)
    if folded != typed:
        found = Group.query.filter_by(slug=folded).one_or_none()
        if found is not None:
            return found
    matches = Group.query.filter_by(name=typed).all()
    if len(matches) == 1:
        return matches[0]
    return None


def _password_hash(raw, required):
    password = "" if raw is None else raw
    if password == "":
        if required:
            return None, "Skriv et passord."
        return None, None
    if len(password) < 4 or len(password) > 128:
        return None, "Skriv et passord."
    return generate_password_hash(password), None


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _remote_addr():
    return request.remote_addr or "unknown"


def _rate_key(kind):
    return kind + ":" + _remote_addr()


def _login_key(group):
    group_id = "-" if group is None else str(group.id)
    return "login:" + _remote_addr() + ":" + group_id


def _rate_window():
    return timedelta(seconds=app.config["RATE_LIMIT_WINDOW"])


def _attempt_at_limit(key, limit):
    row = db.session.get(LoginAttempt, key)
    if row is None:
        return False
    if _now() - row.window_start >= _rate_window():
        return False
    return row.attempts >= limit


def _bump_attempts(key):
    """Increment the shared counter. Insert the row when it is missing."""
    now = _now()
    cutoff = now - _rate_window()
    result = db.session.execute(
        update(LoginAttempt)
        .where(LoginAttempt.key == key)
        .where(LoginAttempt.window_start >= cutoff)
        .values(attempts=LoginAttempt.attempts + 1)
    )
    if result.rowcount:
        db.session.commit()
        return db.session.get(LoginAttempt, key).attempts
    result = db.session.execute(
        update(LoginAttempt)
        .where(LoginAttempt.key == key)
        .values(attempts=1, window_start=now)
    )
    if result.rowcount:
        db.session.commit()
        return 1
    try:
        db.session.add(LoginAttempt(key=key, attempts=1, window_start=now))
        db.session.commit()
        return 1
    except IntegrityError:
        db.session.rollback()
        db.session.execute(
            update(LoginAttempt)
            .where(LoginAttempt.key == key)
            .values(attempts=LoginAttempt.attempts + 1)
        )
        db.session.commit()
        row = db.session.get(LoginAttempt, key)
        if row is None:
            return 1
        return row.attempts


def _clear_attempts(key):
    db.session.execute(delete(LoginAttempt).where(LoginAttempt.key == key))
    db.session.commit()


def _too_many():
    return render_template(
        "notice.html",
        message="For mange forsøk. Vent og prøv igjen.",
    ), 429, {"Retry-After": str(app.config["RATE_LIMIT_WINDOW"])}


@app.route("/inn", methods=["POST"])
def inn():
    typed = request.form.get("group")
    if typed is None:
        typed = ""
    password = request.form.get("password") or ""
    nxt = request.form.get("next") or ""
    group = _group_for_login(typed)
    key = _login_key(group)
    if _attempt_at_limit(key, app.config["RATE_LIMIT_LOGIN"]):
        return _too_many()
    if group is None or group.password_hash is None:
        check_password_hash(_DUMMY_PASSWORD_HASH, password)
        _bump_attempts(key)
        return _gate_page(typed, "Feil gruppenavn eller passord.", next_path=nxt)
    if not check_password_hash(group.password_hash, password):
        _bump_attempts(key)
        return _gate_page(typed, "Feil gruppenavn eller passord.", next_path=nxt)
    _clear_attempts(key)
    session["group_id"] = group.id
    return redirect(_next_for(nxt, group.slug) or "/g/" + group.slug)


def _organizer_open():
    return session.get("organizer") is True


def _admin_secret():
    return (os.environ.get("ADMIN_SECRET") or "").strip()


def _secret_matches(posted):
    expected = _admin_secret()
    if not expected or not posted:
        return False
    return hmac.compare_digest(posted.encode(), expected.encode())


def _is_drift_path():
    return request.path == "/drift" or request.path.startswith("/drift/")


def _log_drift_action(action, group_id, name):
    app.logger.info(
        "drift %s group_id=%s name=%r ip=%s", action, group_id, name, _remote_addr()
    )


@app.before_request
def close_drift_without_secret():
    if not _is_drift_path() or _admin_secret():
        return None
    app.logger.warning("drift closed: ADMIN_SECRET is not set ip=%s", _remote_addr())
    return render_template("notice.html", message="Drift er ikke tilgjengelig."), 503


@app.after_request
def keep_drift_private(response):
    if _is_drift_path():
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/drift", methods=["GET", "POST"])
def drift():
    if request.method == "POST":
        key = _rate_key("drift")
        if _attempt_at_limit(key, app.config["RATE_LIMIT_DRIFT"]):
            app.logger.warning("drift login blocked ip=%s", _remote_addr())
            return _too_many()
        if not _secret_matches(request.form.get("secret") or ""):
            _bump_attempts(key)
            app.logger.warning("drift login failed ip=%s", _remote_addr())
            return render_template("organizer.html", organizer=False, rejected=True)
        _clear_attempts(key)
        session["organizer"] = True
        app.logger.info("drift login ip=%s", _remote_addr())
    if not _organizer_open():
        return render_template("organizer.html", organizer=False, rejected=False)
    return render_template("organizer.html", organizer=True, groups=_organizer_groups())


def _organizer_groups():
    return Group.query.order_by(Group.id.asc()).all()


@app.route("/drift/groups", methods=["POST"])
def create_group():
    if not _organizer_open():
        return render_template("organizer.html", organizer=False, rejected=False)
    name = (request.form.get("name") or "").strip()
    error = _group_name_error(name)
    password_hash, password_error = _password_hash(request.form.get("password") or "", True)
    if error or password_error:
        return render_template(
            "organizer.html",
            organizer=True,
            groups=_organizer_groups(),
            error=error,
            password_error=password_error,
        )
    saved = {}

    def prepare():
        group = Group(name=name, slug=_unique_slug(name), password_hash=password_hash)
        db.session.add(group)
        saved["group"] = group

    if not _commit_slug_attempt(prepare):
        abort(500)
    _log_drift_action("create", saved["group"].id, name)
    return redirect(url_for("show_group", token=saved["group"].slug))


@app.route("/drift/groups/<int:group_id>/passord", methods=["POST"])
def set_organizer_password(group_id):
    if not _organizer_open():
        return render_template("organizer.html", organizer=False, rejected=False)
    group = Group.query.filter_by(id=group_id).one_or_none()
    if group is None:
        abort(404)
    password_hash, password_error = _password_hash(request.form.get("password") or "", True)
    if password_error:
        return render_template(
            "organizer.html",
            organizer=True,
            groups=_organizer_groups(),
            password_error=password_error,
            password_group_id=group.id,
        )
    group.password_hash = password_hash
    db.session.commit()
    _log_drift_action("password", group.id, group.name)
    return redirect(url_for("drift"))


def _delete_group(group):
    """Delete one group. Courses, tees, and holes stay. One commit."""
    group_id = group.id

    def trip_ids():
        return select(Trip.id).where(Trip.group_id == group_id)

    def round_ids():
        return select(Round.id).where(Round.trip_id.in_(trip_ids()))

    def player_ids():
        return select(Player.id).where(Player.group_id == group_id)

    db.session.execute(delete(RoundScore).where(RoundScore.round_id.in_(round_ids())))
    db.session.execute(delete(Round).where(Round.trip_id.in_(trip_ids())))
    db.session.execute(delete(TripPlayer).where(TripPlayer.trip_id.in_(trip_ids())))
    db.session.execute(delete(Trip).where(Trip.group_id == group_id))
    db.session.execute(delete(RoundScore).where(RoundScore.player_id.in_(player_ids())))
    db.session.execute(delete(Player).where(Player.group_id == group_id))
    db.session.execute(delete(GroupAlias).where(GroupAlias.group_id == group_id))
    db.session.execute(delete(Group).where(Group.id == group_id))
    db.session.commit()


@app.route("/drift/groups/<int:group_id>/delete", methods=["POST"])
def delete_group(group_id):
    if not _organizer_open():
        return render_template("organizer.html", organizer=False, rejected=False)
    group = Group.query.filter_by(id=group_id).one_or_none()
    if group is None:
        abort(404)
    typed = (request.form.get("name") or "").strip()
    if typed != group.name.strip():
        return render_template(
            "organizer.html",
            organizer=True,
            groups=_organizer_groups(),
            delete_error="Skriv gruppenavnet.",
            delete_group_id=group.id,
        )
    _delete_group(group)
    _log_drift_action("delete", group_id, typed)
    return redirect(url_for("drift"))


@app.route("/g/<token>/navn", methods=["GET", "POST"])
def rename_group(token):
    group = _group_or_404(token)
    error = None
    name = group.name
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        error = _group_name_error(name)
        if error is None:
            group_id = group.id
            saved = {}

            def prepare():
                current = Group.query.filter_by(id=group_id).one()
                current.name = name
                _remember_slug(current, name)
                saved["group"] = current

            if not _commit_slug_attempt(prepare):
                abort(500)
            return redirect(url_for("show_group", token=saved["group"].slug))
    return render_template("group_name.html", group=group, error=error, name=name)


def _group_segment():
    if not request.path.startswith("/g/"):
        return None
    segment = request.path[3:].split("/", 1)[0]
    if not segment or segment in {".", ".."}:
        return None
    return segment


def _find_group(token):
    group = Group.query.filter_by(slug=token).one_or_none()
    if group is None:
        alias = GroupAlias.query.filter_by(slug=token).one_or_none()
        if alias is not None:
            group = Group.query.filter_by(id=alias.group_id).one_or_none()
    if group is None:
        group = Group.query.filter_by(token=token).one_or_none()
    return group


def _login_redirect(group):
    location = "/?gruppe=" + quote(group.slug, safe="")
    nxt = _next_for(request.path, group.slug)
    if nxt:
        location += "&next=" + quote(nxt, safe="/")
    return redirect(location)


class _LoginRequired(HTTPException):
    code = 302

    def __init__(self, response):
        super().__init__()
        self.response = response

    def get_response(self, environ=None, scope=None):
        return self.response


def _admit_group(group, segment):
    """Allow this group, or send the browser to the login page.

    A second call in the same request sees the session and does nothing.
    """
    if group is None:
        return None
    if session.get("group_id") == group.id:
        return None
    if segment == group.token and group.password_hash is None:
        session["group_id"] = group.id
        return None
    return _login_redirect(group)


def _group_or_404(token):
    group = _find_group(token)
    if group is None:
        abort(404)
    denied = _admit_group(group, token)
    if denied is not None:
        raise _LoginRequired(denied)
    _remember_work(group)
    return group


def _player_or_404(group, player_id):
    player = Player.query.filter_by(id=player_id, group_id=group.id).one_or_none()
    if player is None:
        abort(404)
    return player


def _posted_player():
    name = (request.form.get("name") or "").strip()
    raw = (request.form.get("handicap") or "").strip()
    if not name:
        return name, raw, None, "Skriv et navn."
    if len(name) > 80:
        return name, raw, None, "Navnet er for langt."
    try:
        handicap = float(raw.replace(",", "."))
    except ValueError:
        return name, raw, None, "Skriv et handicap."
    return name, raw, handicap, None


def _group_name_error(name):
    if not name:
        return "Skriv et gruppenavn."
    if len(name) > 120:
        return "Navnet er for langt."
    return None


def _digits(text):
    return bool(text) and text.isascii() and text.isdigit()


@app.route("/g/<token>")
def show_group(token):
    group = _group_or_404(token)
    if token != group.slug and token != group.token:
        return redirect(url_for("show_group", token=group.slug))
    return render_template("group.html", group=group)


@app.route("/g/<token>/passord", methods=["POST"])
def set_group_password(token):
    group = _group_or_404(token)
    password_hash, password_error = _password_hash(request.form.get("password") or "", True)
    if password_error:
        return render_template("group.html", group=group, password_error=password_error)
    group.password_hash = password_hash
    db.session.commit()
    return redirect(url_for("show_group", token=group.slug))


@app.route("/g/<token>/players", methods=["GET", "POST"])
def new_player(token):
    group = _group_or_404(token)
    error = None
    name = ""
    handicap_value = ""
    if request.method == "POST":
        name, handicap_value, handicap, error = _posted_player()
        if error is None:
            try:
                player = Player(name=name, handicap=handicap, group_id=group.id)
            except HandicapError as exc:
                error = str(exc)
            else:
                db.session.add(player)
                db.session.commit()
                return redirect(url_for("show_group", token=group.slug))
    return render_template(
        "players.html",
        group=group,
        error=error,
        name=name,
        handicap_value=handicap_value,
    )


@app.route("/g/<token>/players/<int:player_id>", methods=["GET", "POST"])
def edit_player(token, player_id):
    group = _group_or_404(token)
    player = _player_or_404(group, player_id)
    error = None
    name = player.name
    handicap_value = f"{player.handicap:.1f}"
    if request.method == "POST":
        name, handicap_value, handicap, error = _posted_player()
        if error is None:
            try:
                player.change(name, handicap)
            except HandicapError as exc:
                error = str(exc)
            else:
                db.session.commit()
                return redirect(url_for("show_group", token=group.slug))
    return render_template(
        "player_form.html",
        group=group,
        player=player,
        error=error,
        name=name,
        handicap_value=handicap_value,
    )


@app.route("/g/<token>/players/<int:player_id>/delete", methods=["POST"])
def delete_player(token, player_id):
    group = _group_or_404(token)
    player = _player_or_404(group, player_id)
    db.session.delete(player)
    db.session.commit()
    return redirect(url_for("show_group", token=group.slug))


def _trip_or_404(group, trip_id):
    trip = Trip.query.filter_by(id=trip_id, group_id=group.id).one_or_none()
    if trip is None:
        abort(404)
    _remember_work(group, trip)
    return trip


def _remember_work(group, trip=None):
    """Course pages are shared. Hjem returns to the group, or the trip, last opened."""
    session["work_group"] = group.slug
    if trip is None:
        session.pop("work_trip", None)
    else:
        session["work_trip"] = trip.id


def _work_home():
    slug = session.get("work_group")
    if not slug:
        return url_for("home")
    group = Group.query.filter_by(slug=slug).one_or_none()
    trip_id = session.get("work_trip")
    if group is None:
        session.pop("work_group", None)
        session.pop("work_trip", None)
        return url_for("home")
    if trip_id:
        trip = Trip.query.filter_by(id=trip_id, group_id=group.id).one_or_none()
        if trip is not None:
            return url_for("show_trip", token=group.slug, trip_id=trip.id)
    return url_for("show_group", token=group.slug)


def _round_or_404(trip, round_id):
    golf_round = Round.query.filter_by(id=round_id, trip_id=trip.id).one_or_none()
    if golf_round is None:
        abort(404)
    return golf_round


def _latest_trip(group):
    return (
        Trip.query.filter_by(group_id=group.id)
        .order_by(Trip.created_at.desc(), Trip.id.desc())
        .first()
    )


def _posted_trip_fields():
    name = (request.form.get("name") or "").strip()
    destination = (request.form.get("destination_name") or "").strip()
    yr_raw = (request.form.get("yr_location_id") or "").strip()
    rules = (request.form.get("local_rules") or "").strip()
    error = None
    if not name:
        error = "Skriv et navn."
    elif len(name) > 120:
        error = "Navnet er for langt."
    elif not destination:
        error = "Skriv en destinasjon."
    elif len(destination) > 120:
        error = "Destinasjonen er for lang."
    elif yr_raw and _YR_ID.fullmatch(yr_raw) is None:
        error = "Ugyldig yr-id."
    return name, destination, yr_raw, rules, error


def _checked_players(group):
    selected = []
    for raw in request.form.getlist("player_ids"):
        if _digits(str(raw)):
            selected.append(int(raw))
    if not selected:
        return []
    return (
        Player.query.filter(Player.group_id == group.id, Player.id.in_(selected))
        .order_by(Player.name.asc())
        .all()
    )


def _days_until(trip):
    if not trip.rounds:
        return None
    earliest = min(golf_round.play_date for golf_round in trip.rounds)
    today = date.today()
    if earliest > today:
        return (earliest - today).days
    return None


def _render_trip(group, trip, error, name, destination, yr_raw, rules):
    member_ids = {membership.player_id for membership in trip.memberships}
    return render_template(
        "trip.html",
        group=group,
        trip=trip,
        members=trip.members(),
        available=[player for player in group.players if player.id not in member_ids],
        days_until=_days_until(trip),
        finale_scored=_finale_has_scores(trip),
        error=error,
        name=name,
        destination_name=destination,
        yr_location_id=yr_raw,
        local_rules=rules,
    )


@app.route("/g/<token>/trips", methods=["GET", "POST"])
def new_trip(token):
    group = _group_or_404(token)
    latest = _latest_trip(group)
    error = None
    name = ""
    destination = ""
    yr_raw = ""
    rules = latest.local_rules if latest is not None else ""
    selected_ids = [player.id for player in group.players]
    if request.method == "POST":
        name, destination, yr_raw, rules, error = _posted_trip_fields()
        selected = _checked_players(group)
        selected_ids = [player.id for player in selected]
        if error is None:
            trip = Trip(
                group_id=group.id,
                name=name,
                destination_name=destination,
                yr_location_id=yr_raw or None,
                local_rules=rules,
            )
            for player in selected:
                trip.memberships.append(TripPlayer(player_id=player.id))
            db.session.add(trip)
            db.session.commit()
            return redirect(url_for("show_trip", token=group.slug, trip_id=trip.id))
    return render_template(
        "trip_form.html",
        group=group,
        error=error,
        name=name,
        destination_name=destination,
        yr_location_id=yr_raw,
        local_rules=rules,
        selected_ids=selected_ids,
    )


@app.route("/g/<token>/trips/<int:trip_id>", methods=["GET", "POST"])
def show_trip(token, trip_id):
    group = _group_or_404(token)
    trip = _trip_or_404(group, trip_id)
    if request.method == "POST":
        name, destination, yr_raw, rules, error = _posted_trip_fields()
        if error is None:
            trip.name = name
            trip.destination_name = destination
            trip.yr_location_id = yr_raw or None
            trip.local_rules = rules
            db.session.commit()
            return redirect(url_for("show_trip", token=group.slug, trip_id=trip.id))
        return _render_trip(group, trip, error, name, destination, yr_raw, rules)
    return _render_trip(
        group,
        trip,
        None,
        trip.name,
        trip.destination_name,
        trip.yr_location_id or "",
        trip.local_rules or "",
    )


@app.route("/g/<token>/trips/<int:trip_id>/players/<int:player_id>", methods=["POST"])
def join_trip(token, trip_id, player_id):
    group = _group_or_404(token)
    trip = _trip_or_404(group, trip_id)
    player = _player_or_404(group, player_id)
    already = TripPlayer.query.filter_by(trip_id=trip.id, player_id=player.id).one_or_none()
    if already is None:
        locked = _finale_locked(trip)
        db.session.add(TripPlayer(
            trip_id=trip.id,
            player_id=player.id,
            finale_bonus=0 if locked else None,
        ))
        db.session.commit()
    return redirect(url_for("show_trip", token=group.slug, trip_id=trip.id))


@app.route(
    "/g/<token>/trips/<int:trip_id>/players/<int:player_id>/delete",
    methods=["POST"],
)
def leave_trip(token, trip_id, player_id):
    group = _group_or_404(token)
    trip = _trip_or_404(group, trip_id)
    player = _player_or_404(group, player_id)
    membership = TripPlayer.query.filter_by(trip_id=trip.id, player_id=player.id).one_or_none()
    if membership is None:
        abort(404)
    round_ids = [golf_round.id for golf_round in trip.rounds]
    if round_ids:
        RoundScore.query.filter(
            RoundScore.player_id == player.id,
            RoundScore.round_id.in_(round_ids),
        ).delete(synchronize_session=False)
    db.session.delete(membership)
    _sync_finale_lock(trip)
    db.session.commit()
    return redirect(url_for("show_trip", token=group.slug, trip_id=trip.id))


@app.route("/g/<token>/trips/<int:trip_id>/delete", methods=["POST"])
def delete_trip(token, trip_id):
    group = _group_or_404(token)
    trip = _trip_or_404(group, trip_id)
    for golf_round in list(trip.rounds):
        for score in list(golf_round.scores):
            db.session.delete(score)
    db.session.delete(trip)
    db.session.commit()
    return redirect(url_for("show_group", token=group.slug))


def _posted_round():
    course_id = request.form.get("course_id", type=int)
    tee_id = request.form.get("tee_id", type=int)
    play_raw = (request.form.get("play_date") or "").strip()
    tee_time = (request.form.get("tee_time") or "").strip()
    pick_up = (request.form.get("pick_up") or "").strip()
    course = GolfCourse.get_by_id(course_id) if course_id else None
    tee = None
    if course is not None and tee_id:
        tee = CourseTee.query.filter_by(id=tee_id, course_id=course.id).one_or_none()
    played = None
    error = None
    if course is None:
        error = "Velg en bane."
    elif tee is None:
        error = "Velg et tee."
    else:
        try:
            played = datetime.strptime(play_raw, "%Y-%m-%d").date()
        except ValueError:
            error = "Skriv en dato."
    if error is None and _TEE_TIME.fullmatch(tee_time) is None:
        error = "Skriv en teetime."
    if error is None and len(pick_up) > 12:
        error = "Henting kan ikke være lengre enn 12 tegn."
    return course, tee, played, play_raw, tee_time, pick_up, error


def _finale_round(trip):
    for golf_round in trip.rounds:
        if golf_round.kind == "finale":
            return golf_round
    return None


def _finale_has_scores(trip):
    golf_round = _finale_round(trip)
    return golf_round is not None and bool(golf_round.scores)


def _chosen_kind(trip, current):
    posted = (request.form.get("kind") or "").strip()
    if posted == "":
        return (current.kind if current is not None else "oom"), None
    if posted not in ("oom", "finale", "trening"):
        return "oom", "Velg OOM, trening eller finale."
    other = _finale_round(trip)
    if posted == "finale" and other is not None and (current is None or other.id != current.id):
        return posted, "Turen har allerede en finale."
    return posted, None


def _preferred_tee_id(courses, course_id):
    """Men's tee when the course has both genders. Otherwise the first tee."""
    course = next((item for item in courses if item.id == course_id), None)
    if course is None or not course.tees:
        return None
    for tee in course.tees:
        if tee.gender == "Herre":
            return tee.id
    return course.tees[0].id


def _render_round(group, trip, error, course_id, tee_id, play_raw, tee_time, pick_up, kind, editing):
    courses = GolfCourse.get_all()
    if course_id is None and courses:
        course_id = courses[0].id
    if tee_id is None:
        tee_id = _preferred_tee_id(courses, course_id)
    return render_template(
        "round_form.html",
        group=group,
        trip=trip,
        courses=courses,
        error=error,
        course_id=course_id,
        tee_id=tee_id,
        play_date=play_raw,
        tee_time=tee_time,
        pick_up=pick_up,
        kind=kind,
        editing=editing,
    )


@app.route("/g/<token>/trips/<int:trip_id>/rounds", methods=["GET", "POST"])
def new_round(token, trip_id):
    group = _group_or_404(token)
    trip = _trip_or_404(group, trip_id)
    error = None
    course_id = None
    tee_id = None
    play_raw = ""
    tee_time = ""
    pick_up = ""
    kind = "oom"
    if request.method == "POST":
        course, tee, played, play_raw, tee_time, pick_up, error = _posted_round()
        course_id = course.id if course is not None else request.form.get("course_id", type=int)
        tee_id = tee.id if tee is not None else request.form.get("tee_id", type=int)
        kind, kind_error = _chosen_kind(trip, None)
        if error is None:
            error = kind_error
        if error is None:
            db.session.add(Round(
                trip_id=trip.id,
                course_id=course.id,
                tee_id=tee.id,
                play_date=played,
                tee_time=tee_time,
                pick_up=pick_up or None,
                kind=kind,
            ))
            db.session.commit()
            return redirect(url_for("show_trip", token=group.slug, trip_id=trip.id))
    return _render_round(
        group, trip, error, course_id, tee_id, play_raw, tee_time, pick_up, kind or "oom", False,
    )


@app.route("/g/<token>/trips/<int:trip_id>/rounds/<int:round_id>", methods=["GET", "POST"])
def edit_round(token, trip_id, round_id):
    group = _group_or_404(token)
    trip = _trip_or_404(group, trip_id)
    golf_round = _round_or_404(trip, round_id)
    error = None
    course_id = golf_round.course_id
    tee_id = golf_round.tee_id
    play_raw = golf_round.play_date.isoformat()
    tee_time = golf_round.tee_time
    pick_up = golf_round.pick_up or ""
    kind = golf_round.kind
    if request.method == "POST":
        course, tee, played, play_raw, tee_time, pick_up, error = _posted_round()
        course_id = course.id if course is not None else request.form.get("course_id", type=int)
        tee_id = tee.id if tee is not None else request.form.get("tee_id", type=int)
        kind, kind_error = _chosen_kind(trip, golf_round)
        if error is None:
            error = kind_error
        if error is None:
            golf_round.course_id = course.id
            golf_round.tee_id = tee.id
            golf_round.play_date = played
            golf_round.tee_time = tee_time
            golf_round.pick_up = pick_up or None
            golf_round.kind = kind
            _sync_finale_lock(trip)
            db.session.commit()
            return redirect(url_for("show_trip", token=group.slug, trip_id=trip.id))
    return _render_round(
        group, trip, error, course_id, tee_id, play_raw, tee_time, pick_up, kind or "oom", True,
    )


def _oom_rounds(trip):
    return [golf_round for golf_round in trip.rounds if golf_round.kind == "oom"]


def _scores_for(golf_round):
    rows = RoundScore.query.filter_by(round_id=golf_round.id).all()
    return {row.player_id: row.score for row in rows}


def _trip_oom(trip):
    rounds = _oom_rounds(trip)
    found = [_scores_for(golf_round) for golf_round in rounds]
    entries = []
    for membership in trip.members():
        entries.append({
            "name": membership.player.name,
            "player_id": membership.player_id,
            "handicap": membership.player.handicap,
            "scores": [scores.get(membership.player_id) for scores in found],
        })
    return rounds, oom_table(entries)


def _parse_score(raw):
    text = (raw or "").strip()
    if text == "":
        return None
    if not _digits(text):
        raise ValueError
    score = int(text)
    if score > 200:
        raise ValueError
    return score


def _posted_scores(trip):
    member_ids = {membership.player_id for membership in trip.memberships}
    posted = {}
    for key, value in request.form.items():
        if not key.startswith("score_"):
            continue
        raw_id = key[len("score_"):]
        if not _digits(raw_id) or int(raw_id) not in member_ids:
            abort(404)
        posted[int(raw_id)] = value
    parsed = {}
    for player_id, raw in posted.items():
        try:
            parsed[player_id] = _parse_score(raw)
        except ValueError:
            return None, "Skriv et heltall fra 0 til 200."
    for membership in trip.memberships:
        parsed.setdefault(membership.player_id, None)
    return parsed, None


def _finale_locked(trip):
    return any(membership.finale_bonus is not None for membership in trip.memberships)


def _live_bonus(trip):
    _, table = _trip_oom(trip)
    by_id = {
        row["player_id"]: row["bonus"]
        for row in table
        if row.get("player_id") is not None
    }
    return {
        membership.player_id: by_id.get(membership.player_id, 0)
        for membership in trip.memberships
    }


def _lock_finale_bonus(trip):
    if _finale_locked(trip):
        return
    bonuses = _live_bonus(trip)
    for membership in trip.memberships:
        membership.finale_bonus = bonuses.get(membership.player_id, 0)


def _unlock_finale_bonus(trip):
    for membership in trip.memberships:
        membership.finale_bonus = None


def _round_has_scores(golf_round):
    return db.session.query(RoundScore.id).filter(
        RoundScore.round_id == golf_round.id,
        RoundScore.score.isnot(None),
    ).first() is not None


def _sync_finale_lock(trip):
    """Lock when the finale round has a score, and unlock when it does not."""
    golf_round = _finale_round(trip)
    if golf_round is not None and _round_has_scores(golf_round):
        _lock_finale_bonus(trip)
    else:
        _unlock_finale_bonus(trip)


def _bonus_for(trip):
    if _finale_locked(trip):
        return {
            membership.player_id: (
                0 if membership.finale_bonus is None else membership.finale_bonus
            )
            for membership in trip.memberships
        }
    return _live_bonus(trip)


def _write_scores(golf_round, parsed):
    for player_id, score in parsed.items():
        existing = RoundScore.query.filter_by(
            round_id=golf_round.id,
            player_id=player_id,
        ).all()
        if score is None:
            for row in existing:
                db.session.delete(row)
            continue
        if existing:
            existing[0].score = score
            for extra in existing[1:]:
                db.session.delete(extra)
        else:
            db.session.add(RoundScore(
                round_id=golf_round.id,
                player_id=player_id,
                score=score,
            ))
    if golf_round.kind == "finale":
        _sync_finale_lock(golf_round.trip)


def _score_rows(trip, golf_round, values):
    rows = []
    for membership in trip.members():
        player = membership.player
        if values is None:
            stored = _scores_for(golf_round).get(player.id)
            value = "" if stored is None else str(stored)
        else:
            raw = values.get(player.id)
            value = "" if raw is None else str(raw)
        rows.append({"player": player, "value": value})
    return rows


def _round_stroke_rows(trip, tee):
    return [
        {
            "name": membership.player.name,
            "handicap": membership.player.handicap,
            "strokes": course_handicap(
                membership.player.handicap,
                tee.slope_rating,
                tee.course_rating,
                tee.par,
            ),
        }
        for membership in trip.members()
    ]


@app.route("/g/<token>/trips/<int:trip_id>/rounds/<int:round_id>/mottatte-slag")
def round_strokes(token, trip_id, round_id):
    group = _group_or_404(token)
    trip = _trip_or_404(group, trip_id)
    golf_round = _round_or_404(trip, round_id)
    return render_template(
        "round_strokes.html",
        group=group,
        trip=trip,
        golf_round=golf_round,
        rows=_round_stroke_rows(trip, golf_round.tee),
    )


@app.route(
    "/g/<token>/trips/<int:trip_id>/rounds/<int:round_id>/scores",
    methods=["GET", "POST"],
)
def edit_scores(token, trip_id, round_id):
    group = _group_or_404(token)
    trip = _trip_or_404(group, trip_id)
    golf_round = _round_or_404(trip, round_id)
    error = None
    values = None
    if request.method == "POST":
        parsed, error = _posted_scores(trip)
        if error is None:
            _write_scores(golf_round, parsed)
            db.session.commit()
            return redirect(url_for("show_trip", token=group.slug, trip_id=trip.id))
        values = {}
        for membership in trip.memberships:
            values[membership.player_id] = request.form.get(f"score_{membership.player_id}")
    return render_template(
        "scores.html",
        group=group,
        trip=trip,
        golf_round=golf_round,
        rows=_score_rows(trip, golf_round, values),
        error=error,
    )


def _finale_view(trip, posted):
    golf_round = _finale_round(trip)
    if golf_round is None:
        return None, [], []
    stored = _scores_for(golf_round)
    bonuses = _bonus_for(trip)
    entries = []
    fields = []
    for membership in trip.members():
        player = membership.player
        if posted is None:
            score = stored.get(player.id)
            value = "" if score is None else str(score)
        else:
            raw = posted.get(player.id)
            value = "" if raw is None else str(raw)
            try:
                score = _parse_score(raw)
            except ValueError:
                score = None
        entries.append({
            "name": player.name,
            "handicap": player.handicap,
            "score": score,
            "bonus": bonuses.get(player.id, 0),
        })
        fields.append({"player": player, "value": value, "bonus": bonuses.get(player.id, 0)})
    return golf_round, fields, finale_table(entries)


@app.route("/g/<token>/trips/<int:trip_id>/finale", methods=["GET", "POST"])
def show_finale(token, trip_id):
    group = _group_or_404(token)
    trip = _trip_or_404(group, trip_id)
    golf_round = _finale_round(trip)
    error = None
    posted = None
    if request.method == "POST":
        if golf_round is None:
            abort(404)
        parsed, error = _posted_scores(trip)
        if error is None:
            _write_scores(golf_round, parsed)
            db.session.commit()
            return redirect(url_for("show_finale_result", token=group.slug, trip_id=trip.id))
        posted = {
            membership.player_id: request.form.get(f"score_{membership.player_id}")
            for membership in trip.memberships
        }
    golf_round, fields, table = _finale_view(trip, posted)
    return render_template(
        "finale.html",
        group=group,
        trip=trip,
        golf_round=golf_round,
        rows=fields,
        table=table,
        error=error,
    )


@app.route("/g/<token>/trips/<int:trip_id>/finale/resultat")
def show_finale_result(token, trip_id):
    group = _group_or_404(token)
    trip = _trip_or_404(group, trip_id)
    golf_round, _, table = _finale_view(trip, None)
    return render_template(
        "finale_result.html",
        group=group,
        trip=trip,
        golf_round=golf_round,
        table=table,
    )


@app.route("/g/<token>/trips/<int:trip_id>/oom")
def show_oom(token, trip_id):
    group = _group_or_404(token)
    trip = _trip_or_404(group, trip_id)
    rounds, table = _trip_oom(trip)
    return render_template(
        "oom.html",
        group=group,
        trip=trip,
        rounds=rounds,
        table=table,
    )


def _flight_player_rows(trip):
    return [
        {
            "id": membership.player.id,
            "name": membership.player.name,
            "handicap": membership.player.handicap,
        }
        for membership in trip.members()
    ]


def _load_flight_plan(trip):
    raw = trip.flight_plan
    if not raw:
        return None
    try:
        plan = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(plan, dict) or "schedule" not in plan:
        return None
    return plan


def _default_flight_days(trip):
    dates = {golf_round.play_date for golf_round in trip.rounds}
    return max(len(dates), 1)


def _played_day_indexes(trip, day_count):
    """Mark early days locked when matching round dates already have scores."""
    scored_dates = []
    for golf_round in sorted(trip.rounds, key=lambda row: (row.play_date, row.id)):
        if any(score.score is not None for score in golf_round.scores):
            if golf_round.play_date not in scored_dates:
                scored_dates.append(golf_round.play_date)
    locked = [False] * day_count
    for index, _play_date in enumerate(scored_dates):
        if index < day_count:
            locked[index] = True
    return locked


def _parse_flight_form(trip, regenerate):
    players = _flight_player_rows(trip)
    error = None
    if len(players) < 2:
        return None, "Trenger minst to spillere på turen."
    days_raw = (request.form.get("days") or "").strip()
    try:
        days = int(days_raw)
    except ValueError:
        days = _default_flight_days(trip)
    if days < 1 or days > 14:
        return None, "Antall dager må være mellom 1 og 14."
    size_raw = (request.form.get("flight_size") or "").strip()
    fixed_size = None
    if size_raw:
        try:
            fixed_size = int(size_raw)
        except ValueError:
            return None, "Flightstørrelse må være 2, 3 eller 4."
        if fixed_size not in (2, 3, 4):
            return None, "Flightstørrelse må være 2, 3 eller 4."
    existing = _load_flight_plan(trip)
    player_ids = [player["id"] for player in players]
    plan_current = bool(
        existing
        and existing.get("schedule")
        and roster_matches_schedule(player_ids, existing["schedule"])
    )
    # locks_submitted (or any lock_*) means the form owns lock state.
    # Unlock-all sends locks_submitted with no lock_* boxes checked.
    lock_form = (
        request.form.get("locks_submitted") == "1"
        or any(key.startswith("lock_") for key in request.form)
    )
    if lock_form:
        locked_flags = [
            request.form.get(f"lock_{index}") == "1" for index in range(days)
        ]
    elif existing and existing.get("locked") and plan_current:
        locked_flags = list(existing["locked"][:days])
        while len(locked_flags) < days:
            locked_flags.append(False)
    else:
        locked_flags = _played_day_indexes(trip, days)
    locked_days = [None] * days
    if plan_current and existing.get("schedule"):
        old = existing["schedule"]
        for index, flag in enumerate(locked_flags):
            if flag and index < len(old):
                locked_days[index] = old[index]
    salt = 0
    if existing:
        salt = int(existing.get("salt") or 0)
        if regenerate:
            salt += 1
    seed = generate_seed(trip.id, salt)
    try:
        schedule = optimize_schedule(
            player_ids,
            days,
            fixed_size=fixed_size,
            seed=seed,
            locked=locked_days,
            time_budget_s=1.0,
        )
    except ValueError as exc:
        return None, str(exc)
    plan = {
        "seed": seed,
        "salt": salt,
        "fixed_size": fixed_size,
        "days": days,
        "locked": locked_flags,
        "schedule": schedule,
    }
    return plan, error


def _flight_view(trip, plan, error=None, form_days=None, form_size=""):
    players = _flight_player_rows(trip)
    numbered = number_players(players) if players else []
    ids = [row["id"] for row in numbered]
    view = None
    stale = False
    if plan and plan.get("schedule"):
        form_days = form_days if form_days is not None else plan.get("days")
        if form_size == "" and plan.get("fixed_size"):
            form_size = str(plan["fixed_size"])
        if roster_matches_schedule(ids, plan["schedule"]):
            stats = meet_stats(plan["schedule"], ids)
            annotated = annotate_schedule(plan["schedule"], numbered)
            labels = [row["name"] for row in numbered]
            view = {
                "days": annotated,
                "locked": plan.get("locked") or [False] * len(annotated),
                "matrix": stats["matrix"],
                "labels": labels,
                "never_meet": stats["never_meet"],
                "max_meets": stats["max_meets"],
                "numbers": numbered,
            }
        else:
            stale = True
    if form_days is None:
        form_days = _default_flight_days(trip)
    return {
        "view": view,
        "stale": stale,
        "error": error,
        "form_days": form_days,
        "form_size": form_size,
        "player_count": len(players),
        "numbered": numbered,
    }


@app.route("/g/<token>/trips/<int:trip_id>/flights", methods=["GET", "POST"])
def trip_flights(token, trip_id):
    group = _group_or_404(token)
    trip = _trip_or_404(group, trip_id)
    error = None
    form_days = None
    form_size = ""
    if request.method == "POST":
        regenerate = request.form.get("action") == "regenerate"
        plan, error = _parse_flight_form(trip, regenerate)
        form_days = request.form.get("days")
        form_size = (request.form.get("flight_size") or "").strip()
        try:
            form_days = int(form_days) if form_days else _default_flight_days(trip)
        except ValueError:
            form_days = _default_flight_days(trip)
        if error is None and plan is not None:
            trip.flight_plan = json.dumps(plan)
            db.session.commit()
            return redirect(
                url_for("trip_flights", token=group.slug, trip_id=trip.id)
            )
    plan = _load_flight_plan(trip)
    ctx = _flight_view(trip, plan, error=error, form_days=form_days, form_size=form_size)
    return render_template(
        "flights.html",
        group=group,
        trip=trip,
        **ctx,
    )


@app.route("/baner")
def list_golf_courses():
    """List all registered golf courses."""
    courses = GolfCourse.get_all()
    return render_template("list_golf_courses.html", courses=courses, home_url=_work_home())


def _strokes_page(players, group=None):
    courses = GolfCourse.get_all()
    course_id = request.args.get("course_id", type=int)
    tee_id = request.args.get("tee_id", type=int)
    selected_course = GolfCourse.get_by_id(course_id) if course_id else None
    selected_tee = None
    player_rows = None
    if selected_course and tee_id:
        selected_tee = CourseTee.query.filter_by(
            id=tee_id, course_id=selected_course.id
        ).first()
        if selected_tee and players is not None:
            player_rows = [
                {
                    "player": player,
                    "strokes": course_handicap(
                        player.handicap,
                        selected_tee.slope_rating,
                        selected_tee.course_rating,
                        selected_tee.par,
                    ),
                }
                for player in players
            ]
    return render_template(
        "mottatte_slag.html",
        courses=courses,
        selected_course=selected_course,
        selected_tee=selected_tee,
        player_rows=player_rows,
        course_id=course_id,
        tee_id=tee_id,
        group=group,
        home_url=_work_home(),
    )


@app.route("/baner/mottatte-slag")
def list_course_handicaps():
    """Courses stay shared. Player names stay inside a group."""
    return _strokes_page(None)


@app.route("/g/<token>/mottatte-slag")
def group_strokes(token):
    group = _group_or_404(token)
    return _strokes_page(group.players, group)


@app.route("/baner/hent", methods=["POST"])
def fetch_course_data():
    """Fill par, index, meters or CR/slope from the club's own pages."""
    payload = request.get_json(silent=True) or request.form
    kind = (payload.get("kind") or "").strip()
    name = payload.get("name") or ""
    facility = payload.get("facility") or ""
    http_get = app.config.get("COURSE_HTTP_GET")
    if kind == "scorecard":
        result = fetch_scorecard(name, facility, http_get=http_get)
    elif kind == "rating":
        result = fetch_ratings(name, facility, http_get=http_get)
    else:
        result = {"ok": False, "error": "Ukjent henting. Skjemaet er uendret."}
    return jsonify(result)


@app.route("/baner/ny", methods=["GET", "POST"])
def add_golf_course():
    """Register a golf course with tee boxes."""
    error = None
    form = _empty_course_form()
    if request.method == "POST":
        form = _posted_course_form(request.form)
        name = form["name"]
        facility = form["facility"]
        hole_count, hole_count_error = _parse_hole_count(form["hole_count"])
        rows, parse_error = _parse_tee_rows_from_form(request.form)
        hole_rows, hole_error = _parse_hole_rows_from_form(request.form, hole_count)

        if not name or not facility:
            error = "Banenavn og anlegg må fylles ut."
        elif hole_count_error:
            error = hole_count_error
        elif parse_error:
            error = parse_error
        elif not rows:
            error = "Legg inn minst ett tee-sted."
        elif hole_error:
            error = hole_error
        else:
            hole_detail_error = _course_hole_errors(hole_rows, hole_count, rows)
            if hole_detail_error:
                error = hole_detail_error
            else:
                course = GolfCourse(name=name, facility=facility, hole_count=hole_count)
                db.session.add(course)
                db.session.flush()
                _apply_tee_rows(course, rows)
                _apply_hole_rows(course, hole_rows)
                db.session.commit()
                return redirect(url_for("view_golf_course", course_id=course.id))

    return render_template(
        "add_golf_course.html",
        error=error,
        tee_genders=TEE_GENDERS,
        form=form,
        show_strokes=False,
        home_url=_work_home(),
    )


@app.route("/baner/<int:course_id>", methods=["GET", "POST"])
def view_golf_course(course_id):
    """Show and edit course details, tees, and hole data."""
    course = GolfCourse.get_by_id(course_id)
    if not course:
        return redirect(url_for("list_golf_courses"))

    error = None
    message = request.args.get("message")
    blank_tees = 2 if course.tees else 4
    form = _course_form_state(course, blank_tees)

    if request.method == "POST":
        form = _posted_course_form(request.form)
        name = form["name"]
        facility = form["facility"]
        hole_count, hole_count_error = _parse_hole_count(form["hole_count"])
        rows, parse_error = _parse_tee_rows_from_form(request.form)
        hole_rows, hole_error = _parse_hole_rows_from_form(request.form, hole_count)

        if not name or not facility:
            error = "Banenavn og anlegg må fylles ut."
        elif hole_count_error:
            error = hole_count_error
        elif parse_error:
            error = parse_error
        elif not rows:
            error = "Banen må ha minst ett tee-sted."
        elif hole_error:
            error = hole_error
        else:
            blocked = _tees_used_by_rounds(course, rows)
            hole_detail_error = None if blocked else _course_hole_errors(
                hole_rows, hole_count, rows
            )
            if blocked:
                error = _tee_in_use_message(blocked)
                _restore_tees(form, blocked)
            elif hole_detail_error:
                error = hole_detail_error
            else:
                course.name = name
                course.facility = facility
                course.hole_count = hole_count
                _apply_tee_rows(course, rows)
                _apply_hole_rows(course, hole_rows)
                db.session.commit()
                return redirect(url_for(
                    "view_golf_course",
                    course_id=course.id,
                    message="Banen er oppdatert.",
                ))

    return render_template(
        "view_golf_course.html",
        course=course,
        tee_genders=TEE_GENDERS,
        form=form,
        show_strokes=True,
        error=error,
        message=message,
        home_url=_work_home(),
    )


@app.before_request
def limit_course_posts():
    if request.method != "POST" or not request.path.startswith("/baner"):
        return None
    count = _bump_attempts(_rate_key("baner"))
    if count > app.config["RATE_LIMIT_BANER"]:
        return _too_many()
    return None


csrf = CSRFProtect(app)


@app.errorhandler(404)
def page_not_found(e):
    """Handle 404 errors."""
    return render_template('404.html'), 404

@app.errorhandler(500)
def server_error(e):
    """Handle 500 errors."""
    return render_template('500.html'), 500


@app.errorhandler(CSRFError)
def expired_form(_error):
    return render_template(
        "notice.html",
        message="Skjemaet er utløpt. Last siden på nytt.",
    ), 400

if __name__ == "__main__":
    app.run(debug=True)
