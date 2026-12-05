# 圈子（家族）分析算法设计决策文档

> **本文档用途**：记录圈子分析（`family` 命令 / `POST /api/v1/collect/family`）的现有算法行为、实测数据、以及待决策的设计选项。
> **所有数字均来自真实代码运行实测**，不是推演。复现脚本见文末。
> **状态**：已决策并落地实现（2026-12-05）。

---

## 0. 术语与数据模型

| 术语 | 代码对应 | 含义 |
|---|---|---|
| **成员吧**（forums / 行） | `table.forums` | 你指定要分析的圈子成员，如 显卡、图拉丁、装机 |
| **成分**（contexts / 列） | `table.contexts` | 成员的关注吧，如 Steam、AMD、笔记本 |
| **计数矩阵** | `table.counts` | `[成员吧 × 成分]`，值为加权人数 |
| **有效成员数** | `table.valid_members` | 每行分母：该吧中「至少关注了一个合格成分」的成员权重和 |
| **主表** | `table` | `exclude_forums=全部成员吧`，用于距离 / 降维 / 离心度 / 亲和度 |
| **轴表** | `axis_table` | `exclude_self=False`，仅用于 `--axes` 投影 |

**关键**：主表和轴表是**两张不同的表**。主表里成员吧不能作列（被 `exclude_forums` 排除），轴表里可以。

源码：`src/tieba_analytics/analytics/affinity.py`

---

## 1. 现有算法流程（已实现）

```
① 采集：每个成员吧的成员 → 各自关注了哪些吧（level ≥ level_valid）
② 建主表：exclude_forums = 全部成员吧
   → 成员吧只作行，不作列（避免"A 的行里留着 A 自己的列"造成虚假正交）
③ 稀有成分剔除：逐行阈值 max(min_count, min_share × 该行有效成员数)
   → 整列合计为 0 的成分被删除；--axes 指定的轴受 protected_forums 保护不被剔除
④ 维度筛选（filter_top_components）：
   优先级 = [--axes 指定的轴] > [圈子成员吧本身] > [全体合计覆盖人数降序]
   保留 effective_k = max(k, 优先级数量) 个
⑤ 度量：
   - pairwise_affinity：cosine（TF-IDF 向量）+ jsd_similarity + bhattacharyya（比例向量）
   - distance_matrix：hellinger（默认）/ jsd / aitchison / cosine
   - 降维：classical_mds（默认，与所选距离矩阵几何一致）或 CA（对应分析），固定 2 维
   - 社区发现：detect_communities（亲和度矩阵 + cluster_threshold）
   - 中心性：weighted_degree + eigenvector
   - 中心吧：geometric_center = CA 空间离质心最近的成员吧
   - 离心度：到群体质心的距离 + median + k·1.4826·MAD 稳健阈值
⑥ 轴投影（仅当 --axes 非空）：
   axis_projection(轴表, axes) = counts[吧, 轴] / valid_members[吧]
```

---

## 2. 默认维度数的计算方式

```python
# affinity.py, analyze_affinity()
if top_k_components is None or int(top_k_components) <= 0:
    top_k_components = max(2, min(len(table.contexts), 2 * len(table.forums)))
```

即 **`max(2, min(可用成分数, 2 × 成员吧数))`**。

- `--dims` / API `dims` 传 0 或不传 → 走自动值
- 传正数 → 直接使用该值（超过可用成分数即全部保留）

### 维度筛选的三层优先级（`filter_top_components`）

```python
names = [*(must_keep or []), *(priority_forums or [])]   # ① --axes  ② 成员吧
priority = [...去重且只保留存在于 contexts 的...]
rest = sorted(其余成分, key=(合计覆盖人数, 名称), reverse=True)  # ③
effective_k = max(k, len(priority))
keep = sorted(set((priority + rest)[:effective_k]))
```

**排序口径（实测确认）**：
- 用 `table.counts.sum(axis=0)`，即**各吧原始计数相加**，不是占比、不是 max
- 同一成员在同一吧内只计一次（`seen` 集合去重）
- **含义**：成员多的吧权重更大；被选中的维度**不保证在每个吧里都显著**

### 实测：3 个吧 / 9 个可用成分

| 排名 | 成分 | 合计人数 | 是否保留（k=6） |
|---|---|---|---|
| 1 | Steam | 135 | ✅ |
| 2 | 笔记本 | 105 | ✅ |
| 3 | AMD | 105 | ✅ |
| 4 | 内存 | 100 | ✅ |
| 5 | NVIDIA | 80 | ✅ |
| 6 | 主板 | 75 | ✅ |
| 7 | 散热 | 70 | ❌ |
| 8 | 电源 | 53 | ❌ |
| 9 | 显示器 | 27 | ❌ |

### 实测：`--axes` 覆盖排名

指定 `--axes 电源,显示器`（这俩本来排第 8、9 进不了前 6）：

```
effective_k = max(6, 2) = 6      # 优先级只有 2 个，不撑大上限
保留：AMD、Steam、内存、显示器、电源、笔记本
丢弃：NVIDIA、主板、散热            # ← 排名更高的被挤出去
```

指定 8 个轴（超过自动 k=6）：`effective_k = max(6, 8) = 8` → 8 个轴全保留。

**结论**：
1. `--axes` 指定的轴**永不落选**（优先级最高）
2. 成员吧本身**永不落选**（`priority_forums`）
3. `--axes` 会把排名更高的成分挤出去（设计如此，避免"你请求的视图读成 0"）

---

## 3. 中心吧的含义与敏感性

### 定义

```python
# geometric_center(): CA 空间离质心（重心）最近的成员吧
centroid = [mean over valid_forums of coord[d] for d in dims]
return min(names, key=lambda n: sum((coord[n][d] - centroid[d])**2))
```

### 语义（实测验证）

CA 坐标原点 = "成分结构与全体平均完全一致"。**离原点越近 = 成分越平均 = 越不偏向任何一方**。

实测 3 吧圈子：质心 `[-0.0059, 0.0113]`（几乎就是原点）

| 成员吧 | 到质心距离 | 判定 |
|---|---|---|
| 显卡 | 0.1670 | ← 最近，**center** |
| 装机 | 0.1724 | |
| 图拉丁 | 0.2778 | 最"偏" |

**所以「中心吧 = 相对中立的那个吧」这个理解是对的。**

⚠️ 但注意：CA 空间是**卡方距离**几何，不是 Hellinger。实测同一数据：

| 吧对 | Hellinger | CA 欧氏 |
|---|---|---|
| 显卡↔图拉丁 | 0.149 | 0.425 |
| 显卡↔装机 | 0.066 | 0.195 |

比例接近但不等同。

### ⚠️ 中心吧对维度选择高度敏感（实测）

**实验：同一数据，只改维度上限 k**

| k | 实际维度数 | 中心吧 | CA 前两维解释度 |
|---|---|---|---|
| 6 | 6 | 装机 | [0.696, 0.304] |
| 12 | 12 | 装机 | [0.706, 0.294] |
| 24 | 24 | 装机 | [0.539, 0.461] |
| 48 | 40（全部） | **图拉丁** | [0.514, 0.486] |

**实验：8 个不同圈子（随机种子）x 不同 k**

| 种子 | k=6 | k=12 | k=24 | 稳定性 |
|---|---|---|---|---|
| 1 | 显卡 | 装机 | 图拉丁 | ❌ 翻转两次 |
| 2 | 显卡 | 装机 | 装机 | ❌ 翻转 |
| 3 | 显卡 | 图拉丁 | 显卡 | ❌ 来回跳 |
| 4 | 显卡 | 图拉丁 | 装机 | ❌ 翻转 |
| 5 | 装机 | 装机 | 装机 | ✅ 稳定 |
| 6 | 装机 | 显卡 | 显卡 | ❌ 翻转 |
| 7 | 装机 | 装机 | 装机 | ✅ 稳定 |
| 8 | 装机 | 装机 | 装机 | ✅ 稳定 |

**翻转率 5/8 = 62.5%**

**同时注意**：维度从 6 增到 24 时，CA 前两维解释度从 `[0.70, 0.30]` 掉到 `[0.54, 0.46]`——**加维度会稀释主轴解释力**。

> **结论**：中心吧**不是数据本身的属性**，而是"当前维度配置"的产物。它是降维的派生物，维度一变质心就变、最近的点跟着变。

---

## 4. 距离度量对人数规模的敏感性（实测）

### 人数差异不直接产生距离

四种度量全部先做行归一化（`proportions()` / `_clr_rows`），只看**比例**不看绝对人数。

成分固定 50%/30%/20%，只改人数：

| 人数对比 | Hellinger | JSD | Cosine | Aitchison |
|---|---|---|---|---|
| 1000 vs 1000 | 0.000000 | 0.000000 | 0.000000 | 0.000000 |
| 1000 vs 100 | 0.000000 | 0.000000 | 0.000000 | 0.000000 |
| 1000 vs 10 | 0.000000 | 0.000000 | 0.000000 | 0.000000 |

### ⚠️ 但小吧因抽样噪声会天然偏离中心

大吧 1000 人（精确 50/30/20）vs 小吧 20 人（从**同分布**随机抽）：

| 试验 | 小吧实际抽到 | Hellinger | Aitchison | Cosine |
|---|---|---|---|---|
| 1 | 11/7/2 | 0.1007 | 0.6691 | 0.0162 |
| 2 | 6/7/7 | 0.1552 | 0.7643 | 0.0891 |
| 3 | 14/5/1 | 0.1858 | 1.2499 | 0.0528 |

**两吧真实分布完全相同**，距离却在 0.10~0.19 间跳动。20 人样本的比例标准误约 `√(0.5×0.5/20) ≈ 11%`。

**度量噪声敏感度排序**（同一数据跨度）：Aitchison（0.67~1.25）> JSD > Hellinger > Cosine（0.016~0.089）

> **实践含义**：小吧距离偏大可能只是噪声，不应直接读成"圈子外"。`--sample` 默认 7000，小吧采不满时尤其要注意。

---

## 5. 坐标是否归一化（实测）

### CA 坐标（`embedding.coordinates`）：**不归一化**

```python
coords = (u[:, :k] * s[:k]) / np.sqrt(r_active)[:, None]   # 主坐标
```

实测各吧到原点模长：显卡 0.166、装机 0.184、图拉丁 0.272

**这是标准做法，故意不归一化**，因为：
1. **模长本身有意义**：模长越大 = 越偏离独立性假设 = 越"特立独行"
2. **归一化会破坏 CA 核心性质**：两点间欧氏距离 = 卡方距离

### 轴投影（`--axes` / `axis_coordinates`）：**归一化**

```python
coords[forum] = [counts[forum, 轴] / valid_members[forum] for 轴 in axes]
```

值域 0~1，含义"该吧有多大比例的成员关注这根轴"。分母是 `valid_members`（不是截断后的占比），所以"全员都关注的轴恒读 1.0"。

---

## 6. 圈内对立的量化能力（关键场景实测）

### 场景

C 是大吧，A 和 B 都是 C 的成员，但 **A 和 B 互相不对付**（互不关注）：

```python
SPEC = {
    "C": {"A": 70, "B": 65, "Steam": 80, "X": 50},   # 大吧，两边人都有
    "A": {"C": 120, "Steam": 60, "X": 40, "B": 0},   # A 不关注 B
    "B": {"C": 115, "Steam": 55, "Y": 45, "A": 0},   # B 不关注 A
}
```

### 现状：主表把 A、B 排除在维度外

```
forums(行):   ['C', 'A', 'B']
contexts(列): ['Steam', 'X', 'Y']       # ← A 和 B 不在维度里！
counts:
  C  [80, 50,  0]
  A  [60, 40,  0]
  B  [55,  0, 45]
```

**主表无法直接看"A 维度 vs B 维度"**——这正是问题所在。

### 现状：轴表（`--axes`）能读出对立

`axis_projection` 结果（行=吧，列=轴）：

| | A 轴 | B 轴 | C 轴 |
|---|---|---|---|
| **C** | 0.2641 | 0.2453 | **0.0** |
| **A** | **0.0** | **0.0000** | 0.5454 |
| **B** | **0.0000** | **0.0** | 0.5349 |

**对立信号清晰可读**：
- `A 在 B 轴 = 0.0000`、`B 在 A 轴 = 0.0000` → **双向接近 0 = 互不理睬**
- `A 在 C 轴 = 0.5454`、`B 在 C 轴 = 0.5349` → **共同归属大吧**
- 对角线（自己那根轴）恒为 **0.0**

### ⚠️ 对角线为 0 的原因

`exclude_self=False` 只排除"自己关注自己"（成员不会关注自己所在的吧），所以分子天然是 0，而分母 `valid_members` 含全部成员。

**这个行为在语义上是对的**：`显卡吧成员关注显卡吧的比例` 没有意义（他们本来就在这个吧里）。有意义的是 0.2641 这种数——C 吧成员里有 26.4% 关注了 A 吧。

### ⚠️⚠️ 允许成员吧入维度的严重副作用（实测）

**A-B 亲和度会因为共享 C 列而虚高**：

| 配置 | A-B cosine | jsd_sim | bhattacharyya |
|---|---|---|---|
| **排除成员吧**（现状） | 0.4441 | 0.5742 | 0.5745 |
| **允许成员吧** | **0.8600** | 0.8042 | 0.8043 |

**A 和 B 明明互不对付，相似度却从 0.44 跳到 0.86！**

原因：允许成员吧入维度后，A 的行里有 `C=120`、B 的行里有 `C=115`，这个共同的强成分主导了余弦计算，把"互不关注"这个信号完全淹没了。

**这是「成员吧入维度」提议的核心风险**：圈内互关会让亲和度系统性虚高，对立关系被稀释。

---

## 决策点

### 决策点 1：成员吧能否进入默认维度？

| 方案 | 优点 | 实测代价 |
|---|---|---|
| **A. 保持排除**（现状） | 亲和度不被圈内互关污染；A-B 相似度 0.44 反映真实疏远 | 主表无法直接看"A 维度 vs B 维度"；必须用 `--axes` 才能看对立 |
| **B. 允许进入** | 主表直接包含圈内互关与对立信息；维度语义更完整 | **A-B 相似度虚高 0.44→0.86**；圈内互关会系统性抬高所有成对相似度，对立被稀释 |
| **C. 允许进入但改度量** | 兼顾两者 | 需重新设计度量（如对共享成员吧列做去权/中心化），无现成实现，风险最高 |

**相关代码位置**：`analyze_affinity()` 中 `build_composition_table(..., exclude_forums=targets)`

### 决策点 2：默认维度数是否随成员数增长？

现状固定 `2 × 成员吧数`。用户主张应随成员数增大。

| 方案 | 优点 | 实测代价 |
|---|---|---|
| **A. 保持 2×** | 稳定 | 3 个吧只看 6 维，可能太少 |
| **B. 按成员数缩放**（如 2×、4×、8× 可配） | 大圈子看更多维度 | 中心吧翻转率 **5/8 = 62.5%**；CA 前两维解释度从 [0.70,0.30] 降到 [0.54,0.46]（主轴被稀释） |
| **C. 按有效成员总数缩放** | 数据量越大越可细看 | 同 B，且需额外定义缩放函数；小圈子可能只剩 2 维 |

**关键权衡**：维度增加会**同时**（a）让中心吧频繁翻转（b）稀释主轴解释力。成员多不代表该看更多维度。

### 决策点 3：手动换中心（`--center` / `manual_center`）的语义

**实测现状 = 方案 B**。逐字段比对 `analyze_affinity(center_forum="装机")` vs 自动中心：

| 字段 | 结果 |
|---|---|
| `forums` / `pairwise` / `distances` | **不变** |
| `embedding`（CA 坐标 + 解释度） | **不变** |
| `clusters` / `centrality` | **不变** |
| `centrifugality` / `centrifugality_threshold` | **不变** |
| `center` / `center_method` | **改变**（图拉丁/centroid → 装机/manual） |

`center` 只影响三处：`center_method` 标记、`center_axis` 取哪一行、前端 ★ 画在哪个点（`Charts.tsx:159`）。

| 方案 | 优点 | 代价 |
|---|---|---|
| **A. 维度和数值同时改变** | 中心真正参与计算，语义"重算" | 同一份数据两次查询结果不可比；无法区分"换了视角"和"数据变了"；需重新定义所有度量如何依赖 center |
| **B. 数值不变，仅改显示层中心**（现状） | 可比性强；`--center` 是显示参数 | `center_axis` 语义不清（只是换了一行取值，无代表性保证） |

**现状即 B**。离心度用 `median + k·MAD` 稳健阈值，**本身不需要 center**（描述各点到群体质心的离散度）。

**可选改进**：新增显式字段（如 `center_axis_coverage`）标注该中心在各轴上的覆盖率，而不是改动现有数值。

### 决策点 4：`--axes` 对角线（成员吧在自己那根轴）如何处理？

实测现状：对角线恒为 **0.0**。

| 方案 | 优点 | 代价 |
|---|---|---|
| **A. 保持 0**（现状） | 语义正确："显卡吧成员关注显卡吧的比例"无意义 | 用户可能误读为"该吧与自己无关" |
| **B. 改为 1** | 符合"自己属于自己"的直觉 | 需要改分母口径（如"关注了至少一个轴的成员数"），会**改变所有非对角数值**，破坏历史可比性 |
| **C. 保持 0 但在 UI/文档标注** | 无破坏性 | 需额外说明文案 |

### 决策点 5：中心吧敏感性的处理

实测中心吧翻转率 62.5%（改 k 时）。用户已表示"依赖就依赖呗，降维肯定会改变中心"——**接受此依赖**。

| 方案 | 说明 |
|---|---|
| **A. 接受现状** | 中心是降维派生物，维度变则中心变 |
| **B. 改用距离矩阵层面的中心** | 如 `centrality[0]`（亲和度加权度最高），对维度选择更稳定；但语义从"最中立"变为"最核心" |
| **C. 保留 CA 质心法 + 输出稳定性指标** | 如 top-2 候选到质心距离之差，让用户知道这个中心是否"赢得很勉强" |

### 决策点 6：小吧抽样噪声的处理

实测：真实分布完全相同的两个吧，20 人样本的距离在 0.10~0.19 间跳动。

| 方案 | 说明 |
|---|---|
| **A. 接受现状** | 用户自行注意人数 |
| **B. 输出时标注人数** | 在离心度/距离结果里带上 `valid_members`，供用户判断可信度 |
| **C. 加置信区间** | 对比例做 bootstrap，给距离加误差棒（计算成本显著上升） |
| **D. 默认度量改为对小样本更稳的** | 实测噪声敏感度 Aitchison > JSD > Hellinger > Cosine；可考虑小样本时自动降级到 Hellinger |

---

## 7. 现有 CLI / API 参数对照

```bash
tieba-analytics family <中心吧> \
  --forums "吧1,吧2,..."       # 其它成员吧（最多 30 个）
  --discover N                 # 从中心吧成分自动发现 Top N 关联吧（上限 30）
  --match 子串                  # discover 时只保留名字含该子串的
  --pages N                    # 每个吧的成员列表页数
  --sample N                   # 每个吧最多分析成员数（0=不限，硬上限 12000）
  --level-valid N              # 关联吧准入等级（1-18）
  --distance hellinger|jsd|aitchison|cosine
  --weight tfidf|count|proportion|binary
  --embedding ca|mds
  --cluster-threshold F
  --center 吧名                # 手动指定中心吧（留空=几何重心）
  --axes "吧A,吧B,..."         # 自定义坐标轴，任意多个
  --dims N                     # 非降维维度数（0=自动 2×吧数）
  --min-share F                # 稀有成分剔除阈值（默认 0.02）
  --min-count N
  --centrifugality-k F         # 离心度阈值 k（默认 3.0）
```

API：`POST /api/v1/collect/family`，请求体字段同名（`center_forum` / `forums` / `axes` / `dims` / `distance_metric` / `weight` / `embedding_method` / `cluster_threshold` / `manual_center` / `min_share` / `min_count` / `centrifugality_k`）。

**约束**：`forums` 最多 30 个、`discover` 最多 30；成员吧并发采集上限 4；`sample_per_forum` 取值 0..12000；少于 2 个可用吧返回 400；成员吧全部失败返回 502。

---

## 8. 复现方式

本文所有实测数字可用如下方式复现（依赖已安装的 `.venv`）：

```python
import sys; sys.path.insert(0, "src")
from tieba_analytics.models import ForumMemberSample, FollowForumRecord, UserProfile
from tieba_analytics.analytics.affinity import (
    build_composition_table, filter_top_components, axis_projection,
    correspondence_analysis, geometric_center, distance_matrix,
    pairwise_affinity, analyze_affinity,
)

def mk(spec):
    """spec: {吧名: {关注吧: 人数}} -> {吧名: [ForumMemberSample]}"""
    res = {}
    for forum, members in spec.items():
        samples, idx = [], 0
        for fname, cnt in members.items():
            for _ in range(cnt):
                idx += 1
                samples.append(ForumMemberSample(
                    profile=UserProfile(portrait=f"tb.1.{forum}.{idx}"),
                    target_forum_level=10,
                    followed_forums=[FollowForumRecord(
                        user_key=f"u{idx}", fname=fname, level=10, exp=1000)],
                    weight=1.0))
        res[forum] = samples
    return res

# 圈内对立场景（第 6 节）
SPEC = {
    "C": {"A": 70, "B": 65, "Steam": 80, "X": 50},
    "A": {"C": 120, "Steam": 60, "X": 40, "B": 0},
    "B": {"C": 115, "Steam": 55, "Y": 45, "A": 0},
}
S = mk(SPEC); T = set(SPEC)
axes = ["A", "B", "C"]
ax = build_composition_table(S, level_to_valid=1, exclude_self=False,
                             min_component_share=0.0, min_component_count=0)
print(axis_projection(ax, axes))          # 对角线恒 0，A/B 互为 0
```

回归测试：`.venv/Scripts/python.exe -m pytest -q`（当前 450 passed）

---

## 9. 决策记录表（待填）

| 决策点 | 选定方案 | 决策者 | 日期 | 备注 |
|---|---|---|---|---|
| 1 成员吧入维度 | **A（主表保持排除）** | 已定案 | 2026-12-05 | 外部主表排除成员吧；内部互关与对立由 `axis_table` 独立提取 `internal_follow_matrix` / `internal_relations` |
| 2 维度数缩放 | **改进版 B（次线性 20~60 维）** | 已定案 | 2026-12-05 | `auto_dimension_count` = `clamp(round(12 + 12*ln(N)), 20, 60)`；`filter_top_components` 改用行归一化每吧 Top-m 保底 + 宏平均区分度排序 |
| 3 手动换中心语义 | **B + 相对视角字段** | 已定案 | 2026-12-05 | 底层距离/降维矩阵不变；新增 `distance_to_center` 与 `axis_delta_from_center` |
| 4 `--axes` 对角线 | **投影层自身达标率 + 内部矩阵 `null`** | 已定案 | 2026-12-05 | 不改 `axis_table` 分母、不影响任何非对角数值；`axis_projection` 自身轴用 `target_forum_level >= level_valid` 达标率，避免对立双吧叠在原点；双轴时输出 `axis_polarity` |
| 5 中心敏感性 | **B + C（全维 Medoid + 边际 + 凝聚核）** | 已定案 | 2026-12-05 | 自动中心由 2D CA 质心改为全维距离 `medoid_center` 并输出 `center_margin`；同步输出内部互关入度最高的 `cohesion_hub`；CA 默认等行质量归一化 |
| 6 小吧噪声 | **B + D（标注样本量 + 噪声底 + Hellinger）** | 已定案 | 2026-12-05 | `centrifugality` 升级为 LOO 质心，默认度量统一为 `hellinger`，输出 `valid_members` / `sampling_noise_floor` / `low_sample_warning` / `belongingness` / 三级 `status` |

**决策后需同步修改的位置**：
- `src/tieba_analytics/analytics/affinity.py`（核心算法）
- `src/tieba_analytics/cli.py`（CLI 参数与帮助文本）
- `src/tieba_analytics/api/app.py`（`FamilyAnalyzeRequest` 校验）
- `src/tieba_analytics/reporting/report_generator.py`（报告渲染）
- `src/tieba-analytics-frontend/frontend/src/types/api.ts`（`FamilyReport` 类型）
- `src/tieba-analytics-frontend/frontend/src/api/mockData.ts`（演示数据）
- `docs/API.md` + `README.md`（文档）
- `tests/test_affinity.py` 等（回归测试，**改算法必须同步改测试**）
