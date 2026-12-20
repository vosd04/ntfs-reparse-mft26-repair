param([Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z]$')][string]$DriveLetter)
# Read-only post-repair checks. Run from an elevated PowerShell window.
$dl = $DriveLetter.ToUpper()
"=== Volume ${dl}: ==="
Get-Volume -DriveLetter $dl | Format-List DriveLetter,FileSystem,HealthStatus,OperationalStatus,Size,SizeRemaining
"=== fsutil dirty query ==="
fsutil dirty query "${dl}:"
"=== fsutil repair state ==="
fsutil repair state "${dl}:"
"=== Ntfs Event ID 55 in the last 15 minutes for ${dl}: ==="
$since = (Get-Date).AddMinutes(-15)
$events = Get-WinEvent -FilterHashtable @{LogName='System'; ProviderName='Ntfs'; Id=55; StartTime=$since} -ErrorAction SilentlyContinue |
    Where-Object { $_.Message -match "(^|[^A-Za-z])${dl}:" }
if ($events) {
    $events | Select-Object -Last 10 | ForEach-Object { "{0:HH:mm:ss} {1}" -f $_.TimeCreated, (($_.Message -split "`r?`n")[1]) }
} else {
    "No Ntfs 55 events for ${dl}: in the last 15 minutes."
}
