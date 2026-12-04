# TiebaScholar

TiebaScholar 是一个基于 Python 的百度贴吧数据采集与分析工具，底层使用 [`lumina37/aiotieba`](https://github.com/lumina37/aiotieba) 异步客户端。它可以按多种策略采集某个贴吧的成员及其关注贴吧，统计跨吧人员成分与共现网络；也可以采集单个用户的历史主题帖、回复、关注贴吧与关注/粉丝关系，生成行为与文本统计；并可选用大语言模型（LLM）生成画像与社区综述（未配置密钥时回退到规则化统计结论）。

采集与分析结果写入本地 SQLite，可导出为自包含 HTML 报告、Markdown、CSV 边表与 Gephi `.gexf` 网络文件，并提供 FastAPI REST 服务（JSON API，交互文档见 `/docs`，本项目不含网页前端）。

## 一、功能概览

- **贴吧成分采集**：提供 `member_list`（会员列表）、`rank_list`（等级排行）、`active_threads`（近期活跃发帖）三种采样策略，可从不同人群角度取样。
- **成分统计**：关联吧重合人数与覆盖率（含 Wilson 置信区间）、经验加权亲和度、等级分层、吧龄/性别/IP 属地分布，以及 Shannon 熵、Pielou 均匀度、HHI、Gini 系数等集中度指标。
- **共现网络**：Top-N 关联吧的 Jaccard / PMI / Lift，可导出 Gephi 网络文件。
- **双吧对比**：对两个快照的关联吧做卡方检验，并用 Benjamini–Hochberg FDR 校正，列出显著差异项。
- **离线下钻**：基于已保存快照，对同时关注某关联吧的人群做交叉下钻，无需再次请求网络。
- **家族亲和与成分距离**：用户手动指定一组吧名作为「圈子范围」；把每个吧表示为其成员「关注吧分布」的向量，计算**受众相似度**（TF-IDF 余弦 / JSD / Bhattacharyya）与**成分距离**（Hellinger / Aitchison / JSD / 余弦），并用对应分析（CA）降维。支持：
  - **手动指定中心吧**（`--center`），否则自动取距离空间重心最近的吧；
  - **自定义坐标轴降维**（`--axes A吧,B吧,...`，**支持任意多个维度**），直接看各衍生吧相对中心对特定吧的亲近/排斥；
  - **非降维默认维度数**（`--dims`，0=按圈子规模自动 `2×吧数`）：每个成员吧只统计排行在前的该数内部成分；
  - **稀有成分剔除**（`--min-share` 默认 2%，`--min-count` 可选），降低噪声与计算量；
  - **离心度（centrifugality）**：到组质心距离（对应生态学 PERMDISP/betadisper 的 beta dispersion），用 `median + k·1.4826·MAD` 稳健阈值判定某吧是否可能不属于该圈子（`--centrifugality-k`）。
    注：稀有成分剔除**无统一学术阈值**；微生物/群落生态常用相对丰度 0.1%–1%（个别 5%），本工具默认 2% 可调；统计上也可用卡方期望频数 ≥5 作为替代准则。
- **成分发展历史（两种时序）**：
  - `activity` 模式（**推荐，时间精确**）：按线程/回复/楼中楼的真实 `create_time` 划分日历时间段，只纳入在该时段内发过言的用户——时间保证最可靠，但纯潜水成员不可见；同一用户的多条发帖/评论按**时间窗口对数加权**（`--activity-window-hours`，默认 8h：`1+log2(每条窗口内条数)`），避免短时刷屏/对骂扭曲成分。线程按发布时间倒序扫描并二分定位起始页；长帖的回复页也会二分定位，避免「窗口后又被顶几百楼」导致窗口内回复全被跳过。
  - `history` 模式（近似）：按成员列表加入顺序（新→旧）分代，覆盖面更全，但时间是「序数分代」而非日历时间。
- **用户分析**：历史主题帖与回复/楼中楼、关注贴吧、关注/粉丝关系；24×7 作息热力图、Burstiness、TTR 词汇丰富度、关键词、互动与社交资本指标。
- **AI 辅助（可选）**：兼容 OpenAI / DeepSeek / Qwen / Ollama 等 OpenAI 兼容接口及 Gemini；未配置密钥时自动回退为规则化统计结论。
- **多种交付格式**：SQLite WAL 数据库、自包含 HTML 报告（内嵌图表）、Markdown、CSV 二分边表、GEXF 网络。
- **查询即建档 / 重复复用**：所有采集过的吧成分与用户（关注/发帖/评论）都写入本地档案；重复查询或后续任何统计，若所需时间段已被归档则直接复用旧数据、不再重复爬取（`--refresh` 强制重采，`--max-age-hours` 控制「当前」数据的有效期）。`activity` 模式还把原始发帖事件按「用户 × 时间 × 类型」归档，因此不同时间段切分可以互相复用。
- **断点续采（checkpoint/resume）**：吧成分、用户、成员顺序历史、活动历史都边采边保存游标与部分样本；中断后**重跑同一命令默认从断点继续**，`--restart` 可强制从头。`tieba-scholar db runs` 查看未完成断点，`db clear-run <key>` 手动清除。
- **归档检索与管理（`db` 命令组）**：像数据库一样按吧、用户、快照、时间检索已建档数据，支持分页、过滤、排序、缓存管理、删除与只读 SQL 控制台；用户/主题帖/回复正文支持 **FTS5 全文检索（trigram，中文可子串匹配，短词自动回落 LIKE）**；并暴露对应的 REST 接口。

## 二、数据流程

```text
aiotieba.Client ──采集──> 领域模型 ──入库──> SQLite (WAL)
                                      │
                                      ├─> 统计分析 (metrics / forum_stats / user_stats / affinity / history_stats)
                                      ├─> AI 画像 (可选)
                                      └─> 报告导出 (HTML / Markdown / CSV / GEXF)
```

> **成员接口限制**：贴吧没有「按指定时间查询成员」的接口。成员列表（`/bawu2/platform/listMemberInfo`）按关注先后返回（新成员在前、老成员在后），且最多 500 页（约 1.2 万成员，超出会跳回第一页）。因此 `history` 模式是按加入顺序的**序数分代近似**，并存在「已取关成员缺失」的幸存者偏差，需要 STOKEN。若要**精确时间**，用 `activity` 模式——它不依赖成员列表，而是按帖子/回复的真实 `create_time` 划分时间段（线程默认按「**发布时间**」倒序扫描，二分定位起始页，读到早于区间即停），代价是只覆盖活跃发帖用户。
>
> **样本上限**：`forum` / `family` / `activity` 的 `--sample`/`--max-members` 默认 **7000**，`0=不限`；`history --sample 0` 表示**自动**（总上限 7000 按批均分），不是不限。成员列表另有 **约 12000（500 页）硬上限**——该上限只约束走成员列表的 `forum` / `family` / `history`，`activity` 按发帖时间采样、**不受 12000 限制**（CLI 与 REST API 行为一致）。**超出上限一律均匀随机抽样，不截断尾部**。帖子/回复的翻页抓取仍受页数预算（`--pages` / `--thread-pages` / `--max-pages`）限制，超出部分无法翻到。
>
> **权重口径**：单吧成分分析（`forum`/快照报告）按等权（一人一票）统计；时间窗口对数权重仅用于跨吧亲和度、坐标轴/离心度与两种成分历史。

## 三、快速安装与配置

```bash
# 1. 创建 Python 3.11+ 虚拟环境并安装
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -e .

# 可选：安装 jieba 提升中文关键词分词精度
pip install -e ".[nlp]"

# 2. 配置环境变量
cp .env.example .env
# 在 .env 中填入 TIEBA_BDUSS（可选，建议配置以提升可用性）
# 以及 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL（可选，用于 AI 分析）
```

常用环境变量（完整见 `.env.example`）：

| 变量 | 说明 |
|---|---|
| `TIEBA_BDUSS` / `TIEBA_STOKEN` | 贴吧账号凭证（可选） |
| `TIEBA_MAX_CONCURRENCY` / `TIEBA_RATE_LIMIT_PER_SEC` | 并发上限与令牌桶限速 |
| `TIEBA_MAX_RETRIES` / `TIEBA_RETRY_BASE_DELAY` | 失败重试次数与指数退避基数 |
| `TIEBA_SCHOLAR_API_TOKEN` | Web API 鉴权令牌（留空=不鉴权） |
| `TIEBA_DB_PATH` / `TIEBA_OUTPUT_DIR` | 数据库与报告输出目录 |
| `LLM_PROVIDER` / `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` | AI 服务配置；`LLM_BASE_URL` 留空时按 provider 自动选择；未配置则使用离线统计基线 |

## 四、命令行用法

```bash
# 1. 单吧成分采集 + 多维统计 + AI 社区综述 + HTML/Markdown/GEXF 导出
tieba-scholar forum 显卡 --strategy active_threads --pages 10 --level-out 4 --level-valid 4

# 2. 基于已有快照对某关联吧人群做交叉下钻（离线，无需请求网络）
tieba-scholar drilldown snap_xxxxxxxxxx 图拉丁

# 3. 单用户采集（历史主帖、历史回复、关注吧与关注/粉丝）+ AI 用户画像
tieba-scholar user 123456789 --thread-pages 5 --post-pages 5

# 4. 双吧成分卡方检验 + Benjamini-Hochberg FDR 显著性对比
tieba-scholar compare snap_aaaaaa snap_bbbbbb

# 5. 导出数据集（CSV 二分边表 + JSON + Gephi GEXF）
tieba-scholar export snap_xxxxxxxxxx

# 6. 家族亲和与成分距离（中心吧 + 衍生吧；可自动发现或显式列举）
tieba-scholar family bangdream --forums "邦多利抗压,邦多利黑泥,丰川祥子,千早爱音吐槽,丰川祥子吐槽" --pages 3 --sample 120
tieba-scholar family bangdream --discover 8 --match 邦多利
# 手动中心 + 指定坐标轴 + 噪声过滤 + 离心度阈值
tieba-scholar family bangdream --forums "mygo,丰川祥子,千早爱音" --center bangdream \
  --axes "mygo,丰川祥子,若叶睦" --dims 8 --min-share 0.02 --centrifugality-k 3.0

# 7. 成分发展历史 · activity 模式（真实发帖时间，推荐；时间最精确）
tieba-scholar activity bangdream --start 2023-01-01 --end 2024-06-30 --segments 6 --activity-window-hours 8

# 7b. 成分发展历史 · history 模式（按成员加入顺序的序数近似，覆盖更全，需 STOKEN）
tieba-scholar history bangdream --cohorts 8 --sample 60 --follow-forum-pages 5

# 8. 启动 FastAPI 服务（JSON API；交互文档 http://127.0.0.1:8000/docs）
tieba-scholar serve --port 8000
tieba-scholar serve --host 0.0.0.0 --port 8000   # 非回环且无 TIEBA_SCHOLAR_API_TOKEN 时会打印安全警告
```

### 归档检索与管理（类数据库）

```bash
tieba-scholar db stats                          # 归档总量
tieba-scholar db forums --keyword 邦 --limit 30 # 检索贴吧档案
tieba-scholar db users --keyword 祥子 --gender female --order post_num
tieba-scholar db user tb.1.xxxxxxxx             # 单用户详情（资料/统计/Top关注吧/最近发帖/所属快照）
tieba-scholar db snapshots --forum 显卡
tieba-scholar db snapshot snap_xxxxxxxx
tieba-scholar db events --forum 显卡 --start 2024-01-01 --end 2024-06-30
tieba-scholar db cache                          # --kind / --clear / --delete KEY
tieba-scholar db runs                           # 查看未完成采集断点
tieba-scholar db clear-run <run_key>            # 清除断点（下次从头）
# 任一采集命令默认断点续采；加 --restart 强制从头
tieba-scholar forum 显卡 --restart
tieba-scholar db search --kind posts --keyword 祥子吐槽   # 全文检索（用户/主题帖/回复）
tieba-scholar db rebuild-fts                   # 重建全文索引
tieba-scholar db sql "SELECT forum_name, valid_users FROM forum_snapshots ORDER BY valid_users DESC LIMIT 10"
tieba-scholar db delete-user tb.1.xxxxxxxx --yes
tieba-scholar db vacuum
```

## 五、REST API

```bash
tieba-scholar serve --host 127.0.0.1 --port 8000
```

- **交互式文档（Swagger UI）**：<http://127.0.0.1:8000/docs>
- **ReDoc**：<http://127.0.0.1:8000/redoc>
- **OpenAPI 规范**：<http://127.0.0.1:8000/openapi.json>
- 根路径 `/` 返回 JSON 接口索引，**不提供网页控制台**。

**每个 CLI 能力都有对应接口**，完整参数、请求体与错误码见 [`docs/API.md`](docs/API.md)。

| CLI | REST |
|---|---|
| `forum` | `POST /api/v1/collect/forum` |
| `user` | `POST /api/v1/collect/user` |
| `family` | `POST /api/v1/collect/family` |
| `history` | `POST /api/v1/collect/history/member-order` |
| `activity` | `POST /api/v1/collect/history/activity` |
| `drilldown` | `POST /api/v1/snapshots/{snapshot_id}/drilldown` |
| `compare` | `GET /api/v1/snapshots/{a}/compare/{b}` |
| `export` | `GET /api/v1/snapshots/{snapshot_id}/export?format=json\|csv\|gexf` |
| `db stats/forums/users/user/snapshots/snapshot/events/search` | `GET /api/v1/archive/...` |
| `db runs/clear-run/cache/rebuild-fts/sql/delete-*/vacuum` | `/api/v1/maintenance/...` |

鉴权：设置 `TIEBA_SCHOLAR_API_TOKEN` 后，除 `/`、`/health`、`/docs`、`/openapi.json`、`/redoc` 外均需
`Authorization: Bearer <token>`（方案名大小写不敏感）。

所有采集接口都支持 `refresh`（忽略缓存但仍断点续采）与 `restart`（清断点从头）两个开关，
以及 `max_age_hours`（当前数据缓存有效期，默认 168）。

## 六、项目结构

```text
tieba-scholar/
├── pyproject.toml
├── .env.example
├── LICENSE                          # GNU AGPL-3.0-or-later 完整许可证文本
├── src/tieba_scholar/
│   ├── config.py                    # 环境变量与 .env 配置管理
│   ├── models.py                    # 领域数据模型与等级经验映射
│   ├── storage/database.py          # SQLite WAL 持久化、CSV 导出与归档检索/管理
│   ├── collector/
│   │   ├── gateway.py               # aiotieba.Client 异步网关（限速/并发/重试）
│   │   ├── concurrency.py           # 受限并发与分页并发抓取
│   │   ├── cache.py                 # 查询即建档 + 复用（吧成分/用户/历史/活动事件）
│   │   ├── serialization.py         # 样本与历史数据集序列化
│   │   ├── forum_collector.py       # 单吧多源采样与交叉下钻
│   │   ├── history_collector.py     # 成员加入顺序的近似成分历史
│   │   ├── activity_history.py      # 真实发帖时间的精确成分历史
│   │   └── user_collector.py        # 用户档案、历史主帖/回复、关注吧与社交图谱
│   ├── analytics/
│   │   ├── metrics.py               # Wilson CI / Shannon / Pielou / HHI / Gini / Burstiness / PMI / Chi2+FDR
│   │   ├── forum_stats.py           # 单吧多维统计、共现网络与双吧对比
│   │   ├── affinity.py             # 家族亲和/成分距离/对应分析/社区发现/中心性
│   │   ├── history_stats.py         # 分代成分时间线、漂移与升降关联吧
│   │   └── user_stats.py            # 用户时间动力学、文本特征与社交资本统计
│   ├── ai/
│   │   ├── llm_client.py            # OpenAI 兼容 / Gemini 异步客户端
│   │   ├── prompts.py               # 证据约束型画像 Prompt Schema
│   │   └── profiler.py              # AI 画像分析器（含离线统计基线降级）
│   ├── reporting/
│   │   ├── charts.py                # Matplotlib 统计图表
│   │   └── report_generator.py      # 自包含 HTML 与 Markdown 报告生成器
│   ├── api/app.py                   # FastAPI REST API（仅 JSON，无前端页面）
│   └── cli.py                       # Click + Rich CLI 入口
└── tests/                           # 离线自动化测试套件（含 aiotieba Mock）
```

## 七、开源协议与伦理声明

- 本项目采用 **[GNU Affero General Public License v3.0 or later（AGPL-3.0-or-later）](LICENSE)** 发布。
  选择 AGPL 是因为它在所有开源协议中**传染性（copyleft）最强、开放精神最彻底**：任何修改、衍生作品，以及**以网络服务形式对外提供**本软件的部署，都必须同样以 AGPL 公开完整源代码，避免「拿开源代码做闭源 SaaS」的情形。
- 本工具面向**研究与学习**用途，默认启用令牌桶限速与并发控制；请遵守平台服务条款与数据伦理规范，勿用于人肉搜索、骚扰或商业恶意抓取。
