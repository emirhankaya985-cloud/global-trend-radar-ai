const OWNER = "emirhankaya985-cloud";
const REPO = "global-trend-radar-ai";
const TARGETS = { trend: { workflow: "radar.yml", title: "neon-recovery/" }, market: { workflow: "market-news.yml", title: "market-recovery/" } };
const API = "https://api.github.com";

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const json = (data, status = 200) =>
  new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json; charset=utf-8" },
  });

function log(stage, fields = {}) {
  console.log(JSON.stringify({ component: "gtrrecovery", stage, ...fields }));
}

function isoSlot(date) {
  return date.toISOString().slice(0, 13) + ":00:00Z";
}

async function github(path, token, options = {}) {
  const response = await fetch(API + path, {
    ...options,
    headers: {
      Accept: "application/vnd.github+json",
      Authorization: "Bearer " + token,
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "GlobalTrendRadarNeonRecovery",
      ...(options.headers || {}),
    },
    signal: AbortSignal.timeout(12000),
  });
  return response;
}

async function recoverWorkflow(request, target) {
    const invocation = request.headers.get("x-neon-trigger-invocation-id");
    if (request.method !== "POST" || !invocation) {
      return json({ error: "Neon scheduled trigger required" }, 401);
    }

    let payload;
    try {
      payload = await request.json();
    } catch {
      return json({ error: "Invalid trigger payload" }, 400);
    }

    // New Market fallback is bound to the existing genuine scheduled trigger only.
    // The Neon proxy strips client-supplied x-neon-* headers; also bind the body
    // invocation and exact configured trigger ID, per the trigger wire contract.
    if (target === TARGETS.market &&
        (payload?.version !== 1 || payload?.invocation_id !== invocation ||
         payload?.trigger?.type !== "schedule" ||
         payload?.trigger?.id !== "trigger-0cf132f5-158e-408e-9ba2-e9cf4e0c0afc")) {
      return json({ error: "Unexpected Market trigger delivery" }, 401);
    }
    const scheduledAt = payload?.data?.scheduled_at;
    const scheduledDate = new Date(scheduledAt);
    if (!scheduledAt || Number.isNaN(scheduledDate.getTime())) {
      return json({ error: "Missing scheduled_at" }, 400);
    }

    const slotDate = new Date(scheduledDate);
    slotDate.setUTCMinutes(0, 0, 0);
    const slot = isoSlot(slotDate);
    const token = process.env.GITHUB_TOKEN;
    const fields = { slot, invocation_id: invocation, workflow: target.workflow };

    if (!token) {
      log("token_missing", fields);
      return json({ error: "GITHUB_TOKEN secret is not configured" }, 503);
    }

    const start37 = slotDate.getTime() + 37 * 60_000;
    const start50 = slotDate.getTime() + 50 * 60_000;
    // Production recovery is only authorized around the scheduled :50 window.
    if (scheduledDate.getTime() !== start50 ||
        Date.now() < start50 - 60_000 || Date.now() > start50 + 12 * 60_000) {
      log("outside_recovery_window", fields);
      return json({ ok: true, action: "skipped_outside_recovery_window", slot });
    }
    const endOfSlot = slotDate.getTime() + 60 * 60_000;
    if (target === TARGETS.market && Date.now() >= endOfSlot) {
      log("market_stale_slot", fields);
      return json({ ok: true, action: "skipped_stale_slot", slot });
    }
    const deadline = Math.min(Date.now() + 150_000, start50 + 14 * 60_000,
      target === TARGETS.market ? endOfSlot : Infinity);
    let decision = "no_run";

    while (Date.now() < deadline) {
      const response = await github(
        "/repos/" + OWNER + "/" + REPO +
          "/actions/workflows/" + target.workflow + "/runs?branch=main&per_page=100",
        token,
      );
      if (!response.ok) {
        const body = (await response.text()).slice(0, 300);
        log("actions_read_failed", { ...fields, status: response.status, detail: body });
        return json({ error: "GitHub Actions status lookup failed" }, 502);
      }

      const data = await response.json();
      const runs = (data.workflow_runs || []).filter((run) =>
        run.head_branch === "main" &&
        run.event === "schedule" &&
        Date.parse(run.created_at) >= start37 &&
        Date.parse(run.created_at) < start50 + 60_000
      );
      const primary = runs
        .filter((run) => Date.parse(run.created_at) < start50)
        .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))[0];
      const githubBackup = runs
        .filter((run) => Date.parse(run.created_at) >= start50)
        .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))[0];

      const recoveries = (data.workflow_runs || []).filter((run) =>
        run.event === "workflow_dispatch" &&
        run.display_title === target.title + slot &&
        Date.parse(run.created_at) >= start50 - 60_000 &&
        Date.parse(run.created_at) <= start50 + 15 * 60_000
      );
      if (recoveries.length) {
        log("recovery_already_dispatched", { ...fields, run_id: recoveries[0].id });
        return json({ ok: true, action: "already_dispatched", slot });
      }

      const primarySucceeded =
        primary?.status === "completed" && primary.conclusion === "success";
      if (primarySucceeded) {
        log("primary_succeeded", { ...fields, run_id: primary.id });
        return json({ ok: true, action: "skipped_primary_success", slot });
      }

      const waitingOnGithubBackup =
        githubBackup && githubBackup.status !== "completed";
      const primaryPending = primary && primary.status !== "completed";
      if (waitingOnGithubBackup || primaryPending) {
        decision = "waiting_for_actions";
        await wait(10000);
        continue;
      }

      if (primary && primary.status === "completed" &&
          primary.conclusion !== "success") {
        decision = "primary_failed";
        break;
      }
      if (githubBackup?.status === "completed" &&
          githubBackup.conclusion === "success") {
        log("github_backup_succeeded", { ...fields, run_id: githubBackup.id });
        return json({ ok: true, action: "skipped_github_backup_success", slot });
      }
      if (githubBackup?.status === "completed" &&
          githubBackup.conclusion !== "success") {
        decision = "github_backup_failed";
        break;
      }
      decision = "no_scheduled_run";
      await wait(10000);
    }

    // Never queue a competing Market run while an accepted native run is pending.
    if (target === TARGETS.market && decision === "waiting_for_actions") {
      log("market_native_pending", fields);
      return json({ ok: true, action: "skipped_native_pending", slot });
    }
    // Recheck before dispatch; a slow Actions API call may cross the hour.
    if (target === TARGETS.market && Date.now() >= endOfSlot) {
      log("market_stale_slot", fields);
      return json({ ok: true, action: "skipped_stale_slot", slot });
    }
    const response = await github(
      "/repos/" + OWNER + "/" + REPO + "/actions/workflows/" + target.workflow + "/dispatches",
      token,
      {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          ref: "main",
          inputs: {
            recovery_slot: slot,
            recovery_invocation: invocation,
          },
        }),
      },
    );
    if (response.status !== 204) {
      log("dispatch_failed", { ...fields, reason: decision, status: response.status });
      return json({ error: "GitHub workflow dispatch failed", reason: decision }, 502);
    }

    log("recovery_dispatched", { ...fields, reason: decision });
    return json({ ok: true, action: "dispatched", reason: decision, slot });
}

export default {
  async fetch(request) {
    // Reuse the existing :50 Neon trigger; each workflow keeps its own durable slot.
    // A Market failure cannot block Trend recovery or vice versa; no prior-hour replay.
    const marketRequest = request.clone();
    const [trend, market] = await Promise.allSettled([
      recoverWorkflow(request, TARGETS.trend),
      recoverWorkflow(marketRequest, TARGETS.market),
    ]);
    // Preserve the original Trend response/status, and record Market independently.
    if (market.status === "rejected") {
      log("market_recovery_unhandled", { workflow: TARGETS.market.workflow });
    } else if (!market.value.ok) {
      log("market_recovery_failed", { workflow: TARGETS.market.workflow, status: market.value.status });
    }
    if (trend.status === "rejected") {
      log("trend_recovery_unhandled", { workflow: TARGETS.trend.workflow });
      return json({ error: "Trend recovery failed" }, 502);
    }
    return trend.value;
  },
};
