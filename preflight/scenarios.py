from dataclasses import dataclass

from preflight.domain import Cohort


@dataclass(frozen=True)
class Scenario:
    key: str
    service: str
    title: str
    description: str
    stable_revision: str
    canary_revision: str
    stable: Cohort
    canary: Cohort
    pull_request: str
    change_title: str
    change_path: str
    stable_series: tuple[float, ...]
    canary_series: tuple[float, ...]


SCENARIOS = {
    item.key: item
    for item in (
        Scenario(
            "checkout-regression",
            "checkout-api",
            "支付超时回归",
            "新版付款失败率明显升高",
            "9dc1b2a",
            "f8e34c1",
            Cohort(requests=8640, errors=20, p95_ms=227),
            Cohort(requests=1324, errors=86, p95_ms=1284),
            "#248",
            "将支付网关超时从 3 秒降到 1 秒",
            "services/checkout/config/payment.yaml",
            (0.21, 0.18, 0.26, 0.16, 0.27, 0.22, 0.19, 0.29, 0.23),
            (0.28, 0.22, 0.37, 0.71, 2.2, 3.84, 4.1, 5.68, 6.5),
        ),
        Scenario(
            "catalog-healthy",
            "catalog-api",
            "商品目录正常放量",
            "新旧版本指标均在发布阈值内",
            "b1f48e3",
            "e9950ca",
            Cohort(requests=5890, errors=24, p95_ms=183),
            Cohort(requests=1480, errors=7, p95_ms=167),
            "#137",
            "优化商品目录查询",
            "services/catalog/queries/products.py",
            (0.43, 0.50, 0.38, 0.37, 0.46, 0.43, 0.45, 0.41, 0.41),
            (0.47, 0.60, 0.55, 0.54, 0.62, 0.51, 0.37, 0.40, 0.47),
        ),
        Scenario(
            "inventory-low-traffic",
            "inventory-sync",
            "库存同步样本不足",
            "灰度窗口只收到少量请求",
            "80b7ca1",
            "a3dc98d",
            Cohort(requests=794, errors=3, p95_ms=321),
            Cohort(requests=36, errors=0, p95_ms=312),
            "#092",
            "调整库存同步批量大小",
            "services/inventory/config/sync.yaml",
            (0.31, 0.34, 0.40, 0.48, 0.41, 0.37, 0.35, 0.40, 0.38),
            (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        ),
    )
}

STAGE_WEIGHTS = (10, 50, 100)


def next_weight(weight: int) -> int:
    return STAGE_WEIGHTS[STAGE_WEIGHTS.index(weight) + 1]


def metrics(scenario: Scenario, window_minutes: int) -> dict:
    def serialize(cohort: Cohort) -> dict:
        return {**cohort.model_dump(), "error_rate": round(cohort.error_rate, 2)}

    return {
        "source": "内置回放 · 版本分组指标",
        "window_minutes": window_minutes,
        "stable": serialize(scenario.stable),
        "canary": serialize(scenario.canary),
        "points": [
            {
                "minutes_ago": round(
                    window_minutes * (1 - index / (len(scenario.stable_series) - 1))
                ),
                "stable": stable,
                "canary": canary,
            }
            for index, (stable, canary) in enumerate(
                zip(scenario.stable_series, scenario.canary_series, strict=True)
            )
        ],
    }


def scenario_changes(scenario: Scenario) -> list[dict[str, str]]:
    return [
        {
            "pull_request": scenario.pull_request,
            "title": scenario.change_title,
            "path": scenario.change_path,
            "revision": scenario.canary_revision,
            "source": "内置构建与 GitHub 变更记录",
        }
    ]
