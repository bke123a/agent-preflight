---
source: checkout-client-timeout
version: "1"
service: checkout-api
title: 支付客户端等待时间过短
available_at: 2026-01-01T00:00:00Z
signals: [canary_errors, payment_timeout]
dependencies: [payment-provider]
---

# 历史演练案例

## Symptoms

灰度版本出现更多 504 和支付超时，旧版错误率保持正常。

## Root cause

新版收紧客户端超时，渠道延迟分布保持平稳。

## Verification

按版本查看失败请求，验证耗时是否聚集在新的客户端超时点附近。

## Resolution

恢复稳定版超时设置，核对成功率恢复。
