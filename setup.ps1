$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Require-Command([string]$Name) {
    $cmd = Get-Command $Name -ErrorAction SilentlyContinue
    if (-not $cmd) { throw "Не найдена зависимость: $Name" }
    return $cmd.Source
}

function Check-Version([string]$Path, [string[]]$Args, [version]$Minimum, [string]$Label) {
    $line = (& $Path @Args 2>&1 | Select-Object -First 1 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { throw "Не удалось проверить версию $Label. Вывод: $line" }
    $match = [regex]::Match($line, '\d+\.\d+(?:\.\d+)?')
    if (-not $match.Success) { throw "Не удалось разобрать версию $Label из: $line" }
    $version = [version]($match.Value + $(if (($match.Value.Split('.')).Count -eq 2) { '.0' } else { '' }))
    if ($version -lt $Minimum) { throw "$Label $Minimum или новее необходим. Найдено: $version" }
    Write-Host "OK: $Label $version"
}

$pythonCmd = Require-Command "python"
$nodeCmd = Require-Command "node"
$npmCmd = Require-Command "npm"
$null = Require-Command "ffmpeg"
$null = Require-Command "ffprobe"
Check-Version $pythonCmd @("--version") ([version]"3.10.0") "Python"
Check-Version $nodeCmd @("--version") ([version]"18.0.0") "Node.js"
Check-Version $npmCmd @("--version") ([version]"9.0.0") "npm"

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    & $pythonCmd -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Не удалось создать виртуальное окружение Python" }
}
$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
& $python -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "Не удалось обновить pip в .venv" }
& $python -m pip install -r requirements-windows.txt
if ($LASTEXITCODE -ne 0) { throw "Не удалось установить Python-зависимости в .venv" }

foreach ($dir in @("workspace", "workspace/jobs", "workspace/brands", "workspace/assets", "runtime", "config")) {
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
}
if (-not (Test-Path "config/reels-fabric.json")) {
    Copy-Item "config/reels-fabric.example.json" "config/reels-fabric.json"
}

$enginePython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$kit = Join-Path $PSScriptRoot "plugins\it-reelsmaker\skills\it-reelsmaker\scripts\kit.py"
$remotion = Join-Path $PSScriptRoot "runtime\remotion"
if (-not (Test-Path (Join-Path $remotion "package.json"))) {
    & $enginePython $kit new $remotion
    if ($LASTEXITCODE -ne 0) { throw "Не удалось создать Remotion-проект командой kit.py new" }
}
if (-not (Test-Path (Join-Path $remotion "node_modules"))) {
    Push-Location $remotion
    try {
        & $npmCmd install
        if ($LASTEXITCODE -ne 0) { throw "Не удалось установить npm-зависимости Remotion в локальный проект" }
    } finally { Pop-Location }
}
Push-Location $remotion
try {
    $browserCheck = & (Join-Path $remotion "node_modules\.bin\remotion.cmd") browser ensure --browser=chrome 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Remotion не подтвердил наличие браузера сейчас; первый рендер попытается подготовить его автоматически. Вывод: $($browserCheck | Out-String)"
    }
} finally { Pop-Location }
Write-Host "Среда Python, Remotion и браузер готовы. Дополнительно проверьте: .venv\Scripts\python.exe fabric.py doctor"
