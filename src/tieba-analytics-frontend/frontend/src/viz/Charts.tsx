import React, { useState } from 'react';
import type { CompareItem, CooccurrenceEdge, FamilyReport, HistoryReport, NetworkCentrality, RelatedForumStat } from '../types/api';

interface PaletteProps {
  palette: string[];
}

/** 1. Related Forums Horizontal Bar Chart with Wilson 95% CI Whiskers */
export const RelatedForumsChart: React.FC<{ items: RelatedForumStat[] } & PaletteProps> = ({ items, palette }) => {
  const top = items.slice(0, 10);
  const maxVal = Math.max(...top.map((d) => d.ci_high || d.coverage), 0.1);
  const rowH = 34;
  const h = top.length * rowH + 28;
  return (
    <svg viewBox={`0 0 640 ${h}`} style={{ width: '100%', height: 'auto', display: 'block' }}>
      {top.map((d, i) => {
        const y = 16 + i * rowH;
        const barW = (d.coverage / maxVal) * 360;
        const ciL = 135 + (d.ci_low / maxVal) * 360;
        const ciH = 135 + (d.ci_high / maxVal) * 360;
        return (
          <g key={d.fname}>
            <text x="124" y={y + 16} textAnchor="end" fontSize="12" fill="url(#svg-ink-grad)">
              {d.fname}
            </text>
            <rect x="135" y={y + 4} width={Math.max(4, barW)} height="16" rx="6" fill={palette[i % palette.length]} opacity="0.86" />
            <line x1={ciL} y1={y + 12} x2={ciH} y2={y + 12} stroke="var(--ink-primary-end)" strokeWidth="1.6" />
            <line x1={ciL} y1={y + 7} x2={ciL} y2={y + 17} stroke="var(--ink-primary-end)" strokeWidth="1.4" />
            <line x1={ciH} y1={y + 7} x2={ciH} y2={y + 17} stroke="var(--ink-primary-end)" strokeWidth="1.4" />
            <text x={Math.max(145 + barW, ciH + 8)} y={y + 16} fontSize="11.5" fill="url(#svg-ink-muted)">
              {(d.coverage * 100).toFixed(1)}% ({d.user_count}人 · Lv.{d.mean_level.toFixed(1)})
            </text>
          </g>
        );
      })}
    </svg>
  );
};

/** 2. Interactive Co-occurrence Network Graph (Jaccard / PMI / Lift) */
export const CooccurrenceNetwork: React.FC<{ edges: CooccurrenceEdge[]; centrality: NetworkCentrality[] } & PaletteProps> = ({
  edges,
  centrality,
  palette,
}) => {
  const [metric, setMetric] = useState<'jaccard' | 'pmi' | 'lift'>('jaccard');
  const [hovered, setHovered] = useState<string | null>(null);
  const nodes = Array.from(new Set(edges.flatMap((e) => [e.source, e.target])));
  const cx = 280;
  const cy = 170;
  const r = 122;
  const pos: Record<string, { x: number; y: number }> = {};
  nodes.forEach((n, idx) => {
    const angle = (idx / Math.max(1, nodes.length)) * Math.PI * 2 - Math.PI / 2;
    pos[n] = { x: cx + r * Math.cos(angle), y: cy + r * Math.sin(angle) };
  });
  const maxEdge = Math.max(...edges.map((e) => e[metric]), 0.01);
  // 后端 weighted_degree 不保证落在 0..1，按最大值归一化后再映射半径
  const centralityByName = new Map(centrality.map((c) => [c.fname, c.weighted_degree]));
  const maxCentrality = Math.max(...centrality.map((c) => c.weighted_degree), 0);

  return (
    <div>
      <div style={{ display: 'flex', gap: 8, marginBottom: 10 }}>
        {(['jaccard', 'pmi', 'lift'] as const).map((m) => (
          <button key={m} className={`btn ${metric === m ? 'btn-primary' : ''}`} onClick={() => setMetric(m)}>
            <span>边权: {m.toUpperCase()}</span>
          </button>
        ))}
      </div>
      <svg viewBox="0 0 560 340" style={{ width: '100%', height: 'auto', display: 'block' }}>
        {edges.map((e, i) => {
          const p1 = pos[e.source];
          const p2 = pos[e.target];
          const active = !hovered || hovered === e.source || hovered === e.target;
          return (
            <line
              key={i}
              x1={p1.x}
              y1={p1.y}
              x2={p2.x}
              y2={p2.y}
              stroke={palette[i % palette.length]}
              strokeWidth={1.2 + (e[metric] / maxEdge) * 4.5}
              opacity={active ? 0.65 : 0.12}
            />
          );
        })}
        {nodes.map((n, i) => {
          const p = pos[n];
          const raw = centralityByName.get(n);
          const c = raw === undefined || maxCentrality <= 0 ? 0.45 : raw / maxCentrality;
          const rad = 11 + c * 14;
          return (
            <g
              key={n}
              style={{ cursor: 'pointer' }}
              onMouseEnter={() => setHovered(n)}
              onMouseLeave={() => setHovered(null)}
            >
              <circle cx={p.x} cy={p.y} r={rad} fill={palette[i % palette.length]} opacity={hovered && hovered !== n ? 0.45 : 0.92} stroke="var(--surface-elevated)" strokeWidth="2.5" />
              <text x={p.x} y={p.y + rad + 15} textAnchor="middle" fontSize="11.5" fontWeight="600" fill="url(#svg-ink-grad)">
                {n}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
};

/** 3. Snapshot Comparison Diverging Butterfly Chart */
export const CompareButterflyChart: React.FC<{ items: CompareItem[] } & PaletteProps> = ({ items, palette }) => {
  const maxAbs = Math.max(...items.map((d) => Math.abs(d.diff_pp)), 1);
  const h = items.length * 32 + 28;
  return (
    <svg viewBox={`0 0 640 ${h}`} style={{ width: '100%', height: 'auto', display: 'block' }}>
      <line x1="320" y1="8" x2="320" y2={h - 8} stroke="var(--border-strong)" strokeDasharray="4 4" />
      {items.map((d, i) => {
        const y = 16 + i * 32;
        const w = (Math.abs(d.diff_pp) / maxAbs) * 195;
        const isPos = d.diff_pp >= 0;
        return (
          <g key={d.fname}>
            <rect x={isPos ? 320 : 320 - w} y={y} width={Math.max(3, w)} height="18" rx="5" fill={isPos ? palette[0] : palette[1]} opacity={d.significant ? 0.92 : 0.35} />
            <text x={isPos ? 312 : 328} y={y + 13} textAnchor={isPos ? 'end' : 'start'} fontSize="12" fill="url(#svg-ink-grad)">
              {d.fname}
            </text>
            <text x={isPos ? 326 + w : 314 - w} y={y + 13} textAnchor={isPos ? 'start' : 'end'} fontSize="11" fill="url(#svg-ink-muted)">
              {isPos ? '+' : ''}{d.diff_pp.toFixed(1)}pp {d.significant ? '★' : ''}
            </text>
          </g>
        );
      })}
    </svg>
  );
};

/** 4. Family 2D Embedding Scatter Plot (CA / MDS) */
export const FamilyEmbeddingPlot: React.FC<{ report: FamilyReport } & PaletteProps> = ({ report, palette }) => {
  const entries = Object.entries(report.embedding.coordinates);
  const xs = entries.map(([, c]) => c[0] ?? 0);
  const ys = entries.map(([, c]) => c[1] ?? 0);
  const minX = Math.min(...xs, -0.5);
  const maxX = Math.max(...xs, 0.5);
  const minY = Math.min(...ys, -0.5);
  const maxY = Math.max(...ys, 0.5);
  const mapX = (v: number) => 60 + ((v - minX) / Math.max(0.01, maxX - minX)) * 440;
  const mapY = (v: number) => 270 - ((v - minY) / Math.max(0.01, maxY - minY)) * 220;

  return (
    <svg viewBox="0 0 560 320" style={{ width: '100%', height: 'auto', display: 'block' }}>
      <line x1="50" y1="160" x2="510" y2="160" stroke="var(--border-subtle)" strokeDasharray="3 3" />
      <line x1="280" y1="30" x2="280" y2="285" stroke="var(--border-subtle)" strokeDasharray="3 3" />
      {entries.map(([forum, coords], idx) => {
        const px = mapX(coords[0] ?? 0);
        const py = mapY(coords[1] ?? 0);
        const isCenter = forum === report.center;
        return (
          <g key={forum}>
            <circle cx={px} cy={py} r={isCenter ? 13 : 9} fill={palette[idx % palette.length]} stroke="var(--surface-elevated)" strokeWidth="2.5" />
            <text x={px} y={py - 15} textAnchor="middle" fontSize="12" fontWeight={isCenter ? '700' : '500'} fill="url(#svg-ink-grad)">
              {isCenter ? `★ ${forum}` : forum}
            </text>
          </g>
        );
      })}
      <text x="280" y="308" textAnchor="middle" fontSize="11" fill="url(#svg-ink-muted)">
        {report.embedding.method.toUpperCase()} Dim 1 ({((report.embedding.explained[0] ?? 0) * 100).toFixed(1)}%) · Dim 2 ({((report.embedding.explained[1] ?? 0) * 100).toFixed(1)}%)
      </text>
    </svg>
  );
};

/** 4b. Family 2-Axis Stance & Commitment Scatter Plot */
export const FamilyAxisPlot: React.FC<{ report: FamilyReport } & PaletteProps> = ({ report, palette }) => {
  const ax0 = report.axes[0] ?? 'Axis 1';
  const ax1 = report.axes[1] ?? 'Axis 2';
  const entries = Object.entries(report.axis_coordinates);
  const mapX = (v: number) => 64 + Math.max(0, Math.min(1, v)) * 436;
  const mapY = (v: number) => 270 - Math.max(0, Math.min(1, v)) * 220;

  return (
    <svg viewBox="0 0 560 320" style={{ width: '100%', height: 'auto', display: 'block' }}>
      <rect x="64" y="50" width="436" height="220" fill="none" stroke="var(--border-subtle)" />
      <line x1="64" y1="270" x2="500" y2="50" stroke="var(--border-subtle)" strokeDasharray="4 4" />
      {entries.map(([forum, coords], idx) => {
        const x = coords[0] ?? 0;
        const y = coords[1] ?? 0;
        const px = mapX(x);
        const py = mapY(y);
        const isCenter = forum === report.center;
        const pol = report.axis_polarity?.[forum];
        return (
          <g key={forum}>
            <circle cx={px} cy={py} r={isCenter ? 12 : 8.5} fill={palette[idx % palette.length]} stroke="var(--surface-elevated)" strokeWidth="2.5">
              <title>{`${forum} · ${ax0}: ${(x * 100).toFixed(1)}% · ${ax1}: ${(y * 100).toFixed(1)}%${pol ? ` · 极化: ${pol.polarity >= 0 ? '+' : ''}${pol.polarity.toFixed(2)}` : ''}`}</title>
            </circle>
            <text x={px} y={py - 13} textAnchor="middle" fontSize="11.5" fontWeight={isCenter ? '700' : '500'} fill="url(#svg-ink-grad)">
              {isCenter ? `★ ${forum}` : forum}
            </text>
          </g>
        );
      })}
      <text x="282" y="302" textAnchor="middle" fontSize="11" fill="url(#svg-ink-muted)">
        X 轴：{ax0} 覆盖率（自身轴 = 等级达标率）
      </text>
      <text x="20" y="160" textAnchor="middle" fontSize="11" fill="url(#svg-ink-muted)" transform="rotate(-90 20 160)">
        Y 轴：{ax1}
      </text>
    </svg>
  );
};

/** 5. History Composition Multi-Series Timeline */
export const HistoryTimelineChart: React.FC<{ report: HistoryReport } & PaletteProps> = ({ report, palette }) => {
  // timeline 行 = cohort，列 = contexts；第 i 条序列取第 i 列
  const series = report.contexts
    .slice(0, 6)
    .map((name, i) => [name, report.timeline.map((row) => row[i] ?? 0)] as [string, number[]]);
  const n = Math.max(2, report.cohorts.length);
  const maxY = Math.max(...series.flatMap(([, arr]) => arr), 0.2);
  const xAt = (i: number) => 56 + (i / (n - 1)) * 520;
  const yAt = (v: number) => 240 - (v / maxY) * 200;

  return (
    <svg viewBox="0 0 640 286" style={{ width: '100%', height: 'auto', display: 'block' }}>
      {[0, 0.25, 0.5, 0.75, 1].map((t) => {
        const y = 240 - t * 200;
        return (
          <g key={t}>
            <line x1="56" y1={y} x2="576" y2={y} stroke="var(--border-subtle)" strokeDasharray="3 4" />
            <text x="46" y={y + 4} textAnchor="end" fontSize="10.5" fill="url(#svg-ink-muted)">
              {(t * maxY * 100).toFixed(0)}%
            </text>
          </g>
        );
      })}
      {series.map(([name, vals], sIdx) => {
        const d = vals.map((v, i) => `${i === 0 ? 'M' : 'L'} ${xAt(i)} ${yAt(v)}`).join(' ');
        return (
          <g key={name}>
            <path d={d} fill="none" stroke={palette[sIdx % palette.length]} strokeWidth="2.8" strokeLinecap="round" strokeLinejoin="round" />
            {vals.map((v, i) => (
              <circle key={i} cx={xAt(i)} cy={yAt(v)} r="4" fill={palette[sIdx % palette.length]} />
            ))}
            <text x="584" y={yAt(vals[vals.length - 1] ?? 0) + 4} fontSize="11" fill="url(#svg-ink-grad)">
              {name}
            </text>
          </g>
        );
      })}
      {report.cohorts.map((label, i) => (
        <text key={label} x={xAt(i)} y="266" textAnchor="middle" fontSize="11" fill="url(#svg-ink-muted)">
          {label}
        </text>
      ))}
    </svg>
  );
};

/** 6. User 7x24 Activity Heatmap */
export const ActivityHeatmap7x24: React.FC<{ matrix: number[][] } & PaletteProps> = ({ matrix, palette }) => {
  const days = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
  const maxVal = Math.max(...matrix.flat(), 1);
  return (
    <svg viewBox="0 0 640 210" style={{ width: '100%', height: 'auto', display: 'block' }}>
      {matrix.map((row, dIdx) => (
        <g key={dIdx}>
          <text x="36" y={34 + dIdx * 23} textAnchor="end" fontSize="11" fill="url(#svg-ink-muted)">
            {days[dIdx]}
          </text>
          {row.map((val, hIdx) => {
            const alpha = 0.09 + (val / maxVal) * 0.88;
            return (
              <rect
                key={hIdx}
                x={46 + hIdx * 24}
                y={20 + dIdx * 23}
                width="20"
                height="18"
                rx="4"
                fill={palette[0]}
                opacity={alpha}
              >
                <title>{`${days[dIdx]} ${hIdx}:00 · ${val} 条动态`}</title>
              </rect>
            );
          })}
        </g>
      ))}
      {[0, 4, 8, 12, 16, 20, 23].map((h) => (
        <text key={h} x={56 + h * 24} y="196" textAnchor="middle" fontSize="10.5" fill="url(#svg-ink-muted)">
          {h}h
        </text>
      ))}
    </svg>
  );
};
