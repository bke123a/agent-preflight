import type { ReleaseStatus } from "./api";

export const statuses: Record<ReleaseStatus, { label: string; tone: string }> = {
  analyzing: { label: "评估中", tone: "violet" },
  approval: { label: "待审批", tone: "amber" },
  executing: { label: "执行中", tone: "violet" },
  paused: { label: "已暂停", tone: "slate" },
  promoted: { label: "已全量", tone: "green" },
  aborted: { label: "已中止", tone: "rose" },
  needs_review: { label: "待核实", tone: "amber" },
  superseded: { label: "已失效", tone: "slate" },
};

const localTime = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
const localDateTime = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
export const clock = (value: string) => localTime.format(new Date(value));
export const dateTime = (value: string) => localDateTime.format(new Date(value));
export const count = (value: number) => value.toLocaleString("zh-CN");
export const percent = (value: number) => value.toFixed(2) + "%";
