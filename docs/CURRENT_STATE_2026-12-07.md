# 当前状态记录（2026-12-07）

本文只记录**已实测的事实、代码现状、以及遇到的具体问题**，不包含方案构想。

---

## 一、性能改造：已生效

改造来源：另一个 Agent 的性能优化，已覆盖到本地文件。

### 1.1 全局串行锁已移除

**文件**：`src/tieba_analytics/collector/gateway.py`

**改造前** `_SessionNetCore.req2res`：

```python
async with self._lock:
    return await session.request(...)
```

**改造后**：`_lock` 属性不再存在，直接 `return await session.request(...)`。

### 1.2 实测并发效果

运行时验证（16 个并发 `get_member_users` 请求）：

```
net_core: HttpCore
has _lock attr: False
CONC 16 requests: 16成功 0.71s  => 22.4 req/s
```

作为对照，该脚本注释推算串行需约 9.6 秒。

### 1.3 其他已生效改动

| 项 | 改造前 | 改造后 |
|---|---|---|
| `config.max_concurrency` | 12 | 32 |
| `config.rate_limit_per_sec` | 8.0 | 40.0 |
| `config.panel_max_concurrency` | 无 | 6 |
| `config.panel_rate_limit_per_sec` | 无 | 6.0 |
| `fetch_follow_forums(rn)` | 50 | 200 |
| `ForumAnalyzeRequest.enrich_profile` | 无此字段 | 默认 False |
| `/home/get/panel` 会话 | 每次新建 | `_panel_session` 持久化连接池 |

### 1.4 实测速率对比

| 阶段 | 每人耗时 | 1000 人耗时 |
|---|---|---|
| 改造前（最初） | 40 秒 | 约 11 小时 |
| 仅修 rn=50→200 | 1.43 秒 | 约 24 分钟 |
| 完整改造后 | **0.073 秒** | **73 秒** |

实测样本：精神分析吧 1000 人，73 秒，其中 921 人有公开关注（92%）。

### 1.5 enrich_profile 的实测差异

| 配置 | 每人耗时 | 请求数/人 |
|---|---|---|
| `enrich_profile=False` | 0.11 秒 | 1.4 |
| `enrich_profile=True` | 0.15 秒 | 2.4 |

样本：bangdream 吧 50 人。

---

## 二、已发现并修复的 Bug：user_id=0 污染数据

### 2.1 问题

成员列表（`get_member_users`）返回的 `UserProfile` 中 `user_id` 常为 **0**，只有 `user_name` 和 `portrait` 有值。

改造前调用方写法：

```python
follow_id_arg: str | int = prof.user_id or prof.portrait or prof.user_name
```

`user_id=0` 是假值，会继续向后取 `portrait`。但实测发现更严重的问题：

### 2.2 实测证据

```
我的 uid: 2470385096 名字: 频珐
id=0 返回:  55 条
我的 uid 返回: 55 条
完全相同: True
```

**`get_follow_forums(0)` 返回的是 BDUSS 所属账号（当前登录用户）的关注列表**，不是目标用户的。

### 2.3 影响范围

同一条链路的 4 个调用点都受影响：

| 文件 | 行号（改造前） |
|---|---|
| `collector/forum_collector.py` | 367（`follow_id_arg`）、351（`enrich_id_arg`） |
| `collector/user_collector.py` | 543 |
| `collector/history_collector.py` | 303 |
| `collector/activity_history.py` | 1020 |

### 2.4 已做的修复

**调用方**统一改为排除 0：

```python
follow_id_arg: str | int = (
    prof.user_id if prof.user_id and prof.user_id > 0 else ""
) or prof.portrait or prof.user_name
```

**`fetch_follow_forums` 入口**增加防护：

```python
if isinstance(id_arg, int) and id_arg <= 0:
    logger.warning(...)
    id_arg = (user_name_hint or "").strip() or ""
elif isinstance(id_arg, str) and not id_arg.strip():
    id_arg = (user_name_hint or "").strip() or ""
if not id_arg:
    logger.warning("fetch_follow_forums(%r) 无任何可用身份，跳过", user_key)
    return [], True
```

### 2.5 修复后实测

```
fetch_follow_forums('k1') 收到无效 uid=0，改用用户名/portrait 查询
uid=0（应改用用户名）: 0条 hidden=True 来源={}
uid=0 无 hint（应跳过）: 0条 hidden=True 来源={}
```

不再返回当前登录账号的 55 条数据。

---

## 三、未解决的问题：/home/get/panel 接口降级

### 3.1 曾经可用的实测记录

改造前（约 2026-12-06 22:30），同一接口返回完整 `data.honor.grade`：

```
wkyyaaa 裸请求: HTTP 200 no=0 err=成功 grade=3
Q2336943849: HTTP 200 no=0 err=成功 grade=1
shhpju: HTTP 200 no=0 err=成功 grade=2
```

`grade` 结构：

```json
{"6": {"count": 5, "forum_list": ["某个吧", "另一个吧"]},
 "7": {"count": 5, "forum_list": ["..."]},
 "8": {"count": 1, "forum_list": ["..."]}}
```

当时 `梦影仙踪001` 返回：

```
honor_grade -> {'6': 2, '7': 2, '8': 2}
   Lv6: ['...', 'thebazaar']
   Lv7: ['影之诗', '...']
   Lv8: ['新影之诗', 'vr吧']
```

### 3.2 当前实测结果（2026-12-07 12:40 之后）

同一请求，4 个不同用户，全部只返回两个字段，**没有 honor**：

```
梦影仙踪001: no=0 keys=['tb_vip', 'followed_count']
wkyyaaa:     no=0 keys=['tb_vip', 'followed_count']
Q2336943849: no=0 keys=['tb_vip', 'followed_count']
shhpju:      no=0 keys=['tb_vip', 'followed_count']
```

完整响应体：

```json
{"no":0,"error":"成功","data":{"tb_vip":false,"followed_count":0}}
```

注意 `no=0`（成功）且 `error="成功"`，不是报错，只是缺少 `honor` 字段。

### 3.3 已排除的因素

用同一用户测试 4 种请求头组合，结果完全一致（都是 `honor=False`）：

| 请求头组合 | 结果 |
|---|---|
| 仅 User-Agent + Cookie | `honor=False keys=['tb_vip','followed_count']` |
| 加 `X-Requested-With: XMLHttpRequest` | 同上 |
| 再加 `Referer: https://tieba.baidu.com/home/main?un=...` | 同上 |
| 再加 `Accept: application/json, text/javascript, */*; q=0.01` | 同上 |

### 3.4 与代码无关的证据

改造前的 `fetch_honor_grade` 实现（每次新建 Session）与改造后的实现（`_panel_session` 持久化连接池）**都返回空**。直接用 `aiohttp` 裸请求也一样。

### 3.5 当前影响

- `fetch_honor_grade` 返回 `{}`
- `fetch_follow_forums` 的兜底分支 `if not records and user_name_hint` 执行后无数据
- 隐藏关注用户（实测约占 38-39%）拿不到任何关注吧数据
- 整体覆盖率为公开关注用户的比例

实测覆盖率（齐泽克吧，改造后）：`有关注=183(61%)`。

---

## 四、当前代码状态

### 4.1 测试

```
473 passed, 1 skipped, 20 warnings, 5 subtests passed
```

### 4.2 家族统计脚本

文件：`family_job.py`

当前配置：

```python
cfg = TiebaConfig(bduss=BDUSS, proxy=None, proxy_bypass=True,
                  max_concurrency=32, rate_limit_per_sec=40.0, request_timeout=180.0)
...
meta, samples = await svc.forum_composition(
    name, strategy="member_list", pages=500,
    level_to_out=1, level_to_valid=1, max_members=12000,
    follow_forum_pages=5, refresh=False, restart=False,
    enrich_profile=False,
)
await asyncio.gather(*[one(n) for n in FORUMS])   # 45 个吧并行
```

### 4.3 并行 vs 串行实测

4 个吧各 300 人：

| 模式 | 耗时 |
|---|---|
| 并行（`asyncio.gather`） | 98 秒 |
| 串行（推算） | 299 秒 |

### 4.4 数据库现状

```
forum_snapshots: 7 条（多为空壳吧 0 成员）
collection_partial_samples: 0 条
```

---

## 五、已知的其他事实

### 5.1 空壳吧

部分贴吧（如 `千早爱音厨`、`丰川祥子内鬼`、`喵梦吐槽`、`纯田真奈吐槽`）存在 fid 但无成员列表页，`get_member_users` 抛 `IndexError: list index out of range`。当前代码识别为「0 名成员」返回空快照。

### 5.2 成员列表分页不连续

实测「精神分析」吧第 34 页返回 `IndexError`（同时 `err=(302,'Found')`、`total_page=0`），但第 40 页仍有数据。当前 `fetch_pages` 对 `None` 页跳过并继续。

### 5.3 aiotieba rn 上限

`get_follow_forums` 的 `check_rn` 限制为 1..200。`rn=400` 会触发警告 `rn=400 is out of range [1, 200]` 并按 200 处理。

参考：旧 Java 项目 `untitled` 用 `page_size=400` 直接打 HTTP，绕过该校验。

### 5.4 依赖弃用警告

`aiohttp` 提示 `enable_cleanup_closed ignored because ... fixed in Python version sys.version_info(major=3, minor=13, micro=5...)`。

---

## 六、复现命令

### 6.1 验证并发（无锁）

```bash
.venv/Scripts/python.exe - <<'PY'
import asyncio, sys, time
sys.path.insert(0, "src")
from tieba_analytics.config import TiebaConfig
from tieba_analytics.collector.gateway import TiebaGateway

B = "<BDUSS>"
async def main():
    cfg = TiebaConfig(bduss=B, proxy=None, proxy_bypass=True,
                      max_concurrency=32, rate_limit_per_sec=40.0, request_timeout=60.0)
    async with TiebaGateway(cfg) as gw:
        net = gw._client._http_core
        print("has _lock attr:", hasattr(net, "_lock"))
        c = gw._client
        t0 = time.time()
        rs = await asyncio.gather(*[gw.call(c.get_member_users, "bangdream", pn=p)
                                    for p in range(1, 17)])
        print(f"16 requests: {time.time()-t0:.2f}s")
asyncio.run(main())
PY
```

期望：`has _lock attr: False`，`16 requests` 约 0.7 秒。

### 6.2 验证 /home/get/panel

```bash
.venv/Scripts/python.exe - <<'PY'
import asyncio, ssl, aiohttp
B = "<BDUSS>"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
async def main():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
    conn = aiohttp.TCPConnector(ssl=ctx)
    h = {"User-Agent": UA, "Cookie": "BDUSS=" + B}
    async with aiohttp.ClientSession(connector=conn, trust_env=False) as s:
        async with s.get("https://tieba.baidu.com/home/get/panel",
                         params={"un": "wkyyaaa"}, headers=h,
                         timeout=aiohttp.ClientTimeout(total=25)) as r:
            print(await r.text())
asyncio.run(main())
PY
```

当前期望输出：`{"no":0,"error":"成功","data":{"tb_vip":false,"followed_count":0}}`
（曾经还会带 `data.honor.grade`）

### 6.3 验证 user_id=0 污染

```bash
.venv/Scripts/python.exe - <<'PY'
import asyncio, sys
sys.path.insert(0, "src")
from tieba_analytics.config import TiebaConfig
from tieba_analytics.collector.gateway import TiebaGateway
B = "<BDUSS>"
async def main():
    cfg = TiebaConfig(bduss=B, proxy=None, proxy_bypass=True,
                      max_concurrency=32, rate_limit_per_sec=40.0, request_timeout=60.0)
    async with TiebaGateway(cfg) as gw:
        c = gw._client
        me = await gw.call(c.get_self_info)
        r0 = await gw.call(c.get_follow_forums, 0, pn=1, rn=200, allow_soft_errors=True)
        rme = await gw.call(c.get_follow_forums, me.user_id, pn=1, rn=200, allow_soft_errors=True)
        a = set(x.fname for x in (getattr(r0, "objs", None) or []))
        b = set(x.fname for x in (getattr(rme, "objs", None) or []))
        print("id=0 条数:", len(a), "我的uid 条数:", len(b), "完全相同:", a == b)
asyncio.run(main())
PY
```

当前期望：`完全相同: True`（说明 aiotieba 把 0 当成当前登录用户）
