# tap-email

Email Worker behind `<token>@tap.clippertv.app`, the per-rider address for forwarded
receipts. It posts each message to the app's `/inbound/email`; see
`src/clippertv/ingest/tap.py`.

One-time setup:

1. Pick a secret: `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
   Add it as `INBOUND_SECRET` to the Modal secret `clippertv`, then redeploy the app.
2. `npx wrangler deploy` here, then `npx wrangler secret put INBOUND_SECRET` (same value).
3. Cloudflare dashboard, zone clippertv.app, Email > Email Routing: add the subdomain
   `tap.clippertv.app` (it adds the MX and SPF records for the subdomain only; the root
   domain's iCloud mail is untouched). Under Routing rules, set the catch-all for the
   subdomain to "Send to a Worker", `clippertv-tap-email`.
