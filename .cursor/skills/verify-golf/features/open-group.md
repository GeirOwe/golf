# Open or create a group

Home is the login page. It asks for `Gruppenavn` and `Passord`. It does not list groups and it has no link field. An organizer signs in at `/start` and creates a group. The create form includes `Passord`. The browser is not inside the group until that login succeeds.

## Sub-features

- `group-create` saves a group name and a password.
- `group-login` opens `/g/<slug>` with `Gruppenavn` and `Passord`.
- `group-closed` shows that a logged-out `GET /g/<slug>` does not show the group.
- `group-empty` shows the new group with no player sentence and `Ingen turer ennå.`

## How to get to it (user POV)

- Open `/`. The heading is `Innlogging`. Use `Gruppenavn` and `Passord`, then `Fortsett`.
- Open `/start`. If `Kode` is shown, enter it and choose `Fortsett`.
- On `Start`, fill `Gruppenavn` and `Passord`, and choose `Opprett gruppe`.

## Driving it with cursor-ide-browser

Preconditions:

- `verify-golf doctor` has `ok=1` and `isolated=sqlite` for this run.
- `ORGANIZER_SECRET` is `verify-secret`. A cookie from an earlier run on `127.0.0.1` with the same `FLASK_SECRET_KEY` skips `Kode` and shows the group form immediately.

- Action: create a group with a password. On `/start`, fill `Gruppenavn` with `Fjord` and `Passord` with `hemmelig`, and choose `Opprett gruppe`. Result: you are not inside the group. A logged-out request to `/g/fjord` does not show the heading `Fjord`.
- Action: log in. On `/`, fill `Gruppenavn` with `Fjord` and `Passord` with `hemmelig`, and choose `Fortsett`. Result: the address is `/g/fjord`, and the heading is `Fjord`.

## Gotchas

- A missing page has the title and heading `Fore!` and the sentence `Du er out of bounds - siden du leter etter finnes ikke.` The home heading is `Innlogging`.
- The document title is not `Hjem - Lisboa Høst`.
- Creating a group does not print the token. `/start` says `Passord satt` and does not show the token.
- Do not submit `Slett gruppe`.
