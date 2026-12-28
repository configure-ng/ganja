Param(
    # A plain switch, not -Confirm:$false, so "powershell.exe -File" callers can set it.
    [switch]$NoConfirm = $false,
    [switch]$Local = $false,
    [switch]$NoShortcuts = $false,
    # The AI add-on: -AI installs it, -NoAI skips the question.
    [switch]$AI = $false,
    [switch]$NoAI = $false,
    # A release's own files, passed by its installer: Ganja, and the library
    # versions it was tested with. Without them, the latest from GitHub.
    [string]$Wheel = "",
    [string]$Constraints = "",
    [string]$ExePathOutFile = ""
)

$ErrorActionPreference = "Stop"

# This fork (native Windows mic passthrough) is not on PyPI, so install it from
# GitHub. A source archive rather than git+https: uv needs git for that, and
# most Windows machines lack it.
$PackageSource = "ganja @ https://github.com/configure-ng/ganja/archive/refs/heads/master.zip"
if ($Wheel) { $PackageSource = "ganja @ " + ([uri]$Wheel).AbsoluteUri }

Write-Host "--- Ganja Windows Installer ---" -ForegroundColor Cyan

function Resolve-GanjaExe {
    # uv's bin dir first, so an unrelated pip install earlier on PATH does not win.
    $uvBinDir = ""
    try { $uvBinDir = (uv tool dir --bin 2>$null | Out-String).Trim() } catch { }
    $candidates = @(
        $(if ($uvBinDir) { Join-Path $uvBinDir "ganja.exe" }),
        (Get-Command ganja -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source),
        (Join-Path $env:LOCALAPPDATA "uv\bin\ganja.exe"),
        (Join-Path $HOME ".local\bin\ganja.exe") # uv also uses this on some setups
    )
    foreach ($p in $candidates) { if ($p -and (Test-Path $p)) { return $p } }
    return ""
}

function Get-ToolPython {
    # The Python that Ganja is installed into, if it is.
    try {
        $python = Join-Path (uv tool dir 2>$null | Out-String).Trim() "ganja\Scripts\python.exe"
        if (Test-Path $python) { return $python }
    } catch { }
    return ""
}

function Get-RadeonTarget {
    # The chip name AMD's PyTorch for Windows goes by, if this computer has a
    # card that it covers; "" leaves the choice of PyTorch to uv. Whole names:
    # laptop cards sell under nearly the same ones with other chips.
    # https://rocm.docs.amd.com/projects/ai-ecosystem/en/latest/compatibility/compatibility-matrix.html
    if ([System.Environment]::OSVersion.Version.Build -lt 22000) { return "" } # Windows 11
    $cards = @(Get-CimInstance Win32_VideoController | ForEach-Object { "$($_.Name)" -replace "\(TM\)", "" })
    if ($cards -match "NVIDIA") { return "" }
    $targets = [ordered]@{
        "RX 9070( XT| GRE)?|AI PRO R9700S?|AI PRO R9600D?" = "gfx1201"
        "RX 9060( XT( LP)?)?|RX 9050"                      = "gfx1200"
        "RX 7900 (XTX|XT|GRE)|PRO W7900D?|PRO W7800"       = "gfx1100"
        "RX 7800 XT|RX 7700( XT)?|PRO W7700|PRO V710"      = "gfx1101"
        "RX 7600"                                          = "gfx1102"
        "PRO W6800|PRO V620"                               = "gfx1030"
    }
    foreach ($names in $targets.Keys) {
        if ($cards -match "^AMD Radeon ($names)$") { return $targets[$names] }
    }
    return ""
}

# 1. Check for Winget
if (!(Get-Command winget -ErrorAction SilentlyContinue)) {
    Write-Error "Winget not found. Please ensure you are on a modern version of Windows 10 or 11."
    exit 1
}

# Determine packages to install
$installList = @("ganja (via uv)")
$skipDeno = $false
if (Get-Command node -ErrorAction SilentlyContinue) {
    Write-Host "Node.js detected. Skipping Deno installation."
    $skipDeno = $true
}

if (!(Get-Command ffmpeg -ErrorAction SilentlyContinue)) { $installList += "ffmpeg" }
if (!$skipDeno -and !(Get-Command deno -ErrorAction SilentlyContinue)) { $installList += "deno" }

Write-Host "The following packages will be installed/updated: $($installList -join ', ')"
if (!$NoConfirm) {
    $confirmation = Read-Host "Do you want to proceed? (y/n)"
    if ($confirmation -notmatch "^[Yy]$") {
        Write-Host "Installation cancelled."
        exit 1
    }
}

# The AI add-on: the PyTorch models that take the singer out of songs, time
# their lyrics and turn their melody into notes to sing along to. Large, so it
# is asked for; an upgrade of an install that has it (or the note chart add-on
# it grew from) keeps it.
$withAI = $AI
if (!$AI -and !$NoAI) {
    $hasAI = $false
    $toolPython = Get-ToolPython
    if ($toolPython) {
        try {
            & $toolPython -c "import torch" 2>$null
            $hasAI = ($LASTEXITCODE -eq 0)
        } catch { }
    }
    if ($hasAI) {
        $withAI = $true
    } elseif (!$NoConfirm) {
        Write-Host "The AI add-on makes karaoke tracks of ordinary songs (the singer taken out, the"
        Write-Host "lyrics timed word by word) and draws each song's melody as notes to sing along to."
        Write-Host "It downloads 6-8 GB (PyTorch and the models) and works best with an NVIDIA or"
        Write-Host "recent Radeon graphics card."
        $answer = Read-Host "Do you want to install the AI add-on? (y/n)"
        $withAI = $answer -match "^[Yy]$"
    }
}

# 2. Install Dependencies via Winget
Write-Host "Installing Winget dependencies..." -ForegroundColor Yellow

# Install Visual C++ Redistributable (Required for gevent/greenlet)
Write-Host "Checking Visual C++ Redistributable..."
winget list -e --id "Microsoft.VCRedist.2015+.x64" --accept-source-agreements
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing Visual C++ Redistributable (x64)..."
    winget install --id "Microsoft.VCRedist.2015+.x64" -e --silent --accept-source-agreements --accept-package-agreements
} else {
    Write-Host "Visual C++ Redistributable is already installed."
}

# Install FFmpeg
if (!(Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Host "Installing ffmpeg..."
    winget install --id=Gyan.FFmpeg -e --silent --accept-source-agreements --accept-package-agreements
    if ($LASTEXITCODE -ne 0) { throw "Failed to install ffmpeg via winget" }
} else {
    Write-Host "ffmpeg is already installed."
}

# 3. Install Deno
if (!$skipDeno) {
    if (!(Get-Command deno -ErrorAction SilentlyContinue)) {
        Write-Host "Installing deno..."
        winget install --id=DenoLand.Deno -e --silent --accept-source-agreements --accept-package-agreements
        if ($LASTEXITCODE -ne 0) { throw "Failed to install deno via winget" }
    } else {
        Write-Host "deno is already installed."
    }
}

# 4. Install/Configure uv
if (!(Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv..."
    # Attempt to install uv via irm
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    if ($LASTEXITCODE -ne 0) { throw "Failed to install uv" }

    # Reload Path for the current session
    $env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
}
# 5. Install/Upgrade dependencies via uv
Write-Host "Checking for existing uv installations..." -ForegroundColor Yellow
$uvPackages = ""
$uvPackages = uv tool list | Out-String

# 6. install ganja with uv
$wasInstalled = $uvPackages -match "ganja"
$source = if ($Local) { "." } else { $PackageSource }
# Not the newest Python: some libraries have no ready-made build for it until
# months after it comes out, and fugashi does not build without MeCab.
$extraArgs = @("--python", "3.13")
if ($Constraints) { $extraArgs += @("--constraints", $Constraints) }
$radeon = ""
$uvVersion = @()
if ($withAI) {
    Write-Host "Including the AI add-on..." -ForegroundColor Yellow
    $source = if ($Local) { ".[ai]" } else { $PackageSource -replace "^ganja @", "ganja[ai] @" }
    # The vocal separator pins an old beartype that fails on new Pythons.
    $overrides = Join-Path $env:TEMP "ganja-overrides.txt"
    Set-Content -Path $overrides -Value "beartype>=0.22" -Encoding ASCII
    $extraArgs += @("--overrides", $overrides)
    $radeon = Get-RadeonTarget
    if ($radeon) {
        Write-Host "Using AMD's PyTorch for this Radeon card ($radeon)..." -ForegroundColor Yellow
        # uv 0.14 refuses AMD's rocm-sdk-core for having a command called amdclang++.
        $uvVersion = @("tool", "run", "uv@0.13.17")
        # AMD's index also carries common libraries, which come from PyPI when
        # newer there. The ROCm packages are pinned because others hold their
        # names on PyPI: a "newer" one there is not AMD's.
        $extraArgs += @("--index", "https://stable.repo.amd.com/rocm/whl-next/", "--index-strategy", "unsafe-best-match")
        foreach ($package in @(
            "torch[device-$radeon]==2.15.0+rocm10.2.0",
            "torchvision[device-$radeon]==0.29.2+rocm10.2.0",
            "torchaudio==2.11.1+rocm10.2.0",
            "rocm==10.2.0",
            "rocm-sdk-device-$radeon==10.2.0",
            "rocm-bootstrap==0.3.0"
        )) { $extraArgs += @("--with", $package) }
    } else {
        # "auto" picks the CUDA build of PyTorch for an NVIDIA card, else the CPU one.
        $extraArgs += @("--torch-backend", "auto")
    }
}
if ($wasInstalled) {
    # Reinstall rather than "uv tool upgrade": the archive URL never changes, so
    # only a refetch picks up new commits, and it also replaces a PyPI install.
    Write-Host "Upgrading ganja via uv..." -ForegroundColor Yellow
    uv @uvVersion tool install --force --reinstall @extraArgs $source
} else {
    Write-Host "Installing ganja via uv..." -ForegroundColor Yellow
    uv @uvVersion tool install @extraArgs $source
}
if ($LASTEXITCODE -ne 0) { throw "Failed to install/upgrade ganja via uv tool" }

if ($radeon) {
    & (Get-ToolPython) -c "import sys, torch; sys.exit(0 if torch.cuda.is_available() else 3)"
    if ($LASTEXITCODE -eq 0) {
        Write-Host "The AI add-on will use the Radeon card." -ForegroundColor Green
    } else {
        Write-Host "The AI add-on cannot reach the Radeon card and will use the CPU, which is slow." -ForegroundColor Yellow
        Write-Host "Update AMD Software: Adrenalin Edition to 26.11.2 or newer, then restart Ganja." -ForegroundColor Yellow
    }
}

# 7. Locate the installed executable
$ganjaExe = Resolve-GanjaExe
if (!$ganjaExe) {
    Write-Host "Could not find ganja.exe after installation." -ForegroundColor Red
}
if ($ExePathOutFile -and $ganjaExe) {
    # ANSI: Inno Setup's LoadStringFromFile reads it that way.
    Set-Content -Path $ExePathOutFile -Value $ganjaExe -Encoding Default -NoNewline
}

# 8. Create Desktop Shortcuts
if ($NoShortcuts) {
    Write-Host "Skipping desktop shortcuts (-NoShortcuts)." -ForegroundColor Yellow
} else {
    Write-Host "Creating Desktop Shortcuts..." -ForegroundColor Yellow
    try {
        $desktopPath = [System.Environment]::GetFolderPath("Desktop")
        if ([string]::IsNullOrWhiteSpace($desktopPath)) { throw "Could not resolve Desktop path" }

        if ($ganjaExe) {
            $WScriptShell = New-Object -ComObject WScript.Shell

            # Download Icon from GitHub once if needed
            $iconPath = Join-Path ([System.IO.Path]::GetDirectoryName($ganjaExe)) "logo.ico"
            $iconFound = $false
            try {
                $iconUrl = "https://raw.githubusercontent.com/configure-ng/ganja/refs/heads/master/ganja/static/icons/logo.ico"
                if (!(Test-Path $iconPath)) {
                    Invoke-WebRequest -Uri $iconUrl -OutFile $iconPath -ErrorAction Stop
                }
                if (Test-Path $iconPath) { $iconFound = $true }
            } catch {
                Write-Host "Could not download icon from GitHub." -ForegroundColor Cyan
            }

            # Create multiple shortcuts
            $shortcutConfigs = @(
                @{ Name = "Ganja"; Args = "" },
                @{ Name = "Ganja (headless)"; Args = "--headless" }
            )

            foreach ($config in $shortcutConfigs) {
                $sName = $config.Name
                $shortcutPath = Join-Path $desktopPath "$sName.lnk"
                $shortcut = $WScriptShell.CreateShortcut($shortcutPath)
                $shortcut.TargetPath = $ganjaExe
                $shortcut.Arguments = $config.Args
                $shortcut.WorkingDirectory = [System.IO.Path]::GetDirectoryName($ganjaExe)
                if ($iconFound) {
                    $shortcut.IconLocation = "$iconPath,0"
                }
                $shortcut.Save()
                Write-Host "Created shortcut: $sName" -ForegroundColor Green
            }
        } else {
            Write-Host "Could not find ganja.exe to create shortcuts." -ForegroundColor Red
        }
    } catch {
        Write-Host "Failed to create desktop shortcuts: $($_.Exception.Message)" -ForegroundColor Red
    }
}

Write-Host "`n--------------------------------------------------------" -ForegroundColor Green
Write-Host "Installation complete!" -ForegroundColor Green
Write-Host "Please restart your terminal (PowerShell) to ensure all PATH changes are loaded."
Write-Host "USB microphones are picked up automatically: plug one in and sing."
Write-Host "Then, simply run: `ganja` or launch Ganja from the desktop shortcuts."
Write-Host "`nTIP: Put your karaoke files in: $(Join-Path $HOME 'ganja-songs')" -ForegroundColor Cyan
Write-Host "--------------------------------------------------------"

# Offer to set an admin password while the box is still open to everyone.
# -NoConfirm (used by the Inno bootstrapper and the CI smoketest) skips it,
# leaving the open-by-default state untouched.
if (!$NoConfirm -and $ganjaExe) {
    $appData = if ($env:APPDATA) { $env:APPDATA } else { $HOME }
    $defaultConfig = Join-Path $appData "ganja\config.ini"
    $offerPassword = $true
    if ($wasInstalled) {
        if (!(Test-Path $defaultConfig)) {
            # Existing install keeping its config elsewhere, or never run: a
            # default-path password would orphan a file the server never reads.
            $offerPassword = $false
        } else {
            & $ganjaExe set-admin-password --status 2>$null | Out-Null
            if ($LASTEXITCODE -eq 0) { $offerPassword = $false }
        }
    }
    if ($offerPassword) {
        Write-Host "`nSetting an admin password is recommended to secure Ganja. Without one," -ForegroundColor Yellow
        Write-Host "anyone on your network can control playback, edit songs and shut the system down."
        $reply = Read-Host "Set an admin password? [Y/n]"
        if ($reply -match '^(n|no)$') {
            Write-Host "Skipped. Ganja stays open to everyone on the network."
        } else {
            & $ganjaExe set-admin-password
        }
    }
}

# Last, as everything else is done by now: skipped or failed, it costs nothing.
# The Inno bootstrapper downloads them itself, with a button to skip it.
if ($withAI -and $ganjaExe -and !$ExePathOutFile) {
    Write-Host "`nDownloading the AI models (5.2 GB, less what is already here), so the first song" -ForegroundColor Yellow
    Write-Host "does not wait for them. Ganja is installed: press Ctrl+C to leave them for later."
    & $ganjaExe download-models
}
