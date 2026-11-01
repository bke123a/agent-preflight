---
source: checkout-provider-latency
version: "1"
service: checkout-api
title: 共享支付渠道延迟升高
available_at: 2026-01-01T00:00:00Z
signals: [canary_errors, canary_latency, shared_dependency]
dependencies: [payment-provider]
---

# 历史演练案例

## Symptoms

多个版本接入同一支付渠道时延迟升高，偶发 504。

## Root cause

支付渠道处理时间变长，超时更短的版本先失败。

## Verification

按支付渠道比较同一窗口的新旧版本延迟，核对旧版是否也受影响。

## Resolution

切换支付渠道，验证两版延迟恢复。
