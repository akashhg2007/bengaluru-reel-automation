/**
 * Exact-time Cloudflare Worker Cron Scheduler for @bengalurustoriess & YouTube Shorts.
 * Triggers GitHub Actions workflow_dispatch cleanly at 7:00 AM, 12:00 PM, and 4:00 PM IST.
 */

const CRON_TO_SLOT = {
  "30 1 * * *": "morning",
  "30 6 * * *": "noon",
  "30 10 * * *": "evening",
};

function slotFromUtcHour(date) {
  const istMinutes = ((date.getUTCHours() * 60 + date.getUTCMinutes() + 330) % 1440);
  if (istMinutes < 10 * 60) return "morning";
  if (istMinutes < 14 * 60 + 30) return "noon";
  return "evening";
}

async function dispatchWorkflow(env, slot, skipUpload = false, skipIfSlotDone = true) {
  if (!env.GH_TOKEN) {
    throw new Error("Missing GH_TOKEN secret in Cloudflare Worker");
  }
  const url = `https://api.github.com/repos/${env.GH_OWNER}/${env.GH_REPO}/actions/workflows/${env.GH_WORKFLOW}/dispatches`;
  const resp = await fetch(url, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GH_TOKEN}`,
      Accept: "application/vnd.github+json",
      "User-Agent": "bengaluru-reel-scheduler/1.0",
      "X-GitHub-Api-Version": "2022-11-28",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      ref: env.GH_REF || "main",
      inputs: {
        slot,
        skip_upload: skipUpload ? "true" : "false",
        skip_if_slot_done: skipIfSlotDone ? "true" : "false",
      },
    }),
  });
  if (!resp.ok) {
    const errText = await resp.text();
    throw new Error(`GitHub dispatch failed HTTP ${resp.status}: ${errText}`);
  }
  return { ok: true, slot, skip_upload: skipUpload, skip_if_slot_done: skipIfSlotDone, status: resp.status };
}

export default {
  async scheduled(controller, env, ctx) {
    const slot = CRON_TO_SLOT[controller.cron] || slotFromUtcHour(new Date(controller.scheduledTime || Date.now()));
    console.log(`[Scheduler] Cron "${controller.cron}" triggered -> slot=${slot}`);
    const res = await dispatchWorkflow(env, slot, false, true);
    console.log("[Scheduler] Dispatched:", JSON.stringify(res));
  },

  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/") {
      return Response.json({
        ok: true,
        service: "bengaluru-reel-scheduler",
        repo: `${env.GH_OWNER}/${env.GH_REPO}`,
        schedules_ist: ["07:00 (morning)", "12:00 (noon)", "16:00 (evening)"],
      });
    }

    if (request.method === "POST" && url.pathname === "/trigger") {
      const auth = request.headers.get("Authorization") || "";
      if (!env.TRIGGER_SECRET || auth !== `Bearer ${env.TRIGGER_SECRET}`) {
        return Response.json({ ok: false, error: "Unauthorized" }, { status: 401 });
      }
      const slot = url.searchParams.get("slot") || slotFromUtcHour(new Date());
      if (!["morning", "noon", "evening"].includes(slot)) {
        return Response.json({ ok: false, error: "Invalid slot" }, { status: 400 });
      }
      const skipUpload = url.searchParams.get("skip_upload") === "true";
      const skipIfDone = url.searchParams.get("skip_if_slot_done") !== "false";
      const result = await dispatchWorkflow(env, slot, skipUpload, skipIfDone);
      return Response.json(result);
    }

    return Response.json({ ok: false, error: "Not found" }, { status: 404 });
  },
};
