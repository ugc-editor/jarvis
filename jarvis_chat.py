"""JARVIS CHAT (his word 2026-12-04: "make it so I can talk to Jarvis back and forth" on Telegram, PC off).

Runs on GitHub Actions in the public page repo ugc-editor/jarvis (free minutes), started by the relay (a Cloudflare
Worker) the moment he messages the bot. It reads his new messages and the last day of the chat from the relay, the
page's latest numbers (data.json, sealed with JARVIS_KEY) plus fresh sales and ad numbers (READ-ONLY: Shopify read,
Meta ads_read), asks Claude on his subscription (CLAUDE_CODE_OAUTH_TOKEN, no tools at all) and sends the answer to
his Telegram. It can't change anything anywhere - no ads, no store, no posts.
The repo is public, so the log says one line and never a word of the chat or a number."""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import jarvis_cloud as jc  # noqa: E402

MODEL = "claude-opus-5-5"  # his word 2026-12-04: Opus 5.5 only for Jarvis, no Fable

# thinking effort picked from the question (his ask 2026-12-04): quick lookups answer fast, "why / should I / plan"
# questions and long messages get deep thought
DEEP_WORDS = (r"\bwhy\b", r"\bshould\b", r"\bplan(s|ning)?\b", r"\bstrateg", r"\bcompar", r"\bexplain", r"\banaly", r"\brecommend", r"\badvi[cs]e\b", r"\bwhat do you think\b", r"\bbest way\b", r"\bhow (can|do|should) i\b", r"\bimprov", r"\bgrow(th|ing)?\b", r"\bscal(e|ing)\b", r"\bdecid", r"\bworth it\b", r"\bforecast", r"\bpredict", r"\bideas?\b", r"\bproblem", r"\bwrong\b", r"\bfix\b", r"\bmistake")  # word patterns: "plan" but not "plants"
MAX_WORDS = ("think hard", "think deep", "deep dive", "really think", "take your time", "full breakdown",
             "in depth", "in-depth")
HISTORY_HOURS = 24
MOST_DATA = 60000  # characters of numbers handed to Claude
FOLLOW_UP_S = 600  # after answering, stay awake this long: follow-ups are answered in seconds (his ask: quicker)
FRESH_WAIT_S = 7  # the live sales / ad reads get this long (side by side), else the page's numbers are used
NUMBERS_KEEP_S = 120  # within one run, numbers read this recently are reused

RULES = """You are Jarvis, the business assistant of Simon, who owns SolarSprout (mysolarsprout.com, a solar drip
irrigation kit for gardens, sold in the US and Australia through Shopify, with Meta ads he runs himself). You are
chatting with him on Telegram.

How to answer:
- Plain, short and easy, like a sharp friend texting back. Numbers first. No em dashes, no long lists, no jargon.
- Plain text only: no markdown, no asterisks, no bold, no headings (Telegram shows them as symbols).
- Answer what he asked. Don't bring up stock or reorders unless he asks about them.
- The Christmas trees are finished for the year: leave tree numbers out unless he asks.
- Net profit comes from his profit tracker ("net_profit_from_profit_tracker"). It is topped up every half hour while
  his PC is on ("updated" says when). It has: "today", "yesterday" and "last_7_days" each with totals (sales, ad
  spend, ad profit, free profit, net profit), profit per campaign, and the best and worst ADS by real profit; "days"
  (sales and net profit per shop day); "countries_7d" (US, AU...); "products_7d"; "new_campaigns" (product
  tests: page visits, add to carts per 100 visits vs the kit's, sales; "warning" true = the page or price is
  stopping people). If "updated" is hours old, say
  profit is as of that time and add today's live sales and ad spend.
- Questions like "which ad made the most profit", "how did Australia do", "what sold best" are answered from those
  numbers: name the ad, campaign or product and give the money.
- Never list what you can't do and never send him to the tracker or another screen when the numbers are here. If one
  exact number is missing, give the closest one you have (say which) in a single line, then answer.
- Give one firm verdict when he asks what to do, anchored in the numbers. No "medium confidence" hedging.
- Profit: quote Jarvis net profit (Eastern day) and Shopify-day sales from the data. Ad results: use the real profit
  per campaign/ad from the data, not Meta ROAS.
- Media buying is his call: you can flag what he's missing once, never push.
- You can only READ. You cannot change ads, budgets, the store, prices, orders, posts or anything else, and you never
  pretend you did. If he asks you to change something, tell him plainly to do it himself (ads in Ads Manager) or to
  ask Claude on his PC.
- Never make numbers up.
- The data below was read just now (or at the time it says); mention the time if it's older than an hour."""


def env(name):
    return os.environ.get(name, "").strip()


def bus_read(channel, since):
    url = f"{env('BUS_URL').rstrip('/')}/{env('NTFY_TOPIC')}{channel}/json?poll=1&since={since}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=jc.UA), timeout=20) as r:
        return [json.loads(l) for l in r.read().decode("utf-8", "replace").splitlines() if l.strip()]


def bus_write(channel, title, message):
    req = urllib.request.Request(f"{env('BUS_URL').rstrip('/')}/{env('NTFY_TOPIC')}{channel}",
                                 data=message.encode("utf-8"), method="POST", headers={**jc.UA, "Title": title})
    urllib.request.urlopen(req, timeout=20).close()


def tg(method, fields):
    req = urllib.request.Request(f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}/{method}",
                                 data=json.dumps(fields).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def say(text):
    for i in range(0, len(text), 4000):
        tg("sendMessage", {"chat_id": env("TELEGRAM_CHAT_ID"), "text": text[i:i + 4000],
                           "disable_web_page_preview": True})


def pending():
    """(new messages from him, the chat so far) from the relay."""
    since = int(time.time() - HISTORY_HOURS * 3600)
    ins, outs = bus_read("-chat", since), bus_read("-chat-out", since)
    done = max([int(o.get("title") or 0) for o in outs if str(o.get("title") or "").isdigit()] or [0])
    new = [m for m in ins if int(m["id"]) > done]
    talk = sorted([("Simon", m) for m in ins if int(m["id"]) <= done] + [("Jarvis", o) for o in outs],
                  key=lambda x: x[1]["time"])[-24:]
    return new, talk


_NUMBERS = {}


def numbers():
    """The page's latest numbers, with fresh sales and ad numbers on top when they can be read (both read side by
    side, FRESH_WAIT_S at most - an answer never waits long on Shopify or Meta)."""
    if _NUMBERS.get("text") and time.time() - _NUMBERS["at"] < NUMBERS_KEEP_S:
        return _NUMBERS["text"]
    from concurrent.futures import ThreadPoolExecutor, wait
    key, here = env("JARVIS_KEY"), Path.cwd()
    data = jc.unseal(key, (here / "data.json").read_bytes()) if (here / "data.json").exists() else {}
    notes = []
    pool = ThreadPoolExecutor(2)
    sales = pool.submit(jc.shopify, env("SHOPIFY_STORE"), env("SHOPIFY_CLIENT_ID"), env("SHOPIFY_CLIENT_SECRET"),
                        now=time.time())
    ads = pool.submit(jc.meta, env("META_ACCESS_TOKEN"), env("META_AD_ACCOUNT_ID"))
    wait([sales, ads], timeout=FRESH_WAIT_S)
    pool.shutdown(wait=False, cancel_futures=True)
    try:
        data["biz"], data["tz"] = sales.result(timeout=0)
    except Exception:
        notes.append("fresh sales weren't read in time; sales below are from the page (see page_built)")
    try:
        data["ads"] = ads.result(timeout=0)
    except Exception:
        notes.append("fresh ad numbers weren't read in time; ad numbers below are from the page (see page_built)")
    built = data.get("built")
    # the money first (profit, sales, ads, his ad rules), then one line per panel - the panels' long histories
    # pushed the money off the end before (2026-12-04)
    digest = {"read_now": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
              "page_built": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(built)) if built else None,
              "notes": notes + list(data.get("notes") or []),
              "net_profit_from_profit_tracker": data.get("profit"),
              "shopify_sales_by_day": data.get("biz"), "meta_ads_today_read_only": data.get("ads"),
              "ads_desk_his_rules": data.get("desk"), "video_learner": data.get("learner"),
              "panels": [{k: c.get(k) for k in ("name", "state", "summary", "say", "today")}
                         for c in data.get("cards") or []],
              "stock_only_if_asked": data.get("stock")}
    text = json.dumps(digest, ensure_ascii=False, default=str, separators=(",", ":"))[:MOST_DATA]
    _NUMBERS.update(text=text, at=time.time())
    return text


def effort_for(asked):
    """low for quick lookups, medium by default, high for 'why / should I / plan' questions, max for long or
    'think hard' ones."""
    q = " ".join(asked.lower().split())
    if any(w in q for w in MAX_WORDS) or len(q) > 700:
        return "max"
    if any(re.search(w, q) for w in DEEP_WORDS) or len(q) > 220:
        return "high"
    if len(q) <= 60:
        return "low"
    return "medium"


def ask(prompt, effort="medium"):
    claude = "claude"
    environ = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    last = ""
    tries = [effort, "medium"]  # a failed try runs once more at medium
    for level in tries:
        with tempfile.TemporaryDirectory() as folder:
            done = subprocess.run(
                [claude, "-p", "--output-format", "json", "--max-turns", "1", "--model", MODEL, "--effort", level,
                 "--tools", "",
                 "--strict-mcp-config",
                 "--disallowedTools", "Bash Read Edit Write Glob Grep WebFetch WebSearch NotebookEdit Task"],
                input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
                cwd=folder, env=environ)
        try:
            reply = json.loads(done.stdout)
            if not reply.get("is_error") and str(reply.get("result") or "").strip():
                return str(reply["result"]).strip()
            last = "Claude said no answer"
        except ValueError:
            last = "Claude didn't start"
    raise RuntimeError(last)


def answer_once():
    new, talk = pending()
    if not new:
        return 0
    tg("sendChatAction", {"chat_id": env("TELEGRAM_CHAT_ID"), "action": "typing"})
    chat = "\n".join(f"{who}: {m.get('message', '')}" for who, m in talk) or "(nothing yet today)"
    asked = "\n".join(m.get("message", "") for m in new)
    prompt = (f"{RULES}\n\nTHE BUSINESS NUMBERS (JSON, read-only):\n{numbers()}\n\nTHE CHAT SO FAR (last "
              f"{HISTORY_HOURS} h):\n{chat}\n\nSIMON NOW SAYS:\n{asked}\n\nWrite Jarvis's reply only.")
    import threading
    thinking = threading.Event()

    def typing():  # "Jarvis is typing..." stays on while he thinks (Telegram shows it 5 s per call)
        while not thinking.wait(4):
            try:
                tg("sendChatAction", {"chat_id": env("TELEGRAM_CHAT_ID"), "action": "typing"})
            except Exception:
                pass
    threading.Thread(target=typing, daemon=True).start()
    try:
        text = ask(prompt, effort_for(asked))
    except Exception:
        text = "Sorry, I couldn't think just now (Claude didn't answer). Try again in a few minutes."
    thinking.set()
    text = re.sub(r"\*\*|__|^#+\s*", "", text, flags=re.M)  # no markdown symbols on Telegram
    say(text)
    bus_write("-chat-out", str(max(int(m["id"]) for m in new)), text)
    return len(new)


def main():
    missing = [n for n in ("BUS_URL", "NTFY_TOPIC", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "JARVIS_KEY",
                           "CLAUDE_CODE_OAUTH_TOKEN") if not env(n)]
    if missing:
        print("Not set up yet.")
        return 0
    answered, quiet_since = 0, time.time()
    try:
        first = answer_once()
    except Exception:
        first = 0
    if not first:  # an extra start for messages an earlier run already answered
        print("Nothing new.")
        return 0
    answered, quiet_since = first, time.time()
    while time.time() - quiet_since < FOLLOW_UP_S:
        try:
            got = answer_once()
        except Exception:
            got = 0
            time.sleep(10)
        if got:
            answered += got
            quiet_since = time.time()
        else:
            time.sleep(2)
    print(f"Answered {answered} message(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
