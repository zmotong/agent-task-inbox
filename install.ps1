<#
.SYNOPSIS
  Agent Task Inbox - Windows Federated Node One-Click Installer (v3.0.0)
.DESCRIPTION
  Installs Antigravity/WorkBuddy tracking hooks and a Tailscale-bound, Bearer-Token-authenticated
  background HTTP node service so your primary Mac/desktop Task Inbox can monitor and manage this Windows PC.
  Usage:
    irm https://raw.githubusercontent.com/zmotong/agent-task-inbox/main/install.ps1 | iex
#>

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$RepoOwner = "zmotong"
$RepoName = "agent-task-inbox"
$RepoRef = if ($env:TASK_INBOX_REF) { $env:TASK_INBOX_REF } else { "main" }
$Port = if ($env:TASK_INBOX_PORT) { [int]$env:TASK_INBOX_PORT } else { 18499 }
$NodeName = if ($env:TASK_INBOX_NODE_NAME) { $env:TASK_INBOX_NODE_NAME } else { "Windows" }
$InstallDir = if ($env:TASK_INBOX_INSTALL_DIR) { $env:TASK_INBOX_INSTALL_DIR } else { Join-Path $env:USERPROFILE ".gemini\config\plugins\task-inbox" }
$DataDir = if ($env:TASK_INBOX_DATA_DIR) { $env:TASK_INBOX_DATA_DIR } else { Join-Path $env:USERPROFILE ".gemini\antigravity\plugin_data\task-inbox" }
$TaskName = "AgentTaskInboxNode"

function Write-Utf8NoBom([string]$Path, [string]$Content) {
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Content, $utf8NoBom)
}

function Write-Info($msg) { Write-Host "[task-inbox] $msg" -ForegroundColor Cyan }
function Write-Warn($msg) { Write-Host "[task-inbox] $msg" -ForegroundColor Yellow }

# PowerShell 5.1 turns any stderr output from native executables into terminating errors when
# $ErrorActionPreference = "Stop". Always run probes/CLI tools with temporary Continue.
function Test-NativeOk([string]$Exe, [string[]]$ArgList) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Exe @ArgList *> $null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $prev
    }
}

function Run-Native([string]$Exe, [string[]]$ArgList) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Exe @ArgList
        return $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prev
    }
}

# 1. Resolve source directory (local checkout or download zip/git)
$TmpDir = $null
try {
    $ScriptDir = if ($PSScriptRoot) { $PSScriptRoot } else { "" }
    if ($ScriptDir -and (Test-Path (Join-Path $ScriptDir "server\http_server.py"))) {
        $SrcDir = $ScriptDir
        Write-Info "Using local source: $SrcDir"
    } else {
        $TmpDir = Join-Path ([System.IO.Path]::GetTempPath()) ("agent-task-inbox-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
        New-Item -ItemType Directory -Path $TmpDir -Force | Out-Null
        if (Get-Command git -ErrorAction SilentlyContinue) {
            Write-Info "Cloning https://github.com/$RepoOwner/$RepoName.git ($RepoRef)..."
            $rc = Run-Native "git" @("clone", "--depth", "1", "--branch", $RepoRef, "https://github.com/$RepoOwner/$RepoName.git", $TmpDir)
            if ($rc -ne 0) { throw "git clone failed with exit code $rc" }
            $SrcDir = $TmpDir
        } else {
            $ZipPath = Join-Path $TmpDir "repo.zip"
            $ZipUrl = "https://github.com/$RepoOwner/$RepoName/archive/refs/heads/$RepoRef.zip"
            Write-Info "Downloading $ZipUrl ..."
            Invoke-WebRequest -Uri $ZipUrl -OutFile $ZipPath -UseBasicParsing
            Expand-Archive -Path $ZipPath -DestinationPath $TmpDir -Force
            $Sub = Get-ChildItem -Path $TmpDir -Directory | Select-Object -First 1
            $SrcDir = $Sub.FullName
        }
    }

    # 2. Locate Python 3.10+ (skip Windows Store stub, scan common install dirs & Conda, auto-install via winget if missing)
    function Find-Python310 {
        $candidates = @()
        if ($env:TASK_INBOX_PYTHON) {
            $candidates += @{ cmd = $env:TASK_INBOX_PYTHON; args = @() }
        }
        foreach ($name in @("python", "python3")) {
            $g = Get-Command $name -ErrorAction SilentlyContinue
            if ($g -and $g.Source -and ($g.Source -notlike "*\WindowsApps\*")) {
                $candidates += @{ cmd = $g.Source; args = @() }
            }
        }
        if (Get-Command "py" -ErrorAction SilentlyContinue) {
            $candidates += @{ cmd = "py"; args = @("-3") }
        }
        # Scan common Windows Python & Conda installation paths even if not on PATH
        $globDirs = @(
            (Join-Path $env:LOCALAPPDATA "Programs\Python\Python3*"),
            "C:\Python3*",
            "D:\Python3*",
            (Join-Path $env:ProgramFiles "Python3*"),
            (Join-Path $env:USERPROFILE "anaconda3"),
            (Join-Path $env:USERPROFILE "miniconda3"),
            "C:\ProgramData\anaconda3",
            "C:\ProgramData\miniconda3",
            "D:\anaconda3",
            "D:\miniconda3",
            (Join-Path $env:APPDATA "uv\python\cpython-3.1*"),
            (Join-Path $env:LOCALAPPDATA "uv\python\cpython-3.1*")
        )
        foreach ($pattern in $globDirs) {
            foreach ($dir in (Get-Item -Path $pattern -ErrorAction SilentlyContinue | Sort-Object Name -Descending)) {
                $exe = Join-Path $dir.FullName "python.exe"
                if (Test-Path $exe) {
                    $candidates += @{ cmd = $exe; args = @() }
                }
            }
        }
        foreach ($cand in $candidates) {
            if (Test-NativeOk $cand.cmd @($cand.args + @("-c", "import sys; assert sys.version_info >= (3, 10)"))) {
                return $cand
            }
        }
        return $null
    }

    $PyInfo = Find-Python310
    if (-not $PyInfo) {
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            Write-Warn "Python 3.10+ not found. Auto-installing Python 3.12 via winget..."
            winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
            $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
            $PyInfo = Find-Python310
        } else {
            Write-Warn "Python 3.10+ and winget not found. Downloading official Python 3.12.8 installer (silent)..."
            $PyInstaller = Join-Path ([System.IO.Path]::GetTempPath()) "python-3.12.8-amd64.exe"
            Invoke-WebRequest -Uri "https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe" -OutFile $PyInstaller -UseBasicParsing
            Write-Info "Installing Python 3.12.8 silently (takes ~20-40s)..."
            $p = Start-Process -FilePath $PyInstaller -ArgumentList "/quiet InstallAllUsers=0 PrependPath=1 Include_test=0" -Wait -PassThru
            Remove-Item -Path $PyInstaller -Force -ErrorAction SilentlyContinue
            if ($p.ExitCode -ne 0) {
                Write-Warn "Python installer exited with code $($p.ExitCode)"
            }
            $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
            $PyInfo = Find-Python310
        }
    }
    if (-not $PyInfo) {
        throw "Python 3.10+ not found. Please install Python 3.12 (https://www.python.org/downloads/) or run 'winget install -e --id Python.Python.3.12', open a new PowerShell, and re-run."
    }
    $PyCmd = $PyInfo.cmd
    $PyArgsPrefix = $PyInfo.args
    $PyVer = & $PyCmd @($PyArgsPrefix + @("--version"))
    Write-Info "Using Python: $PyCmd ($PyVer)"

    # 3. Copy plugin & server files
    Write-Info "Installing files to $InstallDir ..."
    foreach ($sub in @("", "assets", "skills\inbox", "server", "ui\dist")) {
        New-Item -ItemType Directory -Path (Join-Path $InstallDir $sub) -Force | Out-Null
    }
    New-Item -ItemType Directory -Path $DataDir -Force | Out-Null

    Copy-Item (Join-Path $SrcDir "plugin.json") $InstallDir -Force
    Copy-Item (Join-Path $SrcDir "requirements.txt") $InstallDir -Force
    Copy-Item (Join-Path $SrcDir "assets\logo.svg") (Join-Path $InstallDir "assets") -Force
    Copy-Item (Join-Path $SrcDir "skills\inbox\SKILL.md") (Join-Path $InstallDir "skills\inbox") -Force
    Copy-Item (Join-Path $SrcDir "server\*.py") (Join-Path $InstallDir "server") -Force
    Copy-Item (Join-Path $SrcDir "ui\dist\app.html") (Join-Path $InstallDir "ui\dist") -Force

    # 4. Create isolated .venv and install `mcp`
    $VenvDir = Join-Path $InstallDir ".venv"
    $VenvPy = Join-Path $VenvDir "Scripts\python.exe"
    $VenvPyw = Join-Path $VenvDir "Scripts\pythonw.exe"
    if (-not (Test-Path $VenvPy)) {
        Write-Info "Creating isolated Python virtual environment (.venv)..."
        $rc = Run-Native $PyCmd @($PyArgsPrefix + @("-m", "venv", $VenvDir))
        if ($rc -ne 0) { throw "Failed to create .venv (exit $rc)" }
    }
    if (-not (Test-NativeOk $VenvPy @("-c", "import mcp"))) {
        Write-Info "Installing Python dependencies (mcp)..."
        $ReqPath = Join-Path $InstallDir "requirements.txt"
        $Installed = $false
        if (Get-Command uv -ErrorAction SilentlyContinue) {
            $rc = Run-Native "uv" @("pip", "install", "--python", $VenvPy, "-r", $ReqPath)
            if ($rc -eq 0) { $Installed = $true }
        }
        if (-not $Installed) {
            if (-not (Test-NativeOk $VenvPy @("-m", "pip", "--version"))) {
                Run-Native $VenvPy @("-m", "ensurepip", "--upgrade") | Out-Null
            }
            $rc = Run-Native $VenvPy @("-m", "pip", "install", "--quiet", "-r", $ReqPath)
            if ($rc -ne 0) { throw "Failed to install mcp dependency (exit $rc)" }
        }
    }
    $RunnerPy = if (Test-Path $VenvPyw) { $VenvPyw } else { $VenvPy }

    # 5. Generate Windows mcp_config.json & hooks.json (escaped paths for cmd /c)
    $McpCfg = @{
        mcpServers = @{
            task_inbox = @{
                command = $VenvPy
                args = @(
                    '${PLUGIN_ROOT}\server\mcp_server.py',
                    '--data_dir=${PLUGIN_DATA}'
                )
            }
        }
    }
    Write-Utf8NoBom (Join-Path $InstallDir "mcp_config.json") ($McpCfg | ConvertTo-Json -Depth 5)

    $HookScript = Join-Path $InstallDir "server\hook_handler.py"
    $HookCmd = "`"$VenvPy`" `"$HookScript`""
    $HooksCfg = @{
        "task-inbox-tracker" = @{
            SessionStart = @(@{ type = "command"; command = $HookCmd; timeout = 5 })
            PreInvocation = @(@{ type = "command"; command = $HookCmd; timeout = 5 })
            PreToolUse = @(@{ matcher = "*"; hooks = @(@{ type = "command"; command = $HookCmd; timeout = 5 }) })
            PostToolUse = @(@{ matcher = "*"; hooks = @(@{ type = "command"; command = $HookCmd; timeout = 5 }) })
            Stop = @(@{ type = "command"; command = $HookCmd; timeout = 5 })
        }
    }
    Write-Utf8NoBom (Join-Path $InstallDir "hooks.json") ($HooksCfg | ConvertTo-Json -Depth 6)
    Write-Info "Generated Windows mcp_config.json and hooks.json"

    # 6. Detect Tailscale IPv4 address
    $TailscaleIp = ""
    if (Get-Command tailscale -ErrorAction SilentlyContinue) {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $tsOut = & tailscale ip -4 2>$null
            if ($LASTEXITCODE -eq 0 -and $tsOut) {
                $TailscaleIp = ($tsOut | Select-Object -First 1).Trim()
            }
        } catch {} finally {
            $ErrorActionPreference = $prevEap
        }
    }
    if (-not $TailscaleIp) {
        $TsNic = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object { $_.IPAddress -like "100.*" -and $_.InterfaceAlias -match "Tailscale" } |
            Select-Object -First 1
        if ($TsNic) { $TailscaleIp = $TsNic.IPAddress }
    }
    $BindHost = if ($TailscaleIp) { $TailscaleIp } else { "0.0.0.0" }
    if ($TailscaleIp) {
        Write-Info "Detected Tailscale IP: $TailscaleIp (binding strictly to Tailscale interface)"
    } else {
        Write-Warn "Tailscale IP not detected; binding to 0.0.0.0 (protected by Bearer Token)"
    }

    # 7. Ensure persistent nodes.json with random Bearer Token
    $NodesPath = Join-Path $DataDir "nodes.json"
    $Token = ""
    $ExistingPeers = @()
    if (Test-Path $NodesPath) {
        try {
            $OldCfg = Get-Content $NodesPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($OldCfg.auth_token) { $Token = [string]$OldCfg.auth_token }
            if ($OldCfg.peers) { $ExistingPeers = $OldCfg.peers }
        } catch {}
    }
    if (-not $Token) {
        $Bytes = New-Object byte[] 24
        [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($Bytes)
        $Token = ([System.BitConverter]::ToString($Bytes) -replace "-", "").ToLower()
    }
    $NodesObj = @{
        self_name = $NodeName
        auth_token = $Token
        peers = $ExistingPeers
    }
    Write-Utf8NoBom $NodesPath ($NodesObj | ConvertTo-Json -Depth 5)

    # 8. Create silent launcher script & Windows Scheduled Task (runs at logon, no admin required)
    $LauncherCmd = Join-Path $InstallDir "start-node.cmd"
    $HttpScript = Join-Path $InstallDir "server\http_server.py"
    $HttpArgs = "`"$HttpScript`" --host `"$BindHost`" --port $Port --data_dir `"$DataDir`" --token `"$Token`""
    @"
@echo off
set PLUGIN_DATA=$DataDir
set TASK_INBOX_AUTH_TOKEN=$Token
"$RunnerPy" $HttpArgs
"@ | Set-Content -Path $LauncherCmd -Encoding ASCII

    # Stop previous node process if running
    Get-CimInstance Win32_Process -Filter "Name like 'python%.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like "*task-inbox*http_server.py*" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Milliseconds 300

    try {
        $Action = New-ScheduledTaskAction -Execute $RunnerPy -Argument $HttpArgs
        $Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
        $Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
        Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null
        Write-Info "Registered Windows Scheduled Task '$TaskName' (auto-start at logon)"
    } catch {
        Write-Warn "Could not register Scheduled Task ($($_.Exception.Message)); you can start manually via $LauncherCmd"
    }

    # Add Tailscale-only inbound firewall rule if running elevated
    $IsAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($IsAdmin) {
        try {
            Remove-NetFirewallRule -DisplayName "Agent Task Inbox (Tailscale)" -ErrorAction SilentlyContinue
            New-NetFirewallRule -DisplayName "Agent Task Inbox (Tailscale)" `
                -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port `
                -RemoteAddress "100.64.0.0/10" | Out-Null
            Write-Info "Added Windows Firewall rule allowing TCP $Port from Tailscale (100.64.0.0/10)"
        } catch {
            Write-Warn "Firewall rule skipped: $($_.Exception.Message)"
        }
    } else {
        Write-Warn "Not running as Administrator. If Mac cannot connect, run once in an Admin PowerShell:"
        Write-Host "  New-NetFirewallRule -DisplayName 'Agent Task Inbox (Tailscale)' -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port -RemoteAddress 100.64.0.0/10" -ForegroundColor Gray
    }

    # Start background server immediately
    Start-Process -FilePath $RunnerPy -ArgumentList $HttpArgs -WindowStyle Hidden
    Start-Sleep -Seconds 1

    # Local health check
    $CheckHost = if ($TailscaleIp) { $TailscaleIp } else { "127.0.0.1" }
    try {
        $Resp = Invoke-RestMethod -Uri "http://${CheckHost}:${Port}/api/health" -Headers @{ Authorization = "Bearer $Token"; "X-Task-Inbox-Peer" = "1" } -TimeoutSec 3
        Write-Info "Node health check PASSED: $($Resp.node_name) ($($Resp.platform) v$($Resp.version))"
    } catch {
        Write-Warn "Health check warning: $($_.Exception.Message)"
    }

    $PeerUrl = if ($TailscaleIp) { "http://${TailscaleIp}:${Port}" } else { "http://<WINDOWS_TAILSCALE_IP>:${Port}" }
    Write-Host ""
    Write-Host "==================================================================" -ForegroundColor Green
    Write-Host " Windows Node Ready! Paste this ONE command on your Mac to link:  " -ForegroundColor Green
    Write-Host "==================================================================" -ForegroundColor Green
    Write-Host "~/.gemini/config/plugins/task-inbox/.venv/bin/python3 ~/.gemini/config/plugins/task-inbox/server/peer_ctl.py add --id win --name `"$NodeName`" --url `"$PeerUrl`" --token `"$Token`" --remote-apps `"Windows App,RustDesk`"" -ForegroundColor Yellow
    Write-Host ""
} finally {
    if ($TmpDir -and (Test-Path $TmpDir)) {
        Remove-Item -Path $TmpDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
