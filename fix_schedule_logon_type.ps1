# 把兩個排程的登入類型從 Interactive 改成 S4U（不需要登入、不存密碼，
# 電腦開機狀態即可執行，解決「登出導致排程沒跑」的問題），並開啟
# WakeToRun（到了排程時間 Windows 會主動把電腦從睡眠中叫醒執行，
# 不管當下是閒置、螢幕關閉還是蓋上筆電造成的睡眠/鎖定狀態）。
# 這個操作需要系統管理員權限，請以「系統管理員身分」開啟 PowerShell 後執行：
#   powershell -ExecutionPolicy Bypass -File "C:\futures\stock_picker\fix_schedule_logon_type.ps1"

$ErrorActionPreference = "Stop"

$principal = New-ScheduledTaskPrincipal -UserId "BoChengWang" -LogonType S4U -RunLevel Limited
Set-ScheduledTask -TaskName "TWStockScreenerDaily" -Principal $principal
Set-ScheduledTask -TaskName "TWStockScreenerMarginCatchup" -Principal $principal

$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -WakeToRun
Set-ScheduledTask -TaskName "TWStockScreenerDaily" -Settings $settings
Set-ScheduledTask -TaskName "TWStockScreenerMarginCatchup" -Settings $settings

Write-Output "完成，目前設定："
Get-ScheduledTask -TaskName "TWStockScreenerDaily", "TWStockScreenerMarginCatchup" |
    ForEach-Object { [PSCustomObject]@{ Task = $_.TaskName; LogonType = $_.Principal.LogonType; WakeToRun = $_.Settings.WakeToRun } }
