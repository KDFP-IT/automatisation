param([Parameter(Mandatory)][string]$Spool)
$ErrorActionPreference = 'Stop'
$heartbeat = Join-Path $Spool 'heartbeat'
while ($true) {
    try {
        $jobs = Get-ChildItem -LiteralPath $Spool -Directory
        [IO.File]::WriteAllText($heartbeat, '')
    } catch {
        Write-Warning "Word spool is unavailable: $($_.Exception.Message)"
        Start-Sleep -Seconds 5
        continue
    }
    foreach ($job in $jobs) {
        if ($job.Name -notmatch '^[a-f0-9]{32}$') { continue }
        $root = $job.FullName
        $ready = Join-Path $root 'ready'
        if (!(Test-Path -LiteralPath $ready)) { continue }
        try {
            Move-Item -LiteralPath $ready -Destination (Join-Path $root 'running')
            [IO.File]::WriteAllText($heartbeat, '')
        } catch {
            Write-Warning "Could not claim Word job: $($_.Exception.Message)"
            continue
        }
        $word = $null
        $doc = $null
        $status = 'error'
        try {
            $word = New-Object -ComObject Word.Application
            $word.Visible = $false
            $word.DisplayAlerts = 0
            $word.AutomationSecurity = 3
            $word.Options.UpdateLinksAtOpen = $false
            $doc = $word.Documents.OpenNoRepairDialog((Join-Path $root 'source.docx'), $false, $true, $false)
            $doc.Repaginate()
            $doc.ExportAsFixedFormat((Join-Path $root 'render.pdf'), 17, $false, 0)
            if (!(Test-Path -LiteralPath (Join-Path $root 'render.pdf'))) { throw 'Word не создал PDF.' }
            $status = 'ok'
        } catch {
            Write-Warning "Word render failed: $($_.Exception.Message)"
        } finally {
            if ($null -ne $doc) { try { $doc.Close(0) } catch {} }
            if ($null -ne $word) { try { $word.Quit(0) } catch {} }
        }
        try {
            $marker = Join-Path $root 'done.tmp'
            [IO.File]::WriteAllText($marker, $status)
            Move-Item -LiteralPath $marker -Destination (Join-Path $root 'done')
        } catch {
            Write-Warning "Could not return Word job result: $($_.Exception.Message)"
        }
    }
    Start-Sleep -Milliseconds 500
}
