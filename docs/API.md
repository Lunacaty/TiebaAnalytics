# TiebaScholar REST API

服务启动后：

- **交互式文档（Swagger UI）**：<http://127.0.0.1:8000/docs>
- **ReDoc**：<http://127.0.0.1:8000/redoc>
- **OpenAPI 规范（机器可读）**：<http://127.0.0.1:8000/openapi.json>
- **接口索引**：<http://127.0.0.1:8000/> 返回 JSON（不是网页）

> 本项目**不提供内置网页控制台**。所有能力都是 JSON 接口，用 `/docs` 交互或任意 HTTP 客户端调用。

```bash
tieba-scholar serve --host 127.0.0.1 --port 8000
```

## 鉴权

设置环境变量 `TIEBA_SCHOLAR_API_TOKEN` 后，除 `/`、`/health`、`/docs`、`/openapi.json`、`/redoc` 外的所有接口都需要：

```http
Authorization: Bearer <token>
```

未设置该变量则不鉴权。方案名大小写不敏感（RFC 7235）。

> **安全**：未设置 `TIEBA_SCHOLAR_API_TOKEN` 却绑定非回环地址时，`tieba-scholar serve` 会打印醒目警告——此时所有接口（含 `DELETE /api/v1/maintenance/*` 与只读 SQL）对网络内任何客户端开放。生产部署请务必设置 Token 并只绑定回环地址或置于反向代理之后。

## 能力与 CLI 对应关系

| CLI 命令 | REST 接口 |
|---|---|
| `forum` | `POST /api/v1/collect/forum` |
| `user` | `POST /api/v1/collect/user` |
| `family` | `POST /api/v1/collect/family` |
| `history` | `POST /api/v1/collect/history/member-order` |
| `activity` | `POST /api/v1/collect/history/activity` |
| `drilldown` | `POST /api/v1/snapshots/{snapshot_id}/drilldown` |
| `compare` | `GET /api/v1/snapshots/{a}/compare/{b}` |
| `export` | `GET /api/v1/snapshots/{snapshot_id}/export?format=json\|csv\|gexf` |
| `db stats` | `GET /api/v1/archive/stats` |
| `db forums` | `GET /api/v1/archive/forums` |
| `db users` | `GET /api/v1/archive/users` |
| `db user` | `GET /api/v1/archive/users/{user_key}` |
| `db snapshots` | `GET /api/v1/archive/snapshots` |
| `db snapshot` | `GET /api/v1/archive/snapshots/{snapshot_id}` |
| `db events` | `GET /api/v1/archive/events` |
| `db search` | `GET /api/v1/archive/search` |
| `db runs` | `GET /api/v1/maintenance/runs` |
| `db clear-run` | `DELETE /api/v1/maintenance/runs/{run_key}` |
| `db cache` | `GET` / `DELETE /api/v1/maintenance/cache` |
| `db rebuild-fts` | `POST /api/v1/maintenance/fts/rebuild` |
| `db sql` | `POST /api/v1/maintenance/sql` |
| `db delete-user` | `DELETE /api/v1/maintenance/users/{user_key}` |
| `db delete-forum` | `DELETE /api/v1/maintenance/forums/{forum_name}` |
| `db vacuum` | `POST /api/v1/maintenance/vacuum` |

## 采集类接口

### POST /api/v1/collect/forum

单吧成分采集 + 多维统计 + AI 综述。

```json
{
  "forum_name": "显卡",
  "strategy": "member_list",
  "pages": 10,
  "level_to_out": 4,
  "level_to_valid": 4,
  "max_members": 7000,
  "with_ai": true,
  "refresh": false,
  "restart": false,
  "max_age_hours": 168
}
```

`strategy`：`member_list` | `rank_list` | `active_threads`。
`max_members=0` 表示不限（仍受 12000 硬上限约束）。

响应：

```json
{
  "snapshot_id": "snap_xxxxxxxxxx",
  "report": { "meta": {...}, "summary": {...}, "related_forums": [...], "...": "..." },
  "ai_analysis": { "executive_summary": "...", "_meta": {...} }
}
```

### POST /api/v1/collect/user

用户历史（主题帖 / 回复 / 关注吧 / 社交关系）+ AI 画像。

```json
{
  "identifier": "tb.1.xxxxx",
  "thread_pages": 5,
  "post_pages": 5,
  "follow_forum_pages": 10,
  "with_ai": true,
  "refresh": false,
  "restart": false,
  "max_age_hours": 168
}
```

`identifier` 可为 `user_id`、`portrait` 或用户名。纯数字按 `1..2^63-1` 校验（越界返回 400），用户不存在返回 404，抓取失败返回 502。

### POST /api/v1/collect/family

家族亲和度 / 距离矩阵 / 降维 / 坐标轴投影 / 离心度。

```json
{
  "center_forum": "bangdream",
  "forums": ["mygo", "丰川祥子", "千早爱音"],
  "discover": 0,
  "match": "",
  "pages": 3,
  "sample_per_forum": 7000,
  "level_valid": 4,
  "distance_metric": "hellinger",
  "weight": "tfidf",
  "embedding_method": "ca",
  "cluster_threshold": 0.25,
  "manual_center": "",
  "axes": ["mygo", "丰川祥子"],
  "dims": 0,
  "min_share": 0.02,
  "min_count": 0,
  "centrifugality_k": 3.0
}
```

- `distance_metric`：`hellinger` | `jsd` | `aitchison` | `cosine`
- `weight`：`tfidf` | `count` | `proportion` | `binary`
- `embedding_method`：`ca`（对应分析）| `mds`
- `axes`：**任意多个**坐标轴；`dims=0` 时维度数自动取 `2 × 吧数`
- `forums` 最多 30 个、`discover` 最多 30；成员吧并发采集上限 4；`sample_per_forum` 取值 `0..12000`，`0` 表示不限
- `sample_per_forum` 超过 12000 会因参数校验失败返回 422（取值 `0..12000`，`0` 表示不限；不做静默截断），CLI `--sample` 同样限制在 `0..12000`
- 少于 2 个可用吧返回 400；成员吧全部失败返回 502

### POST /api/v1/collect/history/member-order

按成员加入顺序近似的成分历史（需要 STOKEN 才能看到完整成员列表）。

```json
{
  "forum_name": "bangdream",
  "cohorts": 8,
  "sample_per_cohort": 0,
  "max_pages": 500,
  "follow_forum_pages": 5,
  "level_valid": 1
}
```

`sample_per_cohort=0` 表示自动（总上限 7000 按批均分）。`follow_forum_pages`（默认 5，范围 1..20）控制每个成员关注吧最多抓取页数，与 CLI `history --follow-forum-pages` 对齐。

### POST /api/v1/collect/history/activity

按真实发帖时间的成分历史（精确时序）。

```json
{
  "forum_name": "bangdream",
  "start": "2023-01-01",
  "end": "2024-06-30",
  "segments": 6,
  "max_pages": 200,
  "max_threads": 400,
  "with_comments": true,
  "comment_limit": 10,
  "max_reply_pages": 3,
  "activity_window_hours": 8,
  "sample_per_period": 7000,
  "follow_forum_pages": 5,
  "level_valid": 1
}
```

同一用户在同一 `activity_window_hours` 窗口内的多条发言按 `1 + log2(条数)` 计权，避免短时刷屏/对骂扭曲成分。`activity_window_hours` 必须为有限数值且 `>= 1`（`NaN`/`Inf` 返回 422）；`sample_per_period=0` 表示不限，**且没有 12000 上限**——12,000 只约束成员列表类接口（`forum`/`family`），`activity` 按发帖时间采样，与 CLI `--sample` 保持一致。日期非法或结束早于开始返回 400。

## 快照类接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/snapshots?limit&offset` | 快照列表 |
| GET | `/api/v1/snapshots/{snapshot_id}` | 重新分析已有快照；`?with_ai=true` 一并返回已保存的 AI 分析 |
| GET | `/api/v1/snapshots/{snapshot_id}/ai` | 读取已保存的 AI 分析 |
| POST | `/api/v1/snapshots/{snapshot_id}/drilldown` | 按关联吧交叉下钻（`save=false` 只算不存） |
| GET | `/api/v1/snapshots/{a}/compare/{b}` | 两快照成分差异（卡方 / Fisher + BH-FDR） |
| GET | `/api/v1/snapshots/{snapshot_id}/export` | 导出 `json` / `csv` / `gexf` |

## 归档检索

| 方法 | 路径 | 关键参数 |
|---|---|---|
| GET | `/api/v1/archive/stats` | — |
| GET | `/api/v1/archive/forums` | `keyword`、`limit`、`offset` |
| GET | `/api/v1/archive/users` | `keyword`、`gender`、`ip`、`min_post`、`order` |
| GET | `/api/v1/archive/users/{user_key}` | — |
| GET | `/api/v1/archive/snapshots` | `forum`、`strategy` |
| GET | `/api/v1/archive/snapshots/{snapshot_id}` | — |
| GET | `/api/v1/archive/events` | `forum`、`user_key`、`start_ts`、`end_ts` |
| GET | `/api/v1/archive/search` | `kind=users\|threads\|posts`、`q` |

`order`：`fetched_at` | `post_num` | `fan_num` | `age` | `name`；`gender`：`male` | `female` | `unknown`（兼容简写 `m` / `f`）。

列表类接口的响应结构并非完全统一：`GET /api/v1/archive/*` 返回 `{"total": N, "items": [...]}`；
`GET /api/v1/snapshots` 直接返回快照数组 `[...]`；`GET /api/v1/maintenance/runs` 与 `/maintenance/cache`
返回无 `total` 的 `{"items": [...]}`。以实际响应为准。

全文检索走 FTS5 trigram（中文可子串匹配），关键词不足 3 字时自动回落 `LIKE`。

## 维护类接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/maintenance/runs` | 未完成采集断点 |
| GET | `/api/v1/maintenance/runs/{run_key}` | 断点详情（含 partial 样本数） |
| DELETE | `/api/v1/maintenance/runs/{run_key}` | 清除断点 |
| GET | `/api/v1/maintenance/cache` | 查看采集缓存 |
| DELETE | `/api/v1/maintenance/cache` | 清空（可带 `kind`） |
| DELETE | `/api/v1/maintenance/cache/{cache_key}` | 删除单条 |
| POST | `/api/v1/maintenance/fts/rebuild` | 重建全文索引（不支持 FTS5 时 409） |
| POST | `/api/v1/maintenance/sql` | 只读 SQL（`SELECT`/`WITH`/`PRAGMA`，上限 10000 行、5 秒超时；BLOB 以 hex 返回，NaN/Inf 归一为 null） |
| DELETE | `/api/v1/maintenance/users/{user_key}` | 删除用户档案 |
| DELETE | `/api/v1/maintenance/forums/{forum_name}` | 删除贴吧归档 |
| POST | `/api/v1/maintenance/vacuum` | 压缩数据库 |

`PRAGMA` 仅限白名单：`table_info` / `table_xinfo` / `index_info` / `index_list` / `page_count` / `page_size` / `user_version` / `schema_version`。
`database_list` 已移除，避免泄露服务端 SQLite 文件的宿主机路径；其余 PRAGMA 返回 400。
白名单同样在只读连接的 sqlite3 authorizer 里强制执行，因此 `pragma_*` 表值函数（如 `SELECT * FROM pragma_database_list`）同样被拒绝。

## 断点续采与刷新

所有采集接口都支持三个开关：

- 默认：**从断点续采**（中断后重新请求同一参数会接着跑）
- `refresh: true`：忽略已完成缓存重新采集，但仍复用断点
- `restart: true`：清除断点，从头开始

`max_age_hours` 控制「当前」数据的缓存有效期（默认 168 小时）；历史时间段一旦归档可长期复用。

## 错误码

| 状态码 | 含义 |
|---|---|
| 400 | 参数非法（日期倒置、吧名缺失、SQL 非只读、ID 越界等） |
| 401 | 缺少或错误的 Bearer Token |
| 404 | 用户 / 快照 / 断点 / 缓存不存在 |
| 409 | 能力不可用（如 SQLite 不支持 FTS5） |
| 422 | 请求体不符合 schema（Pydantic 校验） |
| 502 | 上游采集失败（网络/风控） |
