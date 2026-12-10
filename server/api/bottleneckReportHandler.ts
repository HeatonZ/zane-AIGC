import type { BottleneckReport, BottleneckReportQuery } from "../domain/bottleneckContracts.js";

// The dev loader snapshots this one source file. Keep runtime dependencies in the host.
export const abiVersion = 1;
export type ReadBottleneckReport = (query: BottleneckReportQuery) => Promise<BottleneckReport>;
export function handleBottleneckReport(query: BottleneckReportQuery, read: ReadBottleneckReport): Promise<BottleneckReport> {
  return read(query);
}
