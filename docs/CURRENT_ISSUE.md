# 当前问题记录（纯描述，不含方案）

> 记录时间：2026-12-06
> 代码基线：提交 422e357 + chat/TiebaAnalytics-updated.zip 覆盖后
> 本文只描述观察到的事实，不包含结论性建议。

---

## 1. 环境与基线

| 项 | 值 |
|---|---|
| 代码版本 | 覆盖 zip 后（该 zip 基于提交 422e357）|
| 后端测试 | 463 passed（`pytest -q`）|
| 前端构建 | `VITE_DESKTOP=1 npm run build` 退出 0 |
| Python | 3.13，aiotieba 4.9.0，aiohttp 3.14.5 |
| 代理 | 系统代理 127.0.0.1:7897，TUN + fake-IP 模式 |
| BDUSS | 登录验证通过：`get_self_info` 返回 `user_id=2470385096`、`err=None` |

已覆盖的改动文件（10 个）：

```text
desktop/build.ps1
docs/TROUBLESHOOTING_FOLLOW_FORUMS.md
src/tieba-analytics-frontend/frontend/src/App.tsx
src/tieba-analytics-frontend/frontend/src/styles/global.css
src/tieba-analytics-frontend/frontend/src/styles/text-gradient.css
src/tieba-analytics-frontend/frontend/src/themes/ThemeStage.tsx
src/tieba-analytics-frontend/frontend/src/themes/registry.ts
src/tieba_analytics/api/app.py
src/tieba_analytics/collector/gateway.py
tests/test_gateway_transport.py（新增）
```

`gateway.py` 中已存在 `_SessionNetCore` 类（替换 `aiotieba.core.net.NetCore`），
其包含：`family=socket.AF_UNSPEC`、`allow_redirects=True`、显式 `SSLContext`、
`trust_env=False`、`DummyCookieJar`。

---

## 2. 观察到的失败现象

### 2.1 触发命令

```python
cfg = TiebaConfig(bduss=<有效BDUSS>, proxy='http://127.0.0.1:7897', max_concurrency=1)
async with TiebaGateway(cfg) as gw:
    col = ForumCollector(gw)
    meta, samples = await col.collect_forum_composition(
        '拉康', strategy='rank_list', pages=1,
        level_to_out=1, level_to_valid=1, max_members=10)
```

### 2.2 结果

```text
conc=1 失败 RuntimeError 成员资料抓取失败过多（3/10），已中止并保留断点
conc=4 失败 RuntimeError 成员资料抓取失败过多（3/10），已中止并保留断点
```

并发 1 与并发 4 均为 3/10 失败，失败数量一致。

### 2.3 失败成员

```text
2756194062
400048722
57943302
```

### 2.4 采集流程内的日志

```text
[WARN] [get_follow_forums] 次接口返回错误: (1, '用户未登录或登录失败，请重新登录账号')
get_follow_forums failed for 2756194062 pn=1: 次接口返回错误: (1, '用户未登录或登录失败，请重新登录账号')
get_follow_forums failed for 400048722 pn=1: 同上
get_follow_forums failed for 6683252405 pn=1: 同上
get_follow_forums failed for 6742968934 pn=1: 同上
get_follow_forums failed for 4846364609 pn=1: 同上
get_follow_forums failed for 161171686 pn=1: 同上
get_follow_forums failed for 57943302 pn=1: 同上
get_follow_forums failed for 4728445806 pn=1: 同上
get_follow_forums failed for 110266741 pn=1: 同上
get_follow_forums failed for 386351482 pn=1: 同上
get_follow_forums_pc fallback failed for 2756194062: 次接口返回错误: 'like'
get_follow_forums_pc fallback failed for 400048722: 次接口返回错误: 'like'
get_follow_forums_pc fallback failed for 57943302: 次接口返回错误: 'like'
RuntimeError: 成员资料抓取失败过多（3/10），已中止并保留断点
```

### 2.5 另一组日志（把成员逐个单独调用 fetch_follow_forums 时）

```text
get_follow_forums_pc fallback failed for None: 次接口返回错误: (210009, '系统错误')
FAIL <用户名>: RuntimeError 关注吧抓取失败（瞬态网络错误）: None
逐个调用: OK=0 FAIL=10
```

注意此处的 `for None`：传给 `fetch_follow_forums` 的 `id_arg` 为 `None`。

---

## 3. 同一调用在不同路径下的结果差异

对同一组用户 `2756194062 / 400048722 / 57943302`，同一 BDUSS、同一代理：

| 调用方式 | 结果 |
|---|---|
| 单独 `gw.call(client.get_follow_forums, uid, pn=1, rn=50, allow_soft_errors=True)` | `err=None`，`count=0` |
| 先 `gw.call(client.get_user_info, uid)` 再 follow | 同上，`err=None`，`count=0` |
| 在 `collect_forum_composition` 内部调用 | 抛异常 `(1, '用户未登录或登录失败，请重新登录账号')` |

即：**同样的客户端方法、同样的参数，单独调用返回空结果（无错误），
放进 `collect_forum_composition` 流程内则报「用户未登录」。**

同一时刻 `get_self_info` 返回 `err=None, user_id=2470385096`，登录态正常。

---

## 4. 其它已观察到的现象（未定位）

### 4.1 `302 Found`

在把发送层替换集成到 `gateway.py` 的早期尝试中，出现：

```text
UpstreamCollectionError: 次接口返回错误: (302, 'Found'),
  url='https://tieba.baidu.com/f/like/furank?kw=拉康&pn=1&ie=utf-8'
```

该 302 在「配置代理」与「不配置代理」两种情况下都出现过。
当前基线（含 `allow_redirects=True`）下未再复现此条，但未单独验证该接口。

### 4.2 关注吧为空与关注吧不可见无法区分

对 `2756194062` / `400048722` / `57943302` 单独调用时返回 `err=None, count=0`。
仅从返回值无法判断这三种情况：

- 该用户确实没有关注任何吧
- 该用户未公开关注列表
- 接口侧返回了空数据但未设 `err`

---

## 5. 复现所需信息

```text
吧名             拉康
策略             rank_list（get_rank_users）
pages            1
level_to_out     1
level_to_valid   1
max_members      10
代理             http://127.0.0.1:7897（TUN + fake-IP）
max_concurrency  1 或 4（结果相同）
```

```bash
E:/text/tieba-scholar/.venv/Scripts/python.exe -m pytest -q    # 463 passed
```

---

## 6. 相关代码位置（仅定位，不含改动）

| 文件 | 位置 | 内容 |
|---|---|---|
| `src/tieba_analytics/collector/gateway.py` | `_SessionNetCore` 类 | 替换 aiotieba 发送层 |
| `src/tieba_analytics/collector/gateway.py` | `TiebaGateway.__aenter__` | 安装 `_SessionNetCore` 到 `http_core.net_core` |
| `src/tieba_analytics/collector/gateway.py` | `SOFT_ERROR_HINTS` | 软错误关键词元组 |
| `src/tieba_analytics/collector/gateway.py` | `TiebaGateway.call` | 软错误仅当 `allow_soft_errors=True` 且命中关键词时返回 |
| `src/tieba_analytics/collector/user_collector.py` | `fetch_follow_forums` | 主接口 + PC 回退；末尾 `if network_error is not None and not pc_completed: raise` |
| `src/tieba_analytics/collector/forum_collector.py` | `collect_forum_composition` | 失败率 > 5% 时 `raise RuntimeError(...)` |
| `tests/test_gateway_transport.py` | 新增 | 发送层替换相关测试 |

---

## 7. 未验证项

- 失败用户的关注列表在贴吧网页端是否可见（未在浏览器核对）。
- `(1, '用户未登录或登录失败')` 与 `'like'` 两个错误码在贴吧侧的准确含义（未查证）。
- `400048722` / `2756194062` / `57943302` 是否为同一类账号（未统计更多样本）。
- 关闭代理 / 改为直连后是否仍出现同样失败（未测试）。
- `get_follow_forums` 对成功用户返回 50 条是否为单页上限（`rn=50`，未验证翻页）。
