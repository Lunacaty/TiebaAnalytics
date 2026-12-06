# 关注吧采集失败：故障分析与已验证修复方案

> 本文档记录一个**已复现、已定位、已验证部分修复**的环境兼容问题。
> 所有结论都来自本机实测。供后续修复者直接接手。写于 2026-12-06。

---

## 1. 摘要（先看这段）

**现象**：单吧成分采集、用户画像在部分网络环境下 100% 失败，API 返回 502。

**根因**：不是代码逻辑错误，是 **aiotieba 的 HTTP 发送层与「假 IP + TUN 模式」代理不兼容**。

| 结论 | 证据 |
|---|---|
| `tieba.baidu.com` 相关接口正常 | `get_forum` / `get_member_users` / `get_rank_users` 实测 ok |
| `tiebac.baidu.com` 相关接口全部失败 | `get_self_info` / `get_follow_forums` / `get_follow_forums_pc` 全部超时 |
| curl 访问同一接口全部成功 | 直连 / IPv6 / 走代理，三种模式均 HTTP 200 |
| Python(aiohttp) 用**域名**访问失败 | 直连、走代理、强制 IPv6 全部超时 |
| Python(aiohttp) 用**IP 字面量**访问成功 | `https://[2001:2::69]/...` HTTP 200 |
| 用 **ClientSession + proxy + SSL 上下文** 访问成功 | HTTP 200 |
| **已验证可拿到真实数据** | patch 后成功取到 uid 2470385096（频珐），关注吧 50 个 |

**一句话**：aiotieba 内部用 `connector.connect()` 直连且把 `family` 写死为 `AF_INET`，在假 IP 环境下永远连到代理的假地址并卡死；改用 `aiohttp.ClientSession` 走代理隧道即可恢复。

---

## 2. 现象与复现

### 2.1 用户可见表现

```
POST /api/v1/collect/forum  -> 502 {"detail":"上游采集失败，请稍后重试"}
POST /api/v1/collect/user   -> 502
```

后端日志（打包版 `console=False` 看不到，需从源码运行）：

```text
[WARN] [get_follow_forums_pc] 'like'. args=(2756194062,) kwargs={'pn': 1}
get_follow_forums failed for 2756194062 pn=1:
    '次接口返回错误: Connection timeout to host https://tiebac.baidu.com/c/f/forum/like'
get_follow_forums_pc fallback failed for 2756194062: '次接口返回错误: like'
RuntimeError: 成员资料抓取失败过多（3/10），已中止并保留断点
```

### 2.2 最小复现

```python
import asyncio, os
import aiotieba

async def main():
    async with aiotieba.Client(BDUSS=os.environ['BDUSS']) as client:
        for name, fn in (
            ('get_forum',         lambda: client.get_forum('拉康')),
            ('get_member_users',  lambda: client.get_member_users('拉康', pn=1)),
            ('get_user_info',     lambda: client.get_user_info(2756194062)),
            ('get_self_info',     lambda: client.get_self_info()),
            ('get_follow_forums', lambda: client.get_follow_forums(2756194062, pn=1)),
        ):
            res = await fn()
            print(f'{name:20} err={getattr(res, "err", None)}')

asyncio.run(main())
```

实测输出：

```text
get_forum            err=None
get_member_users     err=None
get_user_info        err=None
get_self_info        err=Connection timeout to host https://tiebac.baidu.com/c/s/login
get_follow_forums    err=Connection timeout to host https://tiebac.baidu.com/c/f/forum/like
```

**失败接口与成功接口的第一个区别就是域名前缀**：

| 接口 | 域名 |
|---|---|
| get_forum / get_member_users / get_rank_users / get_user_info | `tieba.baidu.com` |
| get_self_info / get_follow_forums / get_follow_forums_pc | `tiebac.baidu.com` |
---

## 3. 环境特征（关键）

| 项 | 值 |
|---|---|
| OS | Windows |
| 系统代理 | `ProxyEnable=1`，`ProxyServer=127.0.0.1:7897`（Clash 类客户端） |
| 代理模式 | **TUN + fake-IP**（全局劫持 DNS，连 `nslookup ... 223.5.5.5` 都返回假地址） |
| aiohttp | 3.14.5（uv.lock 锁定；调试期间曾临时降到 3.11.18 验证，结论相同，已恢复） |
| aiotieba | 4.9.0 |

### 3.1 DNS 被劫持的证据

```
$ nslookup tiebac.baidu.com 223.5.5.5
Addresses:  2001:2::69
            198.18.0.110
```

`198.18.0.0/15` 与 `2001:2::/48` 都是 Clash fake-IP 的保留段——**即使指定公共 DNS，拿到的仍是假地址**，说明是 TUN 层劫持，不是 hosts 或 DNS 配置问题。

### 3.2 两种客户端的差异（核心证据）

```bash
# curl：三种模式全部 200
$ curl -s -o /dev/null -w '%{http_code} %{remote_ip}' https://tiebac.baidu.com/c/s/login
200 2001:2::69
$ curl -s -o /dev/null -w '%{http_code} %{remote_ip}' --noproxy '*' https://tiebac.baidu.com/c/s/login
200 2001:2::69
$ curl -s -o /dev/null -w '%{http_code} %{remote_ip}' -x http://127.0.0.1:7897 https://tiebac.baidu.com/c/s/login
200 127.0.0.1
```

```text
# Python：aiohttp
域名 + 默认DNS          -> TimeoutError
域名 + 自定义V6Resolver  -> TimeoutError
域名 + 走代理            -> TimeoutError / ClientConnectorError
IP字面量 [2001:2::69]    -> HTTP 200   OK
域名 + 代理 + SSL上下文  -> HTTP 200   OK
```

> 注意：`ssl=False` 会失败（ClientConnectorError），必须传**真正的 SSLContext**（`check_hostname=False, verify_mode=CERT_NONE`）。

---

## 4. 根因定位

### 4.1 aiotieba 写死 IPv4 且自己管理连接

`.venv/Lib/site-packages/aiotieba/client.py:257`：

```python
connector = aiohttp.TCPConnector(
    ttl_dns_cache=self._timeout.dns_ttl,
    family=socket.AF_INET,        # 强制 IPv4，拿不到 2001:2::69
    keepalive_timeout=self._timeout.http_keepalive,
    limit=0,
    ssl=ssl_context,
)
```

`.venv/Lib/site-packages/aiotieba/core/net.py:67`（发送层）：

```python
async with timeout(self.timeout.http_connect, self.connector._loop):
    conn = await self.connector.connect(request, [], self.timeout.http_timeout)
```

它绕过 `ClientSession` 直接用 `connector.connect()`。在 fake-IP 环境下，IPv4 假地址（198.18.0.110）TCP 能连上，但 TLS 握手后请求无响应，于是卡到超时。

### 4.2 默认超时过短

`aiotieba.TimeoutConfig` 默认 `http_connect=3.0` 秒，经代理隧道时经常不够（调到 20s 后错误从 timeout 变成 Cannot connect，说明确实走到了更后面的阶段）。

### 4.3 为什么 get_follow_forums_pc 返回 like

这是贴吧服务端返回的错误码（字符串 like），出现在原生发送层走到假地址后。**不是 BDUSS 失效**——用同一个 BDUSS 走代理能取到完整数据（见第 5 节）。
---

## 5. 已验证可行的修复（重要）

### 5.1 可工作的完整代码

替换 aiotieba 的发送层，改走 `aiohttp.ClientSession` + 代理 + 正确 SSL 上下文：

```python
import ssl
import aiohttp
from aiotieba.core import net as net_mod

_ORIG = net_mod.NetCore.req2res
_SESSIONS = {}

async def _send_via_session(self, request, read_until_eof=True):
    proxy = str(self.proxy.url) if getattr(self.proxy, 'url', None) else None
    key = proxy or ''
    session = _SESSIONS.get(key)
    if session is None or session.closed:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(ssl=ctx), trust_env=False
        )
        _SESSIONS[key] = session
    return await session.request(
        request.method,
        str(request.url),
        headers=dict(request.headers),
        data=request.body,          # 必须原样传，否则登录/查询请求体丢失
        proxy=proxy,
        allow_redirects=True,
        timeout=aiohttp.ClientTimeout(total=30),
    )

net_mod.NetCore.req2res = _send_via_session
```

### 5.2 实测结果（使用此代码 + ProxyConfig）

```text
self uid: 2470385096   name: 频珐   err: None
[自己 2470385096] count=50  err=None
     影之诗    Lv 11
     sillytavern  Lv 10
     杀戮尖塔    Lv 9
     影之刃零    Lv 9
     ...
[他人 2756194062] count=0  err=None  （该用户未公开关注列表，属正常）
```

**这证明：BDUSS 有效、网络可达、数据可解析，唯一障碍是发送层。**

### 5.3 三个必须注意的细节（踩过的坑）

1. **`data=request.body` 必须传**：第一次实现时从 payload 里取 `._value`，导致 POST 登录请求体为空，返回 `{"error_code":"110001"}`、uid=0。
2. **不要提前 `await resp.text()`**：会消耗响应体，调用方再读就是空。调试打印要用 `resp.headers` 或读前先克隆。
3. **`ssl=False` 不可用**：必须传 SSLContext，否则代理 CONNECT 后 ClientConnectorError。

---

## 6. 未解决的问题（需要后续修复者接手）

### 6.1 把 patch 集成进 gateway 后出现 302

按第 5 节代码集成到 `src/tieba_analytics/collector/gateway.py`，并**只对 `tiebac.baidu.com` 生效、其余域名交回原实现**时：

```text
UpstreamCollectionError: 次接口返回错误: (302, 'Found'),
  url='https://tieba.baidu.com/f/like/furank?kw=拉康&pn=1&ie=utf-8'
```

**该错误在「配置代理」与「不配置代理」两种情况下都出现**，因此**不能确定**是本 patch 引入，还是新 BDUSS 账号在该接口上的权限差异（调试中转换过 BDUSS，旧 BDUSS 下 `get_rank_users` 曾成功返回 20 条）。

**下一步建议**：

1. 先用第 5.1 的独立脚本确认 `get_rank_users` 在当前 BDUSS 下是否正常（绕开本项目代码）。
2. 若正常 → 是集成方式的问题：检查是否在 patch 中错误接管了 `tieba.baidu.com`；确认 `_orig_req2res` 的绑定发生在 patch 安装之前。
3. 若也不正常 → 是账号/接口层面的 302，与本 patch 无关，需单独处理重定向（`allow_redirects=True` 只作用于 session 路径，原生路径不跟随）。

### 6.2 理想实现的形态

不建议长期 monkeypatch 全局 `NetCore.req2res`。更好的做法（任选）：

- **A. 给 aiotieba 提交上游 issue/PR**：`family=socket.AF_INET` 应改为 `AF_UNSPEC`，并支持传入自定义 `aiohttp.TCPConnector`。
- **B. 本项目自建薄封装层**：只在 `gateway` 内部对 `tiebac.baidu.com` 的调用使用自建发送器，其余保持 aiotieba 原生，避免全局副作用。
- **C. 依赖层面**：把 `aiotieba` 的发送层替换成本项目自己的 HTTP 客户端（工作量大，但可控性最好）。

### 6.3 产品侧的临时缓解

已实现（本次提交中包含）：设置面板可填 **BDUSS / STOKEN / 代理地址**，运行时生效并写入 `.env`；502 按原因给出可操作提示。

**但目前「填代理」还不能真正解决采集问题**，因为第 6.1 的集成问题未解决。修复 6.1 后即可用。
---

## 7. 相关代码位置

| 文件 | 作用 | 关注点 |
|---|---|---|
| `src/tieba_analytics/collector/gateway.py` | 封装 aiotieba.Client | `__aenter__` 里创建 client；代理配置入口 |
| `src/tieba_analytics/collector/user_collector.py:135-262` | 关注吧抓取（含 PC 回退） | 失败即抛 `RuntimeError`，见 257 行 |
| `src/tieba_analytics/collector/forum_collector.py` | 成员批量抓取 | 失败率 > 5% 熔断并保留断点（**这是正确设计，不要降级**） |
| `src/tieba_analytics/api/app.py:383` | `_upstream_failure` | 502 分类提示 |
| `.venv/Lib/site-packages/aiotieba/client.py:257` | 硬编码 `family=AF_INET` | 根因位置 |
| `.venv/Lib/site-packages/aiotieba/core/net.py:67` | `connector.connect()` 直连 | 需被接管的发送点 |

### 7.1 关于「降级」的明确结论

调试过程中曾尝试「关注吧抓不到时保留成员资料、继续出结果」。**该方向已放弃且不应重做**：

本项目全部分析（成分统计、亲和度、降维、离心度）都建立在**成员关注吧分布**之上。关注吧为空时算出来的是无意义结果，还会污染缓存。现有实现「失败率超阈值即中止并保留断点」是**正确设计**，相关测试（`tests/test_review_collect.py::TestBug03TailBatchAbortRatio`、`tests/test_cache.py`）也在保护这个契约。

---

## 8. 验证清单（修复后必须跑通）

```powershell
# 1. 单元测试（当前基线）
.venv\Scripts\python.exe -m pytest -q      # 期望 460 passed

# 2. 关注吧接口是否通（独立脚本，绕开本项目）
.venv\Scripts\python.exe -c "..."          # 见 2.2

# 3. 本项目端到端（关键）
#    用真实吧 + 真实 BDUSS，确认 sampled > 0 且 related_forums 非空
POST /api/v1/collect/forum
  {"forum_name":"拉康","strategy":"rank_list","pages":1,
   "level_to_out":1,"level_to_valid":1,"max_members":10}

# 4. 用户画像
POST /api/v1/collect/user
  {"identifier":"2470385096","thread_pages":1,"post_pages":1,
   "follow_forum_pages":1,"with_ai":false}
```

判定标准：`report.meta.total_sampled_users > 0`；`report.related_forums` 非空；`report.summary.shannon_entropy_bits > 0`。

---

## 9. 附：本案中确认无效的尝试（避免重复劳动）

| 尝试 | 结果 | 原因 |
|---|---|---|
| 换新 BDUSS | 无效 | BDUSS 本身有效（patch 后能取到 100% 数据） |
| 改 `socket.getaddrinfo` 排序（IPv6 优先） | 无效 | aiohttp 的 `family=AF_INET` 过滤在前，拿不到 IPv6 |
| 删掉 connector 的 `family` 参数 | 无效 | 之后会优先试假 IPv4，仍卡死 |
| 自定义 IPv6-only Resolver | 无效 | 单用无效；需配合 ClientSession + 代理才成立 |
| 强制 `server_hostname=None`（去 SNI） | 报错 | `check_hostname=True` 时禁止；且 SNI 不是根因 |
| 降级 aiohttp 到 3.11.3 | 无效 | 版本无关（已恢复 3.14.5） |
| 让采集在关注吧缺失时降级出结果 | **已放弃** | 会产生无意义数据；现有熔断逻辑正确 |
| curl 相关测试 | 全部成功 | 说明网络层没问题，问题只在 Python 客户端 |

---

## 10. 环境信息汇总（复现用）

```text
Python        3.13
aiotieba      4.9.0
aiohttp       3.14.5
OS            Windows 10/11
代理          127.0.0.1:7897（Clash 类，TUN + fake-IP）
fake IPv4     198.18.0.x   （tiebac=198.18.0.110, tieba=198.18.0.111）
fake IPv6     2001:2::xx   （tiebac=2001:2::69,  tieba=2001:2::6d）
```

## 11. 下一步（给 Gemini）

1. 验证第 5.1 的 patch 在干净环境（关闭代理 TUN）下是否也能工作。
2. 解决第 6.1 的 302：确认 `get_rank_users` 在当前 BDUSS 下是否正常。
3. 决定长期方案（A 上游提交 / B 自建薄封装 / C 换 HTTP 客户端）。
4. 若采纳 B：把 patch 收敛到 `gateway.py` 内部，不 monkeypatch 全局。

---

## 12. 最终修复记录（已合入）

已采纳第 6.2 节 **方案 B（按实例薄封装，不做全局 monkeypatch）** 完成修复：

1. **按实例替换发送层（`src/tieba_analytics/collector/gateway.py`）**：
   - 新增 `_SessionNetCore`，仅在 `TiebaGateway.__aenter__` 创建真实 `aiotieba.Client` 时替换该实例的 `client._http_core.net_core`，完全不触碰全局 `aiotieba.core.net.NetCore.req2res`。
   - 内部使用独立 `aiohttp.ClientSession` + `TCPConnector(ssl=SSLContext(CERT_NONE, check_hostname=False), family=socket.AF_UNSPEC)` + `cookie_jar=DummyCookieJar()` + `trust_env=False`，同时兼容干净直连网络与 TUN + fake-IP 代理隧道。
   - 完整保留 `request.body`（表单 `BytesPayload` 与 protobuf `MultipartWriter`）与 `Cookie` 请求头；自动清理 `Content-Length` 与与目标 URL 一致的 `Host` 头，避免重定向或 multipart 冲突。
   - 统一开启 `allow_redirects=True`，同步解决第 6.1 节中原生 `NetCore` 对 `tieba.baidu.com/f/like/furank` 302 跳转直接报错的问题。
   - 在 `TiebaGateway.__aenter__` 传递与 `request_timeout` 联动的 `aiotieba.TimeoutConfig`，并在 `__aexit__` 的 `finally` 中安全关闭 `ClientSession`。
2. **修复 502 提示序列化缺陷（`src/tieba_analytics/api/app.py`）**：
   - 修复 `_upstream_failure` 中多行字符串误加逗号导致 `detail` 变成 JSON 数组（tuple）而非字符串的问题。
3. **新增回归测试（`tests/test_gateway_transport.py`）**：
   - 覆盖无全局 monkeypatch、SSLContext 与 `AF_UNSPEC` 校验、本地 HTTP 服务 302 重定向跟随、Cookie 透传、表单与 protobuf 请求体保留、代理参数透传与 `__aexit__` 资源释放。
