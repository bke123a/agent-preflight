---
source: eval-billing-schema
version: "1"
service: billing-api
title: schema migration
available_at: 2026-12-01T00:00:00Z
signals: [canary_errors]
---

## Symptoms

A missing column caused all invoice reads to fail.

## Root cause

A schema migration had not reached this database.

## Verification

Check the failing column against the migration table.

## Resolution

Apply the additive migration before redeployment.
