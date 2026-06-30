$ErrorActionPreference = "SilentlyContinue"

Get-CimInstance Win32_Process |
    Where-Object {
        $_.Name -like "powershell*" -and
        $_.CommandLine -like "*run_server_persistent.ps1*"
    } |
    ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force
    }

netstat -ano |
    Select-String ":8000" |
    ForEach-Object {
        $parts = -split $_.Line.Trim()
        if ($parts.Length -ge 5 -and $parts[3] -eq "LISTENING") {
            Stop-Process -Id ([int]$parts[4])
        }
    }
