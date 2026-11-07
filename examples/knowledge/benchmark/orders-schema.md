---
source: eval-orders-schema
version: "1"
service: orders-api
title: 数据库迁移
available_at: 2026-12-01T00:00:00Z
signals: [canary_errors]
---

## Symptoms

订单查询返回 500，日志出现字段不存在。

## Root cause

新查询依赖尚未执行的迁移。

## Verification

核对字段和迁移表。

## Resolution

先应用向后兼容的迁移。
