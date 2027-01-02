"""Health sweep (his ask 2026-12-05: "fix almost all of the issues that would ever need to be fixed").

The self-repair (cloud/self_repair.py) wakes when a job turns red. Most real breakages don't: a job logs the error and
still ends green (2026-12-04: the relay refused every request, yet only the PC check went red). And GitHub sometimes
just skips a scheduled run. Every 2 hours (the Watch job in the public Jarvis page repo) this:
  - starts a read-only job again when GitHub skipped its runs (ad monitor, store check, Jarvis page; the comment
    replier as its normal run),
  - reads the last 3 green runs of every watched job and, when the SAME error line shows up in all 3, asks the
    self-repair to look at it (repository_dispatch, kind "soft").
  - watches the support drafts routine (Claude, on his plan; his yes 2026-12-05): it checks in on the hidden
    "-health" channel after every run (since 2026-12-13 through his own relay, ntfy.sh only as its second route). Three scheduled runs without a check-in, or two check-ins in a row
    saying mail may be missed, = one calm Telegram note (again once a day while it lasts, and "working again" after).
    A GitHub job can't restart a claude.ai routine, so the note says what to look at.
The self-repair keeps its own limits and remembers lines it judged harmless.
It runs in a public repo, so its log shows only counts, never a log line. Standard library only."""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

UA = "SolarSprout/1.0"
API = "https://api.github.com/repos/ugc-editor/"
# (repo, workflow file): (name, hours without a run before it is started again or None, inputs for that run)
WATCH = {
    ("jarvis", "ad-monitor.yml"): ("Ad monitor", 3, {"test": "false"}),
    ("jarvis", "store-check.yml"): ("Store check", 5, {"test": "false"}),
    ("jarvis", "replies.yml"): ("Comment replies", 4, {"dry": "false"}),
    ("jarvis", "pc-check.yml"): ("PC check", None, None),
    ("jarvis", "post.yml"): ("Instagram posting", None, None),
    ("jarvis", "jarvis.yml"): ("Jarvis page", 3, {}),
    ("jarvis", "jarvis-chat.yml"): ("Jarvis chat", None, None),
}
ERR = re.compile(r"Traceback \(most recent call last\)|\b[A-Z]\w*(Error|Exception)\b|HTTP Error \d{3}|\b40[13]\b.*"
                 r"(Forbidden|Unauthorized)|Forbidden|Unauthorized|couldn.t|could not|didn.t answer|refused|"
                 r"\bfailed\b|\bexpired\b|invalid", re.I)
IGNORE = re.compile(r"^##\[|^Run |Post job cleanup|git version|Temporarily overriding HOME|::(group|endgroup)|"
                    r"fatal: not a git repository|npm (warn|notice)|deprecat", re.I)


def gh(method, path, body=None, token="", raw=False):
    req = urllib.request.Request(path if path.startswith("https://") else API + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": "Bearer " + token, "User-Agent": UA,
                                          "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            data = r.read()
            return r.status, (data.decode("utf-8", "replace") if raw else (json.loads(data) if data.strip() else {}))
    except urllib.error.HTTPError as e:
        return e.code, ("" if raw else {})
    except (urllib.error.URLError, OSError, ValueError):  # 2026-12-05 review: a timeout no longer turns Watch red
        return 0, ("" if raw else {})


def signature(line):
    """The error line without times, numbers, ids and links, so the same fault reads the same every run."""
    s = re.sub(r"^\d{4}-\d\d-\d\dT[\d:.]+Z\s*", "", line)
    s = re.sub(r"https?://\S+", "<url>", s)
    s = re.sub(r"\b[0-9a-f]{8,}\b", "<id>", s, flags=re.I)
    s = re.sub(r"\d+", "#", s)
    return " ".join(s.split())[:200]


def errors_in(text):
    out = set()
    for line in text.splitlines():
        line = re.sub(r"^\d{4}-\d\d-\d\dT[\d:.]+Z\s*", "", line).strip()
        counted = re.sub(r"\b\d+\s+(refused|failed|errors?|invalid|expired|couldn.t)\b", "", line, flags=re.I)
        if line and not IGNORE.search(line) and ERR.search(counted):  # "0 refused" in a summary is a count
            out.add(signature(line))
    return out


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def job_log(repo, job_id, token):
    """GitHub answers with a link to the log file; the file itself is fetched WITHOUT the token."""
    req = urllib.request.Request(f"{API}{repo}/actions/jobs/{job_id}/logs",
                                 headers={"Authorization": "Bearer " + token, "User-Agent": UA,
                                          "Accept": "application/vnd.github+json"})
    try:
        urllib.request.build_opener(_NoRedirect).open(req, timeout=30)
        return ""
    except urllib.error.HTTPError as e:
        where = e.headers.get("Location") if e.code in (301, 302, 303, 307, 308) else None
    if not where:
        return ""
    with urllib.request.urlopen(urllib.request.Request(where, headers={"User-Agent": UA}), timeout=60) as r:
        return r.read().decode("utf-8", "replace")


def private_log(run_id, token):
    """The five jobs that moved here (2026-12-27) keep their log in a private box: the release "online-jobs" of the app's
    private repo (cloud/run_private.py). "" = no such log."""
    code, box = gh("GET", "ugc/releases/tags/online-jobs", token=token)
    a = next((a for a in (box.get("assets") or [] if code == 200 else []) if a["name"].startswith("log-") and a["name"].endswith(f"-{run_id}.txt")), None)
    if not a:
        return ""
    req = urllib.request.Request(f"{API}ugc/releases/assets/{a['id']}", headers={"Authorization": "Bearer " + token, "User-Agent": UA,
                                                                                  "Accept": "application/octet-stream"})
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=30) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        where = e.headers.get("Location") if e.code in (301, 302, 303, 307, 308) else None
    if not where:
        return ""
    with urllib.request.urlopen(urllib.request.Request(where, headers={"User-Agent": UA}), timeout=60) as r:
        return r.read().decode("utf-8", "replace")


def run_log(repo, run_id, token):
    if repo == "jarvis":
        text = private_log(run_id, token)
        if text:
            return text
    _, jobs = gh("GET", f"{repo}/actions/runs/{run_id}/jobs", token=token)
    text = []
    for j in jobs.get("jobs") or []:
        try:
            text.append(job_log(repo, j["id"], token))
        except Exception:
            continue
    return "\n".join(text)


def iso(t):
    return datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ").timestamp() if t else 0


def sweep(token, now=None, log=run_log, call=gh):
    now = now or time.time()
    started, asked, looked = [], [], 0
    for (repo, file), (name, stale_h, inputs) in WATCH.items():
        code, got = call("GET", f"{repo}/actions/workflows/{file}/runs?per_page=6", token=token)
        if code != 200:
            continue
        runs = got.get("workflow_runs") or []
        newest = max((iso(r.get("created_at")) for r in runs), default=0)
        if stale_h and runs and now - newest > stale_h * 3600 and inputs is not None:
            body = {"ref": "main", **({"inputs": inputs} if inputs else {})}
            if call("POST", f"{repo}/actions/workflows/{file}/dispatches", body, token=token)[0] == 204:
                started.append(name)
        done = [r for r in runs if r.get("status") == "completed"][:3]
        if len(done) < 3 or any(r.get("conclusion") != "success" for r in done):
            continue  # a red run already goes to the self-repair by itself
        looked += 1
        sets = [errors_in(log(repo, r["id"], token)) for r in done]
        same = sorted(set.intersection(*sets)) if all(sets) else []
        if same:
            payload = {"repo": repo, "run_id": done[0]["id"], "kind": "soft", "sig": same[0]}
            if call("POST", "ugc/dispatches", {"event_type": "repair", "client_payload": payload},
                    token=token)[0] in (200, 204):
                asked.append(name)
    return started, asked, looked


# ------------------------------------------------------------------ the support drafts routine
SUPPORT_HOURS = (1, 3, 11, 13, 15, 17, 19, 21, 23)  # its UTC run hours (the routine's cron)
SUPPORT_DOWN = 3  # scheduled runs in a row without a check-in (same rule as the PC monitor)
SUPPORT_LINE = re.compile(r"(\d+) checked, (\d+) waiting, search (\w+)", re.I)
STATE = Path("state") / "health_sweep.json"
AGAIN_H = 24
UNREADABLE = 24  # looks in a row (2 days) without reading either place before he hears that this watch is blind
SUPPORT_PATIENCE_H = 24  # his word 2026-12-13: no note for what comes back by itself (the plan's 5-hour limit, a missed
TROUBLE_RUNS = 5         # check-in); only a whole day without drafts, or 5 runs in a row that left mail waiting


def missed_support_runs(last, now):
    """Scheduled support runs after the last check-in that should have checked in by now (25 min grace)."""
    t = datetime.fromtimestamp(last, timezone.utc).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    n = 0
    while t.timestamp() <= now - 25 * 60:
        n += t.hour in SUPPORT_HOURS
        t += timedelta(hours=1)
    return n


def support_trouble(line):
    """What the routine's own check-in says went wrong ("" = nothing)."""
    m = SUPPORT_LINE.search(line or "")
    if not m:
        return ""
    checked, waiting, search = int(m.group(1)), int(m.group(2)), m.group(3).lower()
    said = []
    if waiting:
        said.append(f"{waiting} customer email{'s' if waiting > 1 else ''} still without a draft")
    if not checked:
        said.append("it found no emails at all to check")
    elif search != "ok":
        said.append("its inbox search looked incomplete")
    return " and ".join(said)


def read_health(topic, fetch=None):
    """The support check-ins of the last 12 hours, [(time, line)], oldest first - from his relay (BUS_URL) AND ntfy.sh.
    2026-12-13: ntfy.sh refused three check-ins in a row (429, the cloud's shared daily limit) while the routine worked
    fine, and he got a "stopped" note for nothing. One place that can't be read is skipped; it raises only when none can."""
    servers = list(dict.fromkeys([(os.environ.get("BUS_URL") or "").strip().rstrip("/"), "https://ntfy.sh"]))
    if fetch is None:
        def fetch(u):
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": UA}), timeout=20) as r:
                return r.read().decode("utf-8", "replace")
    out, read, problem = [], 0, None
    for server in filter(None, servers):
        try:
            lines = fetch(f"{server}/{topic}-health/json?poll=1&since=12h").splitlines()
            got = [json.loads(raw) for raw in lines if raw.strip()]
        except Exception as e:
            problem = e
            continue
        read += 1
        for m in got:
            text = str(m.get("message") or "")
            if text.split(":")[0].strip().lower() == "support-drafts" and m.get("time"):
                out.append((float(m["time"]), text[:160]))
    if not read:
        raise problem or OSError("nothing to read")
    return sorted(out)


def _tell(st, key, note, now, send):
    """A note counts as told only when it went out (2026-12-05 review)."""
    if send is None or send(*note):
        st["support_told"] = {key: now} if key else {}
        return True
    return False


def support_check(topic, now, st, fetch=None, send=None):
    """(status word, (title, message) or None). st (saved between runs) remembers check-ins older than 12 hours.
    One check-in per clock hour: a run that posted twice (a retry after a refused curl) is still ONE run, so it can
    never look like "two bad runs in a row". send(title, message) -> True when delivered (None = tests)."""
    seen = {int(a // 3600): (a, line) for a, line in (st.get("support") or [])}
    try:
        for at, line in read_health(topic, fetch):
            hour = int(at // 3600)
            if hour not in seen or at >= seen[hour][0]:
                seen[hour] = (at, line)
        st["support_unread"] = 0
    except Exception:
        st["support_unread"] = int(st.get("support_unread") or 0) + 1
        told = st.get("support_told") or {}
        if st["support_unread"] >= UNREADABLE and now - float(told.get("unreadable") or 0) > AGAIN_H * 3600:
            note = ("Can't watch support drafts online",
                    "For 2 days GitHub couldn't read the support routine's check-ins. Open Claude and say: fix the "
                    "support drafts watcher.")
            if _tell(st, "unreadable", note, now, send):
                return "couldn't read", note
        return "couldn't read", None
    log = sorted(seen.values())[-6:]
    st["support"] = log
    first = float(st.setdefault("support_since", now))
    last = log[-1][0] if log else first
    missed = missed_support_runs(last, now)
    problem, note = "", None
    if missed >= SUPPORT_DOWN and now - last >= SUPPORT_PATIENCE_H * 3600:
        problem = "down"
        hours = int((now - last) // 3600)
        note = ("Support drafts haven't run",
                f"No support drafts for {hours} h, so customer emails may be waiting. Check the support inbox "
                "yourself, then open Claude and say: fix the support drafts. You'll get a note when it's back.")
    elif len(log) >= TROUBLE_RUNS and all(support_trouble(line) for _, line in log[-TROUBLE_RUNS:]):
        problem = "trouble"
        note = ("Support drafts may be missing mail",
                f"{TROUBLE_RUNS} support runs in a row said: {support_trouble(log[-1][1])}. Look at the support inbox "
                "yourself, then open Claude and say: fix the support drafts.")
    told = {k: v for k, v in (st.get("support_told") or {}).items() if k != "unreadable"}
    if problem and now - float(told.get(problem) or 0) > AGAIN_H * 3600:
        return problem, (note if _tell(st, problem, note, now, send) else None)
    if not problem and told:
        back = ("Support drafts working again", "The support drafts routine is checking in again.")
        return "ok", (back if _tell(st, "", back, now, send) else None)
    return problem or "ok", None


def telegram(title, message):
    tok, chat = (os.environ.get(k, "").strip() for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"))
    if not (tok and chat):
        return False
    body = urllib.parse.urlencode({"chat_id": chat, "text": f"{title}\n{message}"}).encode()
    try:
        urllib.request.urlopen(urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMessage", data=body,
                                                      headers={"User-Agent": UA}), timeout=20).read()
        return True
    except Exception:
        return False


def load():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(d):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(d), encoding="utf-8")


if __name__ == "__main__":
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if topic:
        st = load()
        word, note = support_check(topic, time.time(), st, send=telegram)
        save(st)
        print("support drafts:", word + (" (note sent)" if note else ""))
    tok = os.environ.get("REPAIR_GH_TOKEN", "").strip()
    if not tok:
        sys.exit(0)
    started, asked, looked = sweep(tok)
    print(f"sweep: {looked} jobs read, {len(started)} skipped job(s) started again, {len(asked)} sent to the self-repair")
