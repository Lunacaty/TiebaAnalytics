# TiebaScholar（原 `tiebachengfen` 学术级全面重构版）

> 从原 Java 21 + Selenium 单文件爬虫（`lunacaty/tiebachengfen`）彻底重构为基于 Python 3.11+ 与 [`lumina37/aiotieba`](https://github.com/lumina37/aiotieba) 的**计算社会科学 / 学术级百度贴吧多维数据统计与 AI 画像分析平台**。

## 一、与原仓库的核心演进对比

| 维度 | 原 `tiebachengfen` (v1.0 Java) | 重构版 `TiebaScholar` (v2.0 Python) |
|---|---|---|
| 底层采集引擎 | Jsoup + 手工 MD5 签名 + Selenium ChromeDriver | 全面基于 [`aiotieba`](https://aiotieba.cc/ref/client/) 异步协程客户端 + 令牌桶限速 + 指数退避重试 |
| 单吧采样策略 | 仅 `/bawu2/platform/listMemberInfo`（500页上限） | 三策略可选：`member_list` / `rank_list`（等级排行）/ `active_threads`（近期活跃发帖），降低抽样偏差 |
| 成分统计维度 | 关联吧人数 + 经验总和 | 95% **Wilson 置信区间**、经验加权亲和度、**Shannon 熵 / Pielou 均匀度 / HHI / Gini 系数**、等级分层、吧龄/性别/IP 地理熵、**PMI/Lift 共现网络**、**双吧卡方 + BH-FDR 显著性对比** |
| 二次交叉下钻 | 控制台重新爬取 | 基于 SQLite 快照离线零请求完成交叉人群下钻 (`drilldown`) |
| 用户深度分析 | 无 | 历史主题帖 (`get_user_threads`) + 回复/楼中楼 (`get_user_posts`) + 关注贴吧 (`get_follow_forums`) + 关注/粉丝图谱 (`get_follows`/`get_fans`) + **24×7 作息热力图 / Burstiness 爆发性指数 / TTR 词汇丰富度 / 关键词** |
| AI 辅助分析 | 无 | 统一异步 LLM 适配（OpenAI / DeepSeek / Qwen / Ollama / Gemini）+ 结构化 JSON 证据约束画像 + 离线统计基线降级 |
| 持久化与交付 | 仅控制台打印 | SQLite WAL 关系库 + 自包含 HTML 学术报告（内嵌高 DPI 图表）+ Markdown + CSV 边表 + Gephi `.gexf` 网络 + FastAPI Web 控制台 |

## 二、快速安装与配置

```bash
# 1. 创建 Python 3.11+ 虚拟环境并安装
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -e .

# 可选：安装 jieba 提升中文关键词分词精度
pip install -e ".[nlp]"

# 2. 配置环境变量
cp .env.example .env
# 在 .env 中填入 TIEBA_BDUSS（可选但强烈建议）以及 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL
```

## 三、命令行（CLI）使用示例

```bash
# 1. 单吧人员成分采集 + 多维统计 + AI 社区生态综述 + HTML/Markdown/GEXF 导出
tieba-scholar forum 显卡 --strategy active_threads --pages 10 --level-out 4 --level-valid 4

# 2. 基于已有快照执行交叉成分二次下钻（离线零请求）
tieba-scholar drilldown snap_xxxxxxxxxx 图拉丁

# 3. 单用户深度采集（历史主帖、历史评论/回复、关注吧与关注/粉丝）+ AI 用户画像
tieba-scholar user 123456789 --thread-pages 5 --post-pages 5

# 4. 双吧成分卡方检验 + Benjamini-Hochberg FDR 显著性对比
tieba-scholar compare snap_aaaaaa snap_bbbbbb

# 5. 导出标准学术数据集（CSV 二分边表 + JSON + Gephi GEXF）
tieba-scholar export snap_xxxxxxxxxx

# 6. 启动 FastAPI 异步服务与 Web 交互控制台 (http://127.0.0.1:8000)
tieba-scholar serve --port 8000
```

## 四、项目目录结构

```text
tieba-scholar/
├── pyproject.toml
├── .env.example
├── LICENSE                          # GNU AGPL-3.0-or-later 完整许可证文本
├── src/tieba_scholar/
│   ├── config.py                    # 环境变量与 .env 配置管理
│   ├── models.py                    # 领域数据模型与等级经验映射
│   ├── storage/database.py          # SQLite WAL 持久化与 CSV 导出
│   ├── collector/
│   │   ├── gateway.py               # aiotieba.Client 异步网关（限速/并发/重试）
│   │   ├── forum_collector.py       # 单吧多源采样与交叉下钻
│   │   └── user_collector.py        # 用户档案、历史主帖/回复、关注吧与社交图谱
│   ├── analytics/
│   │   ├── metrics.py               # Wilson CI / Shannon / Pielou / HHI / Gini / Burstiness / PMI / Chi2+FDR
│   │   ├── forum_stats.py           # 单吧多维统计、共现网络与双吧对比
│   │   └── user_stats.py            # 用户时间动力学、文本特征与社交资本统计
│   ├── ai/
│   │   ├── llm_client.py            # OpenAI 兼容 / Gemini 异步客户端
│   │   ├── prompts.py               # 证据约束型学术画像 Prompt Schema
│   │   └── profiler.py              # AI 画像分析器（含离线统计基线降级）
│   ├── reporting/
│   │   ├── charts.py                # Matplotlib 学术统计图表
│   │   └── report_generator.py      # 自包含 HTML 与 Markdown 报告生成器
│   ├── api/app.py                   # FastAPI REST API + 内置分析台
│   └── cli.py                       # Click + Rich CLI 入口
└── tests/                           # 完整离线自动化测试套件（含高保真 aiotieba Mock）
```

## 五、开源协议与伦理声明

- 本项目基于 `lunacaty/tiebachengfen` 深度重构，采用 **[GNU Affero General Public License v3.0 or later（AGPL-3.0-or-later）](LICENSE)** 发布。
  选择 AGPL 是因为它在所有开源协议中**传染性（copyleft）最强、开放精神最彻底**：任何修改、衍生作品，以及**以网络服务形式对外提供**本软件的部署，都必须同样以 AGPL 公开完整源代码，避免「拿开源代码做闭源 SaaS」的情形。AGPL-3.0 与上游 GPL-3.0 兼容，可覆盖本派生作品。
- 本工具面向**计算社会科学与学术研究**用途，默认启用令牌桶限速与并发控制；请遵守平台服务条款与数据伦理规范，勿用于人肉搜索、骚扰或商业恶意抓取。
