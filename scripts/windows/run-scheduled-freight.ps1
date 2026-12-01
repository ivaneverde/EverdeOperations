#Requires -Version 5.1
<#
.SYNOPSIS
  Freight DailyCheck — Monday-primary with rare catch-up only.

  Normal week: do nothing Tue–Sun. Monday LoadBoard (7:00) + DashboardEmail (7:45 / 9:15)
  own convert, kit rebuild, Blob, and Outlook email.

  Catch-up (rare): if this week's Monday email never landed (technical failure), DailyCheck
  may convert a late dump and/or retry the dashboard email. Pass -Force to override.
#>
param([switch]$Force)

$ErrorActionPreference = "Stop"
. "$PSScriptRoot\scheduler-state.ps1"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Import-EverdeDotEnv (Join-Path $RepoRoot ".env.local")

$logDir = Join-Path $RepoRoot ".everde-scheduler\logs"
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
$logFile = Join-Path $logDir ("freight-{0:yyyyMMdd-HHmmss}.log" -f (Get-Date))
Start-Transcript -Path $logFile -Append | Out-Null

function Get-ThisWeekMonday {
  $d = (Get-Date).Date
  while ($d.DayOfWeek -ne [DayOfWeek]::Monday) {
    $d = $d.AddDays(-1)
  }
  return $d
}

function Test-MondayFreightComplete {
  param([string]$RepoRoot, [datetime]$WeekMonday)
  $email = Get-PipelineState $RepoRoot "freight-dashboard-email"
  if (-not $email -or -not $email.sentDate) { return $false }
  try {
    $sent = [datetime]::Parse($email.sentDate).Date
  } catch {
    return $false
  }
  # Sent on this week's Monday (or later same week) counts as done.
  return ($sent -ge $WeekMonday.Date)
}

try {
  $now = Get-Date
  $weekMonday = Get-ThisWeekMonday
  $isMonday = $now.DayOfWeek -eq [DayOfWeek]::Monday
  $mondayDone = Test-MondayFreightComplete -RepoRoot $RepoRoot -WeekMonday $weekMonday

  if (-not $Force -and -not $isMonday -and $mondayDone) {
    Write-Host ("Freight Monday already complete for week of {0:yyyy-MM-dd} (sentDate recorded). No mid-week convert/rebuild/email." -f $weekMonday) -ForegroundColor Cyan
    exit 0
  }

  if (-not $Force -and -not $isMonday -and -not $mondayDone) {
    Write-Host ("Freight Monday incomplete for week of {0:yyyy-MM-dd} — rare catch-up (convert + email retry)." -f $weekMonday) -ForegroundColor Yellow
  }

  # --- Convert (Monday primary, or catch-up if Monday incomplete / -Force) ---
  Write-Host "Building Load Board xlsb from Oracle archive dump (if new)..." -ForegroundColor Cyan
  $buildScript = Join-Path $RepoRoot "scripts\freight\run-load-board-from-archive.ps1"
  & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $buildScript
  if ($LASTEXITCODE -ne 0) {
    Write-Warning "freight build-load-board exited $LASTEXITCODE (continuing with sync / WeeklyDrop contents)"
  }

  # --- Dashboard email: leave morning to dedicated 7:45 / 9:15 tasks; DailyCheck after 9:30 only ---
  $emailScript = Join-Path $PSScriptRoot "run-scheduled-freight-dashboard-email.ps1"
  $runEmail = $false
  if ($Force) {
    $runEmail = $true
  } elseif ($isMonday) {
    # Dedicated Monday task owns convert→kit→email until after 9:15 catch-up window.
    $emailOwnerUntil = $now.Date.AddHours(9).AddMinutes(30)
    if ($now -lt $emailOwnerUntil) {
      Write-Host "Monday before 9:30 AM: leaving kit/email to Everde-Freight-DashboardEmail-Monday (7:45 + 9:15)." -ForegroundColor Cyan
    } elseif (-not $mondayDone) {
      $runEmail = $true
      Write-Host "Monday catch-up (after 9:30): retry dashboard email if not already sent..." -ForegroundColor Cyan
    } else {
      Write-Host "Monday email already sent this week. Skipping." -ForegroundColor Cyan
    }
  } elseif (-not $mondayDone) {
    $runEmail = $true
    Write-Host "Catch-up: Monday email missing — retrying dashboard email..." -ForegroundColor Yellow
  }

  if ($runEmail -and (Test-Path -LiteralPath $emailScript)) {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $emailScript -WaitMinutes 0
    if ($LASTEXITCODE -ne 0) {
      Write-Warning "Freight dashboard email catch-up exited $LASTEXITCODE"
    }
  }

  # Light sync only (no legacy DataDrops kit). Keep freight.json fingerprints current.
  Write-Host "Syncing freight raw from Load Board share..." -ForegroundColor Cyan
  $syncScript = Join-Path $RepoRoot "scripts\freight\sync-freight-from-source.ps1"
  & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $syncScript
  if ($LASTEXITCODE -ne 0) {
    Write-Warning "freight sync-from-source exited $LASTEXITCODE (continuing with WeeklyDrop contents)"
  }

  $dataRoot = Get-DataDropsRoot
  $weeklyDrop = if ($env:FREIGHT_WEEKLY_DROP) {
    ($env:FREIGHT_WEEKLY_DROP.Trim() -replace "/", "\").TrimEnd("\")
  } else {
    Join-Path $dataRoot "Freight\WeeklyDrop"
  }

  if (-not (Test-Path -LiteralPath $weeklyDrop)) {
    Write-Host "Freight WeeklyDrop not reachable: $weeklyDrop" -ForegroundColor Yellow
    exit 0
  }

  function Get-CanonicalFreightRawName([string]$Name) {
    return ($Name -replace "^Ivan'?s\s+", "")
  }

  function NewestFreightRaw([string]$dir) {
    Get-ChildItem -LiteralPath $dir -Filter "*.xlsb" -File -ErrorAction SilentlyContinue |
      Where-Object {
        $_.Name -notmatch "CALIFORNIA" -and
        ((Get-CanonicalFreightRawName $_.Name) -like "Everde Freight Data*.xlsb")
      } |
      Sort-Object LastWriteTime -Descending |
      Select-Object -First 1
  }

  function Newest([string[]]$patterns) {
    $all = @()
    foreach ($p in $patterns) {
      $all += Get-ChildItem -LiteralPath $weeklyDrop -Filter $p -File -ErrorAction SilentlyContinue
    }
    if ($all.Count -eq 0) { return $null }
    return $all | Sort-Object LastWriteTime -Descending | Select-Object -First 1
  }

  $raw = NewestFreightRaw $weeklyDrop
  if ($raw -and $raw.Name -match "^Ivan'?s\s+") {
    $canon = Get-CanonicalFreightRawName $raw.Name
    $canonPath = Join-Path $weeklyDrop $canon
    if (-not (Test-Path -LiteralPath $canonPath)) {
      Copy-Item -LiteralPath $raw.FullName -Destination $canonPath -Force
      Write-Host "Normalized WeeklyDrop raw name: $($raw.Name) -> $canon" -ForegroundColor Cyan
    }
    $raw = Get-Item -LiteralPath $canonPath
  }

  # Prefer this week's dated handoff dashboard over older WeeklyDrop copies.
  $kit = if ($env:FREIGHT_HANDOFF_KIT) {
    ($env:FREIGHT_HANDOFF_KIT.Trim() -replace "/", "\").TrimEnd("\")
  } else {
    "C:\Users\isunderland\FreightHandoff"
  }
  $dash = $null
  if (Test-Path -LiteralPath $kit) {
    $dash = Get-ChildItem -LiteralPath $kit -Filter "Everde_Freight_Dashboard_*.xlsx" -File -ErrorAction SilentlyContinue |
      Where-Object { $_.Name -notlike "*fill-rate*" } |
      Sort-Object LastWriteTime -Descending |
      Select-Object -First 1
  }
  if (-not $dash) {
    $dash = Newest @(
      "Everde_Freight_Dashboard_*.xlsx",
      "Everde Freight Dashboard*.xlsx",
      "Everde_Freight_Dashboard*.xlsb",
      "Everde Freight Dashboard*.xlsb"
    )
  }

  $prev = Get-PipelineState $RepoRoot "freight"
  $rawFp = Get-FileFingerprint $raw
  $dashFp = Get-FileFingerprint $dash
  $dashNew = $Force -or (Test-WeeklyDropNeedsProcessing $dash $prev.dashboard $prev)

  # Never run legacy DataDrops\Freight\_pipeline update.py — Monday handoff kit only.
  if ($raw -and (Test-WeeklyDropNeedsProcessing $raw $prev.raw $prev)) {
    Write-Host "Raw fingerprint updated ($($raw.Name)); no mid-week kit rebuild." -ForegroundColor Cyan
  }

  if (-not $dash) {
    Write-Host "No dashboard workbook found to publish." -ForegroundColor Yellow
    Set-PipelineState $RepoRoot "freight" @{
      raw         = $rawFp
      dashboard   = $null
      processedAt = (Get-Date).ToUniversalTime().ToString("o")
    }
    exit 0
  }

  if (-not $dashNew) {
    Write-Host "No new freight dashboard since last publish." -ForegroundColor Cyan
    Set-PipelineState $RepoRoot "freight" @{
      raw         = $rawFp
      dashboard   = $dashFp
      processedAt = (Get-Date).ToUniversalTime().ToString("o")
    }
    exit 0
  }

  # Only Blob-publish when Monday catch-up produced a newer workbook (or -Force).
  Write-Host "Publishing freight dashboard: $($dash.Name)" -ForegroundColor Green
  Push-Location $RepoRoot
  try {
    & npm run freight:extract-publish
    if ($LASTEXITCODE -ne 0) { throw "freight:extract-publish failed with exit $LASTEXITCODE" }
  } finally {
    Pop-Location -ErrorAction SilentlyContinue
  }

  Set-PipelineState $RepoRoot "freight" @{
    raw         = $rawFp
    dashboard   = $dashFp
    processedAt = (Get-Date).ToUniversalTime().ToString("o")
  }
  Write-Host "Freight Blob publish complete." -ForegroundColor Green
} finally {
  Stop-Transcript | Out-Null
}
