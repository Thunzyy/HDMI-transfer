# Sender PC detail page

## Intent

Settings lists the sender PCs the receiver knows. Each one carries capture
settings and the result of the sender-side "Find best settings" calibration,
but the list only shows a one-line summary and an inline edit form. A detail
page per PC gathers its settings, its measured best settings with the last
run's candidate table, a way to test from there, editing and deletion.

## Goals

- Each row of the Settings "Sender PCs" list links to `/settings/sender-pcs/<id>`.
- The detail page shows and edits: name, capture device, profile, mode, bpc, fps.
- It shows the best settings found by "Find best settings": measured rate,
  date, chosen bpc/fps, and every candidate of the last run (`tuning_json`).
- It tests from the page: "Find best settings" and "Send a test file" open the
  Send page with this PC selected and the matching button ready and focused
  (`/sender?pc=<id>&tune=1`, `/sender?pc=<id>&trial=1`), to be clicked on the
  sender PC. One click (or Enter) starts it: browsers only grant fullscreen
  on a user gesture, and reloading the URL must not take the receiver again. Opened on the receiver, the page follows the run live from
  `/api/receive/status` (filtered on `sender_profile_id`) and reloads the best
  settings when a new measurement is saved.
- It deletes the PC (confirm, then back to `/settings`).

## Non-goals

- No receiver-only test (capture preview). HDMI is one-way: only the sender PC
  can emit test frames.
- A single test file run does not save anything on the profile.

## Anti-goals

- Filler copy, generic icons, check glyphs (lean-ui / antislop).
- A page that drifts from the shared shell (`shared.css`, header, sidebar).

## Approaches

1. **Static page served by Flask (chosen).** `sender-pc.html` in
   `src/web/static/`, vanilla JS over the existing JSON API, like
   `settings.html` and `history.html`.
2. Server-rendered Jinja template: the project renders no templates anywhere.
3. A panel inside `settings.html` (`#pc-<id>`): the request asks for a page.

## Design

- API: add `GET /api/sender-profiles/<id>` (404 when unknown).
- Route: `GET /settings/sender-pcs/<int:id>` serves `sender-pc.html`; the page
  reads the id from its path and shows a not-found state when the API 404s.
- Page: breadcrumb "Settings / <name>", cards "Settings" (editable, Save),
  "Best settings" (rate, date, bpc/fps, candidate table), "Test" (two links,
  live status line), and a danger "Delete sender PC" action.
- Send page: `sender-page.html` forwards its query string to the iframe.
  `app.js` reads `pc` (select this PC), `tune=1` (ready "Find best settings")
  and `trial=1` (ready a new "Send a test file" button: one trial with the
  saved bpc/fps, result shown in the sender PC info line).
- Settings list: rows become links; edit/delete icon buttons and the edit mode
  of the inline form go away; "Add sender PC" stays.

## Left to the builder

Exact copy, polling interval (~1.5 s), card layout at 375 px.
