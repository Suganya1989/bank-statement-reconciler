# ─────────────────────────────────────────────────────────────────────────────
# run_parallel.ps1  —  parallel weekly invoice extraction for a full month
#
# Usage:
#   .\run_parallel.ps1                      # current month/year
#   .\run_parallel.ps1 -Year 2026 -Month 3  # March 2026
# ─────────────────────────────────────────────────────────────────────────────

param(
    [int]$Year  = (Get-Date).Year,
    [int]$Month = (Get-Date).Month
)

$M       = "{0:D2}" -f $Month
$Root    = $PSScriptRoot
$Chunks  = "$Root\reports\chunks"
$Logs    = "$Root\logs"
$Output  = "$Root\reports"

# Create folders
@("$Chunks\w1","$Chunks\w2","$Chunks\w3","$Chunks\w4",$Logs) |
    ForEach-Object { New-Item -ItemType Directory -Force -Path $_ | Out-Null }

Write-Host "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" -ForegroundColor Cyan
Write-Host "  Parallel Invoice Extraction — $Year-$M" -ForegroundColor Cyan
Write-Host "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" -ForegroundColor Cyan
Write-Host "  Chunks : $Chunks"
Write-Host "  Logs   : $Logs"
Write-Host ""
Write-Host "  Launching 4 parallel processes ..." -ForegroundColor Yellow
Write-Host ""

$StartTime = Get-Date

# ── Helper: build one job ──────────────────────────────────────────────────────
function Start-Chunk {
    param($StartDate, $EndDate, $ChunkDir, $LogFile)
    Start-Job -ScriptBlock {
        Set-Location $using:Root
        python main.py `
            --start-date $using:StartDate `
            --end-date   $using:EndDate `
            --output     $using:ChunkDir `
            2>&1 | Out-File -FilePath $using:LogFile -Encoding utf8
    }
}

# ── Launch all 4 weeks in parallel ────────────────────────────────────────────
$jobs = @(
    @{ Label="Week 1 (01-07)"; Job=(Start-Chunk "$Year-$M-01" "$Year-$M-07" "$Chunks\w1" "$Logs\w1_${Year}${M}.log") }
    @{ Label="Week 2 (08-14)"; Job=(Start-Chunk "$Year-$M-08" "$Year-$M-14" "$Chunks\w2" "$Logs\w2_${Year}${M}.log") }
    @{ Label="Week 3 (15-21)"; Job=(Start-Chunk "$Year-$M-15" "$Year-$M-21" "$Chunks\w3" "$Logs\w3_${Year}${M}.log") }
    @{ Label="Week 4 (22-31)"; Job=(Start-Chunk "$Year-$M-22" "$Year-$M-31" "$Chunks\w4" "$Logs\w4_${Year}${M}.log") }
)

# ── Wait and report results ────────────────────────────────────────────────────
$failed = 0

foreach ($entry in $jobs) {
    $entry.Job | Wait-Job | Out-Null
    if ($entry.Job.State -eq "Completed") {
        Write-Host "  ✓ $($entry.Label) done" -ForegroundColor Green
    } else {
        Write-Host "  ✗ $($entry.Label) failed" -ForegroundColor Red
        $failed++
    }
    $entry.Job | Remove-Job
}

$Elapsed = [int]((Get-Date) - $StartTime).TotalSeconds

Write-Host ""
Write-Host "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" -ForegroundColor Cyan

if ($failed -eq 0) {
    Write-Host "  All chunks complete in ${Elapsed}s" -ForegroundColor Green
    Write-Host "  Weekly reports → $Chunks"
    Write-Host ""
    Write-Host "  Running combined monthly report ..." -ForegroundColor Yellow
    python report_range.py `
        --from-month $Month --from-year $Year `
        --to-month   $Month --to-year   $Year `
        --output $Output
    Write-Host "  Combined report → $Output" -ForegroundColor Green
} else {
    Write-Host "  $failed chunk(s) failed. Check logs in $Logs\" -ForegroundColor Red
    exit 1
}

Write-Host "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" -ForegroundColor Cyan
