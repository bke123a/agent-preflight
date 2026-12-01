---
source: catalog-dependency-latency
version: "1"
service: catalog-api
title: 商品依赖服务延迟升高
available_at: 2026-01-01T00:00:00Z
signals: [canary_latency, shared_dependency]
dependencies: [catalog-provider]
---

# 历史演练案例

## Symptoms

多个版本的商品查询同时变慢。

## Root cause

上游商品依赖的网络往返时间增加。

## Verification

在同一观察窗口对比关键依赖的耗时和错误率。

## Resolution

依赖服务恢复后验证商品查询延迟。
