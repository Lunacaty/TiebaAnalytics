// Electron 主进程：启动内嵌后端，用自定义 app:// 协议托管前端并代理 /api。
const { app, BrowserWindow, protocol, net, dialog } = require('electron');
const path = require('path');
const fs = require('fs');
const netMod = require('net');
const { spawn } = require('child_process');
const { pathToFileURL } = require('url');

const BACKEND_PORT_START = 8765;
const SCHEME = 'app';
const HOST = 'bundle';

let backendProc = null;
let mainWindow = null;
let backendPort = BACKEND_PORT_START;

// 必须在 app ready 之前注册，否则 fetch/CORS 相关能力不可用。
protocol.registerSchemesAsPrivileged([
  {
    scheme: SCHEME,
    privileges: { standard: true, secure: true, supportFetchAPI: true, corsEnabled: true, stream: true },
  },
]);

function frontendDist() {
  // 打包后：resources/frontend/dist；开发时：../src/.../dist
  const packaged = path.join(process.resourcesPath, 'frontend', 'dist');
  if (fs.existsSync(path.join(packaged, 'index.html'))) return packaged;
  return path.join(__dirname, '..', 'src', 'tieba-analytics-frontend', 'frontend', 'dist');
}

function findFreePort(start) {
  return new Promise((resolve) => {
    const srv = netMod.createServer();
    srv.once('error', () => resolve(findFreePort(start + 1)));
    srv.once('listening', () => srv.close(() => resolve(start)));
    srv.listen(start, '127.0.0.1');
  });
}

async function waitForBackend(port, timeoutMs = 60000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await net.fetch('http://127.0.0.1:' + port + '/health');
      if (res.ok) return true;
    } catch {
      // 还没起来
    }
    await new Promise((r) => setTimeout(r, 300));
  }
  return false;
}

function resolveBackendExe() {
  const name = process.platform === 'win32'
    ? 'tieba-analytics-backend.exe'
    : 'tieba-analytics-backend';
  const packaged = path.join(process.resourcesPath, 'backend', name);
  if (fs.existsSync(packaged)) return packaged;
  const dev = path.join(__dirname, 'dist', name);
  if (fs.existsSync(dev)) return dev;
  return null;
}

async function startBackend(port) {
  const exe = resolveBackendExe();
  if (!exe) throw new Error('找不到后端可执行文件，请先运行 desktop/build.ps1 构建');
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
  if (!(await waitForBackend(port))) throw new Error('后端启动超时');
}

/**
 * app://bundle/... 由本进程托管：
 * - /api/* 与 /health  → 转发到内嵌后端（同源，无 CORS 问题）
 * - 其余                → 从前端 dist 读文件
 * 这样前端里写相对路径 /api/v1/... 即可，不会退化成 file:///E:/api/...
 */
function installProtocol() {
  const dist = frontendDist();
  protocol.handle(SCHEME, async (request) => {
    const url = new URL(request.url);
    const pathname = url.pathname || '/';

    if (pathname.startsWith('/api/') || pathname === '/health') {
      const target = 'http://127.0.0.1:' + backendPort + pathname + url.search;
      try {
        const init = { method: request.method, headers: request.headers };
        // GET/HEAD 不能带 body，且 duplex 只对流式 body 合法；否则 net.fetch 抛错。
        if (!['GET', 'HEAD'].includes(request.method) && request.body) {
          init.body = request.body;
          init.duplex = 'half';
        }
        const res = await net.fetch(target, init);
        return res;
      } catch (err) {
        return new Response(JSON.stringify({ detail: '后端不可用: ' + String(err) }), {
          status: 502,
          headers: { 'content-type': 'application/json; charset=utf-8' },
        });
      }
    }

    let rel = decodeURIComponent(pathname);
    if (rel === '/' || rel === '') rel = '/index.html';
    const filePath = path.join(dist, rel);
    // 防目录穿越
    if (!filePath.startsWith(dist)) {
      return new Response('Forbidden', { status: 403 });
    }
    if (!fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
      return new Response('Not Found', { status: 404 });
    }
    return net.fetch(pathToFileURL(filePath).toString());
  });
}

async function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1024,
    minHeight: 700,
    title: 'Tieba Analytics',
    backgroundColor: '#0f1115',
    autoHideMenuBar: true,
    webPreferences: { contextIsolation: true, nodeIntegration: false },
  });
  await mainWindow.loadURL(SCHEME + '://' + HOST + '/index.html');
  if (!app.isPackaged) mainWindow.webContents.openDevTools({ mode: 'detach' });
  mainWindow.on('closed', () => { mainWindow = null; });
}

app.whenReady().then(async () => {
  try {
    backendPort = await findFreePort(BACKEND_PORT_START);
    await startBackend(backendPort);
    installProtocol();
    await createWindow();
  } catch (err) {
    dialog.showErrorBox('启动失败', String(err && err.message ? err.message : err));
    app.quit();
  }
  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) app.quit();
  });
});

function killBackend() {
  if (backendProc && !backendProc.killed) backendProc.kill();
}
app.on('window-all-closed', () => { killBackend(); app.quit(); });
app.on('before-quit', killBackend);
