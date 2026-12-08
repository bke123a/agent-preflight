import { expect, test } from "@playwright/test";

test("imports, searches, and deletes a knowledge report", async ({ page }) => {
  const source = `workspace-report-${Date.now()}`;
  const query = "preflight_upload_" + Date.now();
  const report = [
    "---", `source: ${source}`, 'version: "1"', "service: checkout-api",
    "title: 知识库上传测试", "available_at: 2026-01-01T00:00:00Z",
    "signals: [canary_errors]", "---", "",
    "## Symptoms", query, "", "## Root cause", "新版支付等待时间太短。", "",
    "## Verification", "对比两版支付超时计数。", "",
    "## Resolution", "恢复前一次发布的超时设置。",
  ].join("\n");
  await page.goto("/");
  await page.getByRole("button", { name: "事故知识库" }).click();
  await page.getByLabel("目标服务").selectOption("沙箱环境/checkout-api");
  const [picker] = await Promise.all([
    page.waitForEvent("filechooser"),
    page.getByRole("button", { name: "选择文件" }).click(),
  ]);
  await picker.setFiles({
    name: "incident.md", mimeType: "text/markdown", buffer: Buffer.from(report),
  });
  await expect(page.getByText("incident.md", { exact: true })).toBeVisible();
  await expect(page.getByText("文件已读取，请预览报告。")).toBeVisible();
  await expect(page.getByRole("button", { name: "确认入库" })).toBeDisabled();
  await page.getByRole("button", { name: "预览报告" }).click();
  await expect(page.getByText("报告格式校验通过，可以确认入库。")).toBeVisible();
  await expect(page.getByRole("heading", { name: "知识库上传测试 · v1" })).toBeVisible();
  await page.getByRole("button", { name: "确认入库" }).click();
  await expect(page.getByText("报告已入库。")).toBeVisible();
  const row = page.getByRole("listitem").filter({ hasText: source });
  await row.getByRole("button", { name: "查看原文" }).click();
  await expect(page.locator("pre").filter({ hasText: `source: ${source}` })).toBeVisible();
  await page.getByLabel("故障线索").fill(query);
  await page.getByRole("button", { name: "试搜" }).click();
  await expect(page.locator(".knowledge-tools form").getByText("知识库上传测试")).toBeVisible();
  await row.getByRole("button", { name: "删除", exact: true }).click();
  await page.getByRole("button", { name: "确认删除" }).click();
  await expect(row.getByText(/已删除/)).toBeVisible();
  await page.getByRole("button", { name: "试搜" }).click();
  await expect(page.getByText("没有命中相关文档。")).toBeVisible();
});

test("approves a regression and reaches the confirmed sandbox result", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "回放场景" }).click();
  await page.getByRole("radio", { name: /支付超时回归/ }).check();
  await page.getByRole("button", { name: "开始回放" }).click();
  await expect(page.getByRole("heading", { name: "checkout-api" })).toBeVisible();
  await expect(page.getByRole("img", { name: /错误率趋势/ })).toBeVisible();
  await expect(page.getByRole("heading", { name: "异常发布调查" })).toBeVisible({ timeout: 15_000 });
  await page.getByText("用此快照试算阈值").click();
  await page.getByLabel("灰度版错误率上限（%）").fill("100");
  await page.getByLabel("错误率差上限（百分点）").fill("100");
  await page.getByLabel("P95 延迟倍数上限").fill("100");
  await page.getByRole("button", { name: "试算", exact: true }).click();
  await expect(page.getByText("试算结果 · 达标")).toBeVisible();
  await page.getByRole("button", { name: "批准中止" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("textbox", { name: /审批备注/ }).fill("核对支付超时和变更记录");
  await dialog.getByRole("button", { name: "确认", exact: true }).click();
  await expect(page.getByText("灰度已中止，流量已回到稳定版。")).toBeVisible({ timeout: 10_000 });

  await page.getByRole("button", { name: "填写事故复盘" }).click();
  await page.getByLabel("标题", { exact: true }).fill("结账灰度超时复盘");
  await page.getByLabel("现场症状").fill("新版支付失败率高于稳定版。");
  await page.getByLabel("已确认的根因").fill("灰度版客户端超时比渠道处理耗时短。");
  await page.getByLabel("验证方法").fill("同一渠道旧版保持正常，检查支付配置。");
  await page.getByLabel("处置及结果").fill("中止灰度后流量回到稳定版。");
  await page.getByLabel("新版错误率升高").check();
  await page.getByRole("button", { name: "提交复核" }).click();
  await expect(page.getByText("结账灰度超时复盘 · v1 · 待复核")).toBeVisible();
  await page.getByRole("button", { name: "复核通过并入库" }).click();
  await expect(page.getByText("结账灰度超时复盘 · v1 · 已入库")).toBeVisible();

  await page.getByRole("button", { name: "审计记录" }).click();
  await expect(page.getByRole("button", { name: /灰度已中止，流量已回到稳定版/ }).first()).toBeVisible();
});

test("keeps a sparse canary paused and reloads its timeline", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.getByRole("button", { name: "回放场景" }).click();
  await page.getByRole("radio", { name: /库存同步样本不足/ }).check();
  await page.getByRole("button", { name: "开始回放" }).click();
  await expect(page.getByRole("heading", { name: "inventory-sync" })).toBeVisible();
  await page.getByRole("button", { name: "重新采样" }).click();
  await expect(page.getByText("值班人员请求重新采样。")).toBeVisible();
  await expect(page.getByRole("heading", { name: "维持当前灰度" })).toBeVisible();
  expect(await page.locator("body").evaluate((body) => body.scrollWidth)).toBeLessThanOrEqual(390);
});
