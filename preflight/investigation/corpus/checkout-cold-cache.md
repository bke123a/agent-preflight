---
source: checkout-cold-cache
version: "1"
service: checkout-api
title: 新版缓存尚未预热
available_at: 2026-01-01T00:00:00Z
signals: [canary_latency]
dependencies: [redis]
---

# 历史演练案例

## Symptoms

发布后新版 P95 延迟增加，缓存命中率较低。

## Root cause

冷缓存造成数据库查询增加。

## Verification

对照新旧版缓存命中率和延迟趋势，检查升高是否持续。

## Resolution

完成缓存预热后重新评估灰度。
