"""Payout watch (his ask 2026-12-05: "if the Shopify payouts get paused, it calls me ... don't modify anything with
the payouts at all. Only read only").

Runs online every 2 hours (the Watch job in the public Jarvis page repo, copied there by the PC from
ugc-editor/cloud/jarvis_watch_workflow.yml). It READS the Shopify Payments account and calls his Telegram (CallMeBot)
plus a Telegram note when payouts look paused:
  - the payments account isn't active (or Shopify shows no payments account at all),
  - a payout in the last 10 days failed or was cancelled (banks return a payout days later; each one rings once),
  - a payout has sat "scheduled" for more than 3 days (stuck),
  - no payout for 6 days (or twice his usual gap, if longer) while money is waiting.
One call per problem every 12 hours; one calm note when payouts look normal again. A problem only counts as told
when the call or the Telegram note actually went through.

Only a read-only query is ever sent (no mutation exists in this file). The log never shows an amount or a reason
(the repo is public): only "payouts: ok" / "payouts: problem". Standard library only.
Needs the app's read-only scopes read_shopify_payments_payouts + read_shopify_payments_accounts. TEST=true places a
test call and sends a test note."""
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

UA = {"User-Agent": "SolarSprout/1.0"}
STATE = Path("state") / "payout_watch.json"
VERSION = "2026-07"
# 2026-12-05: payoutSchedule isn't available for his account and bankAccounts needs a stricter scope, so the watch
# reads the account state, the balance and the payouts (enough for every pause sign below).
QUERY = """{ shopifyPaymentsAccount { activated
  balance { amount }
  payouts(first: 20, reverse: true) { nodes { issuedAt status } } } }"""
AGAIN_H = 12
STUCK_DAYS, QUIET_DAYS = 3, 6
CALLMEBOT = "https://api.callmebot.com/start.php"
LAST_CALL = ""


def _req(url, headers=None, data=None, form=None, timeout=30):
    head, body = dict(UA, **(headers or {})), None
    if form is not None:
        body, head["Content-Type"] = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
    elif data is not None:
        body, head["Content-Type"] = json.dumps(data).encode(), "application/json"
    with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=head), timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def read_account(env, req=_req):
    """The payments account (read only), None when Shopify shows no payments account, PermissionError when the app
    can't see payouts yet, RuntimeError for any other error (busy, down: the run turns red and the self-repair looks)."""
    store = env["SHOPIFY_STORE"].strip()
    tok = json.loads(req(f"https://{store}/admin/oauth/access_token",
                         form={"grant_type": "client_credentials", "client_id": env["SHOPIFY_CLIENT_ID"].strip(),
                               "client_secret": env["SHOPIFY_CLIENT_SECRET"].strip()}))["access_token"]
    got = json.loads(req(f"https://{store}/admin/api/{VERSION}/graphql.json",
                         headers={"X-Shopify-Access-Token": tok}, data={"query": QUERY}))
    errors = got.get("errors") or []
    if any((e.get("extensions") or {}).get("code") == "ACCESS_DENIED" for e in errors):
        raise PermissionError("the app can't see payouts yet")
    if errors and not (got.get("data") or {}).get("shopifyPaymentsAccount"):
        codes = sorted({str((e.get("extensions") or {}).get("code") or "error") for e in errors})
        raise RuntimeError("Shopify answered " + ", ".join(codes))
    if "data" not in got:
        raise RuntimeError("Shopify gave no data")
    return got["data"].get("shopifyPaymentsAccount")


def _ts(text):
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def quiet_limit(moving):
    """Days without a payout before it counts as quiet: 6, or twice his usual gap when his schedule is slower
    (2026-12-05 review: the schedule itself can't be read for his account; his payouts are daily)."""
    times = sorted(_ts(p.get("issuedAt")) for p in moving)
    gaps = sorted(b - a for a, b in zip(times, times[1:]) if b > a)
    usual = gaps[len(gaps) // 2] / 86400 if gaps else 0
    return max(QUIET_DAYS, 2 * usual + 1)


def problems(acc, now=None):
    """{key: plain words} for everything that looks like paused payouts. A failed payout's key carries its date, so
    each failure rings once (run() never rings the same failed:<date> twice)."""
    now = now or time.time()
    out = {}
    if acc is None:
        return {"inactive": "Shopify shows no payments account for your store, so payouts are stopped."}
    if not acc.get("activated"):
        out["inactive"] = "Your Shopify Payments account isn't active, so payouts are stopped."
    pays = sorted(((acc.get("payouts") or {}).get("nodes") or []), key=lambda p: _ts(p.get("issuedAt")), reverse=True)
    for p in pays:  # a bank sends a payout back 2-5 days later, when newer payouts already exist
        if p.get("status") in ("FAILED", "CANCELED") and now - _ts(p.get("issuedAt")) < 10 * 86400:
            day = str(p.get("issuedAt") or "")[:10]
            out[f"failed:{p.get('issuedAt')}"] = (f"Your Shopify payout from {day} " +
                                                  ("failed." if p["status"] == "FAILED" else "was cancelled."))
    if any(p.get("status") == "SCHEDULED" and now - _ts(p.get("issuedAt")) > STUCK_DAYS * 86400 for p in pays):
        out["stuck"] = f"A Shopify payout has been stuck on scheduled for more than {STUCK_DAYS} days."
    moving = [p for p in pays if p.get("status") in ("PAID", "IN_TRANSIT", "SCHEDULED")]
    waiting = sum(float((b or {}).get("amount") or 0) for b in acc.get("balance") or []) > 0
    newest = max((_ts(p.get("issuedAt")) for p in moving), default=0)
    limit = quiet_limit(moving)
    if waiting and newest and now - newest > limit * 86400:
        out["quiet"] = f"No Shopify payout for over {int(limit)} days while money is waiting in your balance."
    return out


# ------------------------------------------------------------------ telling him
def telegram(env, title, message, req=_req):
    tok, chat = env.get("TELEGRAM_BOT_TOKEN", "").strip(), env.get("TELEGRAM_CHAT_ID", "").strip()
    if not (tok and chat):
        return False
    try:
        req(f"https://api.telegram.org/bot{tok}/sendMessage",
            data={"chat_id": chat, "text": f"<b>{html.escape(title, False)}</b>\n{html.escape(message, False)}",
                  "parse_mode": "HTML"})
        return True
    except Exception:
        return False


def call(env, words, req=_req, tries=3, wait=70, sleep=time.sleep):
    """Rings his Telegram (CallMeBot reads the words out). A skipped call (FLOOD/busy) is tried again a minute
    later, up to 3 times. True only when CallMeBot says the call ran."""
    user = env.get("CALL_ME_USER", "").strip()
    if not user:
        return False
    user = user if user.startswith("@") or user.lstrip("+").isdigit() else "@" + user
    words = " ".join(f"Jarvis here. {words}".split())[:256]
    url = CALLMEBOT + "?" + urllib.parse.urlencode({"source": "web", "user": user, "text": words, "lang": "en-US-Standard-C",
                                                   "rpt": 2})
    global LAST_CALL
    for attempt in range(tries):
        if attempt:
            sleep(wait)
        try:
            text = " ".join(re.sub(r"(?s)<script.*?</script>|<[^>]+>", " ", req(url, timeout=90)).split())
        except Exception as e:
            LAST_CALL = "no answer (" + type(e).__name__ + ")"
            continue
        # a few words for the public log, never his name: why a call didn't go through
        if re.search(r"not authori[sz]ed|invalid", text, re.I):
            LAST_CALL = "not allowed (bot not authorised)"
            return False
        if re.search(r"flood|too many users", text, re.I):
            LAST_CALL = "CallMeBot busy (flood)"
        elif re.search(r"65 seconds", text, re.I):
            LAST_CALL = "too soon after another call (65 s rule)"
        elif re.search(r"\berror\b|skipped", text, re.I):
            LAST_CALL = "other error"
        elif re.search(r"script ended|call (started|placed|queued)|starting telegram audio call", text, re.I):
            LAST_CALL = "placed"
            return True
        else:
            LAST_CALL = "unknown reply"
    return False


def load():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(d):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(d), encoding="utf-8")


def run(env, now=None, req=_req, ring=None):
    now = now or time.time()
    ring = ring or (lambda words: call(env, words, req=req))
    d = load()
    if (env.get("TEST") or "").lower() == "true":
        rang = ring("Payout watch test. If payouts ever get paused, I will call you like this.")
        telegram(env, "Payout watch test", "Test call " + ("placed." if rang else "didn't go through (CallMeBot was "
                                                                                  "busy). Telegram notes still work."), req=req)
        save(d)
        return "test: call " + ("placed" if rang else "not placed - " + LAST_CALL)
    try:
        acc = read_account(env, req=req)
    except PermissionError:
        if now - float(d.get("told_access") or 0) > 7 * 86400:
            telegram(env, "Payout watch can't see payouts yet",
                     "Add the two read-only payout permissions to the Jarvis app in Shopify (see the steps Claude gave "
                     "you). Until then I can't watch your payouts.", req=req)
            d["told_access"] = now
        save(d)
        return "payouts: can't see them yet"
    found = problems(acc, now)
    called = d.setdefault("called", {})
    failed_told = d.setdefault("failed_told", [])
    fresh = {k: v for k, v in found.items()
             if (k not in failed_told if k.startswith("failed:") else now - float(called.get(k) or 0) > AGAIN_H * 3600)}
    told = True
    if fresh:
        words = " ".join(fresh.values())
        rang = ring("Your Shopify payouts look paused. " + words + " Check your Shopify payouts page.")
        print("call:", "placed" if rang else "not placed - " + LAST_CALL)
        noted = telegram(env, "Shopify payouts look paused", words + " Open Shopify > Settings > Payments > Payouts "
                         "to see why." + ("" if rang else " (The call didn't go through, so this note is the alert.)"),
                         req=req)
        told = bool(rang or noted)
        if told:  # 2026-12-05 review: only when it reached him; otherwise the next run (2 h) tries again
            for k in fresh:
                if k.startswith("failed:"):
                    failed_told.append(k)
                else:
                    called[k] = now
        else:
            print("alert: not delivered, trying again next run")
    if not found and d.get("problem"):
        telegram(env, "Shopify payouts look normal again", "The payout problem I called you about is cleared.", req=req)
    d["problem"] = bool(found) and (told or d.get("problem", False))
    d["called"] = {k: v for k, v in called.items() if k in found}
    d["failed_told"] = failed_told[-30:]
    d["checked"] = now
    save(d)
    return "payouts: problem" if found else "payouts: ok"


if __name__ == "__main__":
    need = ("SHOPIFY_STORE", "SHOPIFY_CLIENT_ID", "SHOPIFY_CLIENT_SECRET")
    if not all(os.environ.get(k) for k in need) and (os.environ.get("TEST") or "").lower() != "true":
        sys.exit("payouts: the Shopify secrets aren't set")
    try:
        print(run(os.environ))
    except Exception as e:  # never show anything private in the public log
        print("payouts: couldn't check this time (" + type(e).__name__ + ")")
        sys.exit(1)
