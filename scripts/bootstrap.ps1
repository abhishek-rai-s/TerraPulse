# FIRST-TIME data download for the whole region (resumable; Ctrl+C is safe).
# Examples:  .\scripts\bootstrap.ps1                 everything from start_year
#            .\scripts\bootstrap.ps1 -Years 2024     one year (good first test)
#            .\scripts\bootstrap.ps1 -Rebuild -Yes   delete the store and start over (needed after changing [STORE] settings)
param([string]$Years, [switch]$Force, [switch]$Rebuild, [switch]$Yes)
. "$PSScriptRoot\common.ps1"
$a = @("-m", "terrapulse.bootstrap"); if ($Years) { $a += @("--years", $Years) }; if ($Force) { $a += "--force" }; if ($Rebuild) { $a += "--rebuild" }; if ($Yes) { $a += "--yes" }
exit (Py-Run $a)
