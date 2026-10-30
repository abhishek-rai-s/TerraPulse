# Fetch months that are missing/failed plus a re-check of the most recent months (late-published scenes). Same live progress output.
. "$PSScriptRoot\common.ps1"; exit (Py-Run @("-m", "terrapulse.update"))
