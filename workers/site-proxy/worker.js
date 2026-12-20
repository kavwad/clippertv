// Cloudflare Worker "clippertv-redirect": proxies clippertv.app to the Modal
// dashboard, and preview.clippertv.app to the read-only preview
// (modal_preview.py). Each hostname needs a custom domain on this Worker and
// a Cloudflare Access application in front of it. Paste into the Worker's
// editor in the Cloudflare dashboard to deploy.
const ORIGINS = {
  "preview.clippertv.app": "kavwad--clippertv-preview-dashboard.us-west.modal.run",
};
const DEFAULT_ORIGIN = "kavwad--clippertv-dashboard.us-west.modal.run";

export default {
  async fetch(request) {
    const url = new URL(request.url);
    const host = url.hostname;
    const origin = ORIGINS[host] ?? DEFAULT_ORIGIN;
    url.hostname = origin; // Host + SNI become Modal's
    const resp = await fetch(new Request(url, request), { redirect: "manual" });
    const loc = resp.headers.get("Location");
    if (loc && loc.includes(origin)) { // keep redirects on our domain
      const r = new Response(resp.body, resp);
      r.headers.set("Location", loc.replaceAll(origin, host));
      return r;
    }
    return resp;
  },
};
