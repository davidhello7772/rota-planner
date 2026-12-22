# Rota Planner — guide for AI agents (and new developers)

Read this before changing anything. `ARCHITECTURE.md` has the module map and
the reasons behind the design; `README.md` is the user's guide.

## What this is

A local program that helps one coordinator prepare the monthly service rota
of a residential centre: ~90 people, ~45 tasks in 9 areas, availability
collected with a form, events and retreats, printouts to pin up. It replaces
a Google Sheet. The user is not a programmer.

## Rules that are not negotiable

1. **Personal data never leaves this computer, except where the coordinator
   chose.** No CDN, no fonts or scripts from outside, no telemetry, and no
   network call other than the three named below. The server listens on
   127.0.0.1 and answers this computer only (`server.is_loopback`, checked
   first on every request): other computers share the data through sync,
   never by connecting to the server. Do not add a way in from the network
   (no password screen, no other addresses). The only data that leaves
   the data folder is the **sealed** sync file (and the pen note), put in the
   place the coordinator chose: a shared folder, a WebDAV server, or their
   Google Drive through their own Google script. There
   are three outgoing connections, all optional. Two go to a server the
   coordinator set up, encrypted with the certificate checked (`tls.py`):
   the e-mail (`mail.py`: a mail server, or the coordinator's own script at
   script.google.com), only when they press Test or Send (names, shifts
   and each person's address then pass through that provider); and the meeting place
   (`places.py`: the WebDAV server, or the coordinator's own script at
   script.google.com, `appscript.py`), talked to in the background by the
   courier (`sync.py`), which only ever receives sealed files. The third asks the program's own
   repository on GitHub whether a newer version exists (`updates.py`: a
   `git fetch`, once a day unless turned off in Settings, or on "Check now");
   it sends nothing about the data, and nothing is ever installed without
   the coordinator's yes. Do not paste real names, phone numbers,
   e-mail addresses or comments into prompts, commits, tests, screenshots or
   issue text.
2. **Never read the real data to develop or test.** `data/` (git-ignored),
   backup copies and any spreadsheet in the user's Downloads folder are real
   people. Use `--demo` data (an invented centre and invented people) or the
   tiny set in `tests/helpers.py`. If you must check an import of a real file,
   print totals only, never rows.
3. **Python standard library only**, Python ≥ 3.9. There is no pip, no venv,
   no node on the user's machine. No build step, no framework, no bundler.
   (3.9 means: no `match`, no `X | Y` unions at runtime, no
   `zip(strict=)`, no `ignore_cleanup_errors`, no `datetime.UTC`.)
4. **All rules and numbers are computed in Python.** The JavaScript only
   displays what the server sends. Never re-implement a rule in JS.
5. **Text is never HTML.** In the interface build DOM with `h()` (`web/js/dom.js`),
   which inserts text nodes; never `innerHTML`, `insertAdjacentHTML`,
   `document.write`, inline `style="…"` or inline scripts (the
   Content-Security-Policy forbids them; set styles through CSSOM
   `el.style.setProperty`). In printed documents use `el()` from
   `exporters/html.py`, which escapes everything.
6. **Notes are for practical matters only, never health.** A note on a
   placement (`Assignment.note`, max 60 characters) is printed with the name;
   a person's note (`Person.note`) is seen by everyone who uses the program.
   The screen says so next to each. Do not add any other free-text field
   about a person without the same warning.
7. **Availability comments are sensitive** (they can mention health). They are
   deleted when the month is over, on request, or (offered, ticked by
   default) when the rota is published for the residents, from the month
   file, its backups and the undo history
   (`App.forget_comments`). Never copy them anywhere else (exports, logs,
   printouts, versions), and never into the sync file once the month is over.
8. **E-mail addresses are kept only to send each person their schedule.**
   A person's address (`Person.email`, see `emails.py`) lives in
   `people.json` only, so also in a backup copy and in the sealed sync file
   to the other computers. It is kept only when the coordinator chose it
   (typed in the person's card, or "Keep" ticked in an import or a sending),
   and is shown only there and in the e-mail windows: never in a month file,
   a printout, an export (.xlsx, .ics, PDF), a version, the undo history or a
   log, and it crosses the network only as the recipient of that person's
   own message. Its one-way fingerprint (`Person.email_fp`) is kept beside it
   to recognise replies to the availability form (older data may hold a
   fingerprint only, until the address is given again). Forgetting or
   replacing an address also removes it from the earlier copies of
   `people.json` and the copies kept before an import (`Store._write`,
   `emails.scrub`), whoever wrote the change (a screen, sync).
9. **Passwords and keys are never sent to the screen** and never leave the
   data folder: the sync key and the WebDAV app password in `sync.json`, the mail account's app password in
   `mail.json` (these must stay readable to log in: private files of this
   computer, never exported or synchronised). The WebDAV password is sent
   only to the server it belongs to: https only, no redirect followed.
   One exception, by design: the key of a Google script is shown inside the
   script the coordinator pastes at Google (`Sync.drive_script`, `Mail.script`).
   It is worked out from the sync key (or made at random for the e-mail when
   there is none) and gives neither that key nor the pairing code; it
   never travels afterwards (requests are signed with it), and Google's one
   redirection to `script.googleusercontent.com` is the only one followed.

## Run, test, try

```bash
python3 run.py --demo                 # demo data in ./data-demo, opens the browser
python3 run.py --demo --reset-demo    # rebuild the demo data first
python3 run.py --data /some/folder --port 8790 --no-browser   # isolated copy for trials
python3 -m unittest discover -s tests -t .                    # all tests (must stay green)
python3 -W error -m unittest discover -s tests -t .           # also fail on warnings
```

The program prints its address with a session token (`?t=…`); the token is
kept in `<data folder>/.session-token`. To try a change in a browser, start
an isolated copy on another port with a throwaway `--data` folder, never the
user's `data/`. Python changes need a restart; JS and CSS only a page reload.

When you stop a server you started, kill **that PID only**. Never `pkill -f`
or kill by pattern: the user's own browser and tools match more patterns
than you expect, and your own shell command line usually contains the pattern.

## Where things are

```
rotaplanner/
  model.py          records (dataclasses) + JSON round trip; SCHEMA_VERSION
  store.py          the data folder: atomic writes, backups, MIGRATIONS
  demand.py         how many people each task needs each day (and an event's number for a usual task)
  eventdays.py      the "Event day" numbers of older files, carried over to the events where records are built
  schedule.py       a month's assignments, indexed; a task "as it is on a day"
  eligibility.py    RULES: who may do what, and how good a choice they are
  checks.py         state of each assignment (ok / warn / conflict / forced / guest)
  months.py         assign, clear, regular week, one-day changes
  month_setup.py    new month, events (also over two months), closures, event tasks, events' numbers for usual tasks
  availability.py   reading the form's replies (e-mail fingerprint, then name); comments and their deletion
  emails.py         e-mail addresses as one-way fingerprints only
  erasure.py        deleting someone for good: records and stored documents ("Former resident")
  retention.py      how long past months are kept: which months expired, which removed people no month needs
  sync.py           several computers: one sealed file each, version vectors, the courier, the pen
  places.py         where the computers meet: a shared folder, a WebDAV server or Google Drive (list, read, write, delete)
  appscript.py      the coordinator's own Google scripts (Drive, e-mail): signed calls; scripts/ holds what they paste
  tls.py            encrypted connections with the certificate checked (mail, WebDAV, Google)
  mail.py           optional: e-mailing each person their schedule
  updates.py        is there a newer version (git fetch), and installing it on a yes
  desktop.py        the program on this computer: uninstalling from the window, the old Update icon
  editing.py        set-up changes: people, tasks, event types, print templates…
  taskcopy.py       copying or moving tasks between the usual tasks and an event (or an event type)
  solver.py         prefill, rebalance, shortages, ideas
  workload.py       a person's hours against their target: every figure and sentence (3.3 / 3.5 h a week)
  report.py tips.py view.py   what the Check screen, the Assistant and the grid show
  transfer.py       all data in one file (move to another computer)
  exporters/        printed documents, versions, personal rotas, .ics, .xlsx, PDF
  people_import.py xlsx_read.py   a list of people from a spreadsheet; reading .xlsx safely
  app.py            every action of the program (state in memory, undo, saving)
  history.py        each month's undo and redo: named steps, packed, in memory only
  server.py         HTTP: static files, JSON API, print pages
  demo.py           demonstration data
  instance.py       one Rota Planner per data folder: the lock, the wake-up door
  service.py        the web server, started and stopped on demand
  window.py paint.py   the control window (Tk) and its smooth shapes and icon
  web/              index.html, css/, js/ (see below)
tests/              unittest, one file per area; helpers.py is the shared tiny data set
install-rota-planner.sh   Mac/Linux installer and updater (one file, outside the program)
```

Front end (`rotaplanner/web/js`): `main.js` (shell, routes, shortcuts),
`state.js` (the single state object; `setUi` = remembered preferences,
`setSession` = this visit, `setMonth`), `actions.js` (every change to the
rota goes through here: toast with Undo, "assign anyway"; undo, redo and
going back, `undoTarget`, `changed`, `afterRestore`), `history.js` (Recent
changes: the list of a month's steps), `api.js`,
`components.js` (inputs, dialog, drawer), `build/` (the rota grid and its
side panel), `pages/` (one module per screen; `pages/tasks.js` is the shell
of the board of Tasks & Areas, drawn by `pages/tasks-usual.js` and
`pages/tasks-event.js`), `taskform.js` (the form of a task: usual, of an
event, of an event type), `copytasks.js` (the window "Copy or move tasks",
from a board or from a task's form), `events.js` (Event settings, an event as the board
shows it), `eventneed.js` (a usual task's number during an event),
`origin.js` (where an event's task comes from: the marks and their legend),
`skills.js` (the Skills window, "Skill needed"), `schedules.js`, `googlescript.js` (the steps at Google shared by both scripts), `mailer.js` / `syncsetup.js` / `backup.js` / `updates.js` (the
e-mail, several computers, backup-copy and version lines of Settings, and
their windows), `sync.js` (other computers: the cloud in the top bar, the
pen, the banners, choosing between versions), `ui.js` (toast, menu, copy,
`settingsLink`, `openBoard`), `help.js` +
`help-content.js`, `print-page.js` (runs on the print pages only).

## How a change usually goes

1. Domain function in the right module (pure, no I/O), with a test.
2. A method on `App` (`app.py`): changes to a month go through
   `self._change(month_id, fn, label=…)` so they are undoable, saved, and
   rolled back if `fn` raises. Every step has a name in plain words (`label`:
   a string, or a function called after the change; never a comment, a note
   or an address); `tests/test_undo.py` fails on a step still called
   "Change". Nothing is recorded or saved when the month did not really
   change. Catalog/settings changes save with `_save_setup`.
3. A route in `server.py` (`MONTH_ACTIONS`, `SETUP_ACTIONS` or `build_routes`).
4. The screen: call it from `actions.js` (rota) or the page module, then
   re-render from state. Reuse `components.js`; colours, sizes and spacing
   come from the tokens at the top of `web/css/app.css` (light and dark).
5. Words for the user: plain English, no jargon; add or adjust the help in
   `web/js/help-content.js` when a screen or a concept changes.

Recipes:

- **A new rule** (who may do what): a function in `eligibility.RULES`
  returning a `Finding` (block / warn / note) or `None`; test in
  `tests/test_rules.py`. The picker, the checks and the solver all use it.
- **A new field on a record**: add it to the dataclass with a default. If
  old files must be transformed (not just defaulted), bump
  `model.SCHEMA_VERSION` and add a step to `store.MIGRATIONS` (keyed by the
  version it upgrades *from*), with a test like `OlderFilesTest`. A step of
  `store.MIGRATIONS` may transform a document only when no other computer
  can hold the old form: documents travel and are compared by content
  (`sync.rank`), so a field that is renamed or re-expressed is read where
  the record is built (`from_dict`, by the presence of the old key, never by
  the version number, without changing the dict), as for the monthly targets
  of format 5 (`Person.from_dict`, `Settings.from_dict`) and the "Event day"
  numbers of format 10 and before (`eventdays.py`, from `Month.from_dict`,
  `Catalog.from_dict`, `ConfigTemplate.from_dict`). A field that an
  older program would silently drop when saving also bumps the version, with
  a step that changes nothing, so that an older copy refuses the newer files
  (format 7: `Event.needs`, `EventType.needs`; format 8: `Person.email`;
  format 9: `people.json`'s `erased`; format 10: `Settings.keep_past_months`,
  `Person.removed_on`; format 11: no more "Event day" number, which an older copy
  would offer again).
- **A new printed document**: a function in `exporters/documents.py`
  returning a `Document`, a `kind` in `App._document_body`, styles in
  `web/css/print.css`, a card in `web/js/pages/publish.js`.
- **A new screen**: a module in `web/js/pages/` exporting `mountX(container)`
  that returns `{ render }`; register it in `SCREENS` in `main.js`; add its
  entry to `SCREENS` in `help-content.js`.

## Vocabulary (use these words, in code comments and on screen)

| Word | Meaning |
|---|---|
| area | Kitchen, Dining room, Cafe… (a group of tasks, with a colour) |
| task | something to do at a time of day; needs N people on given days |
| shift | one task on one day; it has one or more *places* (positions) |
| slot key | `"<task id>|<date>|<position>"`, the identity of one place |
| regular | someone who does the same task on the same weekday |
| target | the hours a week a person is expected to give, on average over the month (`Person.target_hours_per_week`, else `Settings.default_target_hours_per_week`); the month's figure is worked out (`Schedule.target`); "at most" is a limit, another thing |
| event / event type | a retreat, festival…; its type holds the tasks and the numbers each new event of the type starts with |
| event task | a task of one event (`Task.event_id`), needed on some of its days |
| event's number | the people a usual task needs a day during one event (`Event.needs`; 0 is "not needed"); its type remembers it for new events (`EventType.needs`) |
| Event settings | the one small window of an event: name, type, days; "See or change its tasks" opens the board on it |
| **the board** | Tasks & Areas: two sides, the month at the top / the typical month with the event types; "Show" chooses the usual tasks, an event or an event type |
| **rota to fill** | the Build screen: always shows every task, event tasks included (the same task of several events shares one line) |
| **printed main rota** | the month grid on paper; an event's tasks are on it only if the event says so (`Month.on_main_rota(task)`) |
| event rota | one event day by day; always shows all its tasks |
| print template | a saved way to print the main rota: paper, areas, options |
| version | the rota as given to someone (`Version.audience`): the manager, to check, or the residents, published; later changes are marked ● |
| phase | where a month stands: draft, with the manager, corrections, published, adjusted (`versions.phase`) |
| highlighted | an open shift marked "to fill when possible"; printed "Sign up" |
| assigned anyway | a rule knowingly overridden, with an optional reason |
| other computers | other copies of the data, kept in step through a **meeting place** |
| meeting place | where each computer puts its sealed file: a WebDAV server, Google Drive (through the coordinator's own Google script) or a shared folder |
| pairing code | the code typed on every computer; the sync file's key comes from it |
| unit | what sync keeps whole: People, Tasks & areas, Settings, Saved task templates, each month |
| in sync / to get / sent / both changed | the state of a unit among the computers |
| the pen | the right to change the data: one computer at a time holds it; the others look |
| ask to edit / hand over | another computer asks for the pen; the holder sends its changes, then lets go by itself |
| courier | the background thread that sends this computer's file and fetches the others' |
| backup copy | everything in one file (`transfer.py`), saved and restored from Settings; not the same as several computers |

Never blur "rota to fill" and "printed main rota": that confusion already
cost a bug report.

## Things that are easy to get wrong

- **A month owns its tasks.** `Month.areas/tasks` are copies; the catalog is
  the "typical month". Changing one never rewrites the other. Event tasks
  live in the month, and are copied to the other month of an event that runs
  over two (`month_setup.sync_item`), under the same ids.
- **A shift belongs to the month of its date.** The Event view can show days
  of another month: actions must target `monthOf(date)` (`actions.js`), and
  the other month's view lives in `state.session.otherMonths`.
- **Demand has four layers**: the task's own number, by weekday only
  (Monday to Sunday; a task of an event only on the days of its event it is
  set for); an event's number for a usual task (`demand.event_need`: exactly that
  many on the event's days, the larger when two events name it); closures; a
  number typed for one day. Every consumer reads `demand.required` (or
  `demand.rule_headcount` before closures and numbers typed); "usually" on
  screen is made in Python (`month_setup.usually_text`, `demand.day_need`,
  and `month_setup.during_events` for what the events say in a task's form).
  A lower number settles the placements (`month_setup.settle_places`): people
  move down, regular-week placements beyond it are taken off (kept for Undo),
  hand-made ones stay, also in the other month of an event over two
  (`sync_item`). Older files had an "Event day" number (`headcount["event"]`)
  and days made event days by hand: `eventdays.py` carries them over to the
  events, the event types and numbers typed for one day, so a rota already
  made needs the same people. It keeps its own private copy of the old rule:
  do not "simplify" it into a call to `demand.py`, or old files would change
  meaning whenever demand changes.
- **The same task of several events is one line** (hot chocolate on the first
  day of each retreat), on the rota to fill and on paper. One rule,
  `month_setup.shared_lines`, used by `exporters/documents.month_rota_rows`
  (printed main rota, weekly sheets, Excel) and `view.month_view` (each task's
  `line`, a day's `line_time` when it is at another time, the line's
  `line_need`). The grid groups by the `line` the server sends and every chip
  keeps its own task id: each event still owns its copy. The Event view never
  joins.
- **The board follows the month at the top.** Tasks & Areas reads
  `state.session.tasksLens`; `openBoard(lens)` (`ui.js`) is the one way
  another screen asks for it. An event and an event type are drawn by the
  same code (`eventBoard(subject)`): a change for one must be thought out for
  both. The board's data (`session.config`, with the month's events through
  the same `App._event_json` as Set up) is asked again at each visit and
  after each change to the month (`changeMonth` in `actions.js`).
- **"Also for every new <Type>" changes two things**: the month (a step,
  undoable), then the catalog (saved at once, not undone). An event's task
  is linked to its type's by NAME (`month_setup._same_name`); a number for
  a usual task by the task's id (the same in every month).
- **Copying or moving tasks goes through `taskcopy.py`, for both sides.** A
  place is the usual tasks or one event of the same month (typical side: the
  usual tasks or one event type); never across sides. Move archives a usual
  task (never deleted: the regular week and events' numbers refer to it) and
  removes an event's or a type's, with whoever was placed on it; in a month
  it is one step (`App.copy_tasks`, spread to an event over two months), in
  the typical month saved at once (`App.copy_setup_tasks`). Every sentence of
  the window, and what a copy becomes, comes from `taskcopy.choices`.
- **Rules see the nearby days of the months next door.** Wherever rules are
  evaluated, `Schedule(..., around=App._around(month_id))` gets the month
  before and after (read only, never changed); a night on the 31st clashes
  with a morning on the 1st, and a week (Monday to Sunday) counts across two
  months. Those shifts never count in the month's own totals, slots or
  statuses. A new place that evaluates rules must pass `around` too.
- **Parts of the day**: morning before 14:00, afternoon 14:00–17:00, evening
  after 17:00 (`editing.periods_for_times`). A part counts when the task
  spends at least half an hour in it (14:00–17:15 is not an evening task).
  The task form asks the program (`/api/tasks/times`); it does not work this
  out itself. A task can cover several, or be "any time".
- **Undo snapshots are whole months**, packed (zlib of JSON) in
  `App.history` (`history.py`), in memory only. Anything that must really
  disappear (comments) has to be scrubbed from them, through
  `History.scrub` (both lists), and from `backups/` too; a plain text search
  does not see inside a packed snapshot. Undo covers a month's rota only:
  People, Regular week, Settings and the typical month have none, and the
  arrows say so there. A step that accepted suggestions keeps those waiting
  (and what was said beside them), so undoing it shows them again. An
  event or closure over two months: an undo spreads to the other months only
  those its own steps changed (`Step.linked`; any other keeps its current
  form, `App._settle_linked`), and puts back there the placements its spread
  had taken off (`Step.removed`, `month_setup.put_back`), never recording a
  step in the other month.
- **Deleting someone for good reaches every copy.** `App.erase` (only for
  someone removed from the list, never undone) changes the records through
  `erasure.erase` (their places of past days become a guest "Former
  resident", note dropped, and those from today on become open; versions'
  labels follow, by their name or, at their places, by a name nobody on the
  list has), then
  `transfer.scrub_people` rewrites the backups of every file and the
  `before-*.zip` safety copies with `erasure.scrub_document`, and the undo
  history of every month is dropped (labels name people). `people.json`
  keeps their ids in `"erased"` (`Store.erased`; `save_people` never drops
  it): it is the only signal another computer acts on, when it takes a
  People list without a choice (`sync._erased_people`, in `Sync._take`).
  Never read a mere absence from a list as a deletion: an older copy put back
  elsewhere would wipe this computer's copies to go back to. Someone in that
  list who comes back (an import, a version kept by a choice elsewhere) is
  deleted again (`App._erase_again`). A new place that keeps a person's id
  or name must be added to both functions of `erasure.py`.
  **A month past the retention period goes the same way**
  (`Settings.keep_past_months`, `retention.py`, `App.apply_retention`): its
  file and backups (`Store.delete_month`), its folder in the exports folder,
  its entry in each `before-*.zip` (`transfer.forget_months`, through
  `Store.rewrite_safety_copies(drop=…)`), its undo history and its cached
  suggestions; then the people removed from the list 30 days ago or more
  (`Person.removed_on`) whom no month kept and no regular needs (`retention.orphans`) go through `App.erase`, only on a
  computer that may edit (else it takes that computer's list). It runs at
  start, after an import, after Settings are taken from another computer,
  when the period is saved (a shorter one answers 409 with `confirm` until
  the body's `confirmed` repeats the warning shown), and on the first request of a new day
  (`App.daily`, called by `server._api`); a page opening is told once
  (`bootstrap(notice=True)`). Each computer applies the rule itself: sync
  never sends, lists, offers or takes a month older than this computer's
  period (`sync._too_old`, in `Sync._local` and `Sync._units`), so an old
  month is not brought back by a computer that has not applied it yet. A
  new place that keeps a month's data must be added to `apply_retention`. Nothing goes while
  the newest month is long past (`retention.up_to_date`: a wrong clock).
- **Print pages take the token in the address** (`/print/<month>/<kind>?t=…`)
  because a new tab cannot send a header. API routes take it in the
  `X-Rota-Token` header only.
- **The main rota is fitted to its paper by `print-page.js`**, which also
  cuts A2/A1 posters into A3 sheets. The same script is inlined into the
  stand-alone HTML used for PDF. Test print changes in the print preview.
- **Sync never mixes inside a unit, and never chooses between versions by
  itself.** What another computer has newer, and this one did not touch, is
  taken automatically (`Sync.apply_automatic`, with a safety copy); several
  different versions are always the coordinator's choice. Only the courier
  (`Sync.exchange`) talks to the meeting place, never with a lock on the data
  held; the screens read the local mirror (`data/sync-cache/`) and never wait
  for a server. Lock order: `app.lock`, then `sync.lock`. Any new data file
  must be added to `transfer.TOP_LEVEL` (so it is exported, checked and
  synchronised) or deliberately kept local like `sync.json` and `mail.json`.
- **A call to the Google script costs a second or more.** `DrivePlace` and
  `scripts/drive.gs` keep them few (contents come with the listing, the
  listing comes back with a write, the script keeps its own list of files);
  `tests/test_sync_many.py` and `tests/test_places.py` count the calls.
  `tests/appscript_fake.py` stands in for the scripts in the Python tests,
  and must be changed with them; the scripts themselves are run by Node,
  where Node is installed (`tests/drive_script_cases.js`,
  `tests/mail_script_cases.js`, skipped otherwise: add a case there for
  whatever a script must get right). Every script shares its door
  (`scripts/door.gs`: who is let in), added by `appscript.script_source`. A change to `drive.gs` is
  also tried on a real Google account before it is called done, and needs the coordinator to
  paste and deploy again: bump `VERSION` there and `DrivePlace.DRIVE_VERSION`
  when an older script would no longer do.
- **The 25 % ceiling is the suggestions' own, not a rule.** `solver.prefill`
  takes nobody past `SUGGEST_UP_TO` × their target (`ceiling=`); it is not
  in `eligibility.RULES`, and the picker, the checks, Ideas, Not enough
  people and Rebalance do not use it (by hand the coordinator places whoever
  they want). `solver.prefill` returns three things: `(proposals, left,
  report)`; the report (what stays open and why, every sentence made in
  Python) waits beside the suggestions in `App._suggested` and goes in the
  month view as `"suggested"`. "Suggest for these too" is the same prefill
  with `"beyond": true`: no ceiling, the waiting suggestions `held` (their
  shifts stay filled; the repair may give one to someone else, the
  improvement leaves them alone) and returned again with the new ones.
- **Hours a week come from one place.** A target is hours a week, on
  average; what is judged is the month's average: its hours over the weeks
  that count (`Schedule.week_average`: the month's days ÷ 7, less the time
  someone is away when Settings says so). The rules and the solver compare
  through the month's figure (`Schedule.target`), which comes to the same.
  Every figure and sentence about someone's hours against their target is
  made by `workload.py` (`summary`, `reason`, `over_target_text`…) and sent
  to the screen: a screen never divides hours by a target, and `3.3 / 3.5 h
  a week` is written the same way everywhere. The list for a shift draws its
  two bars (the shift's week, the month, with what the shift would add) from
  ready-made segments (`workload.choice`; `held=True` for the person on the
  shift, shown above the list and never in it) and says time away from the
  availability reply (`workload.away`). A week (Monday to Sunday) is
  whole across two months: `Schedule.hours_in_week`, like `shifts_in_week`,
  counts the days of the month next door when it has a rota
  (`Schedule.calendar_weeks` says which days count). A week over twice the
  target in two shifts or more is only pointed out (`workload.FAR_ABOVE`),
  never a rule. Nothing there may raise or divide by zero (a target of 0,
  someone away all month): imports and sync run `view.month_view` through
  `transfer.checked`, which also tries what the set-up screens work out
  (`transfer._set_up_screens_work`): a new builder that reads the catalog's
  or a month's tasks for a screen must be added there.
- **One computer edits at a time (the pen).** Every POST that changes shared
  data passes `server._pen` first (`PEN_FREE` lists the exceptions): a new
  route that changes data needs nothing; one that only looks, or only
  changes this computer's own settings, must be added to `PEN_FREE`.
  Everything under `/api/mail/` is pen-free (this computer's own sending
  account): a route that changes the people or a month (an address kept,
  `Month.mailed`) goes elsewhere (`people/emails/save`, `months/…/mail/one`).
- **`install-rota-planner.sh` installs and updates** (git clone/fetch from
  GitHub: over https when the repository is public, else with a read-only
  deploy key and GitHub's pinned host key). The program can also update itself
  from Settings (`updates.py`), with the same steps in the same order: keep
  the two in step. Keep it working with the Mac's bash 3.2, keep the
  whole script inside `main` (it may replace itself while running), and keep
  its tests (`tests/test_installer.py`) green. It refuses to update while
  `data/.running` names a live Rota Planner (written by `__main__.mark_running`),
  copies the data with `transfer.keep_safety_copy` first (so that function's
  name and arguments must stay), and goes back if the new version does not
  import. A new start file must be made executable there too. It makes one
  icon only ("Rota Planner"): new versions are offered in the browser and in
  the window, never by a separate icon. It also
  installs what is missing (git, Python, Tk: system packages with `sudo` on
  Linux; Apple's developer tools and a python.org Python, checked as signed by
  the PSF and accepted by `spctl`, on a Mac), always after showing the command
  and asking, never running as root itself. `--uninstall` removes the program,
  only the icons and keys it made for this copy, and moves the data aside
  (`--delete-data`: deleted, after typing DELETE); it refuses while
  `data/.running` names a live Rota Planner. The window's "Uninstall…" runs
  it (`desktop.uninstall`), after stopping everything that could write in the
  data folder. With other computers it first sends the last changes and gives
  the pen back (`Sync.farewell`): this computer's sealed file leaves the
  meeting place only once no other computer is behind, and deleting the data
  is refused while changes made here could not be sent. Uninstalling never
  changes anything on the other computers.
- **The control window (`window.py`) is Tk, from the standard library.**
  Shapes are painted by `paint.py` (Tk's own are jagged on Linux and
  Windows); colours are read from the tokens in `web/css/app.css`
  (`window.palettes`), so the window follows any change there. Its pages (status,
  a new version, Uninstall, uninstalling, done) are built by `Window.show`. Tk is touched only from its own thread: other threads set a
  flag that `Window.tick` picks up. It shows, never decides: wording such as
  the other computers' status comes from Python (`sync.summary`, also used
  by the top bar). Without Tk 8.6 or a screen, `--window` falls back to the
  terminal, or opens one when started from an icon (never runs unseen).
- **One Rota Planner per data folder** (`instance.py`): the lock on
  `data/.lock` is taken before anything else; a second start wakes the first
  through a socket on 127.0.0.1 that only reacts to the secret in the private
  `data/.instance`. `--reset-demo` refuses while it runs.
- **Direct PDF needs Edge, Chrome or Chromium.** Vivaldi and snap browsers
  hang in headless mode and are deliberately not used (`exporters/pdf.py`);
  the fallback is the browser's Print → Save as PDF.
- **Settings stays one calm page of four cards** (Centre and hours,
  Schedules by e-mail, Your data, The program). Values adjusted from time to time are
  plain forms with their own Save (`saveBar`: it turns blue once something
  changed). Anything set up once is **one status line** (`statusLine` in
  `components.js`: name, On/Off badge, one sentence, buttons); its set-up
  opens in a window, with numbered steps and an `explain(…)` fold for each
  technical word. Add to a card rather than adding a card, and send other
  screens to a part with `settingsLink(part, …)` (`ui.js`).
- **Renders must not lose what the user is typing.** Screens re-render on
  every state change: keep inputs alive with `replaceKeepingFocus` and
  `data-focus-id`, or build the form once (see `pages/settings.js`).

## Tasks, bugs and ideas: the Taskbook

Work still to do is tracked in **Taskbook**, the team's tracker: one
Markdown file per item, in a shared data folder that Taskbook commits and
syncs by itself. Rota Planner is the project `ROTA` (`projects/rota/`). The
data folder is the one named in `~/.config/taskbook/config.json`
(`dataDir`, usually `~/team-tasks`); its address is private and is not
written here. Its file format is in the folder's `TASKBOOK-GUIDE.md`
(`taskbook guide` prints it): read it before writing an item.

**When the user asks to add a task, a bug or a feature:**

1. Get the id: `taskbook next-id rota --data <data folder>`.
2. Write `projects/rota/items/ROTA-<n>.md` with the fields the guide lists,
   in its order. At least: `id`, `title`, `type` (task, bug or feature),
   `status`, `priority`, `section`, `labels`, `created` and `updated`
   (`date -u +%FT%TZ`, never guessed), `created_by` (the person in
   `taskbook.yml` whose e-mail is `git config user.email` in the data folder).
   - `status`: a report nobody has looked at yet is `triage`; work the user
     has decided on is `backlog` (accepted) or `todo` (planned).
   - `section`: `Program` for changes to this repository, `DPIA` for the
     data protection actions people carry out. `labels` come from
     `project.yml` (`gdpr`, `privacy`, `security`, `sync`, `print`, `ui`…).
   - `blocked_by` when one item needs another first; `parent` for the parts
     of a bigger one; `related` for the rest.
3. The **title** says what the user gets, in plain words, like a commit
   message. The **description** says why (the report, the risk, the
   decision), what was decided, and what is still open. A checklist is fine.
4. A **directive** (instructions for an AI agent) only for work an agent can
   do in this repository; never for what only a person can do (forms,
   accounts, notices, talking to people). Start from the project's template
   for the item's type (`directive_templates` in `project.yml`) and fill it
   in: what to do and where (modules, screens, the function to copy), the
   decisions already made, what not to touch, "Done when" (what the
   coordinator can do, which tests prove it, the full test command), and the
   template's Rules line unchanged. A directive is code someone will run:
   write one only when the user asks for it, and never put a secret in it.
5. **Privacy**: the data folder is synchronised to a hosting service, and the
   same rule as this repository applies. No real names, e-mail addresses,
   comments, health details or anything that identifies the centre's people:
   describe a case with invented data, as in the tests.
6. Check the files with `taskbook check --data <data folder>`. Don't run git
   in the data folder: Taskbook commits and syncs.

**Working on an item:** the branch is `rota-<n>-short-title`. The commit
message stays plain English saying what the user gets, with `Fixes
ROTA-<n>` as its last line before the `Co-Authored-By` line. Once the work is
done, the item goes to `review`; it is closed (`done`, with `resolution` and
`closed`) only when the user says so.

**Running a directive** (from Taskbook's *Run with Claude*, or `taskbook
run ROTA-<n>`) works in a worktree on its own branch and commits nothing.
Each computer needs, once: `taskbook agent checkout ROTA <this folder>` and
`taskbook agent allow ROTA "python3 -W error -m unittest discover -s tests -t ."`.
The run cannot open a browser or run the reviews: everything in "Before you
say it is done" below still applies before the work is merged.

## Before you say it is done

- `python3 -W error -m unittest discover -s tests -t .` passes.
- **After any significant change** (a new feature, a new screen, a change to
  rules, data format, saving or more than a few files), **run a code review**
  of the whole change (`/code-review`) and fix what it finds before saying it
  is done.
- **When the server's checks, the session token, keys, the sync file, imports or personal data
  are touched, also run a security review** (`/security-review`) and fix what
  it finds.
- **Update the help** (`web/js/help-content.js`: screen points, tips,
  "How do I…" questions, ⓘ hints) whenever a screen, a button, a word or a
  concept changes, and the README when the user's steps change.
- You tried it in a browser on an isolated demo copy: the changed screen, in
  a narrow and a wide window, light and dark, with the keyboard.
- No real name appears in anything you wrote. No new dependency. No network.
- One focused commit per change, message in plain English saying what the
  user gets. The code is written to be **public**: nothing that identifies
  the centre, its people or its real timetable goes into code, tests, demo
  data, documents or commit messages (the demo centre is invented), and
  commits are made with a private "noreply" e-mail address. Push only when
  the user asks. Only code, tests and documentation go to the repository:
  `data/`, `data-demo/` and `exports/` are git-ignored and must stay so.
