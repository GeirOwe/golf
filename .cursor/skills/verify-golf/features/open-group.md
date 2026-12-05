# Open or create a group

Home is the login page. It asks for `Gruppenavn` and `Passord`, and it keeps the link section `Lenken til gruppen`. It does not list groups. An organizer signs in at `/start` and creates a group. The browser is not inside the group until you log in with the password, or until you open the token link while no password is set.

## Sub-features

- `gate-open` pastes a token link and opens that group.
- `group-create` saves a group name and an optional password.
- `group-login` opens `/g/<slug>` with `Gruppenavn` and `Passord`.
- `group-closed` shows that a logged-out `GET /g/<slug>` does not show the group.
- `group-empty` shows the new group with no player sentence and `Ingen turer ennå.`

## How to get to it (user POV)

- Open `/`. The heading is `Innlogging`. Use `Gruppenavn` and `Passord`, then `Fortsett`.
- On the same page, use `Lenken til gruppen`, then `Åpne`, when you have a token link.
- Open `/start`. If `Kode` is shown, enter it and choose `Fortsett`.
- On `Start`, fill `Gruppenavn`, optionally `Passord`, and choose `Opprett gruppe`.

## Driving it with cursor-ide-browser

Preconditions:

- `verify-golf doctor` has `ok=1` and `isolated=sqlite` for this run.
- `ORGANIZER_SECRET` is `verify-secret`. A cookie from an earlier run on `127.0.0.1` with the same `FLASK_SECRET_KEY` skips `Kode` and shows the group form immediately.

- Action: create a group without a password. On `/start`, fill `Gruppenavn` with `Lisboa`, leave `Passord` empty, and choose `Opprett gruppe`. Result: the address is not a page whose heading is `Lisboa`. Go back to `/start`. The list shows `/g/` followed by the token, and it does not say `Passord satt`.
- Action: open that group from the token. On `/`, fill `Lenken til gruppen` with the token path `/g/<token>` and choose `Åpne`. Result: the heading is `Lisboa`, and the page says `Ingen turer ennå.`
- Action: create a group with a password. On `/start`, fill `Gruppenavn` with `Fjord` and `Passord` with `hemmelig`, and choose `Opprett gruppe`. Result: you are not inside the group. A logged-out request to `/g/fjord` does not show the heading `Fjord`.
- Action: log in. On `/`, fill `Gruppenavn` with `Fjord` and `Passord` with `hemmelig`, and choose `Fortsett`. Result: the address is `/g/fjord`, and the heading is `Fjord`.

## Gotchas

- A missing page has the title and heading `Fore!` and the sentence `Du er out of bounds - siden du leter etter finnes ikke.` The home heading is `Innlogging`. The link section still says `Lenken til gruppen`.
- The document title is not `Hjem - Lisboa Høst`.
- Creating a group does not print the URL. With no password, copy the token path from `/start`. With a password, `/start` says `Passord satt` and does not show the token.
