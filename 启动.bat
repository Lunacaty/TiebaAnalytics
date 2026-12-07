@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [错误] 找不到 .venv，请先在仓库根目录创建虚拟环境。
  pause
  exit /b 1
)

if not exist "src\tieba-analytics-frontend\frontend\dist\index.html" (
  echo [提示] 前端尚未构建，正在构建...
  pushd src\tieba-analytics-frontend\frontend
  call npm install
  call npm run build
  popd
  if not exist "src\tieba-analytics-frontend\frontend\dist\index.html" (
    echo [错误] 前端构建失败。
    pause
    exit /b 1
  )
)

echo 启动中，浏览器会自动打开...
".venv\Scripts\python.exe" run_local.py
pause
