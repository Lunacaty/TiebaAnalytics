# 邦多利家族统计卡死事故记录（2026-12-07）

本文只记录**实测现象、证据、代码现状**，不含方案构想与建议。

---

## 一、事故概述

| 项 | 值 |
|---|---|
| 任务 | 45 个 BanG Dream 系贴吧的家族成分统计 |
| 脚本 | `family_job.py` |
| 启动时间 | 2026-12-07 约 13:0x |
| 卡死开始 | 2026-12-07 13:29:26（最后一条 WARN） |
| 取证时间 | 2026-12-07 14:07:49 |
| 卡死时长 | 约 37 分钟 |
| 进程 PID | 34152（存活） |
| 进程 CPU 累计 | 145.2 秒（取证时已停止增长） |
| 进程内存 | 1.02 GB → 204 MB（取证时下降） |

---

## 二、可观测现象

### 2.1 进度数字完全冻结

`family_run.log` 每 15 秒写一行，但内容逐字相同：

```
[13:33:49]   [在采 32 个] 素睦 934/1467 | mygo长崎素世 867/1038 | 百合包容 840/1016 | 新若叶睦 851/2155 | 百合吐槽 718/2314 | 八幡海铃 852/3529 | 高松灯吐槽 798/2923 | 要乐奈 1109/4870
[13:34:04]   [在采 32 个] 素睦 934/1467 | mygo长崎素世 867/1038 | ...
[13:34:19]   [在采 32 个] 素睦 934/1467 | mygo长崎索世 867/1038 | ...
...（持续 37 分钟，所有数字一字未变）
[14:07:35]   [在采 32 个] 素睦 934/1467 | mygo长崎素世 867/1038 | ...
```

注意：脚本本身仍在运行（每 15 秒照样写日志），说明 **asyncio 事件循环没有崩溃，只是没有任务在推进**。

### 2.2 网络活动完全停止

30 秒采样窗口内：

| 指标 | 采样前 | 采样后 |
|---|---|---|
| `WARN` 日志行数 | 6059 | 6059 |
| `collection_partial_samples` | 17400 | 17400 |

零新增。既没有网络请求，也没有数据库写入。

### 2.3 进程内有 Chrome 但无 chromedriver

```
Chrome 进程数: 33 → 35（取证期间仍在增加）
chromedriver 进程数: 0
```

Chrome 进程启动时间分布：

```
22436 2026/12/6 14:31:42   （前一天遗留）
21804 2026/12/6 14:31:43   （前一天遗留）
49916 2026/12/7 13:39:20   ← 卡死期间新建
50672 2026/12/7 13:39:23   ← 卡死期间新建
```

### 2.4 py-spy 抓栈：所有线程 idle

```
Thread 37252 (idle): "MainThread"
Thread 1428 (idle): "asyncio_0"
Thread 44388 (idle): "asyncio_1"
Thread 33600 (idle): "asyncio_2"
Thread 38436 (idle): "asyncio_3"
Thread 38548 (idle): "Tornado selector"
Thread 38212 (idle): "panel-driver_0"
```

`panel-driver_0` 的栈：

```
_worker (concurrent\futures\thread.py:90)
    executor_reference: <weakref.ReferenceType ...>
    work_queue: <_queue.SimpleQueue ...>
Thread.run (threading.py:994)
```

即该线程在**等待任务队列**，处于空闲状态，不是阻塞在 IO 上。

### 2.5 网络连接状态

`netstat` 中该 PID 的连接：

```
TCP    [fdfe:dcba:9876::1]:3908   [2001:2::22]:443   CLOSE_WAIT   34152
TCP    [fdfe:dcba:9876::1]:10724  [2001:2::22]:443   CLOSE_WAIT   34152
TCP    [fdfe:dcba:9876::1]:14270  [2001:2::22]:443   CLOSE_WAIT   34152
```

3 个 `CLOSE_WAIT`（对端已关闭、本端未 close），4 个 `ESTABLISHED`。

---

## 三、触发链路的证据

### 3.1 大量 PC 回退失败

`family_stdout.log` 的 WARN 分类统计：

```
   5979 [get_follow_forums_pc]
     79 [get_member_users]
      1 [get_follow_forums]
```

`get_follow_forums_pc` 的典型错误：

```
<2026-12-07 13:28:46> [WARN] [get_follow_forums_pc] 'like'. args=('tb.1.35f4f171...',) kwargs={'pn': 1}
<2026-12-07 13:28:48> [WARN] [get_follow_forums_pc] 'like'. args=('tb.1.3c8c2320...',) kwargs={'pn': 1}
<2026-12-07 13:29:26> [WARN] [get_follow_forums_pc] 'like'. args=('tb.1.6a33c318...',) kwargs={'pn': 1}
```

最后一条 WARN 时间 **13:29:26**，之后完全静默。

### 3.2 PanelFetcher 已升级到第三层

进程内存在 `panel-driver_0` 线程（Selenium 的 `ThreadPoolExecutor`，`thread_name_prefix="panel-driver"`），说明 `PanelFetcher` 的级联已经走到第三层 Selenium。

级联逻辑（`src/tieba_analytics/collector/panel_fetcher.py:824`）：

```python
async def fetch(self, user_name: str) -> dict[str, list[str]]:
    idx = self._active_index
    backend = self._backends[idx]
    res = await backend.fetch(user_name)
    if not res.degraded:
        self._consecutive_degraded = 0
        return res.grade
    # 连续 degraded_threshold（默认 2）次后升级
    async with self._escalate_lock:
        if self._consecutive_degraded >= self._degrade_threshold:
            self._active_index += 1
            next_backend = self._backends[self._active_index]
```

即走到第三层意味着：**第一层（curl_cffi）与第二层（Playwright）都已连续降级**。

---

## 四、贴吧侧的响应：百度安全验证

### 4.1 Selenium 启动 Chrome 后的实际结果

单独测试（`webdriver.Chrome(options=opts)`，headless）：

```
DRIVER OK 7.0s
page title: 百度安全验证
```

driver 启动成功（7.0 秒），但访问 `https://tieba.baidu.com/` 后：

```
URL:   https://tieba.baidu.com/
TITLE: 百度安全验证
LEN:   42659
```

### 4.2 页面特征

页面文本（去标签后）：

```
百度安全验证 百度安全验证 请完成下方验证 拖动滑块... 验证通过 请再次拖动使图像吻合 网络不给力请刷新重试 ...
```

HTML 结构扫描：

| 检测项 | 结果 |
|---|---|
| `iframe` | 0 |
| `class="...pass..."` | 29 |
| `id="...pass..."` | 0 |
| `passMod_*` 出现次数 | 139 |

`passMod` 子模块包括：`passMod_puzzle`、`passMod_select`、`passMod_interactive`、`passMod_qrcode`。

### 4.3 加载的脚本清单

```
https://bioc-static.cdn.bcebos.com/pages/BiocFacade.js
https://bioc-static.cdn.bcebos.com/pages/bfe_captcha.js
https://wappass.baidu.com/static/touch/js/lib/fingerprint.js
https://hercules.cdn.bcebos.com/pass/bundle.js
https://bioc-static.cdn.bcebos.com/1.10.0.1/1a24ea94f3f/BiocPassCaptcha.js?_=249531
https://bioc-static.cdn.bcebos.com/1.10.0.1/1a24ea94f3f/BiocCaptcha.js?_=249531
https://passport.baidu.com/static/sdk-machine/js/mkd_v2.js?_=249531
```

验证服务端：

```
https://seccaptcha.baidu.com/v1/webapi/static
https://seccaptcha-1.baidu.com/v1/webapi/static
```

页面内含 `ak=MtwiTOYhbgACaxGXidGoCM3MjRimIPL1`。

---

## 五、代码现状

### 5.1 进度回调的实现位置

`src/tieba_analytics/collector/forum_collector.py:483`：

```python
if progress_cb is not None:
    progress_cb(done_count, total)
```

位于 `_run_one` 内，在 `_process_member` 返回**之后**执行：

```python
async def _run_one(item: tuple[UserProfile, int]) -> None:
    nonlocal failures, done_count, follow_degraded
    async with sem:
        sample = await _process_member(item[0], item[1])
    done_count += 1
    ...
    if progress_cb is not None:
        progress_cb(done_count, total)
```

因此 `done_count` 冻结表示 `_process_member` 没有返回。

### 5.2 并发参数

```python
concurrency_cfg = int(getattr(self.gateway.config, "max_concurrency", 32))
worker_limit = max(1, total if concurrency_cfg <= 0 else concurrency_cfg * 2)
sem = asyncio.Semaphore(worker_limit)
```

本次运行 `max_concurrency=32`，故 `worker_limit = 64`。

### 5.3 跨吧用户去重

`src/tieba_analytics/collector/forum_collector.py:405` 起：

```python
existing_fut = shared_inflight.get(ukey)
if existing_fut is not None:
    res = await asyncio.shield(existing_fut)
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

`finally` 中有清理，但清理条件为 `shared_inflight.get(ukey) is fut`。

### 5.4 Selenium 池初始化

`src/tieba_analytics/collector/panel_fetcher.py:590` 起：

```python
async def _ensure_pool(self) -> None:
    if self._drivers is not None:
        return
    async with self._init_lock:
        if self._drivers is not None:
            return
        self._executor = ThreadPoolExecutor(
            max_workers=self._pool_size, thread_name_prefix="panel-driver"
        )
        self._drivers = asyncio.Queue()
        loop = asyncio.get_running_loop()
        for _ in range(self._pool_size):
            drv = await loop.run_in_executor(self._executor, self._create_one_driver)
            self._created_drivers.append(drv)
            await self._drivers.put(drv)
```

`_create_one_driver` 内包含同步的 `driver.get(_ORIGIN_URL)`：

```python
driver = webdriver.Chrome(options=opts)
driver.set_page_load_timeout(max(self._timeout, 15.0))
driver.set_script_timeout(max(self._timeout, 15.0))
driver.get(_ORIGIN_URL)
```

### 5.5 级联降级计数

`src/tieba_analytics/collector/panel_fetcher.py:720`：

```python
self._escalate_lock = asyncio.Lock()
self._degrade_threshold = max(1, int(degrade_threshold))   # 默认 2
```

---

## 六、数据落盘状态（取证时）

| 项 | 值 |
|---|---|
| `collection_partial_samples` | 17400 条 |
| `forum_snapshots` | 20 条 |
| `collection_runs` 状态 running | 36 条 |

进度日志显示的在采吧数与 `running` 数量不一致（日志显示 32 个在采，数据库 36 个 running）。

---

## 七、依赖安装状态

| 包 | 版本 |
|---|---|
| curl-cffi | 0.17.0 |
| playwright | 1.65.3 |
| selenium | 4.54.0 |
| Chromium（Playwright） | 159.0.8154.6 |
| py-spy | 已装（用于抓栈） |

Selenium Manager 自动下载 chromedriver 的能力已实测可用：

```
DRIVER OK 7.0s
```

系统 PATH 中无 `chromedriver`，但 Selenium 4.54 自带 Selenium Manager 会自动获取。

---

## 八、复现与取证命令

### 8.1 观察进度冻结

```bash
date '+now %H:%M:%S'
ls -la --time-style=+%H:%M:%S family_run.log
tail -3 family_run.log
```

### 8.2 确认无网络活动

```bash
before=$(grep -c WARN family_stdout.log); sleep 30; after=$(grep -c WARN family_stdout.log)
echo "WARN: $before -> $after"

.venv/Scripts/python.exe -c "import sys,sqlite3; sys.path.insert(0,'src'); from tieba_analytics.config import AppConfig; c=AppConfig.from_env('nonexistent.env'); con=sqlite3.connect(c.db_path); print(con.execute('SELECT COUNT(*) FROM collection_partial_samples').fetchone()[0])"
```

### 8.3 抓线程栈

```bash
.venv/Scripts/python.exe -m pip install py-spy
.venv/Scripts/py-spy.exe dump --pid <PID>
```

### 8.4 查看连接状态

```bash
netstat -ano | grep '<PID>'
```

### 8.5 复现百度安全验证页

```python
from selenium import webdriver
from selenium.webdriver.chrome.options import Options

opts = Options()
opts.add_argument("--headless=new")
opts.add_argument("--disable-gpu")
opts.add_argument("--no-sandbox")
d = webdriver.Chrome(options=opts)
d.get("https://tieba.baidu.com/")
print(d.title)          # 百度安全验证
print(d.current_url)    # https://tieba.baidu.com/
d.quit()
```

### 8.6 PanelFetcher 单独压测（未触发降级）

45 个并发请求，全部成功，无超时：

```
CONC 45个: 45成功 0超时 0异常 2.1s
```

说明 `PanelFetcher` 在低频场景下本身工作正常。


---

## 九、风控页面完整证据（补充）

本节所有原始文件已保存至 `docs/artifacts/`。

### 9.1 保存的产物

| 文件 | 大小 | 内容 |
|---|---|---|
| `captcha_tieba_homepage.html` | 10,771 字节 | 首页被拦截后的完整 HTML |
| `captcha_tieba_homepage.png` | 184,258 字节 | 页面截图（1440×900） |
| `captcha_panel_response.txt` | 7,931 字节 | 同浏览器内访问 `/home/get/panel` 的响应 |
| `captcha_member_response.txt` | 400 字节 | 同浏览器内访问成员列表的响应 |
| `captcha_capture.json` | 1,425 字节 | 本次采集的结构化摘要 |

### 9.2 首页拦截页

```
URL:   https://tieba.baidu.com/
TITLE: 百度安全验证
HTML:  10,771 字节
```

可见文本（去标签）：

```
百度安全验证 请完成验证 校验失败，请重试一次 拖动滑块匹配图案 刷新 反馈
```

加载的脚本（4 个，比首次抓取时的 7 个少）：

```
https://bioc-static.cdn.bcebos.com/pages/BiocFacade.js
https://bioc-static.cdn.bcebos.com/pages/bfe_captcha.js
https://bioc-static.cdn.bcebos.com/1.10.0.1/1a24ea94f3f/BiocPassCaptcha.js?_=249531
https://bioc-static.cdn.bcebos.com/1.10.0.1/1a24ea94f3f/BiocCaptcha.js?_=249531
```

HTML 中含 `passMod` 相关 class 139 处、`pass` 相关 class 29 处，含 `ak=MtwiTOYhbgACaxGXidGoCM3MjRimIPL1`。

### 9.3 同一浏览器内接口并未被拦

关键实测：**首页被拦，但接口正常返回**。

在同一 Selenium 会话中直接访问接口：

**`/home/get/panel?un=wkyyaaa`**（7,931 字节）：

```json
{
  "no": 0,
  "error": "成功",
  "data": {
    "name": "wkyyaaa",
    "identity": 0,
    "name_show": "wkyyaaa",
    "show_nickname": "wkyyaaa",
    ...
    "honor": {
      "grade": {
        "6": {"count": 5, "forum_list": ["...", "中国人口"]},
        "7": {"count": 5, "forum_list": ["...", "ps"]},
        "8": {"count": 1, "forum_list": ["..."]}
      }
    }
  }
}
```

解析 `honor.grade` 结果：

```
grade 存在: True
层级: ['6', '7', '8']
  Lv6: count=5 forums=['...', '中国人口']
  Lv7: count=5 forums=['...', 'ps']
  Lv8: count=1 forums=['...']
```

**`/bawu2/platform/listMemberInfo?word=bangdream&pn=1`**（64,304 字节）：

页面标题为「邦多利会员_bangdream吧」，正常返回成员列表 HTML，未被拦截。

### 9.4 复测 curl_cffi：当前完全正常

在事故取证之后重新测试 `PanelFetcher`：

```
wkyyaaa -> {'6': 2, '7': 2, '8': 1}
Q2336943849 -> {'8': 1}
active tier: 0  degraded: 0
```

`active tier: 0` 表示停在第一层（curl_cffi），`degraded: 0` 表示无降级。

即：**第一层已恢复正常，不再需要升级到 Playwright / Selenium。**

### 9.5 首页拦截与接口可用的对比

| 目标 | 结果 |
|---|---|
| `https://tieba.baidu.com/`（首页） | 返回「百度安全验证」拦截页 |
| `/home/get/panel?un=...` | 正常，含完整 `honor.grade` |
| `/bawu2/platform/listMemberInfo?...` | 正常，返回成员列表 HTML |

### 9.6 采集时的脚本清单（首次抓取，7 个）

```
https://bioc-static.cdn.bcebos.com/pages/BiocFacade.js
https://bioc-static.cdn.bcebos.com/pages/bfe_captcha.js
https://wappass.baidu.com/static/touch/js/lib/fingerprint.js
https://hercules.cdn.bcebos.com/pass/bundle.js
https://bioc-static.cdn.bcebos.com/1.10.0.1/1a24ea94f3f/BiocPassCaptcha.js?_=249531
https://bioc-static.cdn.bcebos.com/1.10.0.1/1a24ea94f3f/BiocCaptcha.js?_=249531
https://passport.baidu.com/static/sdk-machine/js/mkd_v2.js?_=249531
```

验证服务端：

```
https://seccaptcha.baidu.com/v1/webapi/static
https://seccaptcha-1.baidu.com/v1/webapi/static
```

### 9.7 复现命令

```python
import time, json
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
    print("TITLE:", d.title)                      # 百度安全验证
    open("homepage.html", "w", encoding="utf-8").write(d.page_source)
    d.save_screenshot("homepage.png")

    # 同一会话内直接访问接口
    d.get("https://tieba.baidu.com/home/get/panel?un=wkyyaaa")
    time.sleep(1.5)
    pre = d.find_elements("tag name", "pre")
    print(pre[0].text[:300] if pre else "no <pre>")
finally:
    d.quit()
```

