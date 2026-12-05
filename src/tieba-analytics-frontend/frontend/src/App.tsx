import React, { useEffect, useMemo, useState } from 'react';
import { TiebaAnalyticsClient } from './api/client';
import { ACTIVE_THEMES, type ActiveThemeId } from './themes/registry';
import { ThemeStage } from './themes/ThemeStage';
import type {
  ArchiveStats,
  DistanceMetric,
  EmbeddingMethod,
  FamilyReport,
  ForumCollectResponse,
  ForumComparisonReport,
  ForumSnapshotMeta,
  HistoryReport,
  SamplingStrategy,
  SearchKind,
  UserReport,
  WeightMode,
} from './types/api';
import {
  ActivityHeatmap7x24,
  CompareButterflyChart,
  CooccurrenceNetwork,
  FamilyAxisPlot,
  FamilyEmbeddingPlot,
  HistoryTimelineChart,
  RelatedForumsChart,
} from './viz/Charts';

type NavKey = 'overview' | 'forum' | 'compare' | 'family' | 'history' | 'user' | 'archive' | 'maintenance';

const NAV_ITEMS: Array<{ key: NavKey; label: string; desc: string }> = [
  { key: 'overview', label: '归档总览', desc: '全局状态与近期快照' },
  { key: 'user', label: '用户画像', desc: '查用户成分、发帖与作息' },
  { key: 'forum', label: '单吧成分', desc: '采集、下钻、共现与导出' },
  { key: 'compare', label: '双吧对比', desc: '卡方检验与 BH-FDR' },
  { key: 'family', label: '家族亲和', desc: '距离、降维、坐标轴与离心度' },
  { key: 'history', label: '成分历史', desc: '发帖时序与分代漂移' },
  { key: 'archive', label: '归档检索', desc: 'FTS5 全文与多维筛选' },
  { key: 'maintenance', label: '运维 SQL', desc: '断点、缓存、删除与只读SQL' },
];

export const App: React.FC = () => {
  const [themeId, setThemeId] = useState<ActiveThemeId>('jasmine');
  const [nav, setNav] = useState<NavKey>('overview');
  // 桌面版（Electron）由主进程把 /api 代理到内嵌后端，因此 baseUrl 留空、
  // 且默认关闭演示模式；Web 版保持原行为（演示模式、baseUrl 留空走同源代理）。
  const isDesktop = import.meta.env.VITE_DESKTOP === '1';
  const [baseUrl, setBaseUrl] = useState('');
  const [token, setToken] = useState('');
  const [demoMode, setDemoMode] = useState(!isDesktop);
  const [showSettings, setShowSettings] = useState(false);
  const [toast, setToast] = useState('');
  const [busy, setBusy] = useState(false);

  // Domain state
  const [stats, setStats] = useState<ArchiveStats | null>(null);
  const [snapshots, setSnapshots] = useState<ForumSnapshotMeta[]>([]);
  const [forumData, setForumData] = useState<ForumCollectResponse | null>(null);
  const [compareData, setCompareData] = useState<ForumComparisonReport | null>(null);
  const [familyData, setFamilyData] = useState<FamilyReport | null>(null);
  const [historyData, setHistoryData] = useState<HistoryReport | null>(null);
  const [userData, setUserData] = useState<{ user_key: string; report: UserReport; ai_analysis: Record<string, unknown> | null } | null>(null);
  const [archiveTab, setArchiveTab] = useState<'forums' | 'users' | 'snapshots' | 'events' | 'search'>('forums');
  const [archiveRows, setArchiveRows] = useState<Array<Record<string, unknown>>>([]);
  const [searchKind, setSearchKind] = useState<SearchKind>('posts');
  const [searchQ, setSearchQ] = useState('');
  const [runs, setRuns] = useState<Array<Record<string, unknown>>>([]);
  const [cacheItems, setCacheItems] = useState<Array<Record<string, unknown>>>([]);
  const [sqlText, setSqlText] = useState('SELECT snapshot_id, forum_name, sampling_strategy, valid_users, created_at FROM forum_snapshots ORDER BY created_at DESC LIMIT 20');
  const [sqlRows, setSqlRows] = useState<Array<Record<string, unknown>>>([]);
  const [deleteTargetUser, setDeleteTargetUser] = useState('');
  const [deleteTargetForum, setDeleteTargetForum] = useState('');

  // Form inputs
  const [forumName, setForumName] = useState('显卡');
  const [strategy, setStrategy] = useState<SamplingStrategy>('active_threads');
  const [forumPages, setForumPages] = useState(10);
  const [levelOut, setLevelOut] = useState(4);
  const [levelValid, setLevelValid] = useState(4);
  const [drillSub, setDrillSub] = useState('图拉丁');
  const [cmpA, setCmpA] = useState('snap_gpu_20261201');
  const [cmpB, setCmpB] = useState('snap_tlda_20261202');
  const [famCenter, setFamCenter] = useState('显卡');
  const [famForums, setFamForums] = useState('图拉丁,装机,笔记本,游戏本,机械键盘');
  const [famMetric, setFamMetric] = useState<DistanceMetric>('hellinger');
  const [famWeight, setFamWeight] = useState<WeightMode>('tfidf');
  const [famEmbed, setFamEmbed] = useState<EmbeddingMethod>('mds');
  const [famView, setFamView] = useState<'embed' | 'axes'>('embed');
  const [famStopwords, setFamStopwords] = useState(true);
  const [famAxes, setFamAxes] = useState('图拉丁,装机,笔记本,游戏本');
  const [histMode, setHistMode] = useState<'activity' | 'member'>('activity');
  const [histForum, setHistForum] = useState('显卡');
  const [histStart, setHistStart] = useState('2023-01-01');
  const [histEnd, setHistEnd] = useState('2024-06-30');
  const [userIdent, setUserIdent] = useState('tb.1.7a9c2e1b.demoUser');
  const [userThreadPages, setUserThreadPages] = useState(5);
  const [userPostPages, setUserPostPages] = useState(5);
  const [userFollowPages, setUserFollowPages] = useState(10);

  const client = useMemo(() => new TiebaAnalyticsClient({ baseUrl, token, demoMode }), [baseUrl, token, demoMode]);
  const activeTheme = useMemo(() => ACTIVE_THEMES.find((t) => t.id === themeId) ?? ACTIVE_THEMES[0], [themeId]);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', themeId);
  }, [themeId]);

  const notify = (msg: string) => {
    setToast(msg);
    window.setTimeout(() => setToast(''), 3200);
  };

  const runTask = async (fn: () => Promise<void>) => {
    setBusy(true);
    try {
      await fn();
    } catch (e) {
      notify(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    void runTask(async () => {
      const [st, snaps, fRes, cmp, fam, hist, uRes, rList, cList] = await Promise.all([
        client.archiveStats(),
        client.listSnapshots(30, 0),
        client.collectForum({
          forum_name: '显卡', strategy: 'active_threads', pages: 10, level_to_out: 4, level_to_valid: 4,
          max_members: 7000, with_ai: true, refresh: false, restart: false, max_age_hours: 168,
        }),
        client.compareSnapshots('snap_gpu_20261201', 'snap_tlda_20261202'),
        client.collectFamily({
          center_forum: '显卡', forums: ['图拉丁', '装机', '笔记本', '游戏本', '机械键盘'],
          discover: 0, match: '', pages: 3, sample_per_forum: 7000, level_valid: 4,
          distance_metric: 'hellinger', weight: 'tfidf', embedding_method: 'ca', cluster_threshold: 0.25,
          manual_center: '', axes: ['图拉丁', '装机', '笔记本', '游戏本'], dims: 0, min_share: 0.02,
          min_count: 0, centrifugality_k: 3.0, refresh: false, restart: false, max_age_hours: 168,
        }),
        client.collectActivityHistory({
          forum_name: '显卡', start: '2023-01-01', end: '2024-06-30', segments: 6, max_pages: 200,
          max_threads: 400, with_comments: true, comment_limit: 10, max_reply_pages: 3, activity_window_hours: 8,
          sample_per_period: 7000, follow_forum_pages: 5, level_valid: 1, refresh: false, restart: false, max_age_hours: 168,
        }),
        client.collectUser({
          identifier: 'tb.1.7a9c2e1b.demoUser', thread_pages: 5, post_pages: 5, follow_forum_pages: 10,
          with_ai: true, refresh: false, restart: false, max_age_hours: 168,
        }),
        client.listRuns(),
        client.listCache(),
      ]);
      setStats(st); setSnapshots(snaps); setForumData(fRes); setCompareData(cmp); setFamilyData(fam);
      setHistoryData(hist.report); setUserData(uRes); setRuns(rList.items); setCacheItems(cList.items);
      setArchiveRows((await client.archiveForums('')).items);
    });
  }, [client]);

  const handleExport = async (format: 'json' | 'csv' | 'gexf') => {
    if (!forumData) return;
    await runTask(async () => {
      const blob = await client.exportSnapshot(forumData.snapshot_id, format);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url; a.download = `${forumData.snapshot_id}.${format}`; a.click();
      URL.revokeObjectURL(url);
      notify(`已导出 ${forumData.snapshot_id}.${format}`);
    });
  };

  return (
    <>
      <ThemeStage theme={themeId} />
      <div className="app-shell">
        <aside className="sidebar">
          <div style={{ padding: '4px 6px 8px' }}>
            <h1 style={{ margin: 0, fontFamily: 'var(--font-display)', fontSize: 22, letterSpacing: '0.03em' }}>Tieba Analytics</h1>
            <p className="t-grad-muted" style={{ margin: '4px 0 0', fontSize: 12 }}>贴吧数据可视化工作台</p>
          </div>

          <nav style={{ display: 'flex', flexDirection: 'column', gap: 5, flex: 1 }}>
            {NAV_ITEMS.map((item) => (
              <button key={item.key} className={`nav-item ${nav === item.key ? 'active' : ''}`} onClick={() => setNav(item.key)}>
                <div style={{ display: 'flex', flexDirection: 'column' }}>
                  <span>{item.label}</span>
                  <small className="t-grad-muted" style={{ fontSize: 11 }}>{item.desc}</small>
                </div>
              </button>
            ))}
          </nav>

          <div className="card" style={{ padding: 12 }}>
            <p className="t-grad-muted" style={{ margin: '0 0 8px', fontSize: 11.5 }}>全部 18 套满幅 SVG 主题</p>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 5, maxHeight: 178, overflowY: 'auto' }}>
              {ACTIVE_THEMES.map((t) => (
                <button key={t.id} className={`btn ${themeId === t.id ? 'btn-primary' : ''}`} style={{ padding: '6px 8px', fontSize: 11.5 }} onClick={() => setThemeId(t.id)}>
                  <span>{t.name}</span>
                </button>
              ))}
            </div>
            <button className="btn" style={{ width: '100%', marginTop: 8, fontSize: 12 }} onClick={() => setShowSettings(true)}>
              <span>{demoMode ? '演示模式 · 连接后端' : '已连接后端 · 设置'}</span>
            </button>
          </div>
        </aside>

        <main className="main-stage">
          <header style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 20, gap: 12, flexWrap: 'wrap' }}>
            <div>
              <h2 style={{ margin: 0, fontFamily: 'var(--font-display)', fontSize: 24 }}>{NAV_ITEMS.find((i) => i.key === nav)?.label}</h2>
              
            </div>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              {busy && <span className="t-grad-accent" style={{ fontSize: 13 }}>正在同步数据…</span>}
              {toast && <div className="card" style={{ padding: '6px 12px', fontSize: 12 }}><span className="t-grad-accent">{toast}</span></div>}
            </div>
          </header>

          {nav === 'overview' && stats && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
              <div className="grid-4">
                {[['已归档用户', stats.users.toLocaleString()], ['成分快照数', stats.forum_snapshots.toLocaleString()], ['覆盖贴吧数', stats.distinct_forums.toLocaleString()], ['活动事件数', stats.activity_events.toLocaleString()]].map(([label, value]) => (
                  <div className="card" key={label}>
                    <p className="t-grad-muted" style={{ margin: 0, fontSize: 12 }}>{label}</p>
                    <h3 className="kpi-value" style={{ margin: '8px 0 0', fontSize: 28, fontFamily: 'var(--font-display)' }}>{value}</h3>
                  </div>
                ))}
              </div>
              <div className="grid-2">
                <div className="card">
                  <h3 style={{ margin: '0 0 12px', fontSize: 16 }}>近期成分快照</h3>
                  <table className="data-table">
                    <thead><tr><th>贴吧</th><th>策略</th><th>有效用户</th><th>操作</th></tr></thead>
                    <tbody>
                      {snapshots.map((s) => (
                        <tr key={s.snapshot_id}>
                          <td>{s.forum_name}</td><td>{s.sampling_strategy}</td><td>{s.valid_users}</td>
                          <td><button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => { setNav('forum'); void runTask(async () => setForumData(await client.getSnapshot(s.snapshot_id, true))); }}><span>查看分析</span></button></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div className="card">
                  <h3 style={{ margin: '0 0 10px', fontSize: 16 }}>全部 18 套主题已就绪</h3>
                  <p className="t-grad-secondary" style={{ margin: '0 0 10px', fontSize: 13, lineHeight: 1.7 }}>
                    全部 18 套主题均配备满幅动态 SVG 背景、定制卡片几何形态与通过审计的段级微渐变文字，可在左下角随时一键切换。
                  </p>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                    {ACTIVE_THEMES.map((t) => (
                      <button key={t.id} className={`btn ${themeId === t.id ? 'btn-primary' : ''}`} style={{ padding: '4px 9px', fontSize: 11.5 }} onClick={() => setThemeId(t.id)}>
                        <span>{t.name}</span>
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            </div>
          )}

          {nav === 'forum' && forumData && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
              <div className="card" style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                <div style={{ flex: '1 1 140px' }}><label style={{ fontSize: 12 }}>目标吧名</label><input className="input-field" value={forumName} onChange={(e) => setForumName(e.target.value)} /></div>
                <div style={{ flex: '1 1 150px' }}>
                  <label style={{ fontSize: 12 }}>采样策略</label>
                  <select className="input-field" value={strategy} onChange={(e) => setStrategy(e.target.value as SamplingStrategy)}>
                    <option value="active_threads">active_threads（近期活跃）</option><option value="member_list">member_list（会员列表）</option><option value="rank_list">rank_list（等级排行）</option>
                  </select>
                </div>
                <div style={{ width: 82 }}><label style={{ fontSize: 12 }}>页数</label><input className="input-field" type="number" value={forumPages} onChange={(e) => setForumPages(Number(e.target.value))} /></div>
                <div style={{ width: 82 }}><label style={{ fontSize: 12 }}>准出级</label><input className="input-field" type="number" value={levelOut} onChange={(e) => setLevelOut(Number(e.target.value))} /></div>
                <div style={{ width: 82 }}><label style={{ fontSize: 12 }}>准入级</label><input className="input-field" type="number" value={levelValid} onChange={(e) => setLevelValid(Number(e.target.value))} /></div>
                <button className="btn btn-primary" onClick={() => void runTask(async () => {
                  const res = await client.collectForum({ forum_name: forumName, strategy, pages: forumPages, level_to_out: levelOut, level_to_valid: levelValid, max_members: 7000, with_ai: true, refresh: false, restart: false, max_age_hours: 168 });
                  setForumData(res); notify(`已完成「${forumName}」采集分析`);
                })}><span>开始采集分析</span></button>
                <div style={{ display: 'flex', gap: 6 }}>
                  <button className="btn" onClick={() => void handleExport('json')}><span>JSON</span></button>
                  <button className="btn" onClick={() => void handleExport('csv')}><span>CSV</span></button>
                  <button className="btn" onClick={() => void handleExport('gexf')}><span>GEXF</span></button>
                </div>
              </div>
              <div className="grid-4">
                {[['有效样本', forumData.report.summary.valid_user_count], ['Shannon 熵 (bits)', forumData.report.summary.shannon_entropy_bits.toFixed(2)], ['Pielou 均匀度', forumData.report.summary.pielou_evenness.toFixed(3)], ['HHI 集中度', forumData.report.summary.hhi_concentration.toFixed(4)]].map(([k, v]) => (
                  <div className="card" key={String(k)}><p className="t-grad-muted" style={{ margin: 0, fontSize: 12 }}>{k}</p><h3 className="kpi-value" style={{ margin: '6px 0 0', fontSize: 24 }}>{v}</h3></div>
                ))}
              </div>
              <div className="grid-2">
                <div className="card"><h3 style={{ margin: '0 0 10px', fontSize: 16 }}>关联吧重合率与 Wilson 95% 置信区间</h3><RelatedForumsChart items={forumData.report.related_forums} palette={activeTheme.chartPalette} /></div>
                <div className="card"><h3 style={{ margin: '0 0 10px', fontSize: 16 }}>Top-N 跨吧共现网络</h3><CooccurrenceNetwork edges={forumData.report.cooccurrence_edges} centrality={forumData.report.network_centrality} palette={activeTheme.chartPalette} /></div>
              </div>
              <div className="grid-2">
                <div className="card">
                  <h3 style={{ margin: '0 0 10px', fontSize: 16 }}>离线下钻（交叉群体分析）</h3>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <input className="input-field" value={drillSub} onChange={(e) => setDrillSub(e.target.value)} placeholder="输入关联吧名" />
                    <button className="btn btn-primary" onClick={() => void runTask(async () => {
                      const res = await client.drilldownSnapshot(forumData.snapshot_id, { sub_forum_name: drillSub, level_valid: levelValid, save: true });
                      setForumData({ snapshot_id: res.snapshot_id, report: res.report, ai_analysis: null }); notify(`已生成下钻快照：${res.report.meta.forum_name}`);
                    })}><span>执行下钻</span></button>
                  </div>
                </div>
                <div className="card"><h3 style={{ margin: '0 0 10px', fontSize: 16 }}>AI 社区综述</h3><p style={{ margin: 0, fontSize: 13.5, lineHeight: 1.7 }}>{String(forumData.ai_analysis?.executive_summary ?? '暂无综述')}</p></div>
              </div>
            </div>
          )}

          {nav === 'compare' && compareData && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
              <div className="card" style={{ display: 'flex', gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}>
                <div style={{ flex: 1 }}><label style={{ fontSize: 12 }}>快照 A</label><input className="input-field" value={cmpA} onChange={(e) => setCmpA(e.target.value)} /></div>
                <div style={{ flex: 1 }}><label style={{ fontSize: 12 }}>快照 B</label><input className="input-field" value={cmpB} onChange={(e) => setCmpB(e.target.value)} /></div>
                <button className="btn btn-primary" onClick={() => void runTask(async () => { setCompareData(await client.compareSnapshots(cmpA, cmpB)); notify('双吧卡方与 BH-FDR 检验完成'); })}><span>执行对比检验</span></button>
              </div>
              <div className="card">
                <h3 style={{ margin: '0 0 8px', fontSize: 16 }}>{compareData.forum_a} vs {compareData.forum_b} · 余弦 {compareData.cosine_similarity} · JSD {compareData.jensen_shannon_divergence}</h3>
                <CompareButterflyChart items={compareData.items} palette={activeTheme.chartPalette} />
              </div>
            </div>
          )}

          {nav === 'family' && familyData && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
              <div className="card" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 10 }}>
                <div><label style={{ fontSize: 12 }}>中心吧</label><input className="input-field" value={famCenter} onChange={(e) => setFamCenter(e.target.value)} /></div>
                <div><label style={{ fontSize: 12 }}>成员吧（逗号分隔）</label><input className="input-field" value={famForums} onChange={(e) => setFamForums(e.target.value)} /></div>
                <div><label style={{ fontSize: 12 }}>自定义坐标轴</label><input className="input-field" value={famAxes} onChange={(e) => setFamAxes(e.target.value)} /></div>
                <div>
                  <label style={{ fontSize: 12 }}>距离 / 降维</label>
                  <div style={{ display: 'flex', gap: 6 }}>
                    <select className="input-field" value={famMetric} onChange={(e) => setFamMetric(e.target.value as DistanceMetric)} title="决定如何衡量两个贴吧的外部成分距离">
                      <option value="hellinger">Hellinger（默认·稳健）</option>
                      <option value="jsd">JSD（信息论对照）</option>
                      <option value="aitchison">Aitchison（大样本倍率）</option>
                      <option value="cosine">Cosine（头部方向）</option>
                    </select>
                    <select className="input-field" value={famEmbed} onChange={(e) => setFamEmbed(e.target.value as EmbeddingMethod)} title="决定如何将高维关系投影到 2D 散点图">
                      <option value="mds">MDS（对齐距离矩阵）</option>
                      <option value="ca">CA（列联表卡方）</option>
                    </select>
                  </div>
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', justifyContent: 'flex-end', gap: 6 }}>
                  <label style={{ fontSize: 12, display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
                    <input type="checkbox" checked={famStopwords} onChange={(e) => setFamStopwords(e.target.checked)} />
                    过滤跨圈大吧黑名单
                  </label>
                  <button className="btn btn-primary" style={{ width: '100%' }} onClick={() => void runTask(async () => {
                    const res = await client.collectFamily({
                      center_forum: famCenter, forums: famForums.split(',').map((s) => s.trim()).filter(Boolean),
                      discover: 0, match: '', pages: 3, sample_per_forum: 7000, level_valid: 4,
                      distance_metric: famMetric, weight: famWeight, embedding_method: famEmbed,
                      cluster_threshold: 0.25, manual_center: '', axes: famAxes.split(',').map((s) => s.trim()).filter(Boolean),
                      dims: 0, min_share: 0.02, min_count: 0, centrifugality_k: 3.0, exclude_stopwords: famStopwords, extra_stopwords: [], refresh: false, restart: false, max_age_hours: 168,
                    });
                    setFamilyData(res); notify('家族亲和与降维分析完成');
                  })}><span>分析家族图谱</span></button>
                </div>
              </div>
              <div className="grid-2">
                <div className="card">
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, gap: 8, flexWrap: 'wrap' }}>
                    <h3 style={{ margin: 0, fontSize: 16 }}>
                      {famView === 'axes' && familyData.axes.length >= 2
                        ? `自定义双轴立场（${familyData.axes[0]} vs ${familyData.axes[1]}）`
                        : `二维降维空间（重心：${familyData.center}${familyData.cohesion_hub ? ` · 凝聚核：${familyData.cohesion_hub}` : ''}）`}
                    </h3>
                    {familyData.axes.length >= 2 && (
                      <div style={{ display: 'flex', gap: 6 }}>
                        <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => setFamView('embed')}>降维图</button>
                        <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => setFamView('axes')}>双轴立场</button>
                      </div>
                    )}
                  </div>
                  {famView === 'axes' && familyData.axes.length >= 2
                    ? <FamilyAxisPlot report={familyData} palette={activeTheme.chartPalette} />
                    : <FamilyEmbeddingPlot report={familyData} palette={activeTheme.chartPalette} />}
                </div>
                <div className="card">
                  <h3 style={{ margin: '0 0 10px', fontSize: 16 }}>归属度与离心度检验（LOO 阈值 {familyData.centrifugality_threshold}）</h3>
                  <table className="data-table">
                    <thead><tr><th>贴吧</th><th>样本</th><th>归属度</th><th>质心距离</th><th>稳健得分</th><th>判定</th></tr></thead>
                    <tbody>{familyData.centrifugality.map((c) => {
                      const statusText = c.status === 'outsider' ? '疑似圈外人' : c.status === 'peripheral' ? '边缘成员' : c.is_outlier ? '疑似圈外人' : '圈内成员';
                      return (<tr key={c.forum}><td>{c.forum}</td><td>{c.valid_members != null ? `${Math.round(c.valid_members)}${c.low_sample_warning ? ' ⚠' : ''}` : '—'}</td><td>{c.belongingness != null ? `${(c.belongingness * 100).toFixed(0)}%` : '—'}</td><td>{c.distance_to_centroid.toFixed(3)}</td><td>{c.score.toFixed(2)}</td><td><span className={c.is_outlier ? 't-grad-accent' : 't-grad-muted'}>{statusText}</span></td></tr>);
                    })}</tbody>
                  </table>
                </div>
              </div>
              {familyData.internal_relations && familyData.internal_relations.length > 0 && (
                <div className="card">
                  <h3 style={{ margin: '0 0 10px', fontSize: 16 }}>圈内互关与对立检验（基于内部有向关注矩阵）</h3>
                  <table className="data-table">
                    <thead><tr><th>吧 A</th><th>吧 B</th><th>A→B</th><th>B→A</th><th>外部相似</th><th>对立指数</th><th>关系判定</th></tr></thead>
                    <tbody>{familyData.internal_relations.slice(0, 15).map((r) => {
                      const label = r.relation === 'rivalry' ? '同源对立/互避' : r.relation === 'dependency' ? '单向依附' : r.relation === 'ally' ? '互关同盟' : '一般';
                      return (<tr key={`${r.a}-${r.b}`}><td>{r.a}</td><td>{r.b}</td><td>{(r.a_to_b * 100).toFixed(1)}%</td><td>{(r.b_to_a * 100).toFixed(1)}%</td><td>{r.external_similarity.toFixed(3)}</td><td>{r.rivalry_score.toFixed(3)}</td><td><span className={r.relation === 'rivalry' ? 't-grad-accent' : 't-grad-muted'}>{label}</span></td></tr>);
                    })}</tbody>
                  </table>
                </div>
              )}
            </div>
          )}

          {nav === 'history' && historyData && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
              <div className="card" style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                <div>
                  <label style={{ fontSize: 12 }}>时序模式</label>
                  <select className="input-field" value={histMode} onChange={(e) => setHistMode(e.target.value as 'activity' | 'member')}>
                    <option value="activity">activity（真实发帖时间）</option><option value="member">member-order（成员加入顺序）</option>
                  </select>
                </div>
                <div><label style={{ fontSize: 12 }}>目标吧</label><input className="input-field" value={histForum} onChange={(e) => setHistForum(e.target.value)} /></div>
                {histMode === 'activity' && (
                  <>
                    <div><label style={{ fontSize: 12 }}>开始日期</label><input className="input-field" value={histStart} onChange={(e) => setHistStart(e.target.value)} /></div>
                    <div><label style={{ fontSize: 12 }}>结束日期</label><input className="input-field" value={histEnd} onChange={(e) => setHistEnd(e.target.value)} /></div>
                  </>
                )}
                <button className="btn btn-primary" onClick={() => void runTask(async () => {
                  if (histMode === 'activity') {
                    const r = await client.collectActivityHistory({ forum_name: histForum, start: histStart, end: histEnd, segments: 6, max_pages: 200, max_threads: 400, with_comments: true, comment_limit: 10, max_reply_pages: 3, activity_window_hours: 8, sample_per_period: 7000, follow_forum_pages: 5, level_valid: 1, refresh: false, restart: false, max_age_hours: 168 });
                    setHistoryData(r.report);
                  } else {
                    const r = await client.collectMemberHistory({ forum_name: histForum, cohorts: 8, sample_per_cohort: 0, max_pages: 500, follow_forum_pages: 5, level_valid: 1, refresh: false, restart: false, max_age_hours: 168 });
                    setHistoryData(r.report);
                  }
                  notify('时序演化分析完成');
                })}><span>生成时序演化</span></button>
              </div>
              <div className="card"><h3 style={{ margin: '0 0 6px', fontSize: 16 }}>{historyData.forum_name} · 成分演化曲线</h3><p className="t-grad-muted" style={{ margin: '0 0 12px', fontSize: 12.5 }}>{historyData.note}</p><HistoryTimelineChart report={historyData} palette={activeTheme.chartPalette} /></div>
            </div>
          )}

          {nav === 'user' && userData && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
              <div className="card" style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                <div style={{ flex: '2 1 220px' }}><label style={{ fontSize: 12 }}>用户标识（用户名 / user_id / portrait）</label><input className="input-field" value={userIdent} onChange={(e) => setUserIdent(e.target.value)} placeholder="例如 108492731 或 tb.1.xxx 或 用户名" /></div>
                <div style={{ width: 88 }}><label style={{ fontSize: 12 }}>主帖页</label><input className="input-field" type="number" value={userThreadPages} onChange={(e) => setUserThreadPages(Number(e.target.value))} /></div>
                <div style={{ width: 88 }}><label style={{ fontSize: 12 }}>回复页</label><input className="input-field" type="number" value={userPostPages} onChange={(e) => setUserPostPages(Number(e.target.value))} /></div>
                <div style={{ width: 88 }}><label style={{ fontSize: 12 }}>关注页</label><input className="input-field" type="number" value={userFollowPages} onChange={(e) => setUserFollowPages(Number(e.target.value))} /></div>
                <button className="btn btn-primary" onClick={() => void runTask(async () => {
                  setUserData(await client.collectUser({ identifier: userIdent, thread_pages: userThreadPages, post_pages: userPostPages, follow_forum_pages: userFollowPages, with_ai: true, refresh: false, restart: false, max_age_hours: 168 }));
                  notify(`已完成用户「${userIdent}」成分采集与画像`);
                })}><span>发起用户成分查询</span></button>
              </div>
              <div className="grid-2">
                <div className="card">
                  <h3 style={{ margin: '0 0 8px', fontSize: 16 }}>{userData.report.profile.nick_name}（吧龄 {userData.report.profile.age} 年 · IP {userData.report.profile.ip_location}）</h3>
                  <p className="t-grad-secondary" style={{ margin: '0 0 12px', fontSize: 13 }}>{String(userData.ai_analysis?.executive_summary ?? '')}</p>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                    {userData.report.textual_features.top_keywords.map(([word, count]) => (<span key={word} className="btn" style={{ padding: '4px 10px', fontSize: 12 }}><span>{word} · {count}</span></span>))}
                  </div>
                </div>
                <div className="card"><h3 style={{ margin: '0 0 10px', fontSize: 16 }}>7×24 作息热力图（峰值 {userData.report.temporal_dynamics.peak_hour_cst}:00 CST）</h3><ActivityHeatmap7x24 matrix={userData.report.temporal_dynamics.heatmap_7x24} palette={activeTheme.chartPalette} /></div>
              </div>
            </div>
          )}

          {nav === 'archive' && (
            <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                {(['forums', 'users', 'snapshots', 'events', 'search'] as const).map((t) => (
                  <button key={t} className={`btn ${archiveTab === t ? 'btn-primary' : ''}`} onClick={() => {
                    setArchiveTab(t);
                    void runTask(async () => {
                      if (t === 'forums') setArchiveRows((await client.archiveForums(searchQ)).items);
                      if (t === 'users') setArchiveRows((await client.archiveUsers({ keyword: searchQ })).items);
                      if (t === 'snapshots') setArchiveRows((await client.archiveSnapshots(searchQ)).items as unknown as Array<Record<string, unknown>>);
                      if (t === 'events') setArchiveRows((await client.archiveEvents({ forum: searchQ })).items);
                      if (t === 'search') setArchiveRows((await client.archiveSearch(searchKind, searchQ)).items);
                    });
                  }}><span>{t === 'forums' ? '贴吧档案' : t === 'users' ? '用户档案' : t === 'snapshots' ? '快照档案' : t === 'events' ? '活动事件' : 'FTS5 全文检索'}</span></button>
                ))}
              </div>
              <div style={{ display: 'flex', gap: 8 }}>
                {archiveTab === 'search' && (
                  <select className="input-field" style={{ width: 140 }} value={searchKind} onChange={(e) => setSearchKind(e.target.value as SearchKind)}>
                    <option value="posts">回复/楼中楼</option><option value="threads">主题帖</option><option value="users">用户</option>
                  </select>
                )}
                <input className="input-field" value={searchQ} onChange={(e) => setSearchQ(e.target.value)} placeholder="输入关键词（支持中文 FTS5 trigram 子串检索）" />
                <button className="btn btn-primary" onClick={() => void runTask(async () => {
                  if (archiveTab === 'forums') setArchiveRows((await client.archiveForums(searchQ)).items);
                  if (archiveTab === 'users') setArchiveRows((await client.archiveUsers({ keyword: searchQ })).items);
                  if (archiveTab === 'snapshots') setArchiveRows((await client.archiveSnapshots(searchQ)).items as unknown as Array<Record<string, unknown>>);
                  if (archiveTab === 'events') setArchiveRows((await client.archiveEvents({ forum: searchQ })).items);
                  if (archiveTab === 'search') setArchiveRows((await client.archiveSearch(searchKind, searchQ)).items);
                })}><span>检索</span></button>
              </div>
              <div style={{ overflowX: 'auto' }}>
                <table className="data-table">
                  <thead><tr>{archiveRows[0] && Object.keys(archiveRows[0]).slice(0, 6).map((k) => <th key={k}>{k}</th>)}</tr></thead>
                  <tbody>{archiveRows.map((row, idx) => (<tr key={idx}>{Object.keys(archiveRows[0] ?? {}).slice(0, 6).map((k) => <td key={k}>{String(row[k] ?? '')}</td>)}</tr>))}</tbody>
                </table>
              </div>
            </div>
          )}

          {nav === 'maintenance' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
              <div className="grid-2">
                <div className="card">
                  <h3 style={{ margin: '0 0 10px', fontSize: 16 }}>未完成采集断点（{runs.length}）</h3>
                  {runs.map((r) => (
                    <div key={String(r.run_key)} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '8px 0', borderBottom: '1px solid var(--border-subtle)' }}>
                      <div><span style={{ fontSize: 13 }}>{String(r.run_key)}</span><br /><small className="t-grad-muted">{String(r.stage)} · 已采 {String(r.partial_samples ?? 0)} 条</small></div>
                      <button className="btn" onClick={() => void runTask(async () => { await client.clearRun(String(r.run_key)); setRuns((p) => p.filter((x) => x.run_key !== r.run_key)); notify('已清除断点'); })}><span>清除</span></button>
                    </div>
                  ))}
                </div>
                <div className="card">
                  <h3 style={{ margin: '0 0 10px', fontSize: 16 }}>缓存、索引与归档删除</h3>
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 12 }}>
                    <button className="btn" onClick={() => void runTask(async () => { await client.rebuildFts(); notify('FTS5 索引已重建'); })}><span>重建 FTS5</span></button>
                    <button className="btn" onClick={() => void runTask(async () => { await client.vacuum(); notify('VACUUM 完成'); })}><span>压缩数据库</span></button>
                    <button className="btn" onClick={() => void runTask(async () => { await client.clearCache(''); setCacheItems([]); notify('已清空缓存'); })}><span>清空缓存 ({cacheItems.length})</span></button>
                  </div>
                  <div style={{ display: 'flex', gap: 8, marginBottom: 8 }}>
                    <input className="input-field" value={deleteTargetUser} onChange={(e) => setDeleteTargetUser(e.target.value)} placeholder="输入 user_key 删除用户档案" />
                    <button className="btn" onClick={() => void runTask(async () => { if (!deleteTargetUser.trim()) return; await client.deleteUser(deleteTargetUser.trim()); notify(`已删除用户档案 ${deleteTargetUser}`); setDeleteTargetUser(''); })}><span>删用户</span></button>
                  </div>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <input className="input-field" value={deleteTargetForum} onChange={(e) => setDeleteTargetForum(e.target.value)} placeholder="输入贴吧名删除贴吧归档" />
                    <button className="btn" onClick={() => void runTask(async () => { if (!deleteTargetForum.trim()) return; await client.deleteForum(deleteTargetForum.trim()); notify(`已删除贴吧归档 ${deleteTargetForum}`); setDeleteTargetForum(''); })}><span>删贴吧</span></button>
                  </div>
                </div>
              </div>
              <div className="card">
                <h3 style={{ margin: '0 0 8px', fontSize: 16 }}>只读 SQL 控制台（SELECT / WITH / 白名单 PRAGMA）</h3>
                <textarea className="input-field" rows={3} value={sqlText} onChange={(e) => setSqlText(e.target.value)} style={{ fontFamily: 'monospace', marginBottom: 10 }} />
                <button className="btn btn-primary" onClick={() => void runTask(async () => { const res = await client.runSql({ sql: sqlText, limit: 500 }); setSqlRows(res.rows); notify(`查询返回 ${res.count} 行`); })}><span>执行只读 SQL</span></button>
                {sqlRows.length > 0 && (
                  <div style={{ overflowX: 'auto', marginTop: 12 }}>
                    <table className="data-table">
                      <thead><tr>{Object.keys(sqlRows[0]).map((k) => <th key={k}>{k}</th>)}</tr></thead>
                      <tbody>{sqlRows.map((row, i) => <tr key={i}>{Object.keys(sqlRows[0]).map((k) => <td key={k}>{String(row[k] ?? '')}</td>)}</tr>)}</tbody>
                    </table>
                  </div>
                )}
              </div>
            </div>
          )}
        </main>
      </div>

      {showSettings && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(10,16,24,0.45)', backdropFilter: 'blur(6px)', display: 'grid', placeItems: 'center', zIndex: 50 }}>
          <div className="card" style={{ width: 'min(460px, 92vw)' }}>
            <h3 style={{ margin: '0 0 12px', fontSize: 18 }}>前后端连接设置</h3>
            <label style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 12, fontSize: 13 }}>
              <input type="checkbox" checked={demoMode} onChange={(e) => setDemoMode(e.target.checked)} />
              <span>启用离线演示数据模式（关闭后直连 FastAPI 后端）</span>
            </label>
            <div style={{ marginBottom: 10 }}><label style={{ fontSize: 12 }}>API Base URL（留空则走 Vite / Nginx 同源代理）</label><input className="input-field" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="例如 http://127.0.0.1:8000" /></div>
            <div style={{ marginBottom: 16 }}><label style={{ fontSize: 12 }}>Bearer Token（若后端配置了 TIEBA_ANALYTICS_API_TOKEN）</label><input className="input-field" type="password" value={token} onChange={(e) => setToken(e.target.value)} placeholder="留空表示无鉴权" /></div>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button className="btn" onClick={() => setShowSettings(false)}><span>关闭</span></button>
              <button className="btn btn-primary" onClick={() => { setShowSettings(false); notify(demoMode ? '已切换至演示数据模式' : '已应用后端连接配置'); }}><span>保存并应用</span></button>
            </div>
          </div>
        </div>
      )}
    </>
  );
};
