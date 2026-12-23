# Start the dashboard or pass the same arguments as launch_app.py.
$ErrorActionPreference = 'Stop'

Push-Location -LiteralPath $PSScriptRoot
try {
    $python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    # This copy is written last. Without it .venv is missing or unfinished.
    $installed = Join-Path $PSScriptRoot '.venv\requirements.txt'
    if (-not (Test-Path -LiteralPath $installed)) {
        # The pinned packages have no wheels for Python 3.13 and newer.
        $created = $false
        foreach ($candidate in 'py -3.12', 'py -3.11', 'py -3.10', 'python') {
            [string[]]$command = -split $candidate
            if (-not (Get-Command -Name $command[0] -CommandType Application -ErrorAction SilentlyContinue)) { continue }
            $options = @($command | Select-Object -Skip 1)
            & $command[0] @options -c 'import sys; sys.exit(not (3, 10) <= sys.version_info[:2] <= (3, 12))'
            if ($LASTEXITCODE -ne 0) { continue }
            & $command[0] @options -m venv --clear .venv
            if ($LASTEXITCODE -ne 0) { throw 'Creating .venv failed.' }
            $created = $true
            break
        }
        if (-not $created) { throw 'Install Python 3.12 from python.org. Versions 3.10 and 3.11 work too.' }
    }
    # Install again whenever requirements.txt changes.
    $wanted = Get-Content -LiteralPath 'requirements.txt' -Raw
    if (-not (Test-Path -LiteralPath $installed) -or (Get-Content -LiteralPath $installed -Raw) -ne $wanted) {
        & $python -m pip install -r requirements.txt
        if ($LASTEXITCODE -ne 0) { throw 'Installing the dependencies failed.' }
        Copy-Item -LiteralPath 'requirements.txt' -Destination $installed
    }
    & $python -X utf8 launch_app.py @args
    $result = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $result
