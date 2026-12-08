import { expect, test } from "@playwright/test";

test("publishes a real canary and blocks rollout on a critical endpoint", async ({ page, request }) => {
  test.skip(process.env.PREFLIGHT_E2E_LIVE !== "1", "Requires the kind checkout stack");
  test.setTimeout(180_000);
  const path = "/api/v1/targets/checkout/checkout-api/policies";
  const policies = await (await request.get(path)).json();
  const policy = {
    ...policies.default,
    version: "endpoint-" + Date.now(),
    minimum_observation_seconds: 45,
    max_error_rate: 12,
    max_error_delta: 12,
    endpoint_gates: { priority: { minimum_requests: 3, max_error_rate: 5,
      max_error_delta: 5, max_latency_ratio: 2 } },
  };
  expect((await request.post(path, { data: policy })).status()).toBe(201);

  await page.goto("/");
  await page.getByRole("button", { name: "发起发布", exact: true }).click();
  await page.getByLabel("候选镜像").selectOption("preflight-checkout:v3-priority");
  await page.getByRole("button", { name: "发起灰度", exact: true }).click();
  await page.getByRole("button", { name: "确认发布", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: "Rollout 已更新" })).toBeVisible();
  await page.getByRole("button", { name: "查看灰度评估" }).click({ timeout: 60_000 });
  await expect(page.getByText(/priority · .*错误率/).first()).toBeVisible({ timeout: 100_000 });
  const history = await (await request.get(
    "/api/v1/publishing/targets/checkout/checkout-api/history",
  )).json();
  const detail = await (await request.get("/api/v1/releases/" + history[0].release_id)).json();
  expect(detail.weight).toBe(10);
  expect(detail.action.kind).toBe("abort");
  expect(detail.observation.outcome).toBe("regression");
  expect(detail.observation.telemetry.canary.error_rate).toBeLessThanOrEqual(12);
  expect(detail.observation.telemetry.endpoints.priority.canary.error_rate).toBe(100);
  await expect(page.getByRole("heading", { name: "异常发布调查" })).toBeVisible({ timeout: 25_000 });
  await page.getByRole("button", { name: "批准中止" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "确认", exact: true }).click();
  await expect.poll(async () => {
    const release = await (await request.get("/api/v1/releases/" + detail.id)).json();
    return [release.status, release.weight];
  }, { timeout: 45_000 }).toEqual(["aborted", 0]);
});
