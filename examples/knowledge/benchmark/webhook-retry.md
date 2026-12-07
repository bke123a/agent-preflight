---
source: eval-webhook-retry
version: "1"
service: webhook-api
title: retry storm
available_at: 2026-12-01T00:00:00Z
signals: [canary_errors]
---

## Symptoms

A retry storm doubled outbound delivery volume.

## Root cause

The release reset the backoff after timeouts.

## Verification

Compare retry attempts per logical delivery.

## Resolution

Restore persistent exponential backoff.
