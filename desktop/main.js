// Electron 主进程：启动内嵌后端、代理 /api、加载前端。
const { app, BrowserWindow, session } = require('electron');
const path = require('path');
const fs = require('fs');
const net = require('net');
const { spawn } = require('child_process');

const BACKEND_PORT = 8765;
const isDev = !app.isPackaged;

let backendProc = null;
let mainWindow = null;

/** 找一个空闲端口，避免与用户已有服务冲突。 */
function findFreePort(start) {
  return new Promise((resolve) => {
    const srv = net.createServer();
    srv.once('error', () => resolve(findFreePort(start + 1)));
    srv.once('listening', () => srv.close(() => resolve(start)));
    srv.listen(start, '127.0.0.1');
  });
}

/** 等待后端 /health 就绪。 */
async function waitForBackend(port, timeoutMs = 60000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(`http://127.0.0.1:${port}/health`);
      if (res.ok) return true;
    } catch {
      // 后端还没起来，继续等
    }
    await new Promise((r) => setTimeout(r, 300));
  }
  return false;
}

function resolveBackendExe() {
  const name = process.platform === 'win32'
    ? 'tieba-analytics-backend.exe'
    : 'tieba-analytics-backend';
  // 打包后放在 resources/backend/ 下
  const packaged = path.join(process.resourcesPath, 'backend', name);
  if (fs.existsSync(packaged)) return packaged;
  // 开发时用 PyInstaller 产物
  const dev = path.join(__dirname, '..', 'desktop', 'dist', name);
  if (fs.existsSync(dev)) return dev;
  return null;
}

async function startBackend(port) {
  const exe = resolveBackendExe();
  if (!exe) {
    throw new Error('找不到后端可执行文件，请先运行 desktop 构建脚本');
  }
  backendProc = spawn(exe, [], {
    env: {
      ...process.env,
      TIEBA_ANALYTICS_PORT: String(port),
      TIEBA_ANALYTICS_HOST: '127.0.0.1',
    },
    stdio: 'ignore',
    windowsHide: true,
  });
  backendProc.on('error', (err) => console.error('[backend] spawn failed:', err));
  const ok = await waitForBackend(port);
  if (!ok) throw new Error('后端启动超时');
}

/** 把前端发往 /api 和 /health 的请求转发到本地后端。 */
function installProxy(backendPort) {
  const filter = { urls: ['http://127.0.0.1:*/*'] };
  session.defaultSession.webRequest.onBeforeRequest(filter, (details, callback) => {
    const url = new URL(details.url);
    if (url.pathname.startsWith('/api') || url.pathname.startsWith('/health')) {
      callback({ redirectURL: `http://127.0.0.1:${backendPort}${url.pathname}${url.search}` });
      return;
    }
    callback({});
  });
}

async function createWindow(backendPort) {
  mainWindow = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1024,
    minHeight: 700,
    title: 'Tieba Analytics',
    backgroundColor: '#0f1115',
    autoHideMenuBar: true,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  // 前端构建产物以 file:// 加载；/api 请求经 webRequest 代理到后端。
  const indexPath = path.join(__dirname, '..', 'frontend', 'dist', 'index.html');
  await mainWindow.loadFile(indexPath);

  if (isDev) mainWindow.webContents.openDevTools({ mode: 'detach' });
  mainWindow.on('closed', () => { mainWindow = null; });
}

app.whenReady().then(async () => {
  try {
    const backendPort = await findFreePort(BACKEND_PORT);
    await startBackend(backendPort);
    installProxy(backendPort);
    await createWindow(backendPort);
  } catch (err) {
    const { dialog } = require('electron');
    dialog.showErrorBox('启动失败', String(err && err.message ? err.message : err));
    app.quit();
  }

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) app.quit();
  });
});

app.on('window-all-closed', () => {
  if (backendProc && !backendProc.killed) backendProc.kill();
  app.quit();
});

app.on('before-quit', () => {
  if (backendProc && !backendProc.killed) backendProc.kill();
});
