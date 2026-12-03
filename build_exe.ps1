# 打包通用视频下载器为 EXE（PowerShell 版，避免 bat 中文编码问题）
# 用法：右键 → 使用 PowerShell 运行，或在 PS 里执行 .\build_exe.ps1
$ErrorActionPreference = "Stop"
$py = "C:\Users\25034\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
Set-Location $PSScriptRoot
$release = Join-Path $PSScriptRoot "release"

Write-Host "===== 清理旧构建 ====="
Remove-Item -Recurse -Force build, dist, $release -ErrorAction SilentlyContinue
Get-ChildItem -Filter "*.spec" | Remove-Item -Force

Write-Host "===== 安装依赖 ====="
& $py -m pip install pyinstaller playwright -q

Write-Host "===== 打包 GUI 版 ====="
& $py -m PyInstaller --noconfirm --clean --onefile --windowed --name UniversalDownloader `
  --hidden-import tkinter --hidden-import requests --hidden-import bs4 --hidden-import lxml `
  --hidden-import playwright --hidden-import playwright.sync_api --hidden-import cf_bypass gui.py

Write-Host "===== 打包 CLI 版 ====="
& $py -m PyInstaller --noconfirm --clean --onefile --console --name UniversalDownloader_CLI `
  --hidden-import requests --hidden-import bs4 --hidden-import lxml `
  --hidden-import playwright --hidden-import playwright.sync_api --hidden-import cf_bypass cli.py

Write-Host "===== 组装发布目录 ====="
New-Item -ItemType Directory -Force -Path $release | Out-Null
Move-Item (Join-Path $PSScriptRoot "dist\UniversalDownloader.exe") (Join-Path $release "通用视频下载器.exe")
Copy-Item (Join-Path $release "通用视频下载器.exe") (Join-Path $release "通用视频下载器_新版.exe")
Move-Item (Join-Path $PSScriptRoot "dist\UniversalDownloader_CLI.exe") (Join-Path $release "通用视频下载器_CLI.exe")
Copy-Item (Join-Path $PSScriptRoot "sites.json") $release
Copy-Item (Join-Path $PSScriptRoot "README.md") $release
Remove-Item -Recurse -Force dist

# 浏览器绕过：随程序附带 Playwright Chromium（整包拷走即可用）
$mb = Join-Path $env:LOCALAPPDATA "ms-playwright"
if (Test-Path $mb) {
  $dst = Join-Path $release "ms-playwright"
  New-Item -ItemType Directory -Force -Path $dst | Out-Null
  Get-ChildItem $mb -Directory | Where-Object { $_.Name -match '^(chromium|chromium_headless_shell|ffmpeg|winldd)-\d+$' } | ForEach-Object {
    Copy-Item -Recurse -Force $_.FullName (Join-Path $dst $_.Name)
    Write-Host "已附带浏览器组件: $($_.Name)"
  }
} else {
  Write-Host "未找到本机 ms-playwright，跳过浏览器附带；可运行: playwright install chromium"
}

# 附带 ffmpeg（用于 TS->MP4 remux；找不到也能运行，只是输出 TS 容器）
$ff = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\Gyan.FFmpeg*\**\ffmpeg.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
if ($ff) {
  $bin = $ff.Directory.FullName
  Copy-Item (Join-Path $bin "ffmpeg.exe") $release
  Copy-Item (Join-Path $bin "ffprobe.exe") $release
  Write-Host "已附带 ffmpeg: $bin"
}

Write-Host "===== 完成 ====="
Get-ChildItem $release | Select-Object Name, @{n="MB";e={[math]::Round($_.Length/1MB,1)}} | Format-Table -AutoSize
Write-Host "发布目录: $release"
