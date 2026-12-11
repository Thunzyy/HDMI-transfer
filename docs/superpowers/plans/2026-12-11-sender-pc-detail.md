# Sender PC Detail Page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A page per sender PC at `/settings/sender-pcs/<id>`. It shows and edits the PC's settings, shows its measured best settings, starts tests on the Send page and follows them live, and deletes the PC.

**Architecture:** a static `sender-pc.html` served by Flask and written in vanilla JS over the existing `/api/sender-profiles` API, plus a new `GET /api/sender-profiles/<id>`. The Send wrapper forwards its query string to the sender iframe. `app.js` reads `pc`, `tune` and `trial` to start an action for a given PC.

**Tech Stack:** Flask, vanilla HTML/JS, `shared.css`, pytest, Selenium headless Chrome (`--browser`).

**Spec:** `docs/superpowers/specs/2026-12-11-sender-pc-detail-design.md`

## Global Constraints

- Shared shell: the same `<header id="header">` and `<aside id="sidebar">` nav as `settings.html`, with the Settings link `class="active"`.
- Lean UI: no icons on text buttons, no check glyph, no filler or reassurance copy. Any icon uses the project family (24 viewBox, stroke 1.75, round caps).
- Vocabulary: "Sender PC", "Mode" (Fountain/Sequential/Auto-detect), "Profile" (Speed/Balanced/Quality), "Encoding" (bpc), "Frame rate".
- `sender.html` is generated: after editing `app.js`, run `python tools/build_sender_html.py`.
- No AI attribution in commits or the PR.

## Review Focus

- Unknown or deleted id: the page shows a not-found state that links back to Settings, never a blank page or a JS error (browser test in Task 3).
- Never-tuned PC (`tuned_at` null, `tuning_json` null): the Best settings card shows one short line and no empty table (browser test in Task 3).
- PC name with HTML in it (`<b>x</b>`): rendered as text everywhere, never parsed (browser test in Task 3).
- Receiver busy with another PC: the live status ignores `/api/receive/status` when `sender_profile_id` differs (browser test in Task 3).
- `?pc=<unknown id>&tune=1` on the Send page: no tuning starts and the selection falls back as usual (browser test in Task 4).

---

### Task 1: API and page route

**Files:**
- Modify: `src/interfaces/web/routes_profiles.py` (`api_sender_profile` accepts GET)
- Modify: `src/interfaces/web/app_factory.py` (`_register_page_routes`)
- Create: `src/web/static/sender-pc.html` (placeholder shell, filled in Task 3)
- Test: `tests/test_web_profiles_api.py`, `tests/test_web_app_factory.py`

**Interfaces:**
- Produces: `GET /api/sender-profiles/<int:id>` → 200 with the profile dict (as in the list), or 404 `{"error": "Unknown sender PC"}`. `GET /settings/sender-pcs/<int:id>` → 200 `text/html` (`sender-pc.html`) for any id.

- [ ] **Step 1: Failing tests.** `test_get_single_profile` (create → GET returns the same `name`, `bpc`, `tuning_json`); in `test_unknown_profile_returns_404`, add `client.get("/api/sender-profiles/99").status_code == 404`; `test_sender_pc_page_route` (`/settings/sender-pcs/3` → 200 and `b'id="senderPcPage"'` in the body).
- [ ] **Step 2:** `python -m pytest -q tests/test_web_profiles_api.py tests/test_web_app_factory.py`. Expected: the new tests FAIL.
- [ ] **Step 3:** Add GET to the methods and return `jsonify(store.get(profile_id))`. Add the route `sender_pc_page(profile_id: int)`. Create the shell HTML with `<main id="center" data-page="senderPcPage">` … (the test checks `id="senderPcPage"` on the page container).
- [ ] **Step 4:** Rerun. Expected: PASS.
- [ ] **Step 5:** Commit `feat(settings): serve a sender PC by id and its detail page route`.

### Task 2: Send page forwards query, sender reads pc/tune/trial

**Files:**
- Modify: `src/web/static/sender-page.html`: an inline script sets `sender-frame.src = "/sender/app" + location.search`.
- Modify: `src/interfaces/browser_sender/app.js` (`applyUrlParams`, `loadSenderPcs`, new `runTestFile()`), then regenerate `sender.html`.
- Test: `tests/browser/test_sender_calibration.py`

**Interfaces:**
- Produces: URL params on the sender app: `pc=<id>` selects that PC when it exists, taking precedence over localStorage. `tune=1` calls `findBestSettings()` once the PCs have loaded. `trial=1` calls `runTestFile()`: one `runTrial({bpc: pc.bpc, fps: pc.fps || <detected/profile fps>})` inside the same tuning guard (fullscreen, then restore the user's file). It writes the result to `senderPcInfo` as `Test file: <rate>` or `Test file failed: <reason>` and PUTs nothing.

- [ ] **Step 1: Failing browser tests** (same fake-receiver pattern as `test_find_best_settings_measures_candidates_and_saves_the_fastest`, profiles 7 and 9):
  - `test_url_pc_and_tune_start_tuning_for_that_pc`: `?pc=9&tune=1` → `senderPcSelect.value == "9"` and every `/api/receive/start` body has `profile_id == 9`.
  - `test_url_trial_runs_one_test_and_saves_nothing`: `?pc=7&trial=1` → exactly one start with `trial: true` and `bpc == 1` (pc.bpc), zero PUTs, and `senderPcInfo` starts with `Test file:`.
  - `test_url_unknown_pc_starts_nothing`: `?pc=99&tune=1` → zero starts after 2 s.
- [ ] **Step 2:** `python -m pytest -q tests/browser/test_sender_calibration.py --browser -k url`. Expected: FAIL.
- [ ] **Step 3:** Implement, then run `python tools/build_sender_html.py`.
- [ ] **Step 4:** Rerun the 3 tests and the whole file. Expected: PASS. Also run `python tools/build_sender_html.py --check`, which should print "up to date".
- [ ] **Step 5:** Commit `feat(send): open the sender on a sender PC with tune or trial from the URL`.

### Task 3: Detail page

**Files:**
- Modify: `src/web/static/sender-pc.html`
- Test: `tests/browser/test_sender_pc_page.py` (real Flask app with `make_server`, `create_app(runtime=False)`, state dir in `tmp_path`, profiles created via the API, `/api/receive/status` and `/api/devices` stubbed as in `test_receiver_segments.py`).

**Interfaces:**
- Consumes: Task 1 endpoints; `PUT`/`DELETE /api/sender-profiles/<id>`; `/api/devices?cached_only=1`; `/api/receive/status` (`state`, `trial`, `sender_profile_id`, `speed_kbps`, `sha256_ok`, `progress`).
- Element ids (tests use them): `pcTitle`, `pcForm`, `pcName`, `pcDevice`, `pcProfile`, `pcMode`, `pcBpc`, `pcFps`, `pcSave`, `pcFormStatus`, `bestRate`, `bestMeta`, `tuneTable`, `tuneLink`, `trialLink`, `liveStatus`, `deleteBtn`, `notFound`.

- [ ] **Step 1: Failing tests:**
  - `test_shows_settings_and_best_settings`: tuned PC (bpc 2, fps 60, tuned_kbps 1234.5, tuning_json with one ok, one failed and one skipped candidate) → `pcTitle` = name, `pcBpc` value `"2"`, `bestRate` text `1.21 MB/s`, `tuneTable` has 3 rows, `tuneLink` href ends `/sender?pc=<id>&tune=1`, `trialLink` ends `&trial=1`.
  - `test_untuned_pc_has_no_table`: `tuneTable` hidden or absent, `bestMeta` non-empty.
  - `test_edit_saves_via_put`: change `pcBpc` to 3 and the name, then submit → GET returns `bpc == 3` and the new name, and `pcTitle` is updated.
  - `test_delete_confirms_and_returns_to_settings`: click `deleteBtn` (confirm stubbed true) → URL path `/settings`, GET → 404.
  - `test_unknown_id_shows_not_found`: `/settings/sender-pcs/999` → `notFound` visible with a link to `/settings`.
  - `test_name_is_text_not_html`: name `<b>x</b>` → `pcTitle.textContent == "<b>x</b>"`, no `<b>` element.
  - `test_live_status_follows_this_pc_only`: stub status `{active:true, trial:true, state:'receiving', sender_profile_id:<other>}` → `liveStatus` shows idle copy; switch to this PC's id → the text contains `Testing`; then `{state:'complete', trial:true, sha256_ok:true, speed_kbps:900, sender_profile_id:<id>}` → the text contains `900 KB/s`.
  - `test_mobile_375_no_horizontal_scroll`: window 375×812 → `document.documentElement.scrollWidth <= 375`.
- [ ] **Step 2:** `python -m pytest -q tests/browser/test_sender_pc_page.py --browser`. Expected: FAIL.
- [ ] **Step 3:** Build the page: shell from `settings.html`; a `center-top` with a breadcrumb back link to Settings and an `h1#pcTitle`; cards with `setting-group`. Poll status every 1500 ms; when the status goes from a trial to idle/complete for this PC, refetch the profile so the Best settings card picks up a new `tuned_at`. Render everything with `textContent`.
- [ ] **Step 4:** Rerun. Expected: PASS.
- [ ] **Step 5:** Commit `feat(settings): add the sender PC detail page`.

### Task 4: Settings list links to the page

**Files:**
- Modify: `src/web/static/settings.html` (`render()`, the form's edit mode, the click handler)
- Test: `tests/browser/test_sender_pc_page.py`

- [ ] **Step 1: Failing test** `test_settings_rows_link_to_detail`: `/settings` with one PC → `#senderProfileList a.profile-item` href ends `/settings/sender-pcs/<id>`, and there is no `[data-edit]` or `[data-delete]`.
- [ ] **Step 2:** Run it. Expected: FAIL.
- [ ] **Step 3:** Render each row as `<a class="profile-item" href=…>` with a trailing chevron-free layout. Remove `ICONS`, `data-edit`/`data-delete`, `editingId` and the edit branches. The form only creates.
- [ ] **Step 4:** Run the whole suite: `python -m pytest -q` and `python -m pytest -q tests/browser --browser`. Expected: PASS.
- [ ] **Step 5:** Commit `feat(settings): open a sender PC from the list`.

### Task 5: Verify and ship

- [ ] Run the `hdmi-web-test` preview and check `/settings` → click a PC → the detail page, at desktop width and at 375 px, with screenshots. Console has no errors.
- [ ] Push the branch and open a PR against `main` with the spec link, a summary and the test evidence.
