# tap-email

Email Worker for all of clippertv.app's mail. Riders forward receipts to their own
`<code>@clippertv.app` (see `src/clippertv/ingest/tap.py`); personal names listed in
`FORWARDS` are forwarded to a real inbox; everything else bounces.

One-time setup (Cloudflare account "Personal", zone clippertv.app):

1. Email > Email Routing > Destination addresses: add and verify the inbox(es) that
   personal names forward to.
2. Deploy this Worker (`npx wrangler deploy`) and set `FORWARDS`, e.g.
   `{"kaveh": "me@icloud.com"}`.
3. Onboard clippertv.app to Email Routing. This replaces the domain's MX records with
   Cloudflare's (remove the iCloud MX records first) and adds Cloudflare's SPF include.
4. Routing rules: set the catch-all to "Send to a Worker", `clippertv-tap-email`.
5. Optional: a shared `INBOUND_SECRET` in both the Worker and the Modal secret.
