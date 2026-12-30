# HANDOFF

Where the project stands, how it is put together, how to run the tests, and what has not been verified yet. Read it before you start, and update it when you finish something.

## What this is

A private, self-hosted assistant for the day: a dashboard (notes, journal, gym, health reminders, calendar, weather, news, a morning briefing and more), a Telegram bot, and optional apps (Grafana and Prometheus monitoring, local AI with Ollama and Open WebUI, speech to text, n8n and others). It runs in Docker, is installed once, and is updated with git. Linux and macOS work today, WSL2 is planned. It adapts to the hardware, and every optional feature degrades gracefully when its dependency is missing.

## Current state

- Version 0.2.1. Tags `v0.1.0` to `v0.2.1` are on GitHub; there are no GitHub Release pages, the tag is what makes a release. The repository is public.
- Install: `get.sh` (one line, `curl ... | bash`) downloads the project with git and runs `install.sh`. It starts on the newest `v*` tag (stable) or on `main` (`HL_CHANNEL=edge`).
- Update: `homelab update` needs a clean git tree, fetches, refuses a diverged copy, takes a snapshot backup, stops services, fast-forwards, runs data migrations, rebuilds, waits for `/api/bot/doctor`, and rolls back by itself on any failure. Channels: `stable` (highest release tag) and `edge` (`origin/main`).
- Setup wizard on first run: name and time zone, machine, modules, AI engine, Telegram, access. Every step can be skipped.
- Dashboard updates: the dashboard checks for a newer release tag when it opens (GitHub tags API, cached 10 minutes) and shows a popup with the release notes in three kinds: Security (`security:`), New (`feat:`) and Fixed (`fix:`). The notes are the commit subjects between the two tags, from the GitHub compare API, kept in `release-notes.json` in the data folder because tags never move. Update now asks the host helper to run `homelab update --yes` and shows the steps until the new version answers, then reloads. Later hides it until the next version (per browser). After an update, Home shows an Updated card until it is read or closed (`version-seen.json`; a fresh install starts at its own version, so it shows nothing). Settings, Updates shows the same notes and the last five releases. Without the helper the popup shows the commands instead, and offline it shows nothing. Code: `modules/server/__init__.py` (`parse_notes`, `release_notes`, `update_state`), `stack/landing/site/js/update.js`, `css/update.css`.
- Health (0.2.0): medicines are a list in `sg.json` (`meds`), each with how often (every day at up to six times, every week on a weekday, every 2 weeks from a first date, every month on day 1 to 28), an optional stop after N, and reminders on or off. A dose is ticked in the log as `<id>@HHMM`, by meds day (4 AM to 4 AM). The schedule maths is plain functions in `modules/health/meds.py`. Migration `0002_medicines` turns the old morning, lunch and night slots and weekly courses into medicines and keeps their ticks. Telegram reminders (Done, 5 min, 15 min) only go out while the bot is connected: the form hides the switch, the API refuses it, and the reminder loop skips. Buttons sent before 0.2.0 still work. The Health tab shows the first name from Settings, or User.
- Health (0.3.0): pills left per medicine (`left`, `per`), counted off by each tick and put back by an untick; a refill nudge on Telegram 5 days before they run out; `GET /sg/month` for the calendar; quiet hours (`quiet` in `sg.json`) send reminders without a sound. Home shows the next medicine due (`data-card="meds"`, can be hidden in Settings, Menu and home).
- Money (0.3.0, `modules/money`): currency, income each month, monthly bills with their day, and spending, in `money.json` (mode 600). The maths is `modules/money/budget.py` (frozen; `tests/test_money.py` is its contract): today's budget = (income - every bill this month - spent before today) / days left, today included. Bills on the 29th to 31st fall on a short month's last day. The API masks names (first letter and `***`) and amounts unless asked with `?show=1`, and with a settings PIN only when the PIN comes with the request. The dashboard hides them again after a minute or when you leave the tab. Monthly bills only, said once in setup and in the bill form.
- Backups (0.3.0): the host helper runs the nightly backup (Settings, Backups or Schedule), keeps the newest N in `~/.homelab/backups`, and copies the newest to `night.offsite_to` (an external drive, a NAS or a synced folder), locked with OpenSSL AES-256 and PBKDF2 when a passphrase is set (`~/.homelab/backup-passphrase`, mode 600, never in the container). States in `backup-status.json`: missing (drive unplugged, retried every 5 minutes), blocked (macOS privacy), denied, full, inside (a folder in ~/.homelab), nolock (openssl too old). The helper sends its own Telegram alerts, at most once a day each: a failed backup, a copy that could not go, the disk at 90% and 95%, and the bot container down for 10 minutes (it also starts it again). `homelab stop` writes `stopped-by-you.json` so stopping it on purpose is not an alert. Restore from the page runs `homelab restore --yes` through the helper; a locked copy restores from the terminal.
- Updates (0.3.0): the helper runs updates unbuffered, so the Updates page shows live lines. An update rebuilds the image only when `stack/telegram/Dockerfile` or `requirements.txt` changed (the code is mounted), otherwise it restarts. `homelab update` restarts when the files on disk are newer than what runs. Telegram says once per version that a new one is out, with Update now (Settings, Updates can turn this off).
- Custom apps: you can add your own Docker apps from Settings or the command line, each in its own compose project.
- Quote card: with `dashboard.quote_url` set in `config.yaml`, Home shows a quote and its author under the weather. The browser reads the address itself (like the forecast), so it must allow the dashboard's origin (CORS). It loads with the page, a minute past each hour, when the page is visible again and on the refresh button. A failed or empty answer hides it. Code: `stack/landing/site/js/quote.js`, `css/quote.css`, `tests/test_quote.py`.
- Calendar: `ical.secret.txt` in the secrets folder holds one secret iCal link per line (blank lines and `#` comments skipped, `webcal://` read as `https://`). Each link is fetched on its own; one that fails is logged by its line number (never the link) and the others still show. When every link fails, /cal and /tomorrow say the calendar can't be reached. A timed event shorter than 24 hours shows only on the day it starts. Repeats understand COUNT and monthly BYDAY (1MO, -1FR). `HL_PROXY_HOST` in `.env` makes one of your names reach `coolify-proxy` directly from the bot, for a calendar behind Tailscale serve, which refuses connections from Docker. Code: `modules/calendar`, `tests/test_calendar.py`.
- Web answers (Telegram): `search()` reads and saves the same chat history as `chat()` (`core/chat.py` `remember`, 12 messages, no links). A message that leans on the last hour of conversation (he, it, "I meant X") is first rewritten by the local model into a standalone question; "I meant ..." right after a web answer is searched again. Each result carries its published date when SearXNG has one. The top 3 pages are read in parallel (4 s each, 6 s in all) by `modules/search/web.py`, which only reaches public addresses (never loopback, private, link-local or Tailscale, also after a redirect and on the address actually connected), and the passages closest to the question go to the model inside `<source>` blocks marked as data. Everything is sized to `num_ctx` 6144: page text gives way first, then the oldest history. On the CPU model a first question takes about 11 s and a rewritten follow-up about 30 s. Tests: `tests/test_search_followups.py`.
- CI (`.github/workflows`): `leak-scan`, `lint`, `compose`, `pins` and `tests` on every push and pull request. CI and Images have run on `main` and pass (checked 2026-11-21). **Cut release** (`cut-release.yml`) tags a release when `core/version.py` on `main` names a new version, writes the notes, and calls `images.yml` to build and sign the images.

## Architecture map

```
core/            the engine: config, settings, module registry, HTTP API, scheduler, store, LLM client, doctor,
                 setup wizard backend, CLI (core/cli.py), host helper (core/agent.py), migrations, hardware probe
core/hardware/   the machine probe and the profiles that pick AI models
core/telegram/   the bot transport
modules/         one folder per feature (journal, gym, news, ...) with a module.yaml and register(app)
stack/           compose.yaml, the dashboard (stack/landing/site), config.example.yaml, monitoring configs
host/            scripts for the host machine, outside Docker
install.sh       the installer (questions first, then quiet steps with a spinner; full output in $HL_HOME/install.log)
get.sh           the one-line installer
bin/homelab      the command line (a thin wrapper around core/cli.py)
scripts/         guards (data, personal values, tokens, pins) and dev-reset.sh
tests/           unit tests (stdlib unittest), golden API replies, Playwright end-to-end tests on demo data
demo/            fake demo data generator (fixed seed) and the demo screenshots
docs/            modules guide, anti-patterns, this file, the disclaimer
.github/         CI, issue and PR templates, CODEOWNERS, rulesets/main.json
```

Ideas that hold it together:

- **Modules** talk to the core through `core/host.py` (`host.provide` and `host.need`) and never import each other. See `docs/modules.md` and `modules/_template`.
- **Capabilities and doctor.** Each dependency (Ollama, Whisper, Telegram, calendar, host helper) is a capability. `homelab doctor` and the dashboard say what works, what is limited and how to fix it.
- **Config.** `stack/config.yaml` (copied from `config.example.yaml`) plus a `settings.json` in the data folder that the dashboard writes on top. The schema and validation are in `core/config.py`.
- **Hardware.** The installer saves the real machine to `host-hardware.json` in the data folder, because the app inside Docker only sees Docker's virtual machine.
- **Host helper** (`core/agent.py`): a small user-level service (systemd user unit or a LaunchAgent) that lets the containerised app restart apps or start an update by dropping a request file. It has an allowlist, only touches this project's containers, and reboot is off unless you ask for it.
- **Pins.** Every image is pinned to an exact version (`scripts/check-pins.py`). Renovate proposes updates weekly. Watchtower is optional and off.

## Run the tests

```bash
python3 -W ignore -m unittest discover -s tests   # unit tests, about a minute
make check                                        # data guard, personal values, design tokens, image pins, gitleaks
make test                                         # golden API tests and bot router tests
python3 scripts/check-needs.py                     # undefined names, the way modules get theirs from host.need (pip install ruff)
make test-e2e                                     # dashboard smoke tests on demo data (pip install playwright pyyaml; playwright install chromium)
make update-golden                                # re-record the golden API replies (review the git diff first)
make update-baselines                             # re-record the phone-width screenshots (review them first)
python3 demo/screenshots.py                        # re-record the README screenshots from demo data (needs playwright; review them first)
python3 demo/readme_art.py                          # redraw the README banner and the GitHub social preview (same needs; upload the preview under Settings, General)
```

The unit tests and `make check` run on both macOS and Linux. The maintainer has a private list of personal values (`.private/denylist.txt`). `make hooks` turns on maintainer mode when that file exists, and then the check is required. Contributors have no list and are covered by `scripts/check-personal.py` (emails and public IPs), gitleaks, the data guard and review.

## Cut a release

Raise `VERSION` in `core/version.py` in a pull request; merging it is the release (the **Cut release** workflow tags it and writes the notes). The full steps, including several branches going into one release, are in [docs/RELEASING.md](RELEASING.md). `python3 scripts/release.py preview` shows what a release would say before you merge.

## What has been verified

- The unit tests and `make check` pass on an Apple Silicon Mac, including `make check` with the maintainer's personal-value list.
- `get.sh` against a local throwaway repository (fresh download, release and edge channels, second run, refusals).
- `get.sh` over the real internet (2026-11-21): the one-line command in a fresh `ubuntu:24.04` container downloaded into `~/personal-homelab-server` and checked out `v0.2.1` (stable), then ran the installer as a dry run.
- The unit tests and `make check` also pass on Linux (an x86_64 Ubuntu machine).
- The model tags in `core/hardware/profiles.yaml` all exist in the Ollama library (2026-11-21). `gemma4:26b` downloads 18.7 GB, not the 17 written there.
- The compose stack has run for real on one Apple Silicon Mac (OrbStack).

## What has not been verified

- **A real Mac and Linux install** with Colima, Docker Desktop, Docker Engine and a Raspberry Pi. The Colima and official-Linux-Docker paths in `install.sh` are covered by tests with fake tools only.
- **Custom apps on real Docker.** Adding, starting and removing your own app has only run against fake tools.
- **Homebrew record and purge** (what the installer installed, and removing it again) on a real Mac.
- **launchd and systemd.** The host helper, autostart and the reboot path have never run for real on both systems.
- Everything in [docs/TESTING.md](TESTING.md) that is not ticked there. The Install test workflow covers a fresh Linux x64 and arm64 install, once it has run on GitHub.
- **Medicine reminders on a real Telegram bot**, and the 0.1.x to 0.2.0 migration on a real install with old slots and courses. Both are covered by unit tests with fake data only.
- **The dashboard Update button and the update popup** have run only against fake helpers and the demo page, never a real update. 0.1.0 and 0.1.1 have no popup, so the move to 0.1.2 goes through `homelab update` or the Update now button in Settings, Updates (0.1.1 has it). The first real popup is from 0.1.2 to the next release.
- **`homelab update`, rollback and `restore`** against a real remote or a real failure.
- **GitHub workflows.** **Cut release** and **Install test** have not run yet. Image signing and pushing only run on `main` and tags.
- **Pinned image versions** (n8n, Grafana, Open WebUI) were never started together. Check them and take `homelab backup` first. The n8n pin `3.1.0` is a pre-release on GitHub; n8n's `stable` is 2.48.7 (2026-11-21).

## Known gaps and open work

- Some features are India-specific (news sources, cricket) and need generalising. Journal tags and the schedule need a pass.
- Linux host-layer assumptions (metrics, network fallback) are not generalised. AdGuard and SearXNG need config templates.
- A Grafana ntfy alert and the calendar wizard step are not built.
- Backups are unencrypted. `homelab` is not on the PATH until you run `homelab path add`. On Linux the helper needs `sudo loginctl enable-linger $USER` to survive logout (the installer prints it, it cannot run it).
- No cross-process update lock beyond the helper's own check. `homelab update` still builds images locally. Switching to prebuilt registry images is a later step.
- Windows (WSL2) is refused politely for now.
- macOS polish: a compose override (no host-mounted metrics, a light cAdvisor), native Ollama for the Apple GPU, launchd jobs for backup and stats, and a test matrix (OrbStack, Docker Desktop, Colima).
- Budget maths is frozen. A separate budget plan is waiting to slot in.

## Good first things

Run the whole install and reset loop on your own machine and write down everything that surprises you. Fix the first rough edge you hit. Pick one open item above and propose a plan before building. Always work on a branch and open a pull request into `main`.
