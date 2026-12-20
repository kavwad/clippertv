// Email Worker for tap.clippertv.app: hands each forwarded receipt to ClipperTV.
//
// Cloudflare Email Routing sends every message for the subdomain here (a
// catch-all rule). The app decides whose it is from the address's token and
// answers 404 for an address no rider has, which bounces the mail.

const MAX_BYTES = 2 * 1024 * 1024;

export default {
  async email(message, env) {
    if (message.rawSize > MAX_BYTES) {
      message.setReject("Message too large");
      return;
    }
    const raw = await new Response(message.raw).arrayBuffer();
    const resp = await fetch(env.INBOUND_URL, {
      method: "POST",
      headers: {
        authorization: `Bearer ${env.INBOUND_SECRET}`,
        "content-type": "message/rfc822",
        "x-tap-recipient": message.to,
      },
      body: raw,
    });
    if (resp.status === 404) {
      message.setReject("No such address");
      return;
    }
    if (!resp.ok) {
      // Throwing makes Cloudflare refuse the message for now, so the sending
      // server retries later instead of the receipt being lost.
      throw new Error(`ClipperTV answered ${resp.status}`);
    }
  },
};
