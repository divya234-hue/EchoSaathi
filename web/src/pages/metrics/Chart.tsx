import { useEffect, useId, useState } from "react";
import { api, type MetricSeries, type MetricWindow } from "../../api";
import { clock } from "./read";

export type Line = { label: string; dashed?: boolean };
export type ChartPoint = { start: string; values: (number | null)[] };

const WIDTH = 600;
const HEIGHT = 180;

/** A round top for the scale: 1, 2 or 5 times a power of ten. */
export function niceMax(value: number): number {
  if (value <= 0) return 1;
  const power = 10 ** Math.floor(Math.log10(value));
  const step = [1, 2, 5, 10].find((n) => n * power >= value) ?? 10;
  return step * power;
}

/** Points to an SVG path. A gap stays a gap; a point alone is drawn as a dot. */
export function linePath(values: (number | null)[], top: number): string {
  const last = Math.max(1, values.length - 1);
  const parts: string[] = [];
  let open = false;
  values.forEach((value, index) => {
    if (value === null) {
      open = false;
      return;
    }
    const x = ((index / last) * WIDTH).toFixed(1);
    const y = (HEIGHT - (value / top) * HEIGHT).toFixed(1);
    const next = values[index + 1];
    if (open) parts.push(`L${x} ${y}`);
    else parts.push(next === null || next === undefined ? `M${x} ${y}l0 0` : `M${x} ${y}`);
    open = true;
  });
  return parts.join("");
}

/**
 * A line chart with its numbers. The picture is for sighted readers; the same
 * numbers are in a table below it, and the label says what the picture shows.
 */
export function LineChart({
  title,
  points,
  lines,
  format,
}: {
  title: string;
  points: ChartPoint[];
  lines: Line[];
  format: (value: number) => string;
}) {
  const id = useId();
  const measured = points.filter((point) => point.values.some((value) => value !== null));
  if (measured.length === 0)
    return (
      <figure className="chart">
        <figcaption className="chart-title">{title}</figcaption>
        <p className="chart-empty">No measurements in this window.</p>
      </figure>
    );

  const all = measured.flatMap((point) => point.values.filter((v): v is number => v !== null));
  const highest = Math.max(...all);
  const top = niceMax(highest);
  // Times alone are ambiguous once the chart crosses midnight.
  const day = (iso: string) => new Date(iso).toDateString();
  const long = day(points[0].start) !== day(points[points.length - 1].start);
  const when = (iso: string) => clock(iso, long);
  const summary = lines
    .map((line, n) => {
      const values = points.map((p) => p.values[n]).filter((v): v is number => v !== null);
      return values.length
        ? `${line.label}: highest ${format(Math.max(...values))}`
        : `${line.label}: no data`;
    })
    .join("; ");

  return (
    <figure className="chart" aria-labelledby={`${id}-title`}>
      <figcaption id={`${id}-title`} className="chart-title">
        {title}
      </figcaption>
      <ul className="chart-legend">
        {lines.map((line) => (
          <li key={line.label} data-dashed={line.dashed ?? false}>
            <svg viewBox="0 0 24 8" aria-hidden="true">
              <path d="M0 4h24" />
            </svg>
            {line.label}
          </li>
        ))}
      </ul>
      <div className="chart-body">
        <div className="chart-scale" aria-hidden="true">
          <span>{format(top)}</span>
          <span>{format(top / 2)}</span>
          <span>{format(0)}</span>
        </div>
        <svg
          className="chart-plot"
          viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
          preserveAspectRatio="none"
          role="img"
          aria-label={`${title}, from ${when(points[0].start)} to ${when(points[points.length - 1].start)}. ${summary}. The numbers are in the table below.`}
        >
          {[0, 0.5, 1].map((share) => (
            <line key={share} className="chart-grid" x1="0" x2={WIDTH} y1={share * HEIGHT} y2={share * HEIGHT} />
          ))}
          {lines.map((line, n) => (
            <path
              key={line.label}
              className="chart-line"
              data-dashed={line.dashed ?? false}
              d={linePath(
                points.map((p) => p.values[n]),
                top,
              )}
            />
          ))}
        </svg>
        <div className="chart-times" aria-hidden="true">
          <span>{when(points[0].start)}</span>
          <span>{when(points[points.length - 1].start)}</span>
        </div>
      </div>
      <details className="chart-data">
        <summary>Show the numbers</summary>
        {/* biome-ignore lint/a11y/noNoninteractiveTabindex: a scrolling region must be reachable by keyboard */}
        <div className="table-wrap" tabIndex={0} role="region" aria-label={`${title}: numbers`}>
          <table className="data-table">
            <caption className="sr-only">
              {title}. Periods without measurements are left out.
            </caption>
            <thead>
              <tr>
                <th scope="col">Period from</th>
                {lines.map((line) => (
                  <th key={line.label} scope="col">
                    {line.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {measured.map((point) => (
                <tr key={point.start}>
                  <th scope="row">
                    <time dateTime={point.start}>{when(point.start)}</time>
                  </th>
                  {point.values.map((value, n) => (
                    <td key={lines[n].label}>{value === null ? "–" : format(value)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}

export type SeriesRequest = { name: string; a?: string; b?: string };

export type SeriesState =
  | { status: "loading" }
  | { status: "failed"; error: unknown }
  | { status: "ready"; series: MetricSeries[] };

/**
 * Several series over one window, fetched together; only the latest answer counts.
 * A refresh (`version`) keeps showing the last answer until the next one arrives;
 * other series or another window never show the old one.
 */
export function useSeries(
  requests: SeriesRequest[],
  window: MetricWindow,
  version: number,
): SeriesState {
  const key = JSON.stringify([requests, window]);
  const [state, setState] = useState<{ key: string; value: SeriesState }>({
    key,
    value: { status: "loading" },
  });
  // biome-ignore lint/correctness/useExhaustiveDependencies: `key` stands for `requests` and `window`; `version` repeats the request
  useEffect(() => {
    let current = true;
    const settle = (value: SeriesState) => current && setState({ key, value });
    Promise.all(requests.map((r) => api.metricSeries(r.name, window, r.a, r.b)))
      .then((series) => settle({ status: "ready", series }))
      .catch((error) => settle({ status: "failed", error }));
    return () => {
      current = false;
    };
  }, [key, version]);
  return state.key === key ? state.value : { status: "loading" };
}
