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
  // 数据必须跟着程序走，不写用户目录（%APPDATA%）：
  // 显式指定 cwd 为程序所在目录，并给出绝对 TIEBA_DB_PATH，
  // 避免相对路径随启动方式变化导致「数据写进另一个库」。
  const appDir = path.dirname(app.getPath('exe'));
  const dataDir = path.join(appDir, 'data');
  try {
    fs.mkdirSync(dataDir, { recursive: true });
  } catch (err) {
    console.error('[backend] 无法创建数据目录:', dataDir, err);
  }
  // stdin 用 pipe：后端监视管道 EOF，Electron 退出（含崩溃）时 OS 关闭管道，
  // 后端读 EOF 后自杀。这是唯一实测可靠的「父进程死 → 后端死」机制；
  // taskkill /F /T 杀不掉 PyInstaller onefile 解出的 python 子进程。
  backendProc = spawn(exe, [], {
    cwd: appDir,
    env: {
      ...process.env,
      TIEBA_ANALYTICS_PORT: String(port),
      TIEBA_ANALYTICS_HOST: '127.0.0.1',
      TIEBA_DB_PATH: path.join(dataDir, 'tieba_analytics.db'),
    },
    stdio: ['pipe', 'ignore', 'ignore'],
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

let backendStopped = false;

// Windows 上 child.kill() 只结束 wrapper 进程，PyInstaller 单文件 exe
// 解压出的 python 子进程会留在后台（实测关掉 App 后面端仍在跑）。
// 必须用 taskkill /T 连整棵进程树一起结束。
function killBackend() {
  if (backendStopped) return;
  backendStopped = true;
  if (!backendProc || backendProc.killed) return;
  const pid = backendProc.pid;
  if (process.platform === 'win32' && pid) {
    try {
      spawn('taskkill', ['/F', '/T', '/PID', String(pid)], {
        stdio: 'ignore', windowsHide: true,
      });
    } catch (err) {
      console.error('[backend] taskkill failed:', err);
    }
  }
  try {
    backendProc.kill();
  } catch (err) {
    // 已经退出就忽略
  }
}

app.on('window-all-closed', () => { killBackend(); app.quit(); });

// before-quit 可能在窗口关闭前触发；preventDefault 让清理跑完再真正退出，
// 否则 Electron 会直接结束而 taskkill 还没来得及执行。
app.on('before-quit', (event) => {
  if (backendStopped) return;
  event.preventDefault();
  killBackend();
  setTimeout(() => app.quit(), 150);
});

// 进程被强杀 / 崩溃时的最后一道清理。
process.on('exit', killBackend);
process.on('SIGINT', () => { killBackend(); process.exit(0); });
process.on('SIGTERM', () => { killBackend(); process.exit(0); });
