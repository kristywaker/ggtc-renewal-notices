# GGTC yearly renewal notices

Sends one webhook to the GoGet'Em Community GHL account 7 days before each
yearly GoGet'Em Community subscription renews in Stripe. Runs on GitHub
Actions twice a day, so no computer has to be on.

## How it works
1. Reads Stripe with a **read-only** restricted key (it can't charge, refund or change anything).
2. Keeps yearly subscriptions whose product name contains "Community" (The Circle is left out).
3. Skips subscriptions set to cancel, staff/test accounts, $0 renewals and customers with no email.
4. Fires when the renewal (Eastern date) is 7 days away. If a run is ever missed, it still fires
   on the next run, up to 1 day before renewal.
5. Records every sent renewal in `state/sent.json`, so each person gets one webhook per renewal.
6. A failed send is retried 5 times in the run, then again on the next run, and the run is marked
   failed so GitHub emails the repo owner.

## Payload sent to GHL
```json
{
  "event": "yearly_renewal_7_days",
  "full_name": "Chanel Stafford", "first_name": "Chanel", "last_name": "Stafford",
  "email": "member@example.com", "phone": "+19165550000",
  "renewal_date": "2026-12-28", "renewal_date_text": "December 28, 2026",
  "subscription_end_date": "2026-12-28", "subscription_end_date_text": "December 28, 2026",
  "charge_date": "2026-12-28", "charge_date_text": "December 28, 2026",
  "days_until_renewal": 7,
  "amount": 799.0, "amount_text": "$799.00", "currency": "USD",
  "product": "GoGet'Em Community Yearly", "plan": "Yearly",
  "stripe_subscription_id": "sub_...", "stripe_customer_id": "cus_..."
}
```

## Settings
- Secret `STRIPE_READ_KEY` (repo Settings > Secrets and variables > Actions): Stripe restricted key,
  Read on Subscriptions, Customers, Products, Prices. Nothing else.
- `config.json`: `mode` for the scheduled runs (`dry-run` lists who would fire and sends nothing,
  `live` sends) and `ghl_webhook_url`. A `GHL_WEBHOOK_URL` secret, if set, overrides the URL.
- `state/last-run.md`: what the latest run did. `state/sent.json`: every renewal already sent.

## Run by hand
Actions tab > "GGTC yearly renewal notices" > Run workflow > pick `dry-run`, `live` or `test`
(`test` sends one fake person so GHL can map the fields). Each run's summary shows the list.
