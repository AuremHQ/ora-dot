# ORA Dot permanent link - is the link alive?
#
# Checks both ends and says which one is down, in plain words:
#   1. Dot on this PC:      http://127.0.0.1:8898/api/health
#   2. The permanent link:  https://dot.auremcto.com/api/health
#
# Read-only. Changes nothing.

$LocalHealth = "http://127.0.0.1:8898/api/health"
$PublicHealth = "https://dot.auremcto.com/api/health"

function Test-Health($Url) {
    try {
        $r = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 10
        return $r.StatusCode
    } catch {
        if ($_.Exception.Response) { return [int]$_.Exception.Response.StatusCode }
        return 0
    }
}

$local = Test-Health $LocalHealth
$public = Test-Health $PublicHealth

Write-Host "Dot on this PC (127.0.0.1:8898):      $local"
Write-Host "Permanent link (dot.auremcto.com):    $public"
Write-Host ""

if ($local -eq 200 -and $public -eq 200) {
    Write-Host "All good. The phone link works, mic included (HTTPS)."
} elseif ($local -ne 200) {
    Write-Host "Dot itself is down on this PC. Start Dot first - the link cannot work without it."
} elseif ($public -eq 530 -or $public -eq 1033) {
    Write-Host "Dot is up, but the tunnel is not connected. Check the cloudflared service is running."
} elseif ($public -eq 0) {
    Write-Host "Dot is up, but dot.auremcto.com did not answer at all. Check DNS: the record must be proxied (orange cloud) in Cloudflare."
} else {
    Write-Host "Dot is up, the link answered $public. 401/403 on the phone usually means pairing - open the link and pair the phone."
}
