# Descarga los respaldos cifrados del servidor a este PC y verifica su integridad.
# Se programa en Windows (al iniciar sesión y cada 6 h) con:
#   powershell -ExecutionPolicy Bypass -File scripts\respaldo\registrar_tarea.ps1
# El PC no está encendido siempre: por eso descarga todo lo que falte cada vez que corre.
param(
  [string]$Servidor = "root@<IP-del-servidor>",
  [string]$Llave = "$HOME\.ssh\<llave-ssh>",
  [string]$Remoto = "/opt/pulso/deploy/central/respaldos-cifrados",
  [string]$Local = "$env:LOCALAPPDATA\isdown-respaldo",
  [int]$Retencion = 14
)
$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force $Local | Out-Null
$registro = Join-Path $Local "registro.txt"
function Anotar($texto) { "$(Get-Date -Format s) $texto" | Add-Content -Encoding utf8 $registro; Write-Output $texto }
$ssh = @("-i", $Llave, "-o", "BatchMode=yes", "-o", "ConnectTimeout=20")
try {
  $lista = & ssh @ssh $Servidor "ls -1 $Remoto/*.cms 2>/dev/null" | ForEach-Object { Split-Path $_ -Leaf }
  if ($LASTEXITCODE -ne 0 -or -not $lista) { throw "no hay respaldos cifrados en el servidor" }
  $nuevos = 0
  foreach ($nombre in $lista) {
    $destino = Join-Path $Local $nombre
    if (Test-Path $destino) { continue }
    & scp @ssh "${Servidor}:$Remoto/$nombre" "$destino.tmp"
    if ($LASTEXITCODE -ne 0) { throw "falló la copia de $nombre" }
    & scp @ssh "${Servidor}:$Remoto/$nombre.sha256" "$destino.sha256"
    if ($LASTEXITCODE -ne 0) { throw "falló la copia de $nombre.sha256" }
    $esperado = ((Get-Content "$destino.sha256" -Raw).Trim() -split "\s+")[0].ToLower()
    $real = (Get-FileHash "$destino.tmp" -Algorithm SHA256).Hash.ToLower()
    if ($esperado -ne $real) { Remove-Item "$destino.tmp"; throw "SHA-256 distinto en $nombre; se descartó" }
    Move-Item "$destino.tmp" $destino
    $nuevos++
  }
  # Retención local: conserva los últimos $Retencion.
  Get-ChildItem $Local -Filter "pulso-*.cms" | Sort-Object Name -Descending | Select-Object -Skip $Retencion |
    ForEach-Object { Remove-Item $_.FullName, "$($_.FullName).sha256" -ErrorAction SilentlyContinue }
  # Marca de copia externa (solo después de verificar): el central la publica en /api/salud/detalle.
  & ssh @ssh $Servidor "date -u +%Y-%m-%dT%H:%M:%SZ > $Remoto/.ultima_copia_externa"
  $total = (Get-ChildItem $Local -Filter "pulso-*.cms").Count
  Anotar "ok: $nuevos nuevos, $total guardados"
} catch {
  Anotar "ERROR: $($_.Exception.Message)"
  exit 1
}
