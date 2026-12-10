#requires -version 5.1
<#
  Antigravity 汉化补丁工具 —— 一键打包（PowerShell 封装）

  产出两种发布形态（功能相同）：
      dist\Antigravity-Patcher.exe / dist\Restore.exe             onefile 单文件（普通用户）
      dist\onedir\Antigravity-Patcher\ 与 dist\onedir\Restore\     onedir 目录形态（受限环境备用）

  用法：
      .\build.ps1                # 完整打包（onefile + onedir）
      .\build.ps1 -Only onedir   # 只打 onedir 形态
      .\build.ps1 -Only onefile  # 只打 onefile 形态
      .\build.ps1 -CleanOnly     # 只清理 dist / build
      .\build.ps1 -KeepBuild     # 保留 build 中间目录
      .\build.ps1 -NoSmoke       # 跳过打包后的 --version 冒烟

  如果 PowerShell 阻止运行脚本，可临时执行：
      Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
  或直接运行：python build.py
#>
[CmdletBinding()]
param(
    [ValidateSet('all', 'onefile', 'onedir')]
    [string]$Only = 'all',
    [switch]$CleanOnly,
    [switch]$KeepBuild,
    [switch]$NoSmoke
)

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here

# 中文输出统一走 UTF-8，避免控制台乱码
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
try { $OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'

$python = $null
foreach ($cand in @('python', 'python3', 'py')) {
    $cmd = Get-Command $cand -ErrorAction SilentlyContinue
    if ($cmd) { $python = $cmd.Source; break }
}
if (-not $python) {
    Write-Host 'x 未找到 Python，请先安装 Python 3.9+ 并加入 PATH。' -ForegroundColor Red
    exit 1
}

$argsList = @('build.py')
if ($CleanOnly) { $argsList += '--clean-only' }
if ($KeepBuild) { $argsList += '--keep-build' }
if ($NoSmoke)   { $argsList += '--no-smoke' }
if ($Only -ne 'all') { $argsList += @('--only', $Only) }

# PyInstaller 的 INFO 日志走 stderr。PowerShell 把原生命令的 stderr 当错误记录，
# 在 $ErrorActionPreference = 'Stop' 且输出被重定向（2>&1）时会中断脚本。
# 这里临时放宽为 Continue，只以真实退出码判断成败。
$__eap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
& $python @argsList
$code = $LASTEXITCODE
$ErrorActionPreference = $__eap
if ($code -ne 0) {
    Write-Host ("x 打包失败，退出码 {0}" -f $code) -ForegroundColor Red
}
exit $code
