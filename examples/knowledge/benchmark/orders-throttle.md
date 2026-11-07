---
source: eval-orders-throttle
version: "1"
service: orders-api
title: 请求限流
available_at: 2026-12-01T00:00:00Z
signals: [canary_errors]
---

## Symptoms

订单提交触发请求限流。

## Root cause

新版沿用单机限流配置。

## Verification

按实例比较拒绝计数。

## Resolution

恢复原有配额。
