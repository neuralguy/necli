& {
    $ErrorActionPreference = 'Stop'
    if ($env:OS -ne 'Windows_NT' -or ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64' -and $env:PROCESSOR_ARCHITEW6432 -ne 'AMD64')) {
        throw 'This installer requires Windows x86-64'
    }

    $release = Invoke-RestMethod -Uri 'https://api.github.com/repos/neuralguy/necli/releases/latest'
    $asset = $release.assets | Where-Object name -eq 'necli-windows-x86_64.exe'
    if ($asset.digest -notmatch '^sha256:[a-f0-9]{64}$') { throw 'Missing release digest' }
    $bin = Join-Path $env:LOCALAPPDATA 'Programs\NeCLI'
    New-Item -ItemType Directory -Force -Path $bin | Out-Null
    $tmp = Join-Path $bin ("$([guid]::NewGuid()).exe")
    $dest = Join-Path $bin 'necli.exe'
    try {
        Invoke-WebRequest -UseBasicParsing -Uri $asset.browser_download_url -OutFile $tmp
        if ("sha256:$((Get-FileHash -Algorithm SHA256 -LiteralPath $tmp).Hash)" -ne $asset.digest) {
            throw 'SHA-256 mismatch. Installation cancelled'
        }
        & $tmp --help | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Executable check failed' }
        Move-Item -LiteralPath $tmp -Destination $dest -Force
    } finally {
        if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp }
    }

    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    if ($userPath -split ';' -notcontains $bin) {
        [Environment]::SetEnvironmentVariable('Path', "$bin;$userPath", 'User')
    }
    if ($env:Path -split ';' -notcontains $bin) { $env:Path = "$bin;$env:Path" }
    Write-Host "Installed $dest. Run: necli cli"
}
