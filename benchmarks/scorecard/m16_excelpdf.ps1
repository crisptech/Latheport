# M16 16d-2: Excel's own PDFs of generated workbooks, the truth the page layout is judged against.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File m16_excelpdf.ps1 -List <file of paths> -Log <pid log>
#
# Each workbook is opened in its own new, hidden Excel instance (macros off, links not updated, read only, not added
# to the recent files) and saved as a PDF beside it (whole workbook, standard quality, print areas honoured). The
# instance's PID comes from its window handle; it is written to the log before anything else, the instance is quit,
# and if it is still alive after 15 s that PID only is stopped. Any other EXCEL.EXE (the person's own) is never
# touched: a PID that was already running before the instance was made is never stopped.
param([Parameter(Mandatory = $true)][string]$List, [Parameter(Mandatory = $true)][string]$Log)

$ErrorActionPreference = "Stop"
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class Win16d2 {
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
}
"@

function Write-PidLog([string]$line) { Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }

$missing = [Type]::Missing
foreach ($src in Get-Content -LiteralPath $List -Encoding utf8) {
    if (-not $src) { continue }
    $pdf = [IO.Path]::ChangeExtension($src, ".pdf")
    if (Test-Path -LiteralPath $pdf) { Remove-Item -LiteralPath $pdf -Confirm:$false }
    $before = @(Get-Process -Name EXCEL -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
    $xl = New-Object -ComObject Excel.Application
    [uint32]$xpid = 0
    [void][Win16d2]::GetWindowThreadProcessId([IntPtr]$xl.Hwnd, [ref]$xpid)
    $mine = ($xpid -ne 0) -and -not ($before -contains [int]$xpid)
    Write-PidLog ("{0}`tstarted`t{1}`tnew={2}`t{3}" -f (Get-Date -Format "HH:mm:ss"), $xpid, $mine, $src)
    $status = "ok"
    $wb = $null
    try {
        $xl.Visible = $false
        $xl.DisplayAlerts = $false
        $xl.AutomationSecurity = 3      # msoAutomationSecurityForceDisable: macros off
        $xl.ScreenUpdating = $false
        # Open(Filename, UpdateLinks, ReadOnly, Format, Password, WriteResPassword, IgnoreReadOnlyRecommended,
        #      Origin, Delimiter, Editable, Notify, Converter, AddToMru)
        $wb = $xl.Workbooks.Open($src, 0, $true, $missing, $missing, $missing, $true, $missing, $missing, $false,
            $false, $missing, $false)
        # ExportAsFixedFormat(Type xlTypePDF, Filename, Quality xlQualityStandard, IncludeDocProperties,
        #                     IgnorePrintAreas)
        $wb.ExportAsFixedFormat(0, $pdf, 0, $true, $false)
    } catch {
        $status = "failed: " + $_.Exception.Message.Replace("`r", " ").Replace("`n", " ")
    } finally {
        if ($wb -ne $null) { try { $wb.Close($false) } catch {} ; [void][Runtime.InteropServices.Marshal]::ReleaseComObject($wb) }
        try { $xl.Quit() } catch {}
        [void][Runtime.InteropServices.Marshal]::ReleaseComObject($xl)
        $xl = $null
        [GC]::Collect()
        [GC]::WaitForPendingFinalizers()
    }
    $gone = $false
    for ($k = 0; $k -lt 30; $k++) {
        if (-not (Get-Process -Id $xpid -ErrorAction SilentlyContinue)) { $gone = $true; break }
        Start-Sleep -Milliseconds 500
    }
    if (-not $gone -and $mine) {
        Stop-Process -Id $xpid -Force -Confirm:$false
        Write-PidLog ("{0}`tstopped`t{1}" -f (Get-Date -Format "HH:mm:ss"), $xpid)
    }
    Write-PidLog ("{0}`tdone`t{1}`t{2}`t{3}" -f (Get-Date -Format "HH:mm:ss"), $xpid, $status, $pdf)
}
