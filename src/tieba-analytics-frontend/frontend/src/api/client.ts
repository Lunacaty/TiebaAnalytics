import type {
  ActivityHistoryRequest,
  ArchiveStats,
  DrilldownRequest,
  FamilyAnalyzeRequest,
  FamilyReport,
  ForumAnalyzeRequest,
  ForumCollectResponse,
  ForumComparisonReport,
  ForumSnapshotMeta,
  HistoryReport,
  MemberHistoryRequest,
  SearchKind,
  SqlRequest,
  UserAnalyzeRequest,
  UserOrder,
  UserReport,
} from '../types/api';
import { MOCK_DATA } from './mockData';

export interface ClientConfig {
  baseUrl: string;
  token: string;
  demoMode: boolean;
}

export class ApiError extends Error {
  status: number;
  detail: string;
  constructor(status: number, detail: string) {
    super(`HTTP ${status}: ${detail}`);
    this.status = status;
    this.detail = detail;
  }
}

export class TiebaAnalyticsClient {
  private config: ClientConfig;

  constructor(config: ClientConfig) {
    this.config = config;
  }

  updateConfig(partial: Partial<ClientConfig>) {
    this.config = { ...this.config, ...partial };
  }

  getConfig(): ClientConfig {
    return { ...this.config };
  }

  private url(path: string, params?: Record<string, string | number | boolean | undefined>): string {
    const base = this.config.baseUrl.replace(/\/+$/, '');
    const qs = new URLSearchParams();
    if (params) {
      for (const [k, v] of Object.entries(params)) {
        if (v !== undefined && v !== '') qs.set(k, String(v));
      }
    }
    const query = qs.toString();
    return `${base}${path}${query ? `?${query}` : ''}`;
  }

  private headers(json = true): HeadersInit {
    const h: Record<string, string> = {};
    if (json) h['Content-Type'] = 'application/json';
    if (this.config.token.trim()) {
      h['Authorization'] = `Bearer ${this.config.token.trim()}`;
    }
    return h;
  }

  private async request<T>(path: string, init: RequestInit = {}, params?: Record<string, string | number | boolean | undefined>): Promise<T> {
    const res = await fetch(this.url(path, params), {
      ...init,
      headers: {
        ...this.headers(Boolean(init.body)),
        ...(init.headers as Record<string, string> | undefined),
      },
    });
    if (!res.ok) {
      let detail = res.statusText;
      try {
        const body = await res.json();
        detail = typeof body?.detail === 'string' ? body.detail : JSON.stringify(body?.detail ?? body);
      } catch {
        // ignore non-json error body
      }
      throw new ApiError(res.status, detail);
    }
    return res.json() as Promise<T>;
  }

  // ---- Meta ----
  async health(): Promise<{ status: string; version: string }> {
    if (this.config.demoMode) return { status: 'ok (demo)', version: '2.0.0' };
    return this.request('/health');
  }

  async index(): Promise<Record<string, unknown>> {
    if (this.config.demoMode) {
      return { name: 'Tieba Analytics API', version: '2.0.0', auth: 'none', mode: 'demo' };
    }
    return this.request('/');
  }

  // ---- Collect ----
  async collectForum(req: ForumAnalyzeRequest): Promise<ForumCollectResponse> {
    if (this.config.demoMode) {
      return {
        ...MOCK_DATA.forumCollect,
        report: {
          ...MOCK_DATA.forumCollect.report,
          meta: {
            ...MOCK_DATA.forumCollect.report.meta,
            forum_name: req.forum_name || MOCK_DATA.forumCollect.report.meta.forum_name,
            sampling_strategy: req.strategy,
          },
        },
      };
    }
    return this.request('/api/v1/collect/forum', { method: 'POST', body: JSON.stringify(req) });
  }

  async collectUser(req: UserAnalyzeRequest): Promise<{ user_key: string; report: UserReport; ai_analysis: Record<string, unknown> | null }> {
    if (this.config.demoMode) return MOCK_DATA.userCollect;
    return this.request('/api/v1/collect/user', { method: 'POST', body: JSON.stringify(req) });
  }

  async collectFamily(req: FamilyAnalyzeRequest): Promise<FamilyReport> {
    if (this.config.demoMode) return MOCK_DATA.familyReport;
    return this.request('/api/v1/collect/family', { method: 'POST', body: JSON.stringify(req) });
  }

  async collectMemberHistory(req: MemberHistoryRequest): Promise<{ truncated: boolean; total_pages: number; total_members_listed: number; report: HistoryReport }> {
    if (this.config.demoMode) return MOCK_DATA.memberHistory;
    return this.request('/api/v1/collect/history/member-order', { method: 'POST', body: JSON.stringify(req) });
  }

  async collectActivityHistory(req: ActivityHistoryRequest): Promise<{ periods: Array<{ label: string; start_ts: number; end_ts: number }>; truncated: boolean; threads_scanned: number; posts_scanned: number; report: HistoryReport }> {
    if (this.config.demoMode) return MOCK_DATA.activityHistory;
    return this.request('/api/v1/collect/history/activity', { method: 'POST', body: JSON.stringify(req) });
  }

  // ---- Snapshots ----
  async listSnapshots(limit = 50, offset = 0): Promise<ForumSnapshotMeta[]> {
    if (this.config.demoMode) return MOCK_DATA.snapshots;
    return this.request('/api/v1/snapshots', {}, { limit, offset });
  }

  async getSnapshot(snapshotId: string, withAi = true): Promise<ForumCollectResponse> {
    if (this.config.demoMode) return MOCK_DATA.forumCollect;
    return this.request(`/api/v1/snapshots/${encodeURIComponent(snapshotId)}`, {}, { with_ai: withAi });
  }

  async getSnapshotAi(snapshotId: string): Promise<Record<string, unknown>> {
    if (this.config.demoMode) return MOCK_DATA.forumCollect.ai_analysis ?? {};
    return this.request(`/api/v1/snapshots/${encodeURIComponent(snapshotId)}/ai`);
  }

  async drilldownSnapshot(snapshotId: string, req: DrilldownRequest): Promise<{ snapshot_id: string; saved: boolean; report: ForumCollectResponse['report'] }> {
    if (this.config.demoMode) {
      return {
        snapshot_id: `${snapshotId}_drill_${req.sub_forum_name}`,
        saved: req.save,
        report: {
          ...MOCK_DATA.forumCollect.report,
          meta: {
            ...MOCK_DATA.forumCollect.report.meta,
            forum_name: `${MOCK_DATA.forumCollect.report.meta.forum_name} ∩ ${req.sub_forum_name}`,
            parent_snapshot_id: snapshotId,
          },
        },
      };
    }
    return this.request(`/api/v1/snapshots/${encodeURIComponent(snapshotId)}/drilldown`, {
      method: 'POST',
      body: JSON.stringify(req),
    });
  }

  /** 按吧名对比：后端自动取最新快照，过期（默认 15 天）或从未采集则重新采集。 */
  async compareForums(forumA: string, forumB: string, maxAgeDays = 15, pages = 500): Promise<ForumComparisonReport> {
    if (this.config.demoMode) return MOCK_DATA.comparison;
    return this.request('/api/v1/compare/forums', {}, {
      forum_a: forumA, forum_b: forumB, max_age_days: maxAgeDays, pages,
    });
  }

  async compareSnapshots(a: string, b: string): Promise<ForumComparisonReport> {
    if (this.config.demoMode) return MOCK_DATA.comparison;
    return this.request(`/api/v1/snapshots/${encodeURIComponent(a)}/compare/${encodeURIComponent(b)}`);
  }

  async exportSnapshot(snapshotId: string, format: 'json' | 'csv' | 'gexf'): Promise<Blob> {
    if (this.config.demoMode) {
      const payload =
        format === 'json'
          ? JSON.stringify(MOCK_DATA.forumCollect.report, null, 2)
          : format === 'csv'
            ? 'user_key,fname,level,exp\ntb.1.demo01,图拉丁,11,3420\ntb.1.demo02,Steam,9,1280\n'
            : '<?xml version="1.0" encoding="UTF-8"?><gexf version="1.2"><graph mode="static" defaultedgetype="undirected"></graph></gexf>';
      return new Blob([payload], { type: 'text/plain;charset=utf-8' });
    }
    const res = await fetch(this.url(`/api/v1/snapshots/${encodeURIComponent(snapshotId)}/export`, { format }), {
      headers: this.headers(false),
    });
    if (!res.ok) throw new ApiError(res.status, await res.text());
    return res.blob();
  }

  // ---- Archive ----
  async archiveStats(): Promise<ArchiveStats> {
    if (this.config.demoMode) return MOCK_DATA.archiveStats;
    return this.request('/api/v1/archive/stats');
  }

  async archiveForums(keyword = '', limit = 50, offset = 0): Promise<{ total: number; items: Array<Record<string, unknown>> }> {
    if (this.config.demoMode) {
      const items = MOCK_DATA.archiveForums.filter((f) => !keyword || String(f.name).includes(keyword));
      return { total: items.length, items };
    }
    return this.request('/api/v1/archive/forums', {}, { keyword, limit, offset });
  }

  async archiveUsers(params: { keyword?: string; gender?: string; ip?: string; min_post?: number; order?: UserOrder; limit?: number; offset?: number }): Promise<{ total: number; items: Array<Record<string, unknown>> }> {
    if (this.config.demoMode) {
      const items = MOCK_DATA.archiveUsers.filter((u) => {
        if (params.keyword && !`${u.nick_name}${u.user_name}${u.user_key}`.includes(params.keyword)) return false;
        if (params.gender && u.gender !== params.gender) return false;
        if (params.ip && !String(u.ip_location).includes(params.ip)) return false;
        if (params.min_post && Number(u.post_num) < params.min_post) return false;
        return true;
      });
      return { total: items.length, items };
    }
    return this.request('/api/v1/archive/users', {}, params);
  }

  /** 查询凭证配置状态（后端只返回布尔值，不回显内容）。 */
  async getCredentials(): Promise<{ bduss_configured: boolean; stoken_configured: boolean; proxy: string; proxy_bypass?: boolean }> {
    if (this.config.demoMode) return { bduss_configured: false, stoken_configured: false, proxy: '', proxy_bypass: false };
    return this.request('/api/v1/settings/credentials');
  }

  /** 保存贴吧凭证与代理：运行时生效并写入 .env。 */
  async saveCredentials(bduss: string, stoken: string, proxy = '', proxyBypass = false): Promise<{ bduss_configured: boolean; stoken_configured: boolean; proxy?: string; proxy_bypass?: boolean; persisted: boolean }> {
    if (this.config.demoMode) return { bduss_configured: !!bduss, stoken_configured: !!stoken, proxy, proxy_bypass: proxyBypass, persisted: false };
    return this.request('/api/v1/settings/credentials', { method: 'POST', body: JSON.stringify({ bduss, stoken, proxy, proxy_bypass: proxyBypass }) });
  }

  /** 用户发言时间线：主题帖 + 回复 + 楼中楼合并，支持分页。 */
  async userActivity(
    userKey: string,
    kind: 'all' | 'thread' | 'reply' | 'comment' = 'all',
    limit = 20,
    offset = 0,
    forum = '',
    keyword = '',
  ): Promise<{
    user_key: string; kind: string; forum?: string; keyword?: string;
    forums_available?: string[]; total: number; limit: number; offset: number;
    items: Array<Record<string, unknown>>;
  }> {
    if (this.config.demoMode) {
      return { user_key: userKey, kind, forum, keyword, forums_available: [], total: 0, limit, offset, items: [] };
    }
    return this.request(`/api/v1/archive/users/${encodeURIComponent(userKey)}/activity`, {}, {
      kind, limit, offset, forum, keyword,
    });
  }

  /** 查询 LLM 配置（不回显 api_key，只回布尔）。 */
  async getLlmSettings(): Promise<{
    provider: string; base_url: string; model: string;
    temperature: number; timeout: number;
    api_key_configured: boolean; is_configured: boolean;
  }> {
    if (this.config.demoMode) {
      return { provider: 'offline', base_url: '', model: '', temperature: 0.2, timeout: 60, api_key_configured: false, is_configured: false };
    }
    return this.request('/api/v1/settings/llm');
  }

  /** 保存 LLM 配置；api_key 传 __CLEAR__ 表示清除。 */
  async saveLlmSettings(payload: {
    provider?: string; base_url?: string; model?: string;
    api_key?: string; temperature?: number; timeout?: number;
  }): Promise<{ is_configured: boolean; persisted: boolean; api_key_configured: boolean }> {
    if (this.config.demoMode) return { is_configured: false, persisted: false, api_key_configured: false };
    return this.request('/api/v1/settings/llm', { method: 'POST', body: JSON.stringify(payload) });
  }

  async archiveUserDetail(userKey: string): Promise<Record<string, unknown>> {
    if (this.config.demoMode) return MOCK_DATA.userCollect.report as unknown as Record<string, unknown>;
    return this.request(`/api/v1/archive/users/${encodeURIComponent(userKey)}`);
  }

  /** 导出用户画像提示词 Markdown（未配置 LLM 时交给外部 AI 分析）。 */
  async userPromptMarkdown(userKey: string, maxSamples = 60): Promise<string> {
    if (this.config.demoMode) {
      return '# 用户画像分析任务（演示模式）\n\n当前为演示模式，未连接后端。\n';
    }
    const res = await fetch(
      this.url(`/api/v1/archive/users/${encodeURIComponent(userKey)}/prompt`, { max_samples: maxSamples }),
      { headers: this.headers(false) },
    );
    if (!res.ok) throw new ApiError(res.status, await res.text());
    return res.text();
  }

  async archiveSnapshots(forum = '', strategy = '', limit = 50, offset = 0): Promise<{ total: number; items: ForumSnapshotMeta[] }> {
    if (this.config.demoMode) {
      const items = MOCK_DATA.snapshots.filter((s) => (!forum || s.forum_name.includes(forum)) && (!strategy || s.sampling_strategy === strategy));
      return { total: items.length, items };
    }
    return this.request('/api/v1/archive/snapshots', {}, { forum, strategy, limit, offset });
  }

  async archiveSnapshotDetail(snapshotId: string): Promise<Record<string, unknown>> {
    if (this.config.demoMode) return MOCK_DATA.forumCollect.report.meta as unknown as Record<string, unknown>;
    return this.request(`/api/v1/archive/snapshots/${encodeURIComponent(snapshotId)}`);
  }

  async archiveEvents(params: { forum?: string; user_key?: string; start_ts?: number; end_ts?: number; limit?: number; offset?: number }): Promise<{ total: number; items: Array<Record<string, unknown>> }> {
    if (this.config.demoMode) return { total: MOCK_DATA.archiveEvents.length, items: MOCK_DATA.archiveEvents };
    return this.request('/api/v1/archive/events', {}, params);
  }

  async archiveSearch(kind: SearchKind, q: string, limit = 50, offset = 0): Promise<{ kind: SearchKind; total: number; items: Array<Record<string, unknown>> }> {
    if (this.config.demoMode) {
      const items = MOCK_DATA.searchResults[kind].filter((r) => !q || JSON.stringify(r).toLowerCase().includes(q.toLowerCase()));
      return { kind, total: items.length, items };
    }
    return this.request('/api/v1/archive/search', {}, { kind, q, limit, offset });
  }

  // ---- Maintenance ----
  async listRuns(kind = '', includeDone = false, limit = 100): Promise<{ items: Array<Record<string, unknown>> }> {
    if (this.config.demoMode) return { items: MOCK_DATA.runs };
    return this.request('/api/v1/maintenance/runs', {}, { kind, include_done: includeDone, limit });
  }

  async getRun(runKey: string): Promise<Record<string, unknown>> {
    if (this.config.demoMode) return MOCK_DATA.runs[0];
    return this.request(`/api/v1/maintenance/runs/${encodeURIComponent(runKey)}`);
  }

  async clearRun(runKey: string): Promise<{ deleted: string }> {
    if (this.config.demoMode) return { deleted: runKey };
    return this.request(`/api/v1/maintenance/runs/${encodeURIComponent(runKey)}`, { method: 'DELETE' });
  }

  async listCache(kind = '', limit = 100): Promise<{ items: Array<Record<string, unknown>> }> {
    if (this.config.demoMode) return { items: MOCK_DATA.cache };
    return this.request('/api/v1/maintenance/cache', {}, { kind, limit });
  }

  async clearCache(kind = ''): Promise<{ cleared: number }> {
    if (this.config.demoMode) return { cleared: MOCK_DATA.cache.length };
    return this.request('/api/v1/maintenance/cache', { method: 'DELETE' }, { kind });
  }

  async deleteCache(cacheKey: string): Promise<{ deleted: string }> {
    if (this.config.demoMode) return { deleted: cacheKey };
    return this.request(`/api/v1/maintenance/cache/${encodeURIComponent(cacheKey)}`, { method: 'DELETE' });
  }

  async rebuildFts(): Promise<{ rebuilt: boolean }> {
    if (this.config.demoMode) return { rebuilt: true };
    return this.request('/api/v1/maintenance/fts/rebuild', { method: 'POST' });
  }

  async runSql(req: SqlRequest): Promise<{ rows: Array<Record<string, unknown>>; count: number }> {
    if (this.config.demoMode) {
      return {
        rows: MOCK_DATA.snapshots.map((s) => ({
          snapshot_id: s.snapshot_id,
          forum_name: s.forum_name,
          strategy: s.sampling_strategy,
          valid_users: s.valid_users,
          created_at: s.created_at,
        })),
        count: MOCK_DATA.snapshots.length,
      };
    }
    return this.request('/api/v1/maintenance/sql', { method: 'POST', body: JSON.stringify(req) });
  }

  async deleteUser(userKey: string): Promise<{ deleted: string }> {
    if (this.config.demoMode) return { deleted: userKey };
    return this.request(`/api/v1/maintenance/users/${encodeURIComponent(userKey)}`, { method: 'DELETE' });
  }

  async deleteForum(forumName: string): Promise<{ deleted: string; counts: Record<string, number> }> {
    if (this.config.demoMode) return { deleted: forumName, counts: { snapshots: 1, events: 42 } };
    return this.request(`/api/v1/maintenance/forums/${encodeURIComponent(forumName)}`, { method: 'DELETE' });
  }

  async vacuum(): Promise<{ vacuumed: boolean; at: number }> {
    if (this.config.demoMode) return { vacuumed: true, at: Math.floor(Date.now() / 1000) };
    return this.request('/api/v1/maintenance/vacuum', { method: 'POST' });
  }
}
