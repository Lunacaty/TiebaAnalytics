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

/** 无数据时的占位提示，避免整个内容区空白让人以为界面坏了。 */
const EmptyState: React.FC<{ text: string }> = ({ text }) => (
  <div className="card" style={{ padding: 24, textAlign: 'center' }}>
    <p className="t-grad-muted" style={{ margin: 0, fontSize: 13.5, lineHeight: 1.8 }}>{text}</p>
  </div>
);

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
  const [forumPages, setForumPages] = useState(500);
  const [levelOut, setLevelOut] = useState(4);
  const [levelValid, setLevelValid] = useState(4);
  const [drillSub, setDrillSub] = useState('图拉丁');
  // 对比输入的是吧名而非快照 ID：快照是内部概念，用户只需要知道自己要比较哪两个吧
  const [cmpA, setCmpA] = useState('显卡');
  const [cmpB, setCmpB] = useState('图拉丁');
  const [cmpMaxAge, setCmpMaxAge] = useState(15);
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
  // 用户发言时间线：主题帖 + 回复 + 楼中楼合并，按时间倒序，分页
  const [userActivity, setUserActivity] = useState<Array<Record<string, unknown>>>([]);
  const [userActivityTotal, setUserActivityTotal] = useState(0);
  const [userActivityKind, setUserActivityKind] = useState<'all' | 'thread' | 'reply' | 'comment'>('all');
  const [userActivityPage, setUserActivityPage] = useState(0);
  const [activityPageSize] = useState(20);
  // 发言时间线的筛选与跳页
  const [activityForum, setActivityForum] = useState('');
  const [activityKeyword, setActivityKeyword] = useState('');
  const [activityForums, setActivityForums] = useState<string[]>([]);
  const [activityPageInput, setActivityPageInput] = useState('1');
  // 从归档中挑选目标（用户画像 / 单吧成分的复用入口）
  const [archivedUsers, setArchivedUsers] = useState<Array<Record<string, unknown>>>([]);
  const [archivedSnapshots, setArchivedSnapshots] = useState<Array<Record<string, unknown>>>([]);
  const [showArchivePicker, setShowArchivePicker] = useState<'user' | 'forum' | null>(null);
  // LLM 配置：配有密钥时画像/综述在应用内直接生成，否则可导出简报给外部 AI
  const [llmProvider, setLlmProvider] = useState('openai_compatible');
  const [llmBaseUrl, setLlmBaseUrl] = useState('');
  const [llmModel, setLlmModel] = useState('');
  const [llmApiKey, setLlmApiKey] = useState('');
  const [llmConfigured, setLlmConfigured] = useState(false);
  const [llmKeyConfigured, setLlmKeyConfigured] = useState(false);
  const [showPrompt, setShowPrompt] = useState(false);
  const [promptText, setPromptText] = useState('');
  // 贴吧凭证：匿名状态下关注吧/用户画像接口会被拒，需要 BDUSS
  const [bduss, setBduss] = useState('');
  const [stoken, setStoken] = useState('');
  const [proxyUrl, setProxyUrl] = useState('');
  // 贴吧是国内站点：默认直连，不走代理
  const [proxyBypass, setProxyBypass] = useState(true);
  const [credStatus, setCredStatus] = useState<{ bduss: boolean; stoken: boolean; proxy: string; proxy_bypass?: boolean }>({ bduss: false, stoken: false, proxy: '' });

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

  // 启动时只读已有的归档数据，绝不触发真实采集——那会在打开界面时
  // 就对贴吧发请求。每个请求独立容错，单个失败不影响其它面板。
  useEffect(() => {
    void runTask(async () => {
      const settle = async <T,>(p: Promise<T>): Promise<T | null> => {
        try { return await p; } catch { return null; }
      };
      const [st, snaps, rList, cList, forums] = await Promise.all([
        settle(client.archiveStats()),
        settle(client.listSnapshots(30, 0)),
        settle(client.listRuns()),
        settle(client.listCache()),
        settle(client.archiveForums('')),
      ]);
      const llm = await settle(client.getLlmSettings());
      if (llm) {
        setLlmProvider(llm.provider || 'openai_compatible');
        setLlmBaseUrl(llm.base_url || '');
        setLlmModel(llm.model || '');
        setLlmConfigured(Boolean(llm.is_configured));
        setLlmKeyConfigured(Boolean(llm.api_key_configured));
      }
      const cred = await settle(client.getCredentials());
      if (cred) {
        setCredStatus({ bduss: cred.bduss_configured, stoken: cred.stoken_configured, proxy: cred.proxy ?? '', proxy_bypass: cred.proxy_bypass });
        setProxyUrl(cred.proxy ?? '');
        setProxyBypass(cred.proxy_bypass !== false);
      }
      if (st) setStats(st);
      if (snaps) setSnapshots(snaps);
      if (rList) setRuns(rList.items);
      if (cList) setCacheItems(cList.items);
      if (forums) setArchiveRows(forums.items);
    });
  }, [client]);

  // 归档总览的数据在每次切入该页时重新拉取：否则查询过用户/快照后
  // 回到总览仍是启动时的 0，让人以为没有归档。
  useEffect(() => {
    if (nav !== 'overview') return;
    void runTask(async () => {
      const settleOne = async <T,>(p: Promise<T>): Promise<T | null> => {
        try { return await p; } catch { return null; }
      };
      const [st, snaps, forums] = await Promise.all([
        settleOne(client.archiveStats()),
        settleOne(client.listSnapshots(50, 0)),
        settleOne(client.archiveForums('')),
      ]);
      if (st) setStats(st);
      if (snaps) setSnapshots(snaps);
      if (forums) setArchiveRows(forums.items);
    });
  }, [nav, client]);

  /** 拉取用户发言时间线（主题帖 + 回复 + 楼中楼合并，分页）。 */
  const loadUserActivity = async (
    userKey: string,
    kind: 'all' | 'thread' | 'reply' | 'comment',
    page: number,
    forum = activityForum,
    keyword = activityKeyword,
  ) => {
    const res = await client.userActivity(
      userKey, kind, activityPageSize, page * activityPageSize, forum, keyword,
    );
    setUserActivity(res.items);
    setUserActivityTotal(res.total);
    setUserActivityPage(page);
    setActivityPageInput(String(page + 1));
    if (res.forums_available) setActivityForums(res.forums_available);
  };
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
            <p className="t-grad-muted" style={{ margin: '0 0 8px', fontSize: 11.5 }}>全部 {ACTIVE_THEMES.length} 套满幅 SVG 主题</p>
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

          {nav === 'overview' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
              {!stats && <EmptyState text="还没有归档数据。先到「单吧成分」发起一次采集，或到「归档检索」查看现有数据。" />}
              {stats && <div className="grid-4">
                {[['已归档用户', stats.users.toLocaleString()], ['成分快照数', stats.forum_snapshots.toLocaleString()], ['覆盖贴吧数', stats.distinct_forums.toLocaleString()], ['活动事件数', stats.activity_events.toLocaleString()]].map(([label, value]) => (
                  <div className="card" key={label}>
                    <p className="t-grad-muted" style={{ margin: 0, fontSize: 14, fontWeight: 500 }}>{label}</p>
                    <h3 className="kpi-value" style={{ margin: '8px 0 0', fontSize: 28, fontFamily: 'var(--font-display)' }}>{value}</h3>
                  </div>
                ))}
              </div>}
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
              </div>
            </div>
          )}

          {nav === 'forum' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
              <div className="card" style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                <div style={{ flex: '1 1 140px' }}><label style={{ fontSize: 12 }}>目标吧名</label><input className="input-field" value={forumName} onChange={(e) => setForumName(e.target.value)} /></div>
                <div style={{ flex: '1 1 150px' }}>
                  <label style={{ fontSize: 12 }}>采样策略</label>
                  <select className="input-field" value={strategy} onChange={(e) => setStrategy(e.target.value as SamplingStrategy)}>
                    <option value="active_threads">active_threads（最新主题帖，按发帖时间）</option><option value="member_list">member_list（会员列表）</option><option value="rank_list">rank_list（等级排行）</option>
                  </select>
                </div>
                <div style={{ width: 82 }}><label style={{ fontSize: 12 }}>页数</label><input className="input-field" type="number" value={forumPages} onChange={(e) => setForumPages(Number(e.target.value))} /></div>
                <div style={{ width: 82 }}><label style={{ fontSize: 12 }}>准出级</label><input className="input-field" type="number" value={levelOut} onChange={(e) => setLevelOut(Number(e.target.value))} /></div>
                <div style={{ width: 82 }}><label style={{ fontSize: 12 }}>准入级</label><input className="input-field" type="number" value={levelValid} onChange={(e) => setLevelValid(Number(e.target.value))} /></div>
                <button className="btn btn-primary" onClick={() => void runTask(async () => {
                  const res = await client.collectForum({ forum_name: forumName, strategy, pages: forumPages, level_to_out: levelOut, level_to_valid: levelValid, max_members: 7000, with_ai: true, refresh: false, restart: false, max_age_hours: 168 });
                  setForumData(res); notify(`已完成「${forumName}」采集分析`);
                })}><span>开始采集分析</span></button>
                <button className="btn" onClick={() => void runTask(async () => {
                  const res = await client.archiveSnapshots('', '', 100);
                  setArchivedSnapshots(res.items as unknown as Array<Record<string, unknown>>);
                  setShowArchivePicker('forum');
                })}><span>从归档选快照</span></button>
                <div style={{ display: 'flex', gap: 6 }}>
                  <button className="btn" onClick={() => void handleExport('json')}><span>JSON</span></button>
                  <button className="btn" onClick={() => void handleExport('csv')}><span>CSV</span></button>
                  <button className="btn" onClick={() => void handleExport('gexf')}><span>GEXF</span></button>
                </div>
              </div>
              {!forumData && <EmptyState text="还没有成分数据。填写上方参数后点「开始采集分析」；从「归档总览」的快照列表也能点开已有分析。" />}
              {forumData && <>
              <div className="grid-4">
                {[['有效样本', forumData.report.summary.valid_user_count], ['Shannon 熵 (bits)', forumData.report.summary.shannon_entropy_bits.toFixed(2)], ['Pielou 均匀度', forumData.report.summary.pielou_evenness.toFixed(3)], ['HHI 集中度', forumData.report.summary.hhi_concentration.toFixed(4)]].map(([k, v]) => (
                  <div className="card" key={String(k)}><p className="t-grad-muted" style={{ margin: 0, fontSize: 14, fontWeight: 500 }}>{k}</p><h3 className="kpi-value" style={{ margin: '6px 0 0', fontSize: 24 }}>{v}</h3></div>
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
              </>}
            </div>
          )}

          {nav === 'compare' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
              <div className="card" style={{ display: 'flex', gap: 10, alignItems: 'flex-end', flexWrap: 'wrap' }}>
                <div style={{ flex: 1 }}><label style={{ fontSize: 12 }}>吧 A</label><input className="input-field" value={cmpA} onChange={(e) => setCmpA(e.target.value)} placeholder="例如 显卡" /></div>
                <div style={{ flex: 1 }}><label style={{ fontSize: 12 }}>吧 B</label><input className="input-field" value={cmpB} onChange={(e) => setCmpB(e.target.value)} placeholder="例如 图拉丁" /></div>
                <div style={{ width: 150 }}><label style={{ fontSize: 12 }}>快照有效期（天）</label><input className="input-field" type="number" min={0} value={cmpMaxAge} onChange={(e) => setCmpMaxAge(Number(e.target.value))} /></div>
                <button className="btn btn-primary" onClick={() => void runTask(async () => {
                  setCompareData(await client.compareForums(cmpA, cmpB, cmpMaxAge));
                  notify(`${cmpA} vs ${cmpB} 对比完成（快照超过 ${cmpMaxAge} 天会自动重采）`);
                })}><span>执行对比检验</span></button>
              </div>
              {!compareData && <EmptyState text="输入两个吧名即可对比。已有快照且在有效期内直接复用；过期或从未采集会自动去贴吧采集。" />}
              {compareData && <>
              <div className="card">
                <h3 style={{ margin: '0 0 8px', fontSize: 16 }}>{compareData.forum_a} vs {compareData.forum_b} · 余弦 {compareData.cosine_similarity} · JSD {compareData.jensen_shannon_divergence}</h3>
                <CompareButterflyChart items={compareData.items} palette={activeTheme.chartPalette} />
              </div>
              </>}
            </div>
          )}

          {nav === 'family' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
              <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                <p className="t-grad-muted" style={{ margin: 0, fontSize: 12.5, lineHeight: 1.7 }}>
                  填入吧名即可，无需事先采集：没有归档过的吧会自动去贴吧采集；已有归档且未过期的直接复用。
                </p>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 10 }}>
                <div><label style={{ fontSize: 12 }}>中心吧</label><input className="input-field" value={famCenter} onChange={(e) => setFamCenter(e.target.value)} placeholder="例如 显卡" /></div>
                <div><label style={{ fontSize: 12 }}>成员吧（逗号分隔）</label><input className="input-field" value={famForums} onChange={(e) => setFamForums(e.target.value)} placeholder="例如 图拉丁,装机,笔记本" /></div>
                <div><label style={{ fontSize: 12 }}>自定义坐标轴</label><input className="input-field" value={famAxes} onChange={(e) => setFamAxes(e.target.value)} placeholder="留空则不投影" /></div>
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
                      discover: 0, match: '', pages: 500, sample_per_forum: 12000, level_valid: 1,
                      distance_metric: famMetric, weight: famWeight, embedding_method: famEmbed,
                      cluster_threshold: 0.25, manual_center: '', axes: famAxes.split(',').map((s) => s.trim()).filter(Boolean),
                      dims: 0, min_share: 0.02, min_count: 0, centrifugality_k: 3.0, exclude_stopwords: famStopwords, extra_stopwords: [], refresh: false, restart: false, max_age_hours: 168, max_samples_per_forum: 0,
                    });
                    setFamilyData(res); notify('家族亲和与降维分析完成');
                  })}><span>分析家族图谱</span></button>
                </div>
                </div>
              </div>
              {!familyData && <EmptyState text="还没有家族分析结果。填写中心吧与成员吧后点「分析家族图谱」。" />}
              {familyData && <>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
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
              </>}
            </div>
          )}

          {nav === 'history' && (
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
              {!historyData && <EmptyState text="还没有成分历史。选择时序模式并填写目标吧后点「生成时序演化」。" />}
              {historyData && <>
              <div className="card"><h3 style={{ margin: '0 0 6px', fontSize: 16 }}>{historyData.forum_name} · 成分演化曲线</h3><p className="t-grad-muted" style={{ margin: '0 0 12px', fontSize: 12.5 }}>{historyData.note}</p><HistoryTimelineChart report={historyData} palette={activeTheme.chartPalette} /></div>
              </>}
            </div>
          )}

          {nav === 'user' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
              <div className="card" style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end' }}>
                <div style={{ flex: '2 1 220px' }}><label style={{ fontSize: 12 }}>用户标识（用户名 / user_id / portrait）</label><input className="input-field" value={userIdent} onChange={(e) => setUserIdent(e.target.value)} placeholder="例如 108492731 或 tb.1.xxx 或 用户名" /></div>
                <div style={{ width: 100 }}>
                  <label style={{ fontSize: 12 }}>
                    主帖页
                  </label>
                  <input className="input-field" type="number" min={1} max={200} value={userThreadPages} onChange={(e) => setUserThreadPages(Number(e.target.value))} />
                </div>
                <div style={{ width: 100 }}>
                  <label style={{ fontSize: 12 }}>
                    回复页
                  </label>
                  <input className="input-field" type="number" min={1} max={200} value={userPostPages} onChange={(e) => setUserPostPages(Number(e.target.value))} />
                </div>
                <div style={{ width: 100 }}>
                  <label style={{ fontSize: 12 }}>
                    关注页
                  </label>
                  <input className="input-field" type="number" min={1} max={200} value={userFollowPages} onChange={(e) => setUserFollowPages(Number(e.target.value))} />
                </div>
                <button className="btn" onClick={() => void runTask(async () => {
                  const res = await client.collectUser({ identifier: userIdent, thread_pages: 200, post_pages: 200, follow_forum_pages: 200, with_ai: false, refresh: true, restart: false, max_age_hours: 0 });
                  setUserData(res);
                  await loadUserActivity(res.user_key, userActivityKind, 0);
                  notify('已尝试抓取全部关注 / 主帖 / 回复');
                })}><span>爬取全部</span></button>
                <button className="btn btn-primary" onClick={() => void runTask(async () => {
                  const res = await client.collectUser({ identifier: userIdent, thread_pages: userThreadPages, post_pages: userPostPages, follow_forum_pages: userFollowPages, with_ai: true, refresh: false, restart: false, max_age_hours: 168 });
                  setUserData(res);
                  await loadUserActivity(res.user_key, userActivityKind, 0);
                  notify(`已完成用户「${userIdent}」成分采集与画像`);
                })}><span>发起用户成分查询</span></button>
                <button className="btn" onClick={() => void runTask(async () => {
                  const res = await client.archiveUsers({ keyword: '', limit: 100 });
                  setArchivedUsers(res.items as Array<Record<string, unknown>>);
                  setShowArchivePicker('user');
                })}><span>从归档选用户</span></button>
              </div>
              {!userData && <EmptyState text="还没有用户画像。填写用户标识后点「发起用户成分查询」。" />}
              {userData && <>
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
              {/* 关注贴吧列表 + 活跃发帖吧 */}
              <div className="grid-2">
                <div className="card">
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
                    <h3 style={{ margin: 0, fontSize: 16 }}>
                      关注贴吧（共 {userData.report.forum_interests.followed_forum_count} 个，按经验排序）
                    </h3>
                  </div>
                  {userData.report.forum_interests.top_followed_forums.length === 0
                    ? <p className="t-grad-muted" style={{ margin: 0, fontSize: 13 }}>没有采集到关注贴吧（该用户可能隐藏了关注列表）。</p>
                    : (
                    <div style={{ maxHeight: 320, overflowY: 'auto' }}>
                      <table className="data-table">
                        <thead><tr><th>#</th><th>贴吧</th><th>等级</th><th>经验</th></tr></thead>
                        <tbody>{userData.report.forum_interests.top_followed_forums.map((f, i) => (
                          <tr key={f.fname + i}>
                            <td className="t-grad-muted">{i + 1}</td>
                            <td>{f.fname}</td>
                            <td>Lv.{f.level}</td>
                            <td>{f.exp}</td>
                          </tr>
                        ))}</tbody>
                      </table>
                    </div>
                  )}
                </div>
                <div className="card">
                  <h3 style={{ margin: '0 0 10px', fontSize: 16 }}>活跃发帖吧</h3>
                  {userData.report.forum_interests.active_posting_forums.length === 0
                    ? <p className="t-grad-muted" style={{ margin: 0, fontSize: 13 }}>已采集的帖子中没有可统计的吧。</p>
                    : (
                    <table className="data-table">
                      <thead><tr><th>贴吧</th><th>发帖/回复数</th></tr></thead>
                      <tbody>{userData.report.forum_interests.active_posting_forums.map((f, i) => (
                        <tr key={f.fname + i}><td>{f.fname}</td><td>{f.count}</td></tr>
                      ))}</tbody>
                    </table>
                  )}
                  <p className="t-grad-muted" style={{ margin: '10px 0 0', fontSize: 11.5, lineHeight: 1.7 }}>
                    兴趣熵 {userData.report.forum_interests.forum_interest_entropy.toFixed(2)} ·
                    均匀度 {userData.report.forum_interests.forum_interest_evenness.toFixed(3)} ·
                    经验 Gini {userData.report.forum_interests.forum_exp_gini.toFixed(3)} ·
                    HHI {userData.report.forum_interests.forum_exp_hhi.toFixed(4)}
                  </p>
                </div>
              </div>
              </>}

              {/* AI 分析入口：配置了 LLM 就直接分析，否则导出提示词交给外部 AI */}
              {userData && (
              <div className="card">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <h3 style={{ margin: 0, fontSize: 16 }}>AI 深度分析</h3>
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                    <button className="btn" onClick={() => void runTask(async () => {
                      const md = await client.userPromptMarkdown(userData.user_key);
                      setPromptText(md); setShowPrompt(true);
                    })}><span>生成提示词文档</span></button>
                    <button className="btn" onClick={() => void runTask(async () => {
                      const md = await client.userPromptMarkdown(userData.user_key);
                      const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' });
                      const url = URL.createObjectURL(blob);
                      const a = document.createElement('a');
                      a.href = url; a.download = `user-prompt-${userData.user_key}.md`; a.click();
                      URL.revokeObjectURL(url);
                      notify('提示词文档已导出');
                    })}><span>导出 .md</span></button>
                  </div>
                </div>
                <p className="t-grad-muted" style={{ margin: '10px 0 0', fontSize: 12.5, lineHeight: 1.7 }}>
                  未配置 LLM 时，可导出包含完整提示词与抽样数据的 Markdown，直接粘给任意对话式 AI 分析。
                  当前结果模式：{String((userData.ai_analysis as Record<string, unknown> | null)?._meta ? ((userData.ai_analysis as Record<string, unknown>)._meta as Record<string, unknown>).mode : '未知')}
                </p>
                {showPrompt && (
                  <div style={{ marginTop: 12 }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                      <span className="t-grad-muted" style={{ fontSize: 12 }}>提示词预览（可全选复制）</span>
                      <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => { void navigator.clipboard.writeText(promptText); notify('已复制到剪贴板'); }}><span>复制</span></button>
                    </div>
                    <textarea className="input-field" readOnly value={promptText} rows={12} style={{ fontFamily: 'monospace', fontSize: 12 }} />
                  </div>
                )}
              </div>
              )}

              {/* 发言时间线：主题帖 + 回复 + 楼中楼合并，按时间倒序，分页 */}
              {userData && (
              <div className="card">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginBottom: 10 }}>
                  <h3 style={{ margin: 0, fontSize: 16 }}>
                    用户发言（主题帖 + 回复 + 楼中楼合并，按时间倒序）· 共 {userActivityTotal} 条
                  </h3>
                  <div style={{ display: 'flex', gap: 6 }}>
                    {(['all', 'thread', 'reply', 'comment'] as const).map((k) => (
                      <button key={k} className={"btn " + (userActivityKind === k ? 'btn-primary' : '')}
                        style={{ padding: '4px 10px', fontSize: 12 }}
                        onClick={() => void runTask(async () => {
                          setUserActivityKind(k);
                          await loadUserActivity(userData.user_key, k, 0);
                        })}>
                        <span>{k === 'all' ? '全部' : k === 'thread' ? '主题帖' : k === 'reply' ? '回复' : '楼中楼'}</span>
                      </button>
                    ))}
                  </div>
                </div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }}>
                  <select className="input-field" style={{ width: 160 }} value={activityForum}
                    onChange={(e) => {
                      const v = e.target.value;
                      setActivityForum(v);
                      if (userData) void runTask(async () => { await loadUserActivity(userData.user_key, userActivityKind, 0, v, activityKeyword); });
                    }}>
                    <option value="">全部贴吧</option>
                    {activityForums.map((f) => <option key={f} value={f}>{f}</option>)}
                  </select>
                  <input className="input-field" style={{ flex: '1 1 200px' }}
                    value={activityKeyword}
                    onChange={(e) => setActivityKeyword(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' && userData) void runTask(async () => { await loadUserActivity(userData.user_key, userActivityKind, 0, activityForum, activityKeyword); });
                    }}
                    placeholder="搜索标题或正文，回车执行" />
                  <button className="btn" onClick={() => userData && void runTask(async () => {
                    await loadUserActivity(userData.user_key, userActivityKind, 0, activityForum, activityKeyword);
                  })}><span>搜索</span></button>
                  <button className="btn" onClick={() => {
                    setActivityForum(''); setActivityKeyword('');
                    if (userData) void runTask(async () => { await loadUserActivity(userData.user_key, userActivityKind, 0, '', ''); });
                  }}><span>重置</span></button>
                </div>
                {userActivity.length === 0 && <p className="t-grad-muted" style={{ margin: 0, fontSize: 13 }}>该用户在当前筛选下没有已归档的发言。</p>}
                {userActivity.length > 0 && (
                <div style={{ overflowX: 'auto' }}>
                  <table className="data-table">
                    <thead><tr><th>时间</th><th>吧</th><th>类型</th><th>标题 / 所在主题帖</th><th>内容</th></tr></thead>
                    <tbody>{userActivity.map((p, i) => {
                      const ts = Number(p.create_time ?? 0);
                      const when = ts > 0 ? new Date(ts * 1000).toLocaleString('zh-CN') : '—';
                      const kind = String(p.kind ?? '');
                      const label = kind === 'thread' ? '主题帖' : kind === 'comment' ? '楼中楼' : '回复';
                      const cls = kind === 'thread' ? 't-grad-accent' : 't-grad-muted';
                      return (
                        <tr key={String(p.kind) + '-' + String(p.pid ?? i) + '-' + i}>
                          <td style={{ whiteSpace: 'nowrap' }}>{when}</td>
                          <td>{String(p.fname ?? '')}</td>
                          <td><span className={cls}>{label}</span></td>
                          <td>{String(p.title ?? p.thread_title ?? '')}</td>
                          <td>{String(p.snippet ?? p.text ?? '')}</td>
                        </tr>
                      );
                    })}</tbody>
                  </table>
                </div>
                )}
                {userActivityTotal > activityPageSize && (
                  <div style={{ display: 'flex', justifyContent: 'flex-end', alignItems: 'center', gap: 8, marginTop: 10 }}>
                    <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }}
                      disabled={userActivityPage === 0}
                      onClick={() => void runTask(async () => { await loadUserActivity(userData.user_key, userActivityKind, userActivityPage - 1); })}>
                      <span>上一页</span>
                    </button>
                    <span className="t-grad-muted" style={{ fontSize: 12 }}>第</span>
                    <input className="input-field" style={{ width: 64, padding: '4px 8px', fontSize: 12, textAlign: 'center' }}
                      value={activityPageInput}
                      onChange={(e) => setActivityPageInput(e.target.value.replace(/[^0-9]/g, ''))}
                      onKeyDown={(e) => {
                        if (e.key !== 'Enter') return;
                        const total = Math.max(1, Math.ceil(userActivityTotal / activityPageSize));
                        const n = Math.min(total, Math.max(1, parseInt(activityPageInput || '1', 10) || 1));
                        setActivityPageInput(String(n));
                        void runTask(async () => { await loadUserActivity(userData.user_key, userActivityKind, n - 1); });
                      }} />
                    <span className="t-grad-muted" style={{ fontSize: 12 }}>
                      / {Math.max(1, Math.ceil(userActivityTotal / activityPageSize))} 页（回车跳转）
                    </span>
                    <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }}
                      disabled={(userActivityPage + 1) * activityPageSize >= userActivityTotal}
                      onClick={() => void runTask(async () => { await loadUserActivity(userData.user_key, userActivityKind, userActivityPage + 1); })}>
                      <span>下一页</span>
                    </button>
                  </div>
                )}
              </div>
              )}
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

      {showArchivePicker && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(10,16,24,0.45)', backdropFilter: 'blur(6px)', display: 'grid', placeItems: 'center', zIndex: 60 }}>
          <div className="card scroll-host" style={{ width: 'min(720px, 94vw)', maxHeight: '84vh', overflowY: 'auto' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
              <h3 style={{ margin: 0, fontSize: 18 }}>
                {showArchivePicker === 'user' ? '从归档选择用户' : '从归档选择成分快照'}
              </h3>
              <span className="t-grad-muted" style={{ fontSize: 12 }}>
                {showArchivePicker === 'user' ? archivedUsers.length : archivedSnapshots.length} 条
              </span>
            </div>

            {showArchivePicker === 'user' && (
              <>
                {archivedUsers.length === 0 && <p className="t-grad-muted" style={{ fontSize: 13 }}>数据库里还没有用户档案。先在「用户画像」发起一次采集。</p>}
                {archivedUsers.length > 0 && (
                <table className="data-table">
                  <thead><tr><th>昵称</th><th>用户名</th><th>IP</th><th>发帖</th><th>操作</th></tr></thead>
                  <tbody>{archivedUsers.map((u, i) => {
                    const key = String(u.user_key ?? '');
                    return (
                      <tr key={key + i}>
                        <td>{String(u.nick_name ?? '')}</td>
                        <td className="t-grad-muted">{String(u.user_name ?? '')}</td>
                        <td>{String(u.ip_location ?? '')}</td>
                        <td>{String(u.post_num ?? '')}</td>
                        <td><button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => void runTask(async () => {
                          setShowArchivePicker(null);
                          setUserIdent(key);
                          const res = await client.collectUser({ identifier: key, thread_pages: 1, post_pages: 1, follow_forum_pages: 1, with_ai: true, refresh: false, restart: false, max_age_hours: 87600 });
                          setUserData(res);
                          await loadUserActivity(res.user_key, userActivityKind, 0);
                          notify('已加载归档用户：' + key);
                        })}><span>查看画像</span></button></td>
                      </tr>
                    );
                  })}</tbody>
                </table>
                )}
              </>
            )}

            {showArchivePicker === 'forum' && (
              <>
                {archivedSnapshots.length === 0 && <p className="t-grad-muted" style={{ fontSize: 13 }}>数据库里还没有成分快照。先在「单吧成分」发起一次采集。</p>}
                {archivedSnapshots.length > 0 && (
                <table className="data-table">
                  <thead><tr><th>贴吧</th><th>策略</th><th>有效用户</th><th>创建时间</th><th>操作</th></tr></thead>
                  <tbody>{archivedSnapshots.map((s, i) => {
                    const sid = String(s.snapshot_id ?? '');
                    return (
                      <tr key={sid + i}>
                        <td>{String(s.forum_name ?? '')}</td>
                        <td className="t-grad-muted">{String(s.sampling_strategy ?? '')}</td>
                        <td>{String(s.valid_users ?? '')}</td>
                        <td style={{ whiteSpace: 'nowrap' }}>{String(s.created_at ?? '').slice(0, 19)}</td>
                        <td><button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => void runTask(async () => {
                          setShowArchivePicker(null);
                          setForumData(await client.getSnapshot(sid, true));
                          notify('已加载归档快照：' + sid);
                        })}><span>查看成分</span></button></td>
                      </tr>
                    );
                  })}</tbody>
                </table>
                )}
              </>
            )}

            <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 14 }}>
              <button className="btn" onClick={() => setShowArchivePicker(null)}><span>关闭</span></button>
            </div>
          </div>
        </div>
      )}
      {showSettings && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(10,16,24,0.45)', backdropFilter: 'blur(6px)', display: 'grid', placeItems: 'center', zIndex: 50 }}>
          <div className="card scroll-host" style={{ width: 'min(480px, 94vw)', maxHeight: '86vh', overflowY: 'auto' }}>
            <h3 style={{ margin: '0 0 12px', fontSize: 18 }}>连接与凭证设置</h3>
            <label style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 12, fontSize: 13 }}>
              <input type="checkbox" checked={demoMode} onChange={(e) => setDemoMode(e.target.checked)} />
              <span>启用离线演示数据模式（关闭后直连后端）</span>
            </label>
            <div style={{ marginBottom: 10 }}><label style={{ fontSize: 12 }}>API Base URL（桌面版留空即可）</label><input className="input-field" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="例如 http://127.0.0.1:8000" /></div>
            <div style={{ marginBottom: 16 }}><label style={{ fontSize: 12 }}>Bearer Token（若后端配置了 TIEBA_ANALYTICS_API_TOKEN）</label><input className="input-field" type="password" value={token} onChange={(e) => setToken(e.target.value)} placeholder="留空表示无鉴权" /></div>

            <hr style={{ border: 'none', borderTop: '1px solid var(--border-subtle)', margin: '16px 0' }} />
            <h4 style={{ margin: '0 0 8px', fontSize: 14 }}>贴吧凭证</h4>
            <p className="t-grad-muted" style={{ margin: '0 0 10px', fontSize: 12, lineHeight: 1.7 }}>
              不填也能采集公开吧的成员列表，但<b>关注吧、用户画像</b>等接口在匿名状态下会被贴吧拒绝。
              填入 BDUSS 后成功率大幅提升。获取方式：浏览器登录贴吧 → F12 → Application → Cookies → 复制 BDUSS 的值。
            </p>
            <div style={{ marginBottom: 10 }}>
              <label style={{ fontSize: 12 }}>
                BDUSS {credStatus.bduss ? <span className="t-grad-accent">（已配置）</span> : <span className="t-grad-muted">（未配置）</span>}
              </label>
              <input className="input-field" type="password" value={bduss} onChange={(e) => setBduss(e.target.value)} placeholder="粘贴 BDUSS，留空则不修改" />
            </div>
            <div style={{ marginBottom: 16 }}>
              <label style={{ fontSize: 12 }}>
                STOKEN {credStatus.stoken ? <span className="t-grad-accent">（已配置）</span> : <span className="t-grad-muted">（可选）</span>}
              </label>
              <input className="input-field" type="password" value={stoken} onChange={(e) => setStoken(e.target.value)} placeholder="粘贴 STOKEN（成员列表需要），留空则不修改" />
            </div>
            <div style={{ marginBottom: 16 }}>
              <label style={{ fontSize: 12 }}>
                网络代理 {credStatus.proxy ? <span className="t-grad-accent">（{credStatus.proxy}）</span> : <span className="t-grad-muted">（未配置）</span>}
              </label>
              <label style={{ display: 'flex', alignItems: 'center', gap: 8, margin: '6px 0', fontSize: 12.5, cursor: 'pointer' }}>
                <input type="checkbox" checked={proxyBypass} onChange={(e) => setProxyBypass(e.target.checked)} />
                <span>直连贴吧（推荐，国内站点不走代理更快）</span>
              </label>
              <input className="input-field" value={proxyUrl} onChange={(e) => setProxyUrl(e.target.value)} placeholder="例如 http://127.0.0.1:7897，留空则不修改" disabled={proxyBypass} />
              <p className="t-grad-muted" style={{ margin: '4px 0 0', fontSize: 11.5, lineHeight: 1.6 }}>
                若采集时报连接超时，多半是代理把 tiebac.baidu.com 解析成了假 IP。填入本机代理地址可解决。
              </p>
            </div>

            <hr style={{ border: 'none', borderTop: '1px solid var(--border-subtle)', margin: '16px 0' }} />
            <h4 style={{ margin: '0 0 8px', fontSize: 14 }}>
              AI 分析配置 {llmConfigured
                ? <span className="t-grad-accent">（已启用）</span>
                : <span className="t-grad-muted">（未配置，将导出简报给你自己找 AI 分析）</span>}
            </h4>
            <p className="t-grad-muted" style={{ margin: '0 0 10px', fontSize: 12, lineHeight: 1.7 }}>
              配好模型后，用户画像与社区综述会直接在应用内生成；不配置也能用「导出分析简报」把素材交给外部 AI。
            </p>
            <div style={{ marginBottom: 10 }}>
              <label style={{ fontSize: 12 }}>服务商</label>
              <select className="input-field" value={llmProvider} onChange={(e) => setLlmProvider(e.target.value)}>
                <option value="openai_compatible">OpenAI 兼容（OpenAI / DeepSeek / Qwen / Ollama）</option>
                <option value="gemini">Google Gemini</option>
                <option value="ollama">Ollama 本地</option>
                <option value="offline">离线统计（不调用模型）</option>
              </select>
            </div>
            <div style={{ marginBottom: 10 }}>
              <label style={{ fontSize: 12 }}>API 基址（留空按服务商自动选择）</label>
              <input className="input-field" value={llmBaseUrl} onChange={(e) => setLlmBaseUrl(e.target.value)} placeholder="例如 https://api.deepseek.com/v1" />
            </div>
            <div style={{ marginBottom: 10 }}>
              <label style={{ fontSize: 12 }}>模型名</label>
              <input className="input-field" value={llmModel} onChange={(e) => setLlmModel(e.target.value)} placeholder="例如 deepseek-chat / gpt-4o-mini" />
            </div>
            <div style={{ marginBottom: 16 }}>
              <label style={{ fontSize: 12 }}>
                API 密钥 {llmKeyConfigured
                  ? <span className="t-grad-accent">（已配置）</span>
                  : <span className="t-grad-muted">（未配置）</span>}
              </label>
              <input className="input-field" type="password" value={llmApiKey} onChange={(e) => setLlmApiKey(e.target.value)} placeholder="粘贴密钥，留空则不修改" />
            </div>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button className="btn" onClick={() => setShowSettings(false)}><span>关闭</span></button>
              <button className="btn btn-primary" onClick={() => void runTask(async () => {
                if (bduss.trim() || stoken.trim() || proxyUrl.trim() || proxyBypass) {
                  const res = await client.saveCredentials(bduss.trim(), stoken.trim(), proxyUrl.trim(), proxyBypass);
                  setCredStatus({ bduss: res.bduss_configured, stoken: res.stoken_configured, proxy: res.proxy ?? '', proxy_bypass: res.proxy_bypass });
                  setBduss(''); setStoken('');
                }
                const payload: Record<string, unknown> = { provider: llmProvider };
                if (llmBaseUrl.trim()) payload.base_url = llmBaseUrl.trim();
                if (llmModel.trim()) payload.model = llmModel.trim();
                if (llmApiKey.trim()) payload.api_key = llmApiKey.trim();
                const llmRes = await client.saveLlmSettings(payload);
                setLlmConfigured(Boolean(llmRes.is_configured));
                setLlmKeyConfigured(Boolean(llmRes.api_key_configured));
                setLlmApiKey('');
                notify(llmRes.is_configured ? 'AI 分析已启用' : '设置已保存（AI 尚未就绪）');
                setShowSettings(false);
              })}><span>保存并应用</span></button>
            </div>
          </div>
        </div>
      )}
    </>
  );
};
