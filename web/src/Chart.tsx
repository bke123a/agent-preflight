import { LineChart } from "echarts/charts";
import { GridComponent, TooltipComponent } from "echarts/components";
import { init, use } from "echarts/core";
import { CanvasRenderer } from "echarts/renderers";
import { useEffect, useRef } from "react";
import type { Telemetry } from "./api";

use([LineChart, GridComponent, TooltipComponent, CanvasRenderer]);

export function ErrorChart({ telemetry }: { telemetry: Telemetry }) {
  const chartHost = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const node = chartHost.current;
    if (!node) return;

    const chart = init(node);
    const points = telemetry.points;
    chart.setOption({
      animation: false,
      grid: { left: 42, right: 16, top: 13, bottom: 27 },
      tooltip: {
        trigger: "axis",
        valueFormatter: (value: unknown) => typeof value === "number" ? value.toFixed(2) + "%" : "—",
      },
      textStyle: { fontFamily: "Inter Variable, sans-serif", fontSize: 11 },
      xAxis: {
        type: "category", boundaryGap: false,
        data: points.map((point) => point.minutes_ago ? "−" + point.minutes_ago + "m" : "0m"),
        axisLine: { show: false }, axisTick: { show: false },
        axisLabel: { color: "#757387", interval: 1, showMinLabel: true, showMaxLabel: true },
      },
      yAxis: {
        type: "value", min: 0, minInterval: 0.1, splitNumber: 4,
        axisLabel: { formatter: "{value}%", color: "#757387" },
        splitLine: { lineStyle: { color: "#eeedf4", type: "dashed" } },
      },
      series: [
        {
          name: "灰度版", type: "line", smooth: 0.25, showSymbol: false,
          data: points.map((point) => point.canary),
          lineStyle: { width: 2.5, color: "#7656e6" }, itemStyle: { color: "#7656e6" },
          areaStyle: { color: {
            type: "linear", x: 0, y: 0, x2: 0, y2: 1,
            colorStops: [{ offset: 0, color: "#efe7ff" }, { offset: 1, color: "#fcfaff" }],
          } },
        },
        {
          name: "稳定版", type: "line", smooth: 0.25, showSymbol: false,
          data: points.map((point) => point.stable),
          lineStyle: { width: 2, color: "#8694b3", type: "dashed" },
          itemStyle: { color: "#8694b3" },
        },
      ],
    });

    const observer = new ResizeObserver(() => chart.resize());
    observer.observe(node);
    return () => {
      observer.disconnect();
      chart.dispose();
    };
  }, [telemetry]);

  return (
    <div ref={chartHost} className="chart" role="img"
      aria-label={"错误率趋势，灰度版 " + telemetry.canary.error_rate + "%，稳定版 " + telemetry.stable.error_rate + "%"} />
  );
}
