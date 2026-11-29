"""Server status, app logs and restarts, and the server pages of the dashboard."""
import json
import os
import re
import threading
import time
import uuid
from urllib.parse import quote
from urllib.request import urlopen

from core import apps as _apps
from core import custom as _custom
from core import host
from core import versions as _versions
from core.helpers import cached, esc, http, now, safe
from core.version import VERSION

# ================================================================ server
def prom(q):
    return http(f"{PROM}/api/v1/query?query={quote(q)}", timeout=15)["data"]["result"]


def one(q):
    try:
        r = prom(q)
        return float(r[0]["value"][1]) if r else None
    except Exception:
        return None


def daily():
    try:
        d = json.load(open(DAILY))
        return d if time.time() - d["generated"] < 3600 else None
    except Exception:
        return None


def containers():
    """{name: state} for every container, via the read-only Docker proxy."""
    return {c["Names"][0].lstrip("/"): c["State"] for c in http(f"{DOCKER}/containers/json?all=1", timeout=10)}


# Tiles from Docker labels: a container on this machine with homelab.tile.url (or Homepage's homepage.href) gets a tile on its own.
# homelab.tile.title / .sub / .icon / .group, or homepage.name / .description / .icon, fill in the rest.
ICON_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,60}$")


def labelled_tiles(listing):
    """Tiles for running containers that ask for one with labels. listing: Docker's /containers/json. Never raises on odd labels."""
    out, seen = [], set()
    for c in listing or []:
        lab = c.get("Labels") or {}
        if not isinstance(lab, dict) or c.get("State", "running") != "running" or _custom.LABEL in lab:  # your own apps already have a tile
            continue
        url = str(lab.get("homelab.tile.url") or lab.get("homepage.href") or "").strip()
        if not re.match(r"^https?://[^\s\"'<>]+$", url) or len(url) > 300:
            continue
        name = (c.get("Names") or ["/app"])[0].lstrip("/")
        title = str(lab.get("homelab.tile.title") or lab.get("homepage.name") or name).strip()[:30]
        if title.lower() in seen:
            continue
        seen.add(title.lower())
        icon = re.sub(r"\.(png|svg|webp)$", "", str(lab.get("homelab.tile.icon") or lab.get("homepage.icon") or "").strip().lower())
        if icon.startswith(("mdi-", "si-", "sh-")):  # Homepage's own icon sets: not in the icon set the dashboard uses, so the first letter shows instead
            icon = ""
        out.append({"name": title, "sub": str(lab.get("homelab.tile.sub") or lab.get("homepage.description") or "From Docker").strip()[:40],
                    "url": url, "icon": icon if ICON_NAME.match(icon) else "", "c": name,
                    "group": "tools" if str(lab.get("homelab.tile.group", "")).strip().lower() == "tools" else "apps"})
    return sorted(out, key=lambda t: t["name"].lower())


TEMP = 'max(node_hwmon_temp_celsius{chip=~".*coretemp.*"})'


def problems():
    p = []
    try:
        cs = containers()
        p += [f"{app_name(n)} is stopped" for n in ALWAYS_ON if n in cs and cs[n] != "running"]
    except Exception:
        p.append("can't read app status")
    d = daily() or {}
    p += [f"website {s['name']} is down" for s in d.get("sites", []) if not s.get("up_now")]
    p += (d.get("ssd") or {}).get("issues", [])
    disk = one('(1 - node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"}) * 100')
    if disk and disk > 85:
        p.append(f"storage {disk:.0f}% full")
    return p


def server():
    typing()
    cpu = one('100 - avg(rate(node_cpu_seconds_total{mode="idle"}[1m])) * 100')
    if cpu is None:
        return send("😕 I can't reach the server's health data right now. It may be restarting; try again in a minute.")
    t, mem = one(TEMP) or 0, one("(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100") or 0
    disk = one('(1 - node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"}) * 100') or 0
    up = one("time() - node_boot_time_seconds") or 0
    cs = safe(containers, {})
    running = sum(1 for n in ALWAYS_ON if cs.get(n) == "running")
    p = problems()
    d = daily() or {}
    sites = d.get("sites", [])
    head = "✅ <b>Everything is running smoothly</b>" if not p else "⚠️ <b>Needs attention</b>\n" + "\n".join(f"• {esc(x)}" for x in p)
    feel = "cool" if t < 60 else "warm" if t < 80 else "hot"
    lines = [head, "",
             f"🧠 Working at {cpu:.0f}% • memory {mem:.0f}% used",
             f"🌡 {t:.0f}°C ({feel}) • 💾 storage {disk:.0f}% used",
             f"📦 {running} of {len(ALWAYS_ON)} apps running • on for {up / 86400:.1f} days"]
    ai = safe(ai_status, {}) or {}
    q = next((m for m in ai.get("models", []) if m["role"] == "Quick model"), None)
    if ai.get("busy"):
        big = next((m for m in ai["models"] if m["state"] == "working"), None)
        size = f" ({big['gb']:.0f} GB)" if big else ""
        lines.append(f"🤖 AI: {esc(ai['busy'].lower())}{size}. Quick model paused, back when it's done.")
    elif q:
        held = q["gb"] + sum(m["gb"] for m in ai["models"] if m["role"] == "Understanding model")
        lines.append(f"🤖 AI: quick model ({q['params']}) {q['note'].lower()}" + (f", kept loaded ({held:.1f} GB)" if q["state"] == "ready" else ""))
    if sites:
        down = [s for s in sites if not s.get("up_now")]
        lines.append(f"🌐 {len(sites) - len(down)} of {len(sites)} websites online")
    ev = d.get("events", [])
    if ev:
        lines += ["", "<b>Last 24 hours</b>"] + [f"• {esc(e['time'])} {esc(e['text'])}" for e in ev[-5:]]
    send("\n".join(lines), [[B("🔄 Restart an app", "apps:restart"), B("📜 See logs", "apps:logs")],
                            [B("🧹 Free AI memory", "unload"), B("⏻ Restart server", "reboot?")],
                            [B("🔁 Refresh", "server"), *([U("📈 Charts", f"{DASH}:3000/d/homelab-command")] if DASH else [])]])


def app_buttons(action):
    names = sorted(n for n in ALWAYS_ON if n not in ("docker-proxy",))
    rows, row = [], []
    for n in names:
        row.append(B(app_name(n).split(" (")[0], f"{action}?:{n}" if action == "restart" else f"logs:{n}"))
        if len(row) == 2:
            rows.append(row); row = []
    if row:
        rows.append(row)
    return rows


def host_action(action, name=""):
    """Ask the host to do something; waits for its answer. With no host helper installed it answers at once instead of waiting a minute."""
    gone = CAPS.missing(["host_agent"])
    if gone:
        return {"ok": False, "msg": gone[0]}
    rid = uuid.uuid4().hex[:10]
    os.makedirs(f"{DATA}/requests", exist_ok=True)
    open(f"{DATA}/requests/{rid}", "w").write(f"{action} {name}".strip())
    for _ in range(60):
        time.sleep(1)
        res = f"{DATA}/results/{rid}.json"
        if os.path.exists(res):
            return json.load(open(res))
    return {"ok": False, "msg": "no answer from the server"}


def app_memory(names):
    """MB each running container uses right now, read in parallel (a Docker stats read takes a moment each). Missing ones are left out."""
    out = {}

    def one(n):
        try:
            m = http(f"{DOCKER}/containers/{n}/stats?stream=false&one-shot=true", timeout=8).get("memory_stats") or {}
            st = m.get("stats") or {}
            used = (m.get("usage") or 0) - (st.get("inactive_file") or st.get("total_inactive_file") or st.get("cache") or 0)
            if used > 0:
                out[n] = round(used / 1048576)
        except Exception:
            pass
    ts = [threading.Thread(target=one, args=(n,), daemon=True) for n in names]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    return out


def apps_log_tail():
    """The last line of a running app change (from the host helper's apps.log), or "" when none ran in the last ten minutes."""
    p = f"{DATA}/apps.log"
    try:
        if time.time() - os.path.getmtime(p) > 600:
            return ""
        lines = [l.strip() for l in open(p, errors="replace").read().replace("\r", "\n").splitlines() if l.strip()]
        return re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", lines[-1])[:160] if lines else ""
    except OSError:
        return ""


def ntfy_note(a, private=True):
    """The ntfy app: which topic to subscribe to on the phone (the dashboard adds this machine's address), and the tile opens it.
    The topic is what lets someone read your alerts, so it is left out unless private (no PIN is set, or the right one came)."""
    from core import notify as _notify
    if NOTIFY.source() == "config":
        a["note"] = "Alerts go to the ntfy address set in config.yaml (notify.ntfy), not to this app."
        return
    if not private:
        a["note"] = "Enter your PIN in Settings to see the topic your phone subscribes to."
        return
    topic = _notify.local_topic(DATA)
    a["subscribe"] = {"port": _notify.LOCAL_PORT, "topic": topic}
    a["open_path"] = "/" + topic


def catalog(private=True):
    """Every optional app with whether you chose it, its state and the memory it uses now, plus the core apps.
    private: the request may see secrets such as the ntfy topic (no PIN is set, or the right one came with it)."""
    ids = _apps.chosen(DATA)
    try:
        cs = containers()
    except Exception:
        cs = None
    mem = app_memory([n for n, st in cs.items() if st == "running"]) if cs else {}
    out = []
    native = _apps.native(DATA)
    for a in _apps.view(ids):
        if a["id"] in native:  # runs on the machine itself: running when it answers
            a["state"], a["native"] = ("running" if safe(lambda: urlopen(_apps.NATIVE_URL + "/api/tags", timeout=2).status == 200, False) else "stopped"), True
            a["what"] += " Runs on this Mac, using its GPU."
        elif cs is None:
            a["state"] = None
        else:
            st = [cs.get(x, "missing") for x in a["services"]]
            a["state"] = "running" if all(x == "running" for x in st) else "missing" if all(x == "missing" for x in st) else "stopped"
        a["memory_now_mb"] = sum(mem.get(x, 0) for x in a["services"]) or None
        if a["id"] == "ntfy" and a["chosen"]:
            ntfy_note(a, private)
        out.append(a)
    newer = _versions.available(DATA, _custom.load(DATA))
    for a in _custom.view(DATA):
        a["state"] = None if cs is None else cs.get(a["id"], "missing")
        a["memory_now_mb"] = mem.get(a["id"])
        if a["id"] in newer:
            a["newer"], a["major"], a["current"] = newer[a["id"]]["newest"], newer[a["id"]]["major"], a["what"].rpartition(":")[2]
        out.append(a)
    core = [{"id": n, "title": "Telegram assistant" if n == "telegram-bot" else app_name(n).split(" (")[0], "state": None if cs is None else cs.get(n, "missing"),
             "memory_now_mb": mem.get(n)} for n in _apps.CORE]
    reboot = safe(lambda: bool(json.load(open(f"{DATA}/agent.json")).get("reboot")), False)
    tiles = safe(lambda: labelled_tiles(http(f"{DOCKER}/containers/json", timeout=5)), []) if cs is not None else []
    return {"apps": out, "core": core, "labelled": tiles, "docker": cs is not None, "helper": not CAPS.missing(["host_agent"]), "reboot": reboot, "working": apps_log_tail()}


def check_versions():
    """Asks each registry for newer versions of the apps you added yourself. The morning recap and Settings, Apps then say so."""
    mine = _custom.load(DATA)
    if mine:
        _versions.check_all(DATA, mine)


def restart_app(name, msg=None):
    m = edit(msg, f"🔄 Restarting {esc(app_name(name))}…") if msg else send(f"🔄 Restarting {esc(app_name(name))}…")
    r = host_action("restart", name)
    edit(m, f"✅ {esc(app_name(name))} has been restarted." if r.get("ok") else f"❌ Couldn't restart {esc(app_name(name))}: {esc(r.get('msg'))}")


def demux(b):
    """Docker log stream: 8-byte frame headers when the container has no TTY."""
    out, i = [], 0
    while i + 8 <= len(b) and b[i] in (0, 1, 2):
        n = int.from_bytes(b[i + 4:i + 8], "big")
        out.append(b[i + 8:i + 8 + n]); i += 8 + n
    return (b"".join(out) if out else b).decode("utf-8", "replace")


def logs(name):
    try:
        b = http(f"{DOCKER}/containers/{name}/logs?stdout=1&stderr=1&tail=25&timestamps=0", binary=True, timeout=15)
        text = re.sub(r"\x1b\[[0-9;]*m", "", demux(b)).strip()[-3300:]
        send(f"📜 <b>Latest from {esc(app_name(name))}</b>\n<pre>{esc(text) or '(empty)'}</pre>",
             [[B("🔄 Restart it", f"restart?:{name}"), B("🔁 Refresh", f"logs:{name}")]])
    except Exception as e:
        send(f"Couldn't read logs for {esc(name)} ({esc(e)}).")


def free_ai_memory():
    """Unloads every model the AI engine holds in memory. Returns a sentence saying how much was freed."""
    _ai["held"] = True  # the watchdog leaves them out until the AI is next used
    loaded = http(f"{OLLAMA}/api/ps", timeout=10).get("models", [])
    for m in loaded:
        http(f"{OLLAMA}/api/generate", {"model": m["name"], "keep_alive": 0}, timeout=30)
    freed = sum(m.get("size", 0) for m in loaded) / 1e9
    return f"Done. Freed {freed:.1f} GB of memory." if loaded else "The AI wasn't using any memory."


def unload_ai():
    try:
        send("🧹 " + free_ai_memory())
    except Exception as e:
        send(f"Couldn't reach the AI engine ({esc(e)}).")


def find_app(text):
    t = text.lower()
    for n in APPS:
        if n in t or n.replace("-", " ") in t:
            return n
    alias = {"ai chat": "open-webui", "webui": "open-webui", "kuma": "uptime-kuma", "uptime": "uptime-kuma", "ai": "ollama",
             "automation": "n8n", "chart": "grafana", "search": "searxng", "adblock": "adguard", "logs viewer": "dozzle",
             "home page": "landing", "dashboard": "homepage", "voice": "whisper", "phone alerts": "ntfy"}
    return next((v for k, v in alias.items() if k in t), None)

REPO = "theappfoundryco/personal-homelab-server"
UPDATE_STALE = 1200  # an update that has not changed the version after this many seconds counts as failed


def vtuple(v):
    """'v0.2.10' as (0, 2, 10), so 0.2.10 is newer than 0.2.9. None when it is not a plain version."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", str(v or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


from core.release_notes import CATS, NOTE, parse_notes  # noqa: E402,F401  (kept here too: the popup and older tests use them)


@cached(600)
def release_tags():
    """Every plain release tag, newest first (a pre-release such as v1.0.0-rc1 does not count). Raises when the list cannot be read."""
    tags = [t["name"] for t in http(f"https://api.github.com/repos/{REPO}/tags?per_page=100", timeout=8, headers={"Accept": "application/vnd.github+json"}) if vtuple(t.get("name"))]
    return sorted(tags, key=vtuple, reverse=True)


def tags_or_none():
    try:
        return release_tags()
    except Exception:  # offline, or the list cannot be read: nothing is offered, nothing breaks
        return None


def latest_release():
    """The newest release tag (what `homelab update` follows on the stable channel), or None when it cannot be read."""
    tags = tags_or_none()
    return {"tag": tags[0], "url": f"https://github.com/{REPO}/releases/tag/{tags[0]}"} if tags else None


latest_release.clear = lambda: release_tags.clear()


def release_notes(old, new):
    """What changed from version old to version new, from the commit messages between the two tags: {date, security, new, fixed}, or None when it cannot be read.
    Tags never move, so an answer is kept in the data folder and asked for once."""
    key, path = f"v{str(old).lstrip('v')}...v{str(new).lstrip('v')}", f"{DATA}/release-notes.json"
    saved = safe(lambda: json.load(open(path)), {}) or {}
    if key in saved:
        return saved[key]
    try:
        r = http(f"https://api.github.com/repos/{REPO}/compare/{key}", timeout=8, headers={"Accept": "application/vnd.github+json"})
        commits = r.get("commits") or []
        notes = {"date": ((commits[-1].get("commit") or {}).get("committer") or {}).get("date", "")[:10] if commits else "",
                 **parse_notes((c.get("commit") or {}).get("message", "").split("\n")[0] for c in commits)}
    except Exception:
        return None
    saved[key] = notes
    safe(lambda: json.dump(saved, open(path, "w")))
    return notes


def release_history(n=5):
    """The newest n releases up to this version, each with its notes against the release before it."""
    tags = [t for t in (tags_or_none() or []) if vtuple(t) <= vtuple(VERSION)][:n + 1]
    return [{"version": t.lstrip("v"), "url": f"https://github.com/{REPO}/releases/tag/{t}", "notes": release_notes(prev, t) if prev else None, "first": not prev}
            for t, prev in zip(tags, tags[1:] + [None])][:n]


def seen_version(mark=None):
    """The version whose notes were last shown. A fresh install starts at its own version, so only a real update shows the Updated card."""
    path = f"{DATA}/version-seen.json"
    v = (safe(lambda: json.load(open(path)), None) or {}).get("version")
    if not v:
        v = (mark or {}).get("from") or VERSION
        safe(lambda: json.dump({"version": v}, open(path, "w")))
    return v


def update_log_tail(n=4):
    try:
        text = re.sub(r"\x1b\[[0-9;]*m", "", open(f"{DATA}/update.log", errors="replace").read()[-4000:])
        return [l.strip() for l in text.splitlines() if l.strip()][-n:]
    except OSError:
        return []


def update_state(fresh=False):
    """What the Updates card shows: this version, the newest release, and whether an update is running, done or stuck."""
    if fresh:
        latest_release.clear()
    rel = latest_release()
    mark = safe(lambda: json.load(open(f"{DATA}/update-started.json")), None)
    seen = seen_version(mark)
    state = "idle"
    if mark:
        if vtuple(VERSION) != vtuple(mark.get("from")):
            safe(lambda: os.remove(f"{DATA}/update-started.json"))  # the new version is running: done
        else:
            state = "updating" if time.time() - mark.get("at", 0) < UPDATE_STALE else "failed"
    have, want = vtuple(VERSION), vtuple((rel or {}).get("tag"))
    available = bool(have and want and want > have)
    updated = None
    if vtuple(seen) and have and vtuple(seen) < have:
        updated = {"from": seen, "to": VERSION, "notes": release_notes(seen, VERSION)}
    return {"version": VERSION, "latest": rel["tag"].lstrip("v") if rel else None, "available": available, "url": rel["url"] if rel else "",
            "notes": release_notes(VERSION, rel["tag"]) if available else None, "updated": updated, "state": state, "log": update_log_tail() if state != "idle" else [], "helper": not CAPS.missing(["host_agent"]),
            "to": (mark or {}).get("to") if state != "idle" else None, "telegram": not CAPS.missing(["telegram"]), "prefs": update_prefs()}


def start_update():
    """Starts the safe update through the host helper (the dashboard button and the Telegram button both land here). -> (ok, message)."""
    st = update_state()
    if st["state"] == "updating":
        return False, "An update is already running."
    if not st["available"]:
        return False, "You already have the newest version."
    r = host_action("update")
    if r.get("ok"):
        json.dump({"from": VERSION, "to": st["latest"], "at": time.time()}, open(f"{DATA}/update-started.json", "w"))
    return bool(r.get("ok")), r.get("msg", "")


BACKUP_KEYS = {"backup": bool, "backup_at": str, "backup_keep": int, "offsite_to": str, "offsite_keep": int, "alerts": bool}


def backups_view():
    """What Settings, Backups shows: the helper's status file, the night settings, and what this machine can do."""
    night = (SETTINGS.merged().get("night") or {})
    st = safe(lambda: json.load(open(f"{DATA}/backup-status.json")), {}) or {}
    return {"ok": True, "helper": not CAPS.missing(["host_agent"]), "telegram": not CAPS.missing(["telegram"]), "status": st,
            "night": {"backup": bool(night.get("backup")), "backup_at": night.get("backup_at") or "3:30 AM", "backup_keep": night.get("backup_keep") or 7,
                      "offsite_to": night.get("offsite_to") or "", "offsite_keep": night.get("offsite_keep") or 7, "alerts": night.get("alerts", True) is not False}}


def update_prefs():
    return {"telegram": True, **(safe(lambda: json.load(open(f"{DATA}/update-prefs.json")), {}) or {})}


KIND_LINES = (("security", "🔒 <b>Security</b>"), ("new", "✨ <b>New</b>"), ("fixed", "🛠 <b>Fixed</b>"))


def update_text(st):
    n = st.get("notes") or {}
    parts = [f"⬆️ <b>Homelab {esc(st['latest'])} is out</b> (you have {esc(st['version'])})"]
    for k, head in KIND_LINES:
        if n.get(k):
            parts.append(head + "\n" + "\n".join(f"• {esc(x)}" for x in n[k][:6]) + (f"\n• and {len(n[k]) - 6} more" if len(n[k]) > 6 else ""))
    parts.append("A snapshot is taken first, and it goes back by itself if anything fails." if st["helper"] else "Update from the terminal with: homelab update")
    return "\n\n".join(parts)


def check_update():
    """Telegram, once per version: what a new release brings and an Update now button; once it is in, a short note. Quiet while
    Telegram is off, while the dashboard cannot read the release list, or when turned off in Settings, Updates."""
    if CAPS.missing(["telegram"]) or not update_prefs()["telegram"]:
        return
    st = update_state()
    if st.get("updated") and once(f"updated:{VERSION}"):
        safe(lambda: json.dump({"version": VERSION}, open(f"{DATA}/version-seen.json", "w")))  # said on Telegram, so the Home card need not
        send(f"✅ <b>Now on {esc(VERSION)}</b>. Your data and settings are as they were.")
    if st["available"] and st["state"] == "idle" and once(f"update-offer:{st['latest']}"):
        send(update_text(st), [[B("⬆️ Update now", f"upd:go:{st['latest']}"), B("Later", "upd:later")]] if st["helper"] else None)


def register(app):
    host.need(globals(), "ALWAYS_ON", "APPS", "B", "CAPS", "SETTINGS", "DAILY", "DASH", "DATA", "DOCKER", "NOTIFY", "OLLAMA", "PROM", "U", "_ai", "ai_status", "app_name", "edit", "once", "send", "typing")

    router = app.router
    from core.scheduler import Job
    app.scheduler.add(Job("New versions of your apps", check_versions, at=[(10, 15)], weekdays=[0]))  # Mondays; it only tells you

    @router.get("/server/apps")
    def server_apps(req):
        try:
            cs = containers()
        except Exception:  # the Docker reader is optional; without it nothing can be listed, which is not the same as nothing installed
            return {"apps": None, "msg": "The app list needs the Docker reader app (docker-proxy), which is not running. Start it from the stack folder with: docker compose up -d docker-proxy"}
        names = sorted((n for n in APPS if n != "docker-proxy"), key=lambda n: app_name(n).lower())
        return {"apps": [{"id": n, "name": "Telegram assistant" if n == "telegram-bot" else app_name(n).split(" (")[0],
                          "state": cs.get(n, "missing")} for n in names]
                + [{"id": a["id"], "name": a["title"], "state": cs.get(a["id"], "missing")} for a in _custom.load(DATA)]}  # your own apps too

    @router.get("/server/catalog")
    def server_catalog(req):
        from core.settings import guard_request
        sent = req.headers.get("X-Settings-Pin")  # only a PIN that was sent is checked: the home page asks without one, and that must not count as a wrong try
        return catalog(private=not SETTINGS.pin or bool(sent) and guard_request(SETTINGS, req) is None)

    @router.post("/server/apps/change")
    def server_apps_change(req):
        """Add or remove an optional app through the host helper. It answers at once; the dashboard then watches the catalog."""
        from core.settings import guard_request
        if bad := guard_request(SETTINGS, req):  # the settings PIN, when one is set, guards installing and removing too
            return bad
        b = req.json() or {}
        act, app_id = b.get("action"), b.get("id")
        if act not in ("add", "remove") or (app_id not in _apps.CATALOG and app_id not in _custom.ids(DATA)):
            return {"ok": False, "msg": "Unknown app."}, 400
        if act == "remove" and (users := _apps.needed_by(app_id, _apps.chosen(DATA))):
            return {"ok": False, "msg": f"{_apps.CATALOG[users[0]][0]} needs it. Remove that first."}, 409
        r = host_action(act, app_id)
        if not r.get("ok"):
            from core.setup import cli_name, run_in
            cli = cli_name(DATA)
            why = (r.get("msg") or "The host helper did not answer.").rstrip(".") + "."
            return {"ok": False, "msg": f"{why} {run_in(cli)}:", "cmds": [f"{cli} apps {act} {app_id}"]}
        return {"ok": True, "msg": "Adding it. The first time downloads the app, which can take a few minutes." if act == "add" else "Removing it. Its data is kept."}

    @router.post("/server/apps/custom")
    def server_apps_custom(req):
        """Add your own app: checks it, saves it to custom.json, then asks the host helper to start it (the same path as Add)."""
        from core.settings import guard_request
        if bad := guard_request(SETTINGS, req):
            return bad
        try:
            live = http(f"{DOCKER}/containers/json?all=1", timeout=10)
        except Exception:
            live = []
        taken = {p.get("PublicPort") for x in live for p in x.get("Ports") or [] if p.get("PublicPort")}
        names = {n.lstrip("/") for x in live for n in x.get("Names") or []}
        app, why = _custom.check(DATA, req.json() or {}, taken, names)
        if why:
            return {"ok": False, "msg": why}, 400
        _custom.add(DATA, app)
        r = host_action("add", app["id"])
        if not r.get("ok"):
            from core.setup import cli_name, run_in
            cli = cli_name(DATA)
            why = (r.get("msg") or "The host helper did not answer.").rstrip(".") + "."
            return {"ok": False, "saved": app["id"], "msg": f"Saved, but not started: {why} {run_in(cli)}:", "cmds": [f"{cli} apps add {app['id']}"]}
        return {"ok": True, "id": app["id"], "msg": f"Adding {app['title']}. The first time downloads it, which can take a few minutes."}

    @router.post("/server/apps/store")
    def server_apps_store(req):
        """Add an app from the CasaOS store by name: the store's file is fetched now and checked like any app you add, then the host helper starts it."""
        from core import casaos
        from core.settings import guard_request
        if bad := guard_request(SETTINGS, req):
            return bad
        b = req.json() or {}
        name, spec, notes = casaos.prepare(str(b.get("name") or "").strip(), port=b.get("port") or None)
        if not name:
            return {"ok": False, "msg": spec, "matches": notes[:8]}, 400
        try:
            live = http(f"{DOCKER}/containers/json?all=1", timeout=10)
        except Exception:
            live = []
        taken = {p.get("PublicPort") for x in live for p in x.get("Ports") or [] if p.get("PublicPort")}
        app, why = _custom.check(DATA, spec, taken, {n.lstrip("/") for x in live for n in x.get("Names") or []})
        if why:
            return {"ok": False, "msg": why + (" Type another port and try again." if "Port" in why else ""), "port": "Port" in why}, 400
        _custom.add(DATA, app)
        r = host_action("add", app["id"])
        if not r.get("ok"):
            from core.setup import cli_name, run_in
            cli = cli_name(DATA)
            why = (r.get("msg") or "The host helper did not answer.").rstrip(".") + "."
            return {"ok": False, "saved": app["id"], "msg": f"Saved, but not started: {why} {run_in(cli)}:", "cmds": [f"{cli} apps add {app['id']}"], "notes": notes}
        return {"ok": True, "id": app["id"], "msg": f"Adding {app['title']} on port {app['port']}. The first time downloads it, which can take a few minutes.", "notes": notes}

    @router.get("/server/status")
    def server_status(req):
        """What the Home status line needs. Monitoring and the Docker reader are optional apps, so a missing one is
        reported as off (None), never as the server being down. apps lists only containers that exist."""
        try:
            prom("up")
            monitoring = True
        except Exception:
            monitoring = False
        try:
            cs = containers()
        except Exception:
            cs = None
        apps = None if cs is None else [{"id": n, "name": "Telegram assistant" if n == "telegram-bot" else app_name(n).split(" (")[0], "state": s}
                                        for n, s in sorted(cs.items()) if n in APPS and n != "docker-proxy"]
        return {"monitoring": monitoring, "apps": apps}

    @router.post("/server/unload")
    def server_unload(req):
        try:
            return {"ok": True, "msg": free_ai_memory()}
        except Exception:
            return {"ok": False, "msg": "The AI engine isn't reachable right now."}

    @router.post("/server/restart")
    def server_restart(req):
        n = req.json().get("id", "")
        mine = {a["id"]: a["title"] for a in _custom.load(DATA)}
        if (n not in APPS and n not in mine) or n == "docker-proxy":
            return {"ok": False, "msg": "Unknown app."}, 400
        if n in ("telegram-bot", "landing"):  # restarting these cuts this very request off, so answer first
            threading.Thread(target=lambda: (time.sleep(1), host_action("restart", n)), daemon=True).start()
            return {"ok": True, "msg": "Restarting. Back in a few seconds.", "later": True}
        r = host_action("restart", n)
        return {"ok": bool(r.get("ok")), "msg": f"{mine.get(n) or app_name(n).split(' (')[0]} has been restarted." if r.get("ok") else f"Couldn't restart it: {r.get('msg')}"}

    @router.get("/server/update")
    def server_update(req):
        return {"ok": True, **update_state(fresh=req.query.get("fresh") == "1")}

    @router.get("/server/update/history")
    def server_update_history(req):
        return {"ok": True, "version": VERSION, "releases": release_history()}

    @router.post("/server/update/seen")  # the Updated card was read or closed
    def server_update_seen(req):
        safe(lambda: json.dump({"version": VERSION}, open(f"{DATA}/version-seen.json", "w")))
        return {"ok": True}

    @router.post("/server/update")
    def server_update_start(req):
        from core.settings import guard_request
        if bad := guard_request(SETTINGS, req):  # the settings PIN, when one is set, guards updating too
            return bad
        ok, msg = start_update()
        if not ok and msg in ("An update is already running.", "You already have the newest version."):
            return {"ok": False, "msg": msg}, 409
        return {"ok": ok, "msg": msg}

    @router.get("/server/backups")
    def server_backups(req):
        return backups_view()

    @router.post("/server/backups/now")
    def server_backups_now(req):
        r = host_action("backup")
        return {"ok": bool(r.get("ok")), "msg": r.get("msg", "")}

    @router.post("/server/backups/drives")  # look for plugged-in drives, then answer with the list
    def server_backups_drives(req):
        r = host_action("drives")
        return {**backups_view(), "ok": bool(r.get("ok")), "msg": r.get("msg", "")}

    @router.post("/server/backups/settings")  # {backup, backup_at, backup_keep, offsite_to, offsite_keep, alerts}: any of them
    def server_backups_settings(req):
        from core.settings import guard_request
        if bad := guard_request(SETTINGS, req):
            return bad
        b = req.json() or {}
        ch = {f"night.{k}": b[k] for k in BACKUP_KEYS if k in b}
        if not ch or any(not isinstance(b[k], BACKUP_KEYS[k]) or isinstance(b[k], bool) != (BACKUP_KEYS[k] is bool) for k in b if k in BACKUP_KEYS):
            return {"ok": False, "msg": "Nothing to change."}, 400
        for k in ("backup_keep", "offsite_keep"):
            if k in b and not 1 <= b[k] <= 60:
                return {"ok": False, "msg": "Keep between 1 and 60."}, 400
        if "offsite_to" in b:
            ch["night.offsite_to"] = b["offsite_to"].strip()
            if ch["night.offsite_to"] and not ch["night.offsite_to"].startswith(("/", "~")):
                return {"ok": False, "msg": "Use a full folder path, like /Volumes/Backup or ~/Dropbox/homelab."}, 400
        ok, problems = SETTINGS.set(ch)
        if not ok:
            return {"ok": False, "msg": " ".join(problems)}, 400
        host_action("offsite")  # the helper checks the folder now and writes its state
        return backups_view()

    @router.post("/server/backups/passphrase")  # {passphrase}: lock the copies; "" stops locking new ones
    def server_backups_passphrase(req):
        from core.settings import guard_request
        if bad := guard_request(SETTINGS, req):
            return bad
        text = str((req.json() or {}).get("passphrase") or "")
        if text and not 8 <= len(text) <= 64:
            return {"ok": False, "msg": "Use 8 to 64 characters."}, 400
        r = host_action("passphrase", text.encode().hex() if text else "-")
        return {**backups_view(), "ok": bool(r.get("ok")), "msg": r.get("msg", "")}

    @router.post("/server/backups/restore")  # {name}: the dashboard goes away for a minute, then comes back with the backup's data
    def server_backups_restore(req):
        from core.settings import guard_request
        if bad := guard_request(SETTINGS, req):
            return bad
        r = host_action("restore", str((req.json() or {}).get("name") or ""))
        return {"ok": bool(r.get("ok")), "msg": r.get("msg", "")}

    @router.post("/server/update/prefs")  # {telegram: bool}: tell me on Telegram when a new version is out
    def server_update_prefs(req):
        p = {**update_prefs(), "telegram": bool((req.json() or {}).get("telegram"))}
        json.dump(p, open(f"{DATA}/update-prefs.json", "w"))
        return {"ok": True, **p}

    @router.post("/server/gitsync")  # back up to GitHub now; answers with what the run did
    def server_gitsync(req):
        r = host_action("gitsync")
        return r if "at" in r else {"ok": False, "msg": r.get("msg", "")}

    @router.post("/server/reboot")
    def server_reboot(req):
        if req.json().get("confirm") != "reboot":
            return {"ok": False, "msg": "Not confirmed."}, 400
        safe(lambda: send("⏻ Restarting the server from the home page. Back in about 2 minutes.", silent=True))
        threading.Thread(target=lambda: (time.sleep(1), host_action("reboot")), daemon=True).start()
        return {"ok": True}

