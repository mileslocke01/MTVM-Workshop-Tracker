const dispatchUrl =
  "https://api.github.com/repos/mileslocke01/MTVM-Workshop-Tracker/" +
  "actions/workflows/workshop-tracker.yml/dispatches";

export default {
  async scheduled(event, env) {
    if (!env.GITHUB_DISPATCH_TOKEN) {
      throw new Error("GITHUB_DISPATCH_TOKEN must be configured as a Worker secret");
    }

    const response = await fetch(dispatchUrl, {
      method: "POST",
      redirect: "error",
      headers: {
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + env.GITHUB_DISPATCH_TOKEN,
        "Content-Type": "application/json",
        "User-Agent": "MTVM-Workshop-Scheduler",
        "X-GitHub-Api-Version": "2026-03-10",
      },
      body: JSON.stringify({ ref: "main" }),
    });

    if (!response.ok) {
      throw new Error("GitHub Workflow dispatch failed with HTTP " + response.status);
    }

    const run = response.status === 200 ? await response.json() : {};
    console.info(JSON.stringify({
      scheduled_at: new Date(event.scheduledTime).toISOString(),
      workflow_run_id: run.workflow_run_id ?? null,
    }));
  },
};
