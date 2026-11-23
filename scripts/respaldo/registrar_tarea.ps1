# Programa la descarga de respaldos en Windows: al iniciar sesión y cada 6 horas.
# Ejecutar una vez:  powershell -ExecutionPolicy Bypass -File scripts\respaldo\registrar_tarea.ps1
$script = Join-Path $PSScriptRoot "descargar.ps1"
$accion = New-ScheduledTaskAction -Execute "powershell.exe" `
  -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`""
$alIniciar = New-ScheduledTaskTrigger -AtLogOn
$cada6h = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Hours 6)
$opciones = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "isdown - descargar respaldo" -Action $accion -Trigger $alIniciar, $cada6h `
  -Settings $opciones -Description "Copia externa cifrada del respaldo de isdown" -Force
