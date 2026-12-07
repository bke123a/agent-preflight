---
source: eval-webhook-pool
version: "1"
service: webhook-api
title: connection pool
available_at: 2026-12-01T00:00:00Z
signals: [canary_errors]
---

## Symptoms

The connection pool stopped accepting queued webhook deliveries.

## Root cause

An earlier release leaked connection handles.

## Verification

Measure in-use sessions and wait time.

## Resolution

Release connections at the end of each delivery.
