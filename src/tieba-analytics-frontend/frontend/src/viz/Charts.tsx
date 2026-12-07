import React, { useState } from 'react';
import type { CompareItem, CooccurrenceEdge, FamilyReport, HistoryReport, NetworkCentrality, RelatedForumStat } from '../types/api';

interface PaletteProps {
  palette: string[];
}


/** 可缩放 / 可平移的画布视图状态。滚轮缩放、右键拖动平移。 */
function useZoomPan(initial = 1) {
  const [scale, setScale] = useState(initial);
  const [tx, setTx] = useState(0);
  const [ty, setTy] = useState(0);
  const dragRef = React.useRef<{ sx: number; sy: number; tx: number; ty: number } | null>(null);
  const hostRef = React.useRef<HTMLDivElement | null>(null);

  React.useEffect(() => {
    const host = hostRef.current;
    if (!host) return undefined;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const rect = host.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      setScale((prev) => {
        const factor = e.deltaY < 0 ? 1.12 : 1 / 1.12;
        const next = Math.min(8, Math.max(0.35, prev * factor));
        const k = next / prev;
        setTx((curTx) => mx - (mx - curTx) * k);
        setTy((curTy) => my - (my - curTy) * k);
        return next;
      });
    };
    host.addEventListener('wheel', onWheel, { passive: false });
    return () => host.removeEventListener('wheel', onWheel);
  }, []);

  const onMouseDown = (e: React.MouseEvent) => {
    if (e.button !== 2) return;
    e.preventDefault();
    dragRef.current = { sx: e.clientX, sy: e.clientY, tx, ty };
    if (hostRef.current) hostRef.current.style.cursor = 'grabbing';
  };
  const onMouseMove = (e: React.MouseEvent) => {
    if (!dragRef.current) return;
    const d = dragRef.current;
    setTx(d.tx + (e.clientX - d.sx));
    setTy(d.ty + (e.clientY - d.sy));
  };
  const onMouseUp = (e: React.MouseEvent) => {
    if (e.button !== 2) return;
    dragRef.current = null;
    if (hostRef.current) hostRef.current.style.cursor = 'grab';
  };
  const reset = () => { setScale(1); setTx(0); setTy(0); };

  return { scale, tx, ty, hostRef, onMouseDown, onMouseMove, onUp: onMouseUp, reset, setScale };
}

/** 贪心标签避让：为每个点找一个不与已有标签重叠的位置，必要时画引线。 */
function layoutLabels(
  pts: { name: string; x: number; y: number }[],
  viewW: number,
  viewH: number,
) {
  const placed: { x: number; y: number; w: number; h: number }[] = [];
  const out: { name: string; x: number; y: number; leader: boolean }[] = [];
  const textW = (s: string) => Math.max(26, s.length * 11.5);
  const hits = (r: { x: number; y: number; w: number; h: number }) =>
    placed.some((p) => !(r.x + r.w < p.x || p.x + p.w < r.x || r.y + r.h < p.y || p.y + p.h < r.y));
  const cands: Array<[number, number]> = [
    [0, -15], [0, 15], [26, -9], [-26, -9], [26, 9], [-26, 9],
    [0, -30], [0, 30], [48, 0], [-48, 0], [0, -45], [0, 45],
  ];
  for (const p of pts) {
    const W = textW(p.name);
    const H = 13;
    let pick: { cx: number; cy: number; r: { x: number; y: number; w: number; h: number } } | null = null;
    for (const [dx, dy] of cands) {
      const cx = p.x + dx;
      const cy = p.y + dy;
      const r = { x: cx - W / 2, y: cy - H / 2, w: W, h: H };
      if (r.x < 2 || r.x + r.w > viewW - 2 || r.y < 2 || r.y + r.h > viewH - 2) continue;
      if (hits(r)) continue;
      pick = { cx, cy, r };
      break;
    }
    if (!pick) {
      const cx = p.x;
      const cy = p.y - 15;
      pick = { cx, cy, r: { x: cx - W / 2, y: cy - H / 2, w: W, h: H } };
    }
    placed.push(pick.r);
    out.push({
      name: p.name,
      x: pick.cx,
      y: pick.cy,
      leader: Math.abs(pick.cx - p.x) > 3 || Math.abs(pick.cy - p.y) > 3,
    });
  }
  return out;
}

/** 1. Related Forums Horizontal Bar Chart with Wilson 95% CI Whiskers */
export const RelatedForumsChart: React.FC<{ items: RelatedForumStat[] } & PaletteProps> = ({ items, palette }) => {
  const top = items.slice(0, 100);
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
  const VIEW_W = 1040;
  const VIEW_H = 660;
  const PAD_L = 96;
  const PAD_R = 40;
  const PAD_T = 44;
  const PAD_B = 74;
  const plotW = VIEW_W - PAD_L - PAD_R;
  const plotH = VIEW_H - PAD_T - PAD_B;

  const entries = Object.entries(report.embedding.coordinates);
  const xs = entries.map(([, c]) => c[0] ?? 0);
  const ys = entries.map(([, c]) => c[1] ?? 0);
  const minX = Math.min(...xs);
  const maxX = Math.max(...xs);
  const minY = Math.min(...ys);
  const maxY = Math.max(...ys);
  const spanX = Math.max(1e-6, maxX - minX);
  const spanY = Math.max(1e-6, maxY - minY);
  const mapX = (v: number) => PAD_L + ((v - minX) / spanX) * plotW;
  const mapY = (v: number) => PAD_T + plotH - ((v - minY) / spanY) * plotH;

  const zoom = useZoomPan();
  const [picked, setPicked] = useState<string | null>(null);

  const points = React.useMemo(
    () => entries.map(([name, c]) => ({ name, x: mapX(c[0] ?? 0), y: mapY(c[1] ?? 0) })),
    [entries, minX, maxX, minY, maxY],
  );
  const labels = React.useMemo(() => layoutLabels(points, VIEW_W, VIEW_H), [points]);
  const labelOf = React.useMemo(() => {
    const m: Record<string, { x: number; y: number; leader: boolean }> = {};
    for (const l of labels) m[l.name] = l;
    return m;
  }, [labels]);

  const expl1 = ((report.embedding.explained[0] ?? 0) * 100).toFixed(1);
  const expl2 = ((report.embedding.explained[1] ?? 0) * 100).toFixed(1);
  const total = ((report.embedding.explained[0] ?? 0) + (report.embedding.explained[1] ?? 0)) * 100;

  const detail = picked ? (() => {
    const cen = report.centrifugality.find((c) => c.forum === picked);
    const cent = report.centrality.find((c) => c.forum === picked);
    const coords = report.embedding.coordinates[picked] ?? [0, 0];
    return { cen, cent, coords, cluster: report.clusters?.[picked] };
  })() : null;

  return (
    <div style={{ position: 'relative' }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 8, flexWrap: 'wrap' }}>
        <span className="t-grad-muted" style={{ fontSize: 12 }}>
          滚轮缩放 · 右键拖动平移 · 左键点圆点看细节
        </span>
        <button className="btn" style={{ padding: '3px 10px', fontSize: 12 }} onClick={zoom.reset}><span>重置视图</span></button>
        <span className="t-grad-muted" style={{ fontSize: 12 }}>{Math.round(zoom.scale * 100)}%</span>
      </div>
      <div
        ref={zoom.hostRef}
        onMouseDown={zoom.onMouseDown}
        onMouseMove={zoom.onMouseMove}
        onMouseUp={zoom.onUp}
        onMouseLeave={zoom.onUp}
        onContextMenu={(e) => e.preventDefault()}
        style={{
          position: 'relative', height: 660, overflow: 'hidden', cursor: 'grab',
          border: '1px solid var(--border-subtle)', borderRadius: 10,
          background: 'var(--surface-elevated)', userSelect: 'none',
        }}
      >
        <svg viewBox="0 0 1040 660" width="100%" height="100%" preserveAspectRatio="xMidYMid meet" style={{ display: 'block' }}>
          <g transform={`translate(${zoom.tx},${zoom.ty}) scale(${zoom.scale})`}>
            {/* 绘图区背景与网格 */}
            <rect x={PAD_L} y={PAD_T} width={plotW} height={plotH} fill="none" stroke="var(--border-subtle)" />
            {[0.25, 0.5, 0.75].map((f) => (
              <line key={`gx${f}`} x1={PAD_L + f * plotW} y1={PAD_T} x2={PAD_L + f * plotW} y2={PAD_T + plotH}
                stroke="var(--border-subtle)" strokeDasharray="2 6" opacity="0.45" />
            ))}
            {[0.25, 0.5, 0.75].map((f) => (
              <line key={`gy${f}`} x1={PAD_L} y1={PAD_T + f * plotH} x2={PAD_L + plotW} y2={PAD_T + f * plotH}
                stroke="var(--border-subtle)" strokeDasharray="2 6" opacity="0.45" />
            ))}
            {/* 中点参考线 */}
            <line x1={PAD_L} y1={PAD_T + plotH / 2} x2={PAD_L + plotW} y2={PAD_T + plotH / 2} stroke="var(--border-subtle)" strokeDasharray="4 4" opacity="0.7" />
            <line x1={PAD_L + plotW / 2} y1={PAD_T} x2={PAD_L + plotW / 2} y2={PAD_T + plotH} stroke="var(--border-subtle)" strokeDasharray="4 4" opacity="0.7" />

            {/* 引线 */}
            {points.map((p) => {
              const lb = labelOf[p.name];
              if (!lb || !lb.leader) return null;
              return <line key={`ld-${p.name}`} x1={p.x} y1={p.y} x2={lb.x} y2={lb.y} stroke="var(--border-subtle)" strokeWidth={1 / zoom.scale} opacity="0.7" />;
            })}

            {/* 数据点 */}
            {points.map((p, idx) => {
              const isCenter = p.name === report.center;
              const isHub = !!report.cohesion_hub && p.name === report.cohesion_hub;
              const isSel = picked === p.name;
              const r = isCenter ? 10 : isHub ? 8.5 : 6.5;
              return (
                <circle
                  key={`pt-${p.name}`}
                  cx={p.x} cy={p.y} r={isSel ? r + 3 : r}
                  fill={palette[idx % palette.length]}
                  stroke={isSel ? 'var(--ink-primary-end)' : 'var(--surface-elevated)'}
                  strokeWidth={isSel ? 3 : 1.8}
                  style={{ cursor: 'pointer' }}
                  onClick={(e) => { e.stopPropagation(); setPicked(p.name); }}
                >
                  <title>{`${p.name}\nDim1: ${p.x.toFixed(1)}  Dim2: ${p.y.toFixed(1)}`}</title>
                </circle>
              );
            })}

            {/* 标签 */}
            {points.map((p) => {
              const lb = labelOf[p.name];
              if (!lb) return null;
              const isCenter = p.name === report.center;
              return (
                <text key={`tx-${p.name}`} x={lb.x} y={lb.y + 4} textAnchor="middle" fontSize={11.5 / zoom.scale}
                  fontWeight={isCenter ? '700' : '500'} fill="url(#svg-ink-grad)" style={{ pointerEvents: 'none' }}>
                  {isCenter ? `★ ${p.name}` : p.name}
                </text>
              );
            })}
          </g>
          {/* 固定层：轴标题不随缩放变化，始终清晰可读 */}
          <text x={PAD_L + plotW / 2} y={VIEW_H - 44} textAnchor="middle" fontSize="13" fontWeight="600" fill="url(#svg-ink-grad)">
            {`Dim 1 · 第一主成分（解释 ${expl1}%）`}
          </text>
          <text x={PAD_L + plotW / 2} y={VIEW_H - 24} textAnchor="middle" fontSize="11.5" fill="url(#svg-ink-muted)">
            {`← 与主流社群更相似　　更独特 →　（MDS 两轴合计解释 ${total.toFixed(1)}%）`}
          </text>
          <text x={26} y={PAD_T + plotH / 2} textAnchor="middle" fontSize="13" fontWeight="600" fill="url(#svg-ink-grad)" transform={`rotate(-90 26 ${PAD_T + plotH / 2})`}>
            {`Dim 2 · 第二主成分（解释 ${expl2}%）`}
          </text>
          <text x={14} y={PAD_T + plotH / 2} textAnchor="middle" fontSize="11.5" fill="url(#svg-ink-muted)" transform={`rotate(-90 14 ${PAD_T + plotH / 2})`}>
            {`← 派系 A　　派系 B →`}
          </text>
        </svg>

        {detail && (
          <div style={{
            position: 'absolute', top: 12, right: 12, width: 248, padding: '10px 12px',
            background: 'var(--surface-base, #fff)', border: '1px solid var(--border-subtle)',
            borderRadius: 10, boxShadow: '0 6px 24px rgba(0,0,0,0.12)', fontSize: 12, lineHeight: 1.9,
          }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
              <strong style={{ fontSize: 13 }}>{picked}</strong>
              <span role="button" style={{ cursor: 'pointer', opacity: 0.6 }} onClick={() => setPicked(null)}>✕</span>
            </div>
            <div>Dim1 坐标：{detail.coords[0].toFixed(4)}</div>
            <div>Dim2 坐标：{detail.coords[1].toFixed(4)}</div>
            <div>所属簇：{detail.cluster != null ? `C${detail.cluster}` : '—'}</div>
            {detail.cen && (
              <>
                <div>质心距离：{detail.cen.distance_to_centroid.toFixed(4)}</div>
                <div>离心得分：{detail.cen.score.toFixed(3)}</div>
                <div>归属度：{detail.cen.belongingness != null ? `${(detail.cen.belongingness * 100).toFixed(0)}%` : '—'}</div>
                <div>有效样本：{detail.cen.valid_members != null ? Math.round(detail.cen.valid_members) : '—'}</div>
                <div>判定：{detail.cen.status ?? (detail.cen.is_outlier ? 'outsider' : 'core')}</div>
              </>
            )}
            {detail.cent && (
              <div>中心性：{detail.cent.weighted_degree.toFixed(3)}</div>
            )}
          </div>
        )}
      </div>
    </div>
  );
};

/** 4b. Family 2-Axis Stance & Commitment Scatter Plot */
export const FamilyAxisPlot: React.FC<{ report: FamilyReport } & PaletteProps> = ({ report, palette }) => {
  const ax0 = report.axes[0] ?? 'Axis 1';
  const ax1 = report.axes[1] ?? 'Axis 2';
  const VIEW_W = 1040;
  const VIEW_H = 660;
  const PAD_L = 96;
  const PAD_R = 40;
  const PAD_T = 44;
  const PAD_B = 74;
  const plotW = VIEW_W - PAD_L - PAD_R;
  const plotH = VIEW_H - PAD_T - PAD_B;
  const cl = (v: number) => Math.max(0, Math.min(1, v));
  const mapX = (v: number) => PAD_L + cl(v) * plotW;
  const mapY = (v: number) => PAD_T + plotH - cl(v) * plotH;

  const entries = Object.entries(report.axis_coordinates);
  const zoom = useZoomPan();
  const [picked, setPicked] = useState<string | null>(null);

  const points = React.useMemo(
    () => entries.map(([name, c]) => ({ name, x: mapX(c[0] ?? 0), y: mapY(c[1] ?? 0) })),
    [entries],
  );
  const labels = React.useMemo(() => layoutLabels(points, VIEW_W, VIEW_H), [points]);
  const labelOf = React.useMemo(() => {
    const m: Record<string, { x: number; y: number; leader: boolean }> = {};
    for (const l of labels) m[l.name] = l;
    return m;
  }, [labels]);

  const pick = picked ? entries.find(([f]) => f === picked) : null;
  const pol = picked ? report.axis_polarity?.[picked] : undefined;

  return (
    <div style={{ position: 'relative' }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 8, flexWrap: 'wrap' }}>
        <span className="t-grad-muted" style={{ fontSize: 12 }}>滚轮缩放 · 右键拖动平移 · 左键点圆点看细节</span>
        <button className="btn" style={{ padding: '3px 10px', fontSize: 12 }} onClick={zoom.reset}><span>重置视图</span></button>
        <span className="t-grad-muted" style={{ fontSize: 12 }}>{Math.round(zoom.scale * 100)}%</span>
      </div>
      <div
        ref={zoom.hostRef}
        onMouseDown={zoom.onMouseDown}
        onMouseMove={zoom.onMouseMove}
        onMouseUp={zoom.onUp}
        onMouseLeave={zoom.onUp}
        onContextMenu={(e) => e.preventDefault()}
        style={{
          position: 'relative', height: 660, overflow: 'hidden', cursor: 'grab',
          border: '1px solid var(--border-subtle)', borderRadius: 10,
          background: 'var(--surface-elevated)', userSelect: 'none',
        }}
      >
        <svg viewBox="0 0 1040 660" width="100%" height="100%" preserveAspectRatio="xMidYMid meet" style={{ display: 'block' }}>
          <g transform={`translate(${zoom.tx},${zoom.ty}) scale(${zoom.scale})`}>
            <rect x={PAD_L} y={PAD_T} width={plotW} height={plotH} fill="none" stroke="var(--border-subtle)" />
            {[0.25, 0.5, 0.75].map((f) => (
              <g key={`grid${f}`}>
                <line x1={PAD_L + f * plotW} y1={PAD_T} x2={PAD_L + f * plotW} y2={PAD_T + plotH} stroke="var(--border-subtle)" strokeDasharray="2 6" opacity="0.45" />
                <line x1={PAD_L} y1={PAD_T + f * plotH} x2={PAD_L + plotW} y2={PAD_T + f * plotH} stroke="var(--border-subtle)" strokeDasharray="2 6" opacity="0.45" />
              </g>
            ))}
            <line x1={PAD_L} y1={PAD_T + plotH} x2={PAD_L + plotW} y2={PAD_T} stroke="var(--border-subtle)" strokeDasharray="4 4" opacity="0.8" />



            {points.map((p) => {
              const lb = labelOf[p.name];
              if (!lb || !lb.leader) return null;
              return <line key={`ld-${p.name}`} x1={p.x} y1={p.y} x2={lb.x} y2={lb.y} stroke="var(--border-subtle)" strokeWidth={1 / zoom.scale} opacity="0.7" />;
            })}

            {points.map((p, idx) => {
              const isCenter = p.name === report.center;
              const isSel = picked === p.name;
              const r = isCenter ? 10 : 6.5;
              return (
                <circle
                  key={`pt-${p.name}`}
                  cx={p.x} cy={p.y} r={isSel ? r + 3 : r}
                  fill={palette[idx % palette.length]}
                  stroke={isSel ? 'var(--ink-primary-end)' : 'var(--surface-elevated)'}
                  strokeWidth={isSel ? 3 : 1.8}
                  style={{ cursor: 'pointer' }}
                  onClick={(e) => { e.stopPropagation(); setPicked(p.name); }}
                />
              );
            })}

            {points.map((p) => {
              const lb = labelOf[p.name];
              if (!lb) return null;
              const isCenter = p.name === report.center;
              return (
                <text key={`tx-${p.name}`} x={lb.x} y={lb.y + 4} textAnchor="middle" fontSize={11.5 / zoom.scale}
                  fontWeight={isCenter ? '700' : '500'} fill="url(#svg-ink-grad)" style={{ pointerEvents: 'none' }}>
                  {isCenter ? `★ ${p.name}` : p.name}
                </text>
              );
            })}
          </g>
          {/* 固定层：轴标题不随缩放变化 */}
          <text x={PAD_L + plotW / 2} y={VIEW_H - 44} textAnchor="middle" fontSize="13" fontWeight="600" fill="url(#svg-ink-grad)">
            {`X 轴：${ax0} 覆盖率`}
          </text>
          <text x={PAD_L + plotW / 2} y={VIEW_H - 24} textAnchor="middle" fontSize="11.5" fill="url(#svg-ink-muted)">
            {`0% ← 关注该话题的人更少　　关注该话题的人更多 → 100%（自身轴 = 等级达标率）`}
          </text>
          <text x={26} y={PAD_T + plotH / 2} textAnchor="middle" fontSize="13" fontWeight="600" fill="url(#svg-ink-grad)" transform={`rotate(-90 26 ${PAD_T + plotH / 2})`}>
            {`Y 轴：${ax1} 覆盖率`}
          </text>
          <text x={14} y={PAD_T + plotH / 2} textAnchor="middle" fontSize="11.5" fill="url(#svg-ink-muted)" transform={`rotate(-90 14 ${PAD_T + plotH / 2})`}>
            {`虚线 = 两轴覆盖率相等的对角线`}
          </text>
        </svg>

        {pick && (
          <div style={{
            position: 'absolute', top: 12, right: 12, width: 248, padding: '10px 12px',
            background: 'var(--surface-base, #fff)', border: '1px solid var(--border-subtle)',
            borderRadius: 10, boxShadow: '0 6px 24px rgba(0,0,0,0.12)', fontSize: 12, lineHeight: 1.9,
          }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
              <strong style={{ fontSize: 13 }}>{picked}</strong>
              <span role="button" style={{ cursor: 'pointer', opacity: 0.6 }} onClick={() => setPicked(null)}>✕</span>
            </div>
            <div>{ax0} 覆盖率：{((pick[1][0] ?? 0) * 100).toFixed(1)}%</div>
            <div>{ax1} 覆盖率：{((pick[1][1] ?? 0) * 100).toFixed(1)}%</div>
            {pol && (
              <>
                <div>极化值：{pol.polarity.toFixed(3)}</div>
                <div>参与度：{(pol.participation * 100).toFixed(1)}%</div>
                <div>立场：{pol.stance}</div>
              </>
            )}
          </div>
        )}
      </div>
    </div>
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
