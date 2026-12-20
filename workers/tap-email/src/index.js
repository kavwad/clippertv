// Email Worker for clippertv.app: every message for the domain comes here
// (Email Routing's catch-all rule).
//
// - A personal name in FORWARDS (JSON, e.g. {"kaveh": "me@icloud.com"}) is
//   forwarded to that verified destination address.
// - Anything shaped like a rider's code (10 letters/digits) is posted to
//   ClipperTV, which answers 404 for a code no rider has: that mail bounces.
// - Anything else bounces.

const MAX_BYTES = 2 * 1024 * 1024;
const TOKEN = /^[a-z2-9]{10}$/;

export default {
  async email(message, env) {
    const [local] = message.to.toLowerCase().split("@");
    const forwards = JSON.parse(env.FORWARDS || "{}");
    if (forwards[local]) {
      await message.forward(forwards[local]);
      return;
    }
    if (!TOKEN.test(local)) {
      message.setReject("No such address");
      return;
    }
    if (message.rawSize > MAX_BYTES) {
      message.setReject("Message too large");
      return;
    }
    const raw = await new Response(message.raw).arrayBuffer();
    const headers = {
      "content-type": "message/rfc822",
      "x-tap-recipient": message.to,
    };
    if (env.INBOUND_SECRET) headers.authorization = `Bearer ${env.INBOUND_SECRET}`;
    const resp = await fetch(env.INBOUND_URL, { method: "POST", headers, body: raw });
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
