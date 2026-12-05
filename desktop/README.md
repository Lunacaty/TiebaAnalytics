# 桌面客户端（Electron）

把 Tieba Analytics 打包成 Windows 桌面应用：双击运行，内嵌 Python 后端，无需安装 Python/Node。

## 产物

构建后 `desktop/release/` 下有两个文件：

| 文件 | 说明 |
|---|---|
| `Tieba Analytics Setup 0.1.0.exe` | NSIS 安装包，可选安装目录，自动创建桌面/开始菜单快捷方式 |
| `Tieba Analytics 0.1.0.exe` | 便携版，单文件双击即用，不写注册表 |

体积约 200 MB（含一份 Chromium 与打包的 Python 运行时）。

## 架构

```
Tieba Analytics.exe (Electron 主进程)
├── 启动 resources/backend/tieba-analytics-backend.exe  ← PyInstaller 打包的 Python 后端
│     监听 127.0.0.1:8765（自动找空闲端口）
├── session.webRequest 拦截 /api 与 /health → 转发到后端
└── BrowserWindow 加载 resources/frontend/dist/index.html（file://）
```

**为什么用 webRequest 代理而不是 CORS**：前端以 `file://` 加载，直连 `http://127.0.0.1:8765` 会被浏览器同源策略拦截。主进程拦截请求并重定向，前端代码无需任何改动，也不用改后端。

## 构建

```powershell
# 一键构建（前端 → 后端 exe → Electron 安装包）
powershell -ExecutionPolicy Bypass -File desktop/build.ps1
```

分步：

```powershell
# 1. 前端（桌面模式：相对路径）
cd src/tieba-analytics-frontend/frontend
$env:VITE_DESKTOP = "1"
npm run build

# 2. 后端 exe
.venv\Scripts\python.exe -m PyInstaller desktop/backend.spec --noconfirm --distpath desktop/dist --workpath desktop/build

# 3. Electron 安装包
cd desktop
npm install
npm run dist
```

## 关键文件

| 文件 | 作用 |
|---|---|
| `desktop/main.js` | Electron 主进程：找端口、启动后端、装代理、开窗口 |
| `desktop/backend_main.py` | PyInstaller 入口，用环境变量传端口 |
| `desktop/backend.spec` | PyInstaller 配置，含 uvicorn 隐式依赖 |
| `desktop/package.json` | electron-builder 配置（extraResources 注入后端与前端） |
| `desktop/build.ps1` | 一键构建脚本 |

## 前端差异

桌面版通过 `VITE_DESKTOP=1` 启用两处差异（Web 版行为不变）：

1. `vite.config.ts`：`base: './'`，资源用相对路径（`file://` 下绝对路径会 404）
2. `App.tsx`：`demoMode` 默认 `false`，直连后端而非演示数据

## 已知限制

- **仅 Windows**：配置里只设了 win 目标。要出 macOS/Linux 需补 `mac`/`linux` 配置，且 PyInstaller 后端必须在对应平台上构建。
- **未签名**：无代码签名证书，Windows SmartScreen 首次运行可能提示"未知发布者"。
- **体积大**：Electron 自带 Chromium + 打包的 Python 运行时（numpy/scipy/matplotlib）。若需更小体积，可换 Tauri（需 Rust 工具链）。
- **后端日志被丢弃**：`stdio: 'ignore'`，排查问题时可改为 `'inherit'`。

## 排查

启动失败会弹 `dialog.showErrorBox`。常见原因：

- 找不到后端 exe → 确认 `desktop/dist/tieba-analytics-backend.exe` 存在，或 `resources/backend/` 内有文件
- 后端启动超时 → 单独运行后端 exe 看是否报缺依赖
- 界面空白 → 检查 `resources/frontend/dist/index.html` 是否存在，DevTools（开发模式自动打开）看 Console
