# 一键构建桌面应用：前端 -> 后端 exe -> Electron 安装包
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Frontend = Join-Path $Root "src\tieba-analytics-frontend\frontend"
$Desktop = Join-Path $Root "desktop"
$VenvPy = Join-Path $Root ".venv\Scripts\python.exe"

Write-Host "==> [1/3] 构建前端（桌面模式：相对路径）" -ForegroundColor Cyan
Push-Location $Frontend
$env:VITE_DESKTOP = "1"
if (-not (Test-Path "node_modules")) { npm install }
npm run build
if ($LASTEXITCODE -ne 0) { throw "前端构建失败" }
Pop-Location

Write-Host "==> [2/3] 打包后端 exe（PyInstaller）" -ForegroundColor Cyan
Push-Location $Root
& $VenvPy -m PyInstaller desktop/backend.spec --noconfirm --distpath desktop/dist --workpath desktop/build
if ($LASTEXITCODE -ne 0) { throw "后端打包失败" }
Pop-Location

Write-Host "==> [3/3] 构建 Electron 安装包" -ForegroundColor Cyan
Push-Location $Desktop
if (-not (Test-Path "node_modules")) { npm install }
npm run dist
if ($LASTEXITCODE -ne 0) { throw "Electron 打包失败" }
Pop-Location

Write-Host ""
Write-Host "完成。产物在 desktop/release/" -ForegroundColor Green
Get-ChildItem (Join-Path $Desktop "release") -Filter "*.exe" | ForEach-Object { Write-Host ("  " + $_.Name + "  (" + [math]::Round($_.Length/1MB,1) + " MB)") }
