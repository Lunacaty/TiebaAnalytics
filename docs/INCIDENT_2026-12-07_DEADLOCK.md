# 邦多利家族统计卡死事故：完整记录（2026-12-07）

本文只记录**实测现象、证据链、代码现状**，不含方案构想与建议。

---

## 零、一句话结论

任务在 **13:18:01** 升级到 Selenium 兜底层后，`_ensure_pool()` 里的 `run_in_executor(_create_one_driver)` **没有任何超时**，driver 创建永久挂起并持有 `_init_lock`；`_panel_semaphore` 的 6 个槽位被全部堵死，所有依赖 `honor_grade` 的成员处理无法推进，32 个吧的 `asyncio.gather` 永不返回。

---

## 一、事故时间线

| 时刻 | 事件 | 证据来源 |
|---|---|---|
| 13:10:18 | 任务启动 | `family_run.log` 首行 |
| 13:17 前后 | curl_cffi 层开始返回 degraded | 降级日志 |
| 13:18:01 | **降级 1**：curl_cffi → playwright | 日志原文 |
| 13:18:01 | **降级 2**：playwright → selenium | 日志原文 |
| 13:18:45 | 最后一个完成的吧 `mygo丰川祥子吐槽` | `family_run.log` |
| 13:28:34 | 最后一条 WARN 日志 | `family_stdout.log` |
| 13:40:41 | chromedriver.exe 下载完成（24.7 MB） | 文件 mtime |
| 13:29 ~ 14:21 | **53 分钟零进展** | 进度行数值完全冻结 |
| 14:21:51 | 最后一条进度日志 | `family_run.log` |
| 14:57:05 | 取证时进程已不存在 | `taskkill` 报「找不到进程」 |

有效采集仅 **18 分钟**（13:10–13:18），其余 53 分钟完全空转。

---

## 二、降级日志原文

从 `family_stdout.log`（GBK 编码）解码得到，共 2 条：

```
/home/get/panel 在 curl_cffi 后端连续触发静默降级，自动切换至 playwright 后端
/home/get/panel 在 playwright 后端连续触发静默降级，自动切换至 selenium 后端
```

即：**第一层与第二层在任务运行期间都失效了**，级联走到了第三层 Selenium。

---

## 三、卡死点的代码

### 3.1 `_ensure_pool` 无超时

`src/tieba_analytics/collector/panel_fetcher.py`（第 601-612 行）：

```python
async def _ensure_pool(self) -> None:
    if self._drivers is not None:
        return
    async with self._init_lock:                      # ← 进入后一直持有
        if self._drivers is not None:
            return
        self._executor = ThreadPoolExecutor(
            max_workers=self._pool_size, thread_name_prefix="panel-driver"
        )
        self._drivers = asyncio.Queue()
        loop = asyncio.get_running_loop()
        for _ in range(self._pool_size):
            drv = await loop.run_in_executor(   # ← 无 asyncio.wait_for
                self._executor, self._create_one_driver
            )
            self._created_drivers.append(drv)
            await self._drivers.put(drv)
```

`run_in_executor` 外面没有 `asyncio.wait_for`，线程内卡住则协程永久等待。

### 3.2 `_create_one_driver` 里的阻塞调用

`src/tieba_analytics/collector/panel_fetcher.py`（第 562-597 行）：

```python
def _create_one_driver(self) -> Any:
    from selenium import webdriver
    ...
    if self._driver_path:
        driver = webdriver.Chrome(service=Service(self._driver_path), options=opts)
    else:
        driver = webdriver.Chrome(options=opts)      # ← Selenium Manager 自动找 driver
    driver.set_page_load_timeout(max(self._timeout, 15.0))
    driver.set_script_timeout(max(self._timeout, 15.0))
    driver.get(_ORIGIN_URL)                          # ← 阻塞式整页加载
    ...
```

注意：`set_page_load_timeout` 与 `set_script_timeout` **只对已建好的 driver 生效**，对 `webdriver.Chrome()` 的**创建过程**不起作用。

### 3.3 信号量被堵死

`src/tieba_analytics/collector/gateway.py`（第 355-359 行）：

```python
async def _fetch_honor_grade_once(self, clean_name: str) -> dict[str, list[str]]:
    fetcher = self._ensure_panel_fetcher()
    async with self._panel_semaphore:        # ← 6 个槽位
        await self._panel_limiter.acquire()
        return await fetcher.fetch(clean_name)   # ← 内部走到 _ensure_pool 挂死
```

配置：`panel_max_concurrency = 6`、`panel_rate_limit_per_sec = 6.0`。

driver 创建挂起后，这 6 个槽位被永久占用，后续所有 panel 请求都在 `async with` 处排队。

### 3.4 上游的跨吧去重进一步放大

`src/tieba_analytics/collector/forum_collector.py`（第 405-440 行）：

```python
existing_fut = shared_inflight.get(ukey)
if existing_fut is not None:
    res = await asyncio.shield(existing_fut)     # ← 若 fut 永不完成，永久挂起
    ...
loop = asyncio.get_running_loop()
fut: asyncio.Future[...] = loop.create_future()
shared_inflight[ukey] = fut
try:
    res = await _fetch_member_uncached(prof)
    ...
    if not fut.done():
        fut.set_result(res)
except BaseException as exc:
    if not fut.done():
        fut.set_result(None)
    raise
finally:
    if shared_inflight.get(ukey) is fut:
        shared_inflight.pop(ukey, None)
```

`_shared_inflight` 是 `CollectionService` 的**实例级共享 dict**（`cache.py:220`），45 个吧共用同一份。

---

## 四、可观测现象与证据

### 4.1 进度数值完全冻结

`family_run.log` 每 15 秒写一行，53 分钟内逐字相同：

```
[13:33:49]   [在采 32 个] 素睦 934/1467 | mygo长崎素世 867/1038 | 百合包容 840/1016 | 新若叶睦 851/2155 | 百合吐槽 718/2314 | 八幡海铃 852/3529 | 高松灯吐槽 798/2923 | 要乐奈 1109/4870
[14:21:51]   [在采 32 个] 素睦 934/1467 | mygo长崎素世 867/1038 | 百合包容 840/1016 | 新若叶睦 851/2155 | ...
```

注意：脚本的 reporter 协程仍在运行（每 15 秒照样写日志），说明 **asyncio 事件循环没有崩溃**，只是没有采集任务能推进。

### 4.2 网络与数据库零变化

30 秒采样窗口：

| 指标 | 采样前 | 采样后 |
|---|---|---|
| `WARN` 日志行数 | 6059 | 6059 |
| `collection_partial_samples` | 17400 | 17400 |

### 4.3 CPU 几乎不增长

| 时刻 | CPU 累计 |
|---|---|
| 13:45 | 143.03 秒 |
| 14:21 | 146.37 秒 |

36 分钟只增加 **3.3 秒**，仅为 reporter 循环开销。

### 4.4 线程全部 idle

`py-spy dump --pid 34152`：

```
Thread 37252 (idle): "MainThread"          ← 停在 IocpProactor._poll
Thread 1428 (idle): "asyncio_0"
Thread 44388 (idle): "asyncio_1"
Thread 33600 (idle): "asyncio_2"
Thread 38436 (idle): "asyncio_3"
Thread 38548 (idle): "Tornado selector"
Thread 38212 (idle): "panel-driver_0"      ← ThreadPoolExecutor(max_workers=1)
```

`panel-driver_0` 的栈：

```
_worker (concurrent\futures\thread.py:90)
    work_queue: <_queue.SimpleQueue ...>
Thread.run (threading.py:994)
```

MainThread 原生栈：

```
ZwRemoveIoCompletion (ntdll.dll)
GetQueuedCompletionStatus (KERNELBASE.dll)
PyInit__overlapped (_overlapped.pyd)
...
```

进程共 **55 个线程**，py-spy 只能看到 7 个 Python 线程，其余 48 个为原生线程。

### 4.5 没有 chromedriver 进程

```
chromedriver.exe 文件：存在，24,667,648 字节，mtime 2026-12-07 13:40
chromedriver 进程数：0
```

进程 34152 的子进程数：**0**（playwright 的 node.exe 也已退出）。

`~/.cache/selenium/se-metadata.json` 的 mtime 在 14:03:20 仍在变动，说明 Selenium Manager 被反复调用但始终未返回。

### 4.6 连接状态

`netstat` 中该 PID：

```
TCP    [fdfe:dcba:9876::1]:3908   [2001:2::22]:443   CLOSE_WAIT
TCP    [fdfe:dcba:9876::1]:10724  [2001:2::22]:443   CLOSE_WAIT
TCP    [fdfe:dcba:9876::1]:14270  [2001:2::22]:443   CLOSE_WAIT
```

仅 3 个 `CLOSE_WAIT`，**没有任何到贴吧的活跃 ESTABLISHED 连接**。

---

## 五、事故后的复测结果（与事故期间不同）

### 5.1 事故后 curl_cffi 恢复正常

事故取证后（14:13 之后）单独测试：

```
wkyyaaa -> {'6': 2, '7': 2, '8': 1}
Q2336943849 -> {'8': 1}
active tier: 0  degraded: 0
```

`active tier: 0` 表示停在第一层，`degraded: 0` 表示无降级。

### 5.2 事故后 45 并发压测正常

```
BDUSS len: 192
45并发 honor_grade: 45成功 0超时 0.9s
```

### 5.3 裸 curl_cffi 直连正常

```
wkyyaaa: HTTP 200 7931B 0.7s
   no=0 keys=['name', 'identity', 'name_show', ...] honor=YES
   grade={'6': 2, '7': 2, '8': 1}
Q2336943849: HTTP 200 2838B 0.4s
   honor=YES grade={'8': 1}
```

### 5.4 对比说明

事故期间（13:17-13:18）panel 接口**确实连续降级**，事故后（14:13 之后）**完全正常**。

同一账号、同一网络，仅时间不同，结果不同。

---

## 六、贴吧侧的风控表现

### 6.1 首页被拦截

Selenium 访问 `https://tieba.baidu.com/`：

```
URL:   https://tieba.baidu.com/
TITLE: 百度安全验证
HTML:  10,771 字节
```

可见文本：

```
百度安全验证 请完成验证 校验失败，请重试一次 拖动滑块匹配图案 刷新 反馈
```

加载的脚本：

```
https://bioc-static.cdn.bcebos.com/pages/BiocFacade.js
https://bioc-static.cdn.bcebos.com/pages/bfe_captcha.js
https://bioc-static.cdn.bcebos.com/1.10.0.1/1a24ea94f3f/BiocPassCaptcha.js?_=249531
https://bioc-static.cdn.bcebos.com/1.10.0.1/1a24ea94f3f/BiocCaptcha.js?_=249531
```

HTML 含 `passMod` class 139 处、`pass` class 29 处、`ak=MtwiTOYhbgACaxGXidGoCM3MjRimIPL1`。

### 6.2 但接口未被拦截

同一 Selenium 会话内直接访问接口：

**`/home/get/panel?un=wkyyaaa`**（7,931 字节）：

```json
{"no":0,"error":"成功","data":{"name":"wkyyaaa","identity":0,...
  "honor":{"grade":{"6":{"count":5,"forum_list":["...","中国人口"]},
                    "7":{"count":5,"forum_list":["...","ps"]},
                    "8":{"count":1,"forum_list":["..."]}}}}}
```

**`/bawu2/platform/listMemberInfo?word=bangdream&pn=1`**（64,304 字节）：正常返回成员列表 HTML，页面标题「邦多利会员_bangdream吧」。

### 6.3 原始证据文件

保存在 `docs/artifacts/`：

| 文件 | 大小 |
|---|---|
| `captcha_tieba_homepage.html` | 10,771 字节 |
| `captcha_tieba_homepage.png` | 184,258 字节 |
| `captcha_panel_response.txt` | 7,931 字节 |
| `captcha_member_response.txt` | 400 字节 |
| `captcha_capture.json` | 1,425 字节 |

---

## 七、WARN 日志分布

`family_stdout.log` 按接口分类：

```
   5979 [get_follow_forums_pc]
     79 [get_member_users]
      1 [get_follow_forums]
```

`get_follow_forums_pc` 的典型错误：

```
[WARN] [get_follow_forums_pc] 'like'. args=('tb.1.35f4f171...',) kwargs={'pn': 1}
[WARN] [get_follow_forums_pc] 'like'. args=('tb.1.3c8c2320...',) kwargs={'pn': 1}
```

最后一条 WARN 时间：**13:29:26**，之后完全静默。

---

## 八、数据落盘状态（停止后）

| 项 | 值 |
|---|---|
| `forum_snapshots` | 20 条 |
| `collection_partial_samples` | 17,400 条 |
| `collection_runs` status=running | 36 条 |
| `collection_runs` status=done | 19 条 |
| `family_report.json` 的 `stats` | 13 条 |
| `family_report.json` 的 `report` | **不存在** |

13 个已完成吧的明细：

| 贴吧 | sampled | valid | failed | 耗时 |
|---|---|---|---|---|
| 灯爱 | 43 | 24 | 0 | 0.2s |
| 千早爱音厨 | 0 | 0 | 0 | 0.1s |
| 新千早爱音 | 65 | 55 | 0 | 0.1s |
| mygo千早爱音吐槽 | 0 | 0 | **33** | 0.1s |
| 长崎爽世吐槽 | 0 | 0 | 0 | 0.1s |
| 丰川祥子内鬼 | 0 | 0 | 0 | 0.1s |
| 喵梦吐槽 | 0 | 0 | 0 | 0.2s |
| 纯田真奈吐槽 | 0 | 0 | 0 | 0.2s |
| 三角初华吐槽 | 161 | 146 | 0 | 366.2s |
| 长崎素世吐槽 | 334 | 289 | 0 | 371.4s |
| 若叶睦吐槽 | 241 | 215 | 0 | 411.8s |
| 祥睦 | 245 | 223 | 0 | 412.0s |
| mygo丰川祥子吐槽 | 311 | 281 | 0 | 506.2s |

未完成的 32 个吧（bangdream、mygo、avemujica、要乐奈、八幡海铃、新若叶睦、百合吐槽等）**没有任何 stats 条目**。

---

## 九、相关配置

### 9.1 任务脚本

`family_job.py`：

```python
cfg = TiebaConfig(bduss=BDUSS, proxy=None, proxy_bypass=True,
                  max_concurrency=32, rate_limit_per_sec=40.0, request_timeout=180.0)
...
meta, samples = await svc.forum_composition(
    name, strategy="member_list", pages=500,
    level_to_out=1, level_to_valid=1, max_members=12000,
    follow_forum_pages=5, refresh=False, restart=False,
    enrich_profile=False, progress_cb=cb,
)
await asyncio.gather(*[one(n) for n in FORUMS])
```

### 9.2 panel 相关默认值

`src/tieba_analytics/config.py`：

```python
panel_max_concurrency: int = 6
panel_rate_limit_per_sec: float = 6.0
```

`PanelFetcher` 构造参数（`gateway.py:307`）：

```python
PanelFetcher(
    mode=getattr(self.config, "panel_mode", "auto"),
    bduss=self.config.bduss,
    proxy=proxy,
    timeout=self.config.request_timeout,          # 180.0
    concurrency=int(getattr(self.config, "panel_max_concurrency", 6)),
    driver_fallback=bool(getattr(self.config, "panel_driver_fallback", True)),
    driver_pool_size=int(getattr(self.config, "panel_driver_pool_size", 1)),
    headless=bool(getattr(self.config, "panel_headless", True)),
    driver_path=getattr(self.config, "panel_driver_path", None),
)
```

### 9.3 降级阈值

`src/tieba_analytics/collector/panel_fetcher.py:720`：

```python
self._escalate_lock = asyncio.Lock()
self._degrade_threshold = max(1, int(degrade_threshold))   # 默认 2
```

连续 2 次 degraded 即升级到下一层。

---

## 十、Future 泄漏的独立复现

即使不是本次主因，`shared_inflight` 的挂起机制已单独复现：

```python
async def owner():
    fut = loop.create_future()
    inflight["k"] = fut
    try:
        await asyncio.sleep(10)
        fut.set_result("done")
    finally:
        if inflight.get("k") is fut:
            inflight.pop("k", None)

async def waiter():
    f = inflight.get("k")
    return await asyncio.wait_for(asyncio.shield(f), timeout=3)
```

结果：

```
owner 取消后 inflight 剩余: []
waiter 结果: TIMEOUT(挂起)
```

即：owner 被取消后，dict 虽然清干净了，但 `fut` **从未 set_result**，等待者 `await asyncio.shield(fut)` 永久 pending。

---

## 十一、复现与取证命令

### 11.1 确认降级日志

```python
d = open("family_stdout.log", "rb").read()
t = d.decode("gbk", errors="ignore")
for l in t.splitlines():
    if "panel" in l.lower() and ("降级" in l or "切换" in l):
        print(l)
```

### 11.2 确认进程卡死

```bash
date '+%H:%M:%S'
ls -la --time-style=+%H:%M:%S family_run.log
tail -2 family_run.log

# 30 秒采样
before=$(grep -c WARN family_stdout.log); sleep 30; after=$(grep -c WARN family_stdout.log)
echo "WARN: $before -> $after"
```

### 11.3 抓线程栈

```bash
.venv/Scripts/python.exe -m pip install py-spy
.venv/Scripts/py-spy.exe dump --pid <PID>
.venv/Scripts/py-spy.exe dump --pid <PID> --native
```

### 11.4 确认无 driver 进程

```bash
ls -la ~/.cache/selenium/chromedriver/win64/*/chromedriver.exe
tasklist | grep -ci chromedriver
```

### 11.5 复现百度安全验证页

```python
import time
from selenium import webdriver
from selenium.webdriver.chrome.options import Options

opts = Options()
opts.add_argument("--headless=new")
opts.add_argument("--disable-gpu")
opts.add_argument("--no-sandbox")
opts.add_argument("--window-size=1440,900")

d = webdriver.Chrome(options=opts)
try:
    d.get("https://tieba.baidu.com/")
    time.sleep(3)
    print("TITLE:", d.title)                # 百度安全验证
    open("homepage.html", "w", encoding="utf-8").write(d.page_source)
    d.save_screenshot("homepage.png")

    d.get("https://tieba.baidu.com/home/get/panel?un=wkyyaaa")
    time.sleep(1.5)
    pre = d.find_elements("tag name", "pre")
    print(pre[0].text[:300] if pre else "no <pre>")
finally:
    d.quit()
```

### 11.6 事故后复测 panel

```python
import asyncio, sys
sys.path.insert(0, "src")
from tieba_analytics.collector.panel_fetcher import PanelFetcher

async def main():
    f = PanelFetcher(bduss="<192字符BDUSS>", proxy=None, timeout=25.0)
    try:
        for u in ("wkyyaaa", "Q2336943849"):
            print(u, "->", await f.fetch(u))
        print("tier:", f._active_index, "degraded:", f._consecutive_degraded)
    finally:
        await f.aclose()

asyncio.run(main())
```

---

## 十二、环境与依赖

| 项 | 值 |
|---|---|
| Python | 3.13.5 |
| aiohttp | 3.14.5 |
| aiotieba | 4.9.0 |
| curl-cffi | 0.17.0 |
| playwright | 1.65.3 |
| selenium | 4.54.0 |
| Playwright Chromium | 159.0.8154.6 |
| chromedriver（缓存） | 158.0.8127.107 |
| 系统 PATH 中 chromedriver | 无（由 Selenium Manager 自动获取） |
| py-spy | 已装 |

---

## 十三、遗留状态

| 项 | 状态 |
|---|---|
| `family_job.py` 进程 | 已退出（14:21:51 后无日志，`taskkill` 报找不到进程） |
| 32 个 `collection_runs` 的 running 状态 | 未清理，仍标记 running |
| `forum_snapshots` | 20 条 |
| `collection_partial_samples` | 17,400 条 |
| Chrome 进程 | 32 个，经查父进程为 `explorer.exe`（用户自己的浏览器），非本任务产生 |
