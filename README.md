# Golf by Owen Labs

Flask-app for golfturneringen Lisboa Høst. En arrangør oppretter grupper. Hver gruppe har spillere, turer, runder og finale. Baner er felles for alle.

Kjører på [Render](https://golf-app-w497.onrender.com).

## Funksjoner

- Grupper. Kortadressen `/g/<slug>` følger gruppenavnet, for eksempel `/g/lisboa-host`. Du åpner den med gruppepassordet. Hashen ligger på `groups`. Etter omdøping peker den gamle kortadressen videre til den nye, og den krever samme innlogging. En gruppe uten passord åpnes fortsatt på `/g/<token>`.
- Spillere med handicap. Gyldig handicap er 0.0 til 54.0.
- Turer med destinasjon, lokale regler og yr-sted. En spiller som forlater turen mister scorene sine fra den turen.
- Runder med bane, dato, tee time og henting. Datoer vises på norsk, for eksempel `Mandag 10.03`.
- Scoreregistrering per runde. Én score per spiller per runde.
- Tabell OOM. Summerer scorer over 0 fra OOM-runder, regner snitt av de samme scorene, og sorterer på total, deretter lavest handicap, deretter navn. Lik total deler ikke plass.
- Finale. OOM-plass 1–4 gir bonus 4, 3, 2 og 1. Bonusen følger live OOM til finalescorer lagres, og låses deretter. Den låses også opp igjen når finalescorene tømmes, eller når runden ikke lenger er finale. Total er finalescore pluss bonus. Lik total rangeres etter lavest handicap. Lik total og likt handicap deler plass.
- Baner med anlegg og tee (Herre eller Dame, par, course rating, slope). Alle kan opprette og endre baner på `/baner`.
- Mottatte slag etter WHS (se `models.course_handicap`). Uten en gruppe vises ingen spillere.
- `/health` svarer `{"status":"ok"}` uten å bruke databasen.

## Kom i gang

```bash
git clone https://github.com/GeirOwe/golf.git
cd golf
python3 -m venv venv
source venv/bin/activate
pip install -r requirements-dev.txt
```

`requirements.txt` er det Render installerer. `requirements-dev.txt` legger til pytest og flake8.

Lag en `.env` i rotmappa. Filen er gitignorert.

```env
DATABASE_URL=postgresql://user:password@host/neondb?sslmode=require
FLASK_ENV=development
FLASK_SECRET_KEY=a-long-random-string
ADMIN_SECRET=koden-du-skriver-pa-drift
```

Produksjonsdatabasen ligger på Neon. For en lokal, tom database kan du bruke SQLite:

```env
DATABASE_URL=sqlite:///golf.db
```

Start appen:

```bash
flask --app app run
```

Tabellene opprettes ved første vanlige sideforespørsel. `/health` gjør det ikke.

Åpne `/drift` og skriv `ADMIN_SECRET` for å opprette en gruppe. Gruppen krever et passord. Du logger inn på forsiden med gruppenavn og passord. Forsiden har ikke et felt for en innlimt lenke. `/drift` viser ikke tokenet. Arrangøren sletter en gruppe fra `/drift` ved å skrive gruppenavnet.

Uten `ADMIN_SECRET` svarer hele `/drift` med 503. `/start` finnes ikke lenger og svarer 404 uten videresending. `/drift` sender `X-Robots-Tag: noindex, nofollow` og `Cache-Control: no-store`. Mislykkede innlogginger og endringer på `/drift` logges med IP-adresse, aldri med kode, passord eller cookies.

POST-skjemaene sender et CSRF-token. For mange forsøk på innlogging og på `/drift` blir avvist med 429 og `Retry-After`. `/baner` er åpen for alle, og POST mot `/baner` stopper etter for mange forsøk.

## Produksjon

`render.yaml` beskriver webtjenesten. `DATABASE_URL` settes i Render-dashboardet og er merket `sync: false`, så en blueprint-synk ikke bytter fra Neon til en Render-database. Render installerer `requirements.txt` og starter:

```bash
gunicorn -c gunicorn.conf.py app:app
```

Sett `DATABASE_URL`, `FLASK_SECRET_KEY` og `ADMIN_SECRET` i Render. `FLASK_SECRET_KEY` er en lang tilfeldig streng som signerer sesjonen. `ADMIN_SECRET` er koden du skriver på `/drift`. Appen leser ikke `ORGANIZER_SECRET` lenger. En `postgres://`-adresse skrives om til `postgresql://` ved oppstart. Mot Neon brukes pooler-tilkoblingen (`-pooler`) med `NullPool`; ellers en liten connection pool med `pool_pre_ping`.

Sesjonskaken er `Secure` når databasen er Postgres. Lokal kjøring mot SQLite, også med `FLASK_ENV=production`, lar kaken virke over `http://127.0.0.1`.

`scripts/cutover.py` er allerede kjørt mot Neon. Ikke kjør den på nytt. Den stopper selv hvis de nye tabellene allerede finnes. Nye kolonner og indekser, som `finale_bonus` og unik score per spiller og runde, legges på ved oppstart av appen.

## Database

Modellene ligger i `database.py`: `groups` med `password_hash`, `group_aliases`, `players`, `trips`, `trip_players`, `rounds`, `round_scores`, `golf_courses`, `course_tees`, `login_attempts`.

## Prosjektstruktur

```plaintext
golf/
├── app.py              # Flask-app og ruter
├── database.py         # SQLAlchemy-modeller
├── models.py           # HandicapError og WHS mottatte slag
├── scoring.py          # OOM og finale
├── gunicorn.conf.py
├── render.yaml
├── requirements.txt
├── requirements-dev.txt
├── static/
├── templates/
└── .env                # ikke committet
```

## Utvalgte ruter

| Sti | Merknad |
| --- | --- |
| `/` | Innlogging med gruppenavn og passord |
| `/drift` | Arrangør. Krever `ADMIN_SECRET`, ellers 503. Viser ikke tokenet. Sletting krever gruppenavnet |
| `/g/<slug>` | Gruppen. Uten sesjon kommer du til innlogging. `/g/<token>` åpner en gruppe uten passord |
| `/baner` | Felles baner. Åpen for alle. POST er begrenset |
| `/health` | Ingen database |

## Credits

Bygget av Gary Owen.
