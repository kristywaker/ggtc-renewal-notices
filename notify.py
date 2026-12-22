#!/usr/bin/env python3
"""GGTC yearly renewal notices.

Every run: read Stripe (read-only key), find yearly GoGet'Em Community
subscriptions that renew in 1..7 days (US Eastern dates), and POST one
webhook per subscription renewal to GoHighLevel. Each renewal is sent once:
sent renewals are recorded in state/sent.json (committed back by the workflow).

Modes (env MODE):
  dry-run  list who would fire, send nothing (default)
  live     send for real
  test     send ONE sample payload (fake person) so GHL can map fields

Python standard library only, so nothing to install and nothing to break.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state", "sent.json")
LEAD_DAYS = 7          # notify when renewal is this many days out
CATCH_UP_MIN_DAYS = 1  # if a run was missed, still send until 1 day before renewal

# Staff and test accounts: never notified.
EXCLUDE_EMAILS = {
    "akinwandesammy02@gmail.com",
    "tech@gogosrealestate.com",
    "assistant@gogopreneur.com",
    "nsduraes@icloud.com",
    "nataliasduraes@gmail.com",
}
EXCLUDE_NAMES = {"samuel akinwande"}

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "config.json"), encoding="utf-8") as _f:
    CONFIG = json.load(_f)

STRIPE_KEY = os.environ.get("STRIPE_READ_KEY", "").strip()
# A GitHub secret wins; otherwise the URL in config.json is used.
WEBHOOK_URL = (os.environ.get("GHL_WEBHOOK_URL") or CONFIG.get("ghl_webhook_url", "")).strip()
# Manual runs pick a mode; scheduled runs use config.json "mode" (dry-run until switched to live).
MODE = (os.environ.get("MODE") or CONFIG.get("mode", "dry-run")).strip().lower()
SUMMARY = os.environ.get("GITHUB_STEP_SUMMARY")
REPORT_FILE = os.path.join(HERE, "state", "last-run.md")
_report = []


def log(msg):
    print(msg, flush=True)


def summary(md):
    _report.append(md)
    os.makedirs(os.path.dirname(REPORT_FILE), exist_ok=True)
    with open(REPORT_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(_report) + "\n")
    if SUMMARY:
        with open(SUMMARY, "a", encoding="utf-8") as f:
            f.write(md + "\n")


def stripe_get(path, params):
    """GET from the Stripe API with retries. Read-only by construction."""
    query = urllib.parse.urlencode(params, doseq=True)
    url = f"https://api.stripe.com/v1/{path}?{query}"
    for attempt in range(5):
        req = urllib.request.Request(url, headers={
            "Authorization": f"Bearer {STRIPE_KEY}",
            "Stripe-Version": "2024-06-20",  # pinned: current_period_end lives on the subscription
        })
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            if e.code in (429, 500, 502, 503, 504) and attempt < 4:
                time.sleep(2 ** attempt * 3)
                continue
            raise RuntimeError(f"Stripe {path} failed: HTTP {e.code} {body}")
        except urllib.error.URLError as e:
            if attempt < 4:
                time.sleep(2 ** attempt * 3)
                continue
            raise RuntimeError(f"Stripe {path} unreachable: {e}")


def stripe_list(path, params):
    out, after = [], None
    while True:
        p = dict(params, limit=100)
        if after:
            p["starting_after"] = after
        page = stripe_get(path, p)
        out.extend(page["data"])
        if not page.get("has_more"):
            return out
        after = page["data"][-1]["id"]


def post_webhook(payload):
    data = json.dumps(payload).encode("utf-8")
    last = None
    for attempt in range(5):
        req = urllib.request.Request(WEBHOOK_URL, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                if 200 <= r.status < 300:
                    return r.status
                last = f"HTTP {r.status}"
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code} {e.read().decode('utf-8', 'replace')[:200]}"
            if e.code < 500 and e.code != 429:
                break
        except urllib.error.URLError as e:
            last = str(e)
        time.sleep(2 ** attempt * 3)
    raise RuntimeError(f"webhook failed: {last}")


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {"sent": {}}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, sort_keys=True)
        f.write("\n")


def money(cents):
    return f"${cents / 100:,.2f}"


def split_name(full):
    parts = (full or "").strip().split()
    if not parts:
        return "", ""
    return parts[0], " ".join(parts[1:])


def build_payload(sub, cust, product_name, amount_cents, renew_dt, days_out):
    full = (cust.get("name") or "").strip()
    first, last = split_name(full)
    renew_et = renew_dt.astimezone(ET)
    return {
        "event": "yearly_renewal_7_days",
        "full_name": full,
        "first_name": first,
        "last_name": last,
        "email": (cust.get("email") or "").strip().lower(),
        "phone": (cust.get("phone") or "").strip(),
        "renewal_date": renew_et.strftime("%Y-%m-%d"),
        "renewal_date_text": renew_et.strftime("%B %-d, %Y"),
        # Same moment as the renewal: the current paid year ends and the card is charged.
        "subscription_end_date": renew_et.strftime("%Y-%m-%d"),
        "subscription_end_date_text": renew_et.strftime("%B %-d, %Y"),
        "charge_date": renew_et.strftime("%Y-%m-%d"),
        "charge_date_text": renew_et.strftime("%B %-d, %Y"),
        "days_until_renewal": days_out,
        "amount": round(amount_cents / 100, 2),
        "amount_text": money(amount_cents),
        "currency": (sub.get("currency") or "usd").upper(),
        "product": product_name,
        "plan": "Yearly",
        "stripe_subscription_id": sub["id"],
        "stripe_customer_id": cust.get("id", ""),
    }


def plan_amount(sub, item):
    price = item["price"]
    cents = (price.get("unit_amount") or 0) * (item.get("quantity") or 1)
    disc = sub.get("discount") or {}
    coupon = disc.get("coupon") or {}
    if coupon and coupon.get("duration") in ("forever", "repeating"):
        if coupon.get("percent_off"):
            cents = round(cents * (1 - coupon["percent_off"] / 100))
        elif coupon.get("amount_off"):
            cents = max(0, cents - coupon["amount_off"])
    return cents


def renewal_amount(sub, item):
    """What the member is expected to be charged at renewal.

    GoHighLevel applies its coupons as a negative line item when each renewal
    invoice is created, so the subscription itself shows the full plan price.
    The last paid invoice on the subscription is the best predictor of the
    next charge. Falls back to the plan price only when no paid invoice exists.
    A permission error on invoices stops the run (so the watchdog alerts)
    instead of sending a wrong amount.
    Returns (cents, source).
    """
    try:
        invs = stripe_get("invoices", {"subscription": sub["id"], "status": "paid", "limit": 10})["data"]
    except RuntimeError as e:
        if "HTTP 401" in str(e) or "HTTP 403" in str(e):
            raise RuntimeError("Stripe key cannot read invoices. Add Invoices: Read to the "
                               "restricted key so renewal amounts include GHL coupons. " + str(e))
        raise
    invs = [i for i in invs if (i.get("total") or 0) > 0
            and i.get("billing_reason") in ("subscription_cycle", "subscription_create", "subscription_update")]
    if invs:
        last = max(invs, key=lambda i: i.get("created") or 0)
        return last["total"], f"last paid invoice {last['id']}"
    return plan_amount(sub, item), "plan price (no paid invoice found)"


def find_due(now):
    products = {p["id"]: p.get("name") or "" for p in stripe_list("products", {})}
    subs = []
    for status in ("active", "trialing"):
        subs += stripe_list("subscriptions", {"status": status, "expand[]": "data.customer"})

    yearly_total, due, skipped = 0, [], []
    today = now.astimezone(ET).date()
    for sub in subs:
        item = None
        for it in sub["items"]["data"]:
            name = products.get(it["price"].get("product"), "")
            rec = it["price"].get("recurring") or {}
            if "community" in name.lower() and rec.get("interval") == "year":
                item = (it, name)
                break
        if not item:
            continue
        it, product_name = item
        yearly_total += 1
        cust = sub.get("customer") or {}
        if not isinstance(cust, dict) or cust.get("deleted"):
            continue
        email = (cust.get("email") or "").strip().lower()
        name = (cust.get("name") or "").strip()
        period_end = sub.get("current_period_end") or it.get("current_period_end")
        renew_dt = datetime.fromtimestamp(period_end, tz=timezone.utc)
        days_out = (renew_dt.astimezone(ET).date() - today).days
        if not (CATCH_UP_MIN_DAYS <= days_out <= LEAD_DAYS):
            continue
        who = f"{name or '(no name)'} <{email or 'no email'}>"
        if sub.get("cancel_at_period_end") or (sub.get("cancel_at") and sub["cancel_at"] <= period_end):
            skipped.append((who, "set to cancel, will not renew"))
            continue
        if email in EXCLUDE_EMAILS or name.lower() in EXCLUDE_NAMES:
            skipped.append((who, "staff/test account"))
            continue
        if not email:
            skipped.append((who, "no email in Stripe"))
            continue
        amount, amount_source = renewal_amount(sub, it)
        plan = plan_amount(sub, it)
        if amount != plan:
            log(f"{who}: renewal amount {money(amount)} from {amount_source}, plan price {money(plan)}")
        if amount <= 0:
            skipped.append((who, "$0 renewal"))
            continue
        key = f"{sub['id']}:{period_end}"
        payload = build_payload(sub, cust, product_name, amount, renew_dt, days_out)
        payload["amount_source"] = amount_source
        payload["plan_price"] = round(plan / 100, 2)
        due.append((key, payload))
    return yearly_total, due, skipped


def main():
    now = datetime.now(timezone.utc)
    log(f"Mode: {MODE}. Run at {now.astimezone(ET):%Y-%m-%d %H:%M} ET")
    if MODE not in ("dry-run", "live", "test"):
        sys.exit(f"Unknown MODE {MODE}")
    if MODE in ("live", "test") and not WEBHOOK_URL:
        sys.exit("GHL_WEBHOOK_URL secret is missing")

    if MODE == "test":
        # Fake member renewing exactly LEAD_DAYS from today (Eastern), sent to TEST_EMAIL if given.
        import random
        from datetime import timedelta
        first = random.choice(["Jordan", "Taylor", "Morgan", "Riley", "Avery", "Casey", "Quinn", "Harper"])
        last = random.choice(["Rivera", "Bennett", "Collins", "Hayes", "Brooks", "Foster", "Reyes", "Sullivan"])
        d = (now.astimezone(ET) + timedelta(days=LEAD_DAYS))
        ymd, text = d.strftime("%Y-%m-%d"), d.strftime("%B %-d, %Y")
        sample = {
            "event": "yearly_renewal_7_days", "full_name": f"{first} {last}", "first_name": first,
            "last_name": last,
            "email": (os.environ.get("TEST_EMAIL") or "renewal-test@example.com").strip().lower(),
            "phone": "+1555" + str(random.randint(1000000, 9999999)),
            "renewal_date": ymd, "renewal_date_text": text,
            "subscription_end_date": ymd, "subscription_end_date_text": text,
            "charge_date": ymd, "charge_date_text": text,
            "days_until_renewal": LEAD_DAYS, "amount": 799.0, "amount_text": "$799.00", "currency": "USD",
            "product": "GoGet'Em Community Yearly", "plan": "Yearly",
            "stripe_subscription_id": "sub_TEST", "stripe_customer_id": "cus_TEST", "test": True,
        }
        post_webhook(sample)
        log("Test payload sent.")
        summary("### Test payload sent to GHL\n```json\n" + json.dumps(sample, indent=2) + "\n```")
        return

    if not STRIPE_KEY:
        summary(f"## GGTC renewal notices ({MODE})\nRun {now.astimezone(ET):%b %-d, %Y %-I:%M %p} ET. "
                "STOPPED: the STRIPE_READ_KEY secret is missing in the repo settings.")
        sys.exit("STRIPE_READ_KEY secret is missing")

    state = load_state()
    try:
        yearly_total, due, skipped = find_due(now)
    except Exception as e:
        summary(f"## GGTC renewal notices ({MODE})\nRun {now.astimezone(ET):%b %-d, %Y %-I:%M %p} ET. STOPPED: {e}")
        raise
    log(f"Yearly community subscriptions found: {yearly_total}")
    if yearly_total == 0:
        sys.exit("Found 0 yearly subscriptions: the Stripe key or data looks wrong. Failing so someone looks.")

    # Renewals Gogo handles by hand (config.json "skip_renewals": "<sub_id>:<period_end>").
    skip = set(CONFIG.get("skip_renewals", []))
    pending = [(k, p) for k, p in due if k not in state["sent"] and k not in skip]
    already = len(due) - len(pending)
    summary(f"## GGTC renewal notices ({MODE})\nRun {now.astimezone(ET):%b %-d, %Y %-I:%M %p} ET. "
            f"Yearly subs in Stripe: {yearly_total}. Due in {CATCH_UP_MIN_DAYS}-{LEAD_DAYS} days and not sent yet: "
            f"{len(pending)}. Already sent earlier: {already}.\n")
    if pending:
        summary("| Name | Email | Phone | Renews | Days | Amount |\n|---|---|---|---|---|---|")
    failures = []
    for key, p in sorted(pending, key=lambda kp: kp[1]["renewal_date"]):
        line = f"{p['full_name']} | {p['email']} | {p['phone'] or '-'} | {p['renewal_date']} | {p['days_until_renewal']} | {p['amount_text']}"
        summary(f"| {line} |")
        if MODE != "live":
            log(f"WOULD SEND: {line}")
            continue
        try:
            post_webhook(p)
            state["sent"][key] = {"email": p["email"], "name": p["full_name"],
                                  "renewal_date": p["renewal_date"], "sent_at": now.isoformat()}
            save_state(state)  # save after each send so a crash never causes a repeat
            log(f"SENT: {line}")
        except Exception as e:  # keep going for the others, fail the run at the end
            failures.append(f"{p['full_name']} <{p['email']}>: {e}")
            log(f"FAILED: {line}: {e}")
    if skipped:
        summary("\n**Skipped (inside the window but will not be notified):**")
        for who, why in skipped:
            summary(f"- {who}: {why}")
    if failures:
        summary("\n**FAILED SENDS (will retry next run):**\n" + "\n".join(f"- {f}" for f in failures))
        sys.exit(f"{len(failures)} webhook(s) failed; they will be retried on the next run")


if __name__ == "__main__":
    main()
