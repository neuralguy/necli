& {
    $ErrorActionPreference = 'Stop'
    if ($env:OS -ne 'Windows_NT' -or ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64' -and $env:PROCESSOR_ARCHITEW6432 -ne 'AMD64')) {
        throw 'This installer requires Windows x86-64'
    }

    $base = 'https://github.com/neuralguy/necli/releases/latest/download'
    $asset = 'necli-windows-x86_64.exe'
    $bin = Join-Path $env:LOCALAPPDATA 'Programs\NeCLI'
    New-Item -ItemType Directory -Force -Path $bin | Out-Null
    $tmp = Join-Path $bin ("$([guid]::NewGuid()).exe")
    $dest = Join-Path $bin 'necli.exe'
    try {
        Invoke-WebRequest -UseBasicParsing -Uri "$base/$asset" -OutFile $tmp
        Invoke-WebRequest -UseBasicParsing -Uri "$base/$asset.sha256" -OutFile "$tmp.sha256"
        $expected = Get-Content -Raw -LiteralPath "$tmp.sha256"
        if ((Get-FileHash -Algorithm SHA256 -LiteralPath $tmp).Hash -ne $expected.Trim()) {
            throw 'SHA-256 mismatch. Installation cancelled'
        }
        & $tmp --help | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Executable check failed' }
        Move-Item -LiteralPath $tmp -Destination $dest -Force
    } finally {
        foreach ($file in @($tmp, "$tmp.sha256")) {
            if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file }
        }
    }

    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    if ($userPath -split ';' -notcontains $bin) {
        [Environment]::SetEnvironmentVariable('Path', "$bin;$userPath", 'User')
    }
    if ($env:Path -split ';' -notcontains $bin) { $env:Path = "$bin;$env:Path" }
    Write-Host "Installed $dest. Run: necli cli"
}
