#Requires -Version 5.1
<#
.SYNOPSIS
  Register Windows Task Scheduler jobs for daily DataDrops checks (Pacific times by default).

.DESCRIPTION
  Schedules three per-user tasks on THIS machine (easy to re-run on a different PC later):

    Everde-SalesPlan-DailyCheck     8:00 AM + 12:00 PM + 2:30 PM daily — Sales Plan Review\WeeklyDrop -> Azure Blob
    Everde-Freight-LoadBoard-Monday     Monday 7:00 AM — Fila everde_prod dump -> Juanita 2026 xlsb
    Everde-Freight-DashboardEmail-Monday Monday 7:45 AM (+ 9:15 catch-up) — kit + Blob + team email (out by ~9)
    Everde-Retail-DailyCheck       10:00 AM + 12:00 PM + 2:30 PM daily — SalesOpportunity feeds -> Azure Blob when changed
    Everde-Weather-DailyCheck       9:30 AM + 12:00 PM + 2:30 PM daily — Weather Data share scripts -> Blob JSON
    Everde-Nursery-DailyCheck       1:30 PM + 2:30 PM daily — Inventory Metrics xlsb -> HTML + git push when changed
    Everde-NurserySupply-GmailFetch  4:00 AM daily — Gmail XXTT inventory .xls → DataDrops + email Jonathan that file only
    Everde-NurserySupply-DailyCheck  9:00 AM daily — XXTT drop → supply HTML + Blob + git push (no forward)
    Everde-WCRO-DailyCheck          11:00 AM + 12:00 PM + 2:30 PM daily — newest KAOWT _HANDOFF_WCRO_* pack -> Blob
    Afternoon 2:30 PM catch-up is intentional for late drops; each job no-ops if morning fingerprints unchanged.
  Times use the **Windows local clock**. Set the PC to Pacific time, or pass -SalesPlanTime /
  -FreightTime / -NurseryTime / -NurserySupplyTime / -NurserySupplyGmailTime adjusted for your timezone.

  Requires: VPN to reach \\192.168.190.10\..., repo .env.local, Node.js, Python (freight/sales plan),
  git credentials for nursery push. See scripts/windows/WEEKLY_DROP_AGENT.md for IT handoff.

.EXAMPLE
  npm run weekly:register-tasks
  powershell -File scripts/windows/register-weekly-publish-tasks.ps1 -Unregister
#>
param(
  [string]$SalesPlanTime = "08:00",
  [string]$FreightTime = "10:00",
  [string]$MiddayTime = "12:00",
  [string]$CatchUpTime = "14:30",
  [string]$RetailTime = "10:00",
  [string]$WeatherTime = "09:30",
  [string]$NurseryTime = "13:30",
  [string]$NurserySupplyTime = "09:00",
  [string]$NurserySupplyGmailTime = "04:00",
  [string]$WcroTime = "11:00",
  [string]$LoadBoardTime = "07:00",
  [string]$FreightDashboardEmailTime = "07:45",
  [string]$AgentLabel = "",
  [switch]$Unregister
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$ps = (Get-Command powershell.exe).Source

$tasks = @(
  @{
    Name = "Everde-SalesPlan-DailyCheck"
    Time = $SalesPlanTime
    Script = "run-scheduled-sales-plan.ps1"
    Schedule = "Daily"
    Description = "Daily: if new files in Sales Plan Review WeeklyDrop, extract and publish to Azure Blob. Afternoon catch-up no-ops when fingerprints unchanged."
  },
  @{
    Name = "Everde-Freight-DailyCheck"
    Time = $FreightTime
    Script = "run-scheduled-freight.ps1"
    Schedule = "Daily"
    Description = "Freight is Monday-primary (7am convert / 7:45 kit, email by 9). DailyCheck no-ops Tue-Sun when Monday email already sent; rare catch-up only if Monday failed."
  },
  @{
    Name = "Everde-Retail-DailyCheck"
    Time = $RetailTime
    Script = "run-scheduled-retail-build.ps1"
    Schedule = "Daily"
    Description = "Daily: build retail workbooks from share sources when feeds change, then extract and publish to Azure Blob. Catch-up skips if sources unchanged."
  },
  @{
    Name = "Everde-Weather-DailyCheck"
    Time = $WeatherTime
    Script = "run-scheduled-weather.ps1"
    Schedule = "Daily"
    Description = "Daily: Open-Meteo fetch on Weather Data share, refresh portal weather JSON, publish to Azure Blob. Drop-file extract skips if unchanged."
  },
  @{
    Name = "Everde-Nursery-DailyCheck"
    Time = $NurseryTime
    Script = "run-scheduled-nursery.ps1"
    Schedule = "Daily"
    Description = "Daily: if new Inventory Metrics xlsb, refresh nursery HTML and git push for Vercel. Catch-up skips if unchanged."
  },
  @{
    Name = "Everde-NurserySupply-GmailFetch"
    Time = $NurserySupplyGmailTime
    Script = "run-scheduled-nursery-supply-gmail.ps1"
    Schedule = "DailyOnce"
    Description = "Daily 4:00 AM: fetch Oracle XXTT inventory .xls from Gmail into DataDrops (email forward off by default - Jonathan gets Splash Full Inventory Daily instead)."
  },
  @{
    Name = "Everde-NurserySupply-DailyCheck"
    Time = $NurserySupplyTime
    Script = "run-scheduled-nursery-supply.ps1"
    Schedule = "DailyOnce"
    Description = "Daily 9:00 AM: XXTT drop folder → supply HTML, Blob, git push (Gmail forward disabled; 4 AM job owns email)."
  },
  @{
    Name = "Everde-WCRO-DailyCheck"
    Time = $WcroTime
    Script = "run-scheduled-wcro.ps1"
    Schedule = "Daily"
    Description = "Daily: if KAOWT dropped a new _HANDOFF_WCRO_* pack, extract → Blob. Catch-up skips if pack unchanged."
  },
  @{
    Name = "Everde-Freight-LoadBoard-Monday"
    Time = $LoadBoardTime
    Script = "run-scheduled-load-board.ps1"
    Schedule = "Weekly"
    Day = "Monday"
    Description = "Monday 7:00 AM: move Fila freight_load_board dump off everde_prod and write Juanita-format YTD xlsb to Load Board 2026."
  },
  @{
    Name = "Everde-Freight-DashboardEmail-Monday"
    Time = $FreightDashboardEmailTime
    CatchUpTime = "09:15"
    Script = "run-scheduled-freight-dashboard-email.ps1"
    Schedule = "Weekly"
    Day = "Monday"
    Description = "Monday 7:45 AM (+ 9:15 catch-up): build Freight Dashboard from today Juanita YTD xlsb, publish to Blob, email the team by 9 (env.local recipients)."
  }
)

# Preeminent license is manual (Cursor upload / Admin → License) — no scheduled task.
$settings = New-ScheduledTaskSettingsSet `
  -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries `
  -StartWhenAvailable `
  -ExecutionTimeLimit (New-TimeSpan -Hours 4) `
  -MultipleInstances IgnoreNew

$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive

$legacyTaskNames = @(
  "Everde-Freight-WeeklyCheck",
  "Everde-Retail-WeeklyCheck",
  "Everde-Nursery-WeeklyCheck",
  "Everde-NurserySupply-WeeklyCheck",
  "Everde-WCRO-WeeklyExtract",
  "Everde-WCRO-WeeklyCheck",
  "Everde-PreeminentLicense-DailyCheck",
  "Everde-PreeminentLicense-MonthlyCheck"
)

if ($Unregister) {
  foreach ($t in $tasks) {
    Unregister-ScheduledTask -TaskName $t.Name -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Removed: $($t.Name)" -ForegroundColor Yellow
  }
  foreach ($legacy in $legacyTaskNames) {
    Unregister-ScheduledTask -TaskName $legacy -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Removed legacy: $legacy" -ForegroundColor Yellow
  }
  exit 0
}

foreach ($t in $tasks) {
  $scriptPath = Join-Path $PSScriptRoot $t.Script
  $desc = $t.Description
  if ($AgentLabel) { $desc = "[$AgentLabel] $desc" }

  $action = New-ScheduledTaskAction `
    -Execute $ps `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$scriptPath`"" `
    -WorkingDirectory $RepoRoot

  if ($t.Schedule -eq "Weekly") {
    $dow = [System.Enum]::Parse([System.DayOfWeek], $t.Day, $true)
    # Build -At from today's date + HH:mm so the trigger stays wall-clock local (avoids DST 8am/9am skew).
    $atPrimary = [datetime]::ParseExact(
      ((Get-Date).ToString("yyyy-MM-dd") + " " + $t.Time),
      "yyyy-MM-dd HH:mm",
      [System.Globalization.CultureInfo]::InvariantCulture
    )
    $triggers = @(
      (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $dow -At $atPrimary)
    )
    if ($t.CatchUpTime) {
      $atCatch = [datetime]::ParseExact(
        ((Get-Date).ToString("yyyy-MM-dd") + " " + $t.CatchUpTime),
        "yyyy-MM-dd HH:mm",
        [System.Globalization.CultureInfo]::InvariantCulture
      )
      $triggers += (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $dow -At $atCatch)
    }
  } elseif ($t.Schedule -eq "DailyOnce") {
    # Single daily run (e.g. Gmail XXTT lands ~3 AM → process at 9 AM only)
    $triggers = @(
      (New-ScheduledTaskTrigger -Daily -At $t.Time)
    )
  } elseif ($t.Schedule -eq "Monthly") {
    # Windows PowerShell 5.1 has no New-ScheduledTaskTrigger -Monthly; use schtasks.
    $dom = if ($t.DayOfMonth) { [int]$t.DayOfMonth } else { 1 }
    $tr = "`"$ps`" -NoProfile -ExecutionPolicy Bypass -File `"$scriptPath`""
    $null = schtasks /Create /F /TN $t.Name /TR $tr /SC MONTHLY /D $dom /ST $t.Time /RL LIMITED /IT
    if ($LASTEXITCODE -ne 0) { throw "schtasks failed for $($t.Name) exit $LASTEXITCODE" }
    # Refresh description via Register is skipped; set via Set-ScheduledTask if present
    try {
      $existing = Get-ScheduledTask -TaskName $t.Name -ErrorAction Stop
      $existing.Description = $desc
      Set-ScheduledTask -InputObject $existing | Out-Null
    } catch { }
    Write-Host "Registered: $($t.Name) monthly on day $dom at $($t.Time)" -ForegroundColor Green
    continue
  } else {
    $triggers = @(
      (New-ScheduledTaskTrigger -Daily -At $t.Time),
      (New-ScheduledTaskTrigger -Daily -At $MiddayTime),
      (New-ScheduledTaskTrigger -Daily -At $CatchUpTime)
    )
  }

  Register-ScheduledTask `
    -TaskName $t.Name `
    -Action $action `
    -Trigger $triggers `
    -Settings $settings `
    -Principal $principal `
    -Description $desc `
    -Force | Out-Null

  $schedLabel = if ($t.Schedule -eq "Weekly") {
    if ($t.CatchUpTime) {
      "weekly on $($t.Day) at $($t.Time) + catch-up $($t.CatchUpTime)"
    } else {
      "weekly on $($t.Day) at $($t.Time)"
    }
  } elseif ($t.Schedule -eq "DailyOnce") {
    "daily once at $($t.Time)"
  } elseif ($t.Schedule -eq "Monthly") {
    $dom = if ($t.DayOfMonth) { $t.DayOfMonth } else { 1 }
    "monthly on day $dom at $($t.Time)"
  } else {
    "daily at $($t.Time) + midday $MiddayTime + catch-up $CatchUpTime"
  }
  Write-Host "Registered: $($t.Name) $schedLabel" -ForegroundColor Green
}

foreach ($legacy in $legacyTaskNames) {
  Unregister-ScheduledTask -TaskName $legacy -Confirm:$false -ErrorAction SilentlyContinue
  Write-Host "Removed legacy task: $legacy" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Repo: $RepoRoot" -ForegroundColor Cyan
Write-Host "Machine: $env:COMPUTERNAME | User: $env:USERNAME" -ForegroundColor Cyan
Write-Host "Logs: $RepoRoot\.everde-scheduler\logs\" -ForegroundColor Cyan
Write-Host ""
Write-Host "Test manually:" -ForegroundColor Yellow
Write-Host "  powershell -File scripts/windows/run-scheduled-sales-plan.ps1 -Force" -ForegroundColor Yellow
Write-Host "  powershell -File scripts/windows/run-scheduled-freight.ps1 -Force" -ForegroundColor Yellow
Write-Host "  powershell -File scripts/windows/run-scheduled-retail-build.ps1 -Force" -ForegroundColor Yellow
Write-Host "  powershell -File scripts/windows/run-scheduled-weather.ps1 -Force" -ForegroundColor Yellow
Write-Host "  powershell -File scripts/windows/run-scheduled-nursery.ps1 -Force" -ForegroundColor Yellow
Write-Host "  powershell -File scripts/windows/run-scheduled-nursery-supply-gmail.ps1" -ForegroundColor Yellow
Write-Host "  powershell -File scripts/windows/run-scheduled-nursery-supply.ps1 -Force" -ForegroundColor Yellow
Write-Host "  powershell -File scripts/windows/run-scheduled-wcro.ps1 -Force" -ForegroundColor Yellow
Write-Host "  powershell -File scripts/windows/run-scheduled-load-board.ps1 -Force" -ForegroundColor Yellow
Write-Host "  powershell -File scripts/windows/run-scheduled-freight-dashboard-email.ps1 -Force" -ForegroundColor Yellow
Write-Host ""
Write-Host "IT handoff: scripts/windows/WEEKLY_DROP_AGENT.md" -ForegroundColor Yellow
