# 可選加強：幫兩個排程各加一個「使用者登入時」的額外觸發條件。
#
# 原因：筆電用的是「現代待機 (Modern Standby / S0 低電源閒置)」，韌體沒有提供
# 傳統 S3 睡眠可切換，Windows 在這種模式下對排程的「喚醒計時器」處理比較消極，
# 常常要等到你實際碰機器（開螢幕、解鎖）才會真正觸發 StartWhenAvailable 的補跑，
# 而不是準時在排程時間或透過 WakeToRun 主動醒來執行。11/6 的紀錄就是證據：
# 排程設定 19:00，但一直等到 21:41（你讓螢幕恢復使用的時間點附近）才真正開始跑。
#
# 加上「登入時」觸發後，只要你解鎖/登入電腦，Windows 會立刻檢查該排程今天是否
# 已經執行過（沒執行過就會跑），比單純等待 Windows 自己的背景喚醒機制更快更穩定。
# 兩個排程本來的時間觸發（19:00 / 23:30）完全保留，這只是多一層保險。
#
# 這個操作需要系統管理員權限，請以「系統管理員身分」開啟 PowerShell 後執行：
#   powershell -ExecutionPolicy Bypass -File "C:\futures\stock_picker\fix_schedule_extra_trigger.ps1"

$ErrorActionPreference = "Stop"

$logonTrigger = New-ScheduledTaskTrigger -AtLogOn

foreach ($taskName in @("TWStockScreenerDaily", "TWStockScreenerMarginCatchup")) {
    $task = Get-ScheduledTask -TaskName $taskName
    $existingTriggers = $task.Triggers
    $newTriggers = $existingTriggers + $logonTrigger
    Set-ScheduledTask -TaskName $taskName -Trigger $newTriggers
}

Write-Output "完成，目前觸發條件："
foreach ($taskName in @("TWStockScreenerDaily", "TWStockScreenerMarginCatchup")) {
    Write-Output "--- $taskName ---"
    (Get-ScheduledTask -TaskName $taskName).Triggers | Select-Object CimClass, StartBoundary, Enabled
}
