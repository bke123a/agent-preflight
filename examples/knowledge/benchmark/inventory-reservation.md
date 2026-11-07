---
source: eval-inventory-reservation
version: "1"
service: inventory-api
title: 库存预留
available_at: 2026-12-01T00:00:00Z
signals: [canary_errors]
---

## Symptoms

库存预留条件分支出现 503。

## Root cause

新版误把低库存当作内部异常。

## Verification

按错误原因和商品标签验证。

## Resolution

恢复正常的库存拒绝响应。
