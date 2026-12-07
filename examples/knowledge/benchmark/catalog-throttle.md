---
source: eval-catalog-throttle
version: "1"
service: catalog-api
title: rate limit
available_at: 2026-12-01T00:00:00Z
signals: [canary_errors]
---

## Symptoms

Catalog requests hit the shared rate limit.

## Root cause

A client created a new limiter for each worker.

## Verification

Compare throttling by operation and client.

## Resolution

Use the shared limiter and replay representative load.
