# Prefer the per-install inference environment to the Codex-managed interpreter.
$ErrorActionPreference = 'Stop'
$runner = Join-Path $PSScriptRoot 'thaicue.py'
$managed = Join-Path $HOME '.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe'
$pythonPath = $env:THAICUE_PYTHON
$config = Join-Path $PSScriptRoot 'runtime.local.json'
if (-not $pythonPath -and (Test-Path -LiteralPath $config -PathType Leaf)) {
    if ((Get-Item -LiteralPath $config).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Refusing linked ThaiCue runtime settings.'
    }
    $runtime = Get-Content -LiteralPath $config -Encoding UTF8 -Raw | ConvertFrom-Json
    $pythonPath = $runtime.python
    if ($pythonPath -and $pythonPath -notmatch '^[a-zA-Z]:[\\/].+[\\/]python\.exe$') {
        throw 'Invalid local Python path.'
    }
}
if (-not $pythonPath -and (Test-Path -LiteralPath $managed -PathType Leaf)) {
    $pythonPath = $managed
}
if (-not $pythonPath) {
    $pythonPath = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notmatch 'Microsoft[\\/]WindowsApps' } |
        Select-Object -First 1 -ExpandProperty Source
}
if (-not $pythonPath -or -not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
    throw 'Set THAICUE_PYTHON to an existing Python 3.11+ executable.'
}
& $pythonPath -B -X utf8 $runner @args
exit $LASTEXITCODE
