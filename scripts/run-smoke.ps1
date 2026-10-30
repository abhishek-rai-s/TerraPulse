# Default: offline synthetic check. -Real: downloads ONE month for a 2 km box from the satellite catalogue into a temp folder (needs internet).
param([switch]$Real, [string]$Month, [double]$SizeKm = 2)
. "$PSScriptRoot\common.ps1"
$a = @("-m", "terrapulse.smoke"); if ($Real) { $a += "--real" }; if ($Month) { $a += @("--month", $Month) }; $a += @("--size-km", $SizeKm)
exit (Py-Run $a)
