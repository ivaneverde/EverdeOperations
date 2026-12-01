#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
  Enable OpenSSH Server so Cursor on another PC can Remote-SSH into this agent laptop.
#>
$ErrorActionPreference = "Stop"
$log = "C:\Users\isunderland\everde-ai-operations\.everde-scheduler\openssh-setup.log"
New-Item -ItemType Directory -Force -Path (Split-Path $log) | Out-Null
function Log($m) { "$(Get-Date -Format o) $m" | Tee-Object -FilePath $log -Append }

try {
  $cap = Get-WindowsCapability -Online | Where-Object Name -like "OpenSSH.Server*"
  Log ("capability state=" + $cap.State)
  if ($cap.State -ne "Installed") {
    Log "Installing OpenSSH.Server..."
    Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0 | Out-Null
  }

  # Ensure binaries exist
  $sshd = "$env:WINDIR\System32\OpenSSH\sshd.exe"
  if (-not (Test-Path $sshd)) { throw "sshd.exe missing after install: $sshd" }

  # Create/repair service if needed
  if (-not (Get-Service sshd -ErrorAction SilentlyContinue)) {
    Log "Creating sshd service..."
    & "$env:WINDIR\System32\OpenSSH\sshd.exe" -install
  }

  Set-Service -Name sshd -StartupType Automatic
  # ssh-agent optional
  if (Get-Service ssh-agent -ErrorAction SilentlyContinue) {
    Set-Service -Name ssh-agent -StartupType Automatic -ErrorAction SilentlyContinue
    Start-Service ssh-agent -ErrorAction SilentlyContinue
  }

  $sshConfDir = "$env:ProgramData\ssh"
  if (-not (Test-Path $sshConfDir)) { New-Item -ItemType Directory -Path $sshConfDir -Force | Out-Null }
  $sshConf = Join-Path $sshConfDir "sshd_config"
  if (-not (Test-Path $sshConf)) {
    Copy-Item "$env:WINDIR\System32\OpenSSH\sshd_config_default" $sshConf -ErrorAction SilentlyContinue
  }
  # Do NOT set DefaultShell — older Windows OpenSSH rejects it (breaks sshd start).
  if (Test-Path $sshConf) {
    $cleaned = Get-Content $sshConf | Where-Object { $_ -notmatch '^\s*DefaultShell\b' }
    Set-Content -Path $sshConf -Value $cleaned -Encoding ascii
  }

  # Host keys
  & "$env:WINDIR\System32\OpenSSH\ssh-keygen.exe" -A 2>$null

  Start-Service sshd
  if ((Get-Service sshd).Status -ne "Running") { throw "sshd did not stay Running" }

  if (-not (Get-NetFirewallRule -Name "OpenSSH-Server-In-TCP" -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -Name "OpenSSH-Server-In-TCP" -DisplayName "OpenSSH Server (sshd)" `
      -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22 | Out-Null
  } else {
    Enable-NetFirewallRule -Name "OpenSSH-Server-In-TCP"
  }

  $listen = [bool](Get-NetTCPConnection -LocalPort 22 -State Listen -ErrorAction SilentlyContinue)
  Log ("sshd status=" + (Get-Service sshd).Status)
  Log ("listen22=" + $listen)
  Log "OK — from desktop Cursor: Remote-SSH → isunderland@10.178.1.6 → open C:\Users\isunderland\everde-ai-operations"
  Write-Host "OpenSSH ready. Status=$((Get-Service sshd).Status) listen22=$listen" -ForegroundColor Green
} catch {
  Log ("FAIL: " + $_)
  Write-Host "FAIL: $_" -ForegroundColor Red
  exit 1
}
