'use client';

// The only module that imports Recharts. Pages load it with next/dynamic so
// the chart code never reaches the landing, demo, live or logs bundles.
import {
  Bar,
  BarChart,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';

import { clock } from '@/lib/format';
import { rollingErrorRate } from '@/lib/takeaways';
import type { Samples } from '@/lib/types';

export const CHART_HEIGHT = 280;
const AXIS = { fontSize: 12, fill: 'var(--muted)' };

const MARKER_TONE: Record<string, string> = {
  Broken: 'var(--broken)',
  Detected: 'var(--investigating)',
  Approved: 'var(--approval)',
  Fixed: 'var(--healthy)',
};

export function SamplesChart({ data }: { data: Samples }) {
  const rows = rollingErrorRate(data.samples);
  return (
    <ResponsiveContainer width="100%" height={CHART_HEIGHT}>
      <ComposedChart data={rows} margin={{ top: 40, right: 8, bottom: 0, left: -8 }}>
        <CartesianGrid stroke="var(--soft)" vertical={false} />
        <XAxis dataKey="at" type="number" domain={['dataMin', 'dataMax']} tickFormatter={(v: number) => clock(v)} tick={AXIS} minTickGap={40} />
        <YAxis yAxisId="err" domain={[0, 100]} unit="%" tick={AXIS} width={48} />
        <YAxis yAxisId="lat" orientation="right" tickFormatter={(v: number) => (v >= 1000 ? `${v / 1000} s` : `${v} ms`)} tick={AXIS} width={56} />
        <Tooltip
          labelFormatter={(v) => clock(Number(v))}
          formatter={(value, name) => [name === 'Error rate' ? `${value}%` : `${value} ms`, name]}
        />
        <Legend wrapperStyle={{ fontSize: 13 }} />
        <Line yAxisId="err" type="stepAfter" dataKey="error_pct" name="Error rate" stroke="var(--broken)" strokeWidth={2} dot={false} isAnimationActive={false} />
        <Line yAxisId="lat" type="monotone" dataKey="latency_ms" name="Response time" stroke="var(--fixing)" strokeWidth={2} dot={false} connectNulls isAnimationActive={false} />
        {data.markers.map((m, i) => (
          <ReferenceLine
            key={m.label + m.at}
            yAxisId="err"
            x={m.at}
            stroke={MARKER_TONE[m.label] ?? 'var(--ink)'}
            strokeDasharray="4 3"
            // Alternate two label rows so markers close in time stay readable.
            label={{ value: m.label, position: 'top', offset: i % 2 ? 20 : 6, fontSize: 12, fill: MARKER_TONE[m.label] ?? 'var(--ink)' }}
          />
        ))}
      </ComposedChart>
    </ResponsiveContainer>
  );
}

export function GroupedBars<T extends object>({
  data,
  xKey,
  xFormat,
  bars,
}: {
  data: T[];
  xKey: keyof T & string;
  xFormat?: (v: string) => string;
  bars: { key: keyof T & string; label: string; colour: string }[];
}) {
  return (
    <ResponsiveContainer width="100%" height={CHART_HEIGHT}>
      <BarChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: -16 }}>
        <CartesianGrid stroke="var(--soft)" vertical={false} />
        <XAxis dataKey={xKey} tick={AXIS} tickFormatter={xFormat} interval={0} />
        <YAxis allowDecimals={false} tick={AXIS} />
        <Tooltip labelFormatter={(v) => (xFormat ? xFormat(String(v)) : String(v))} cursor={{ fill: 'var(--soft)' }} />
        <Legend wrapperStyle={{ fontSize: 13 }} />
        {bars.map((b) => (
          <Bar key={b.key} dataKey={b.key} name={b.label} fill={b.colour} radius={[4, 4, 0, 0]} isAnimationActive={false} />
        ))}
      </BarChart>
    </ResponsiveContainer>
  );
}
