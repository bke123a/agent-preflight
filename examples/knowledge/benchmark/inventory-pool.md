---
source: eval-inventory-pool
version: "1"
service: inventory-api
title: 连接池耗尽
available_at: 2026-12-01T00:00:00Z
signals: [canary_errors]
---

## Symptoms

库存灰度连接池耗尽，获取连接时返回 503。

## Root cause

新版把并发连接上限改成 2。

## Verification

查看连接获取等待和活跃连接数。

## Resolution

恢复连接上限后灰度错误下降。
