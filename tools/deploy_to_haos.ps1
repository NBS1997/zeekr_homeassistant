<#
.SYNOPSIS
    Deploy the feat/journey-entities zeekr_ev integration to a Home Assistant
    OS instance over its Samba (config) share, from this worktree.

.DESCRIPTION
    You run this yourself. It maps HA's \\<host>\config share using YOUR Samba
    credentials -- `net use` prompts for the password, so it is typed by you and
    never stored, logged, or seen by anyone else -- then:

      1. sanity-checks that the share really is an HA config dir,
      2. backs up the currently deployed custom_components/zeekr_ev to
         \config\zeekr_ev_backup_<timestamp> (outside custom_components so HA
         does not try to load it),
      3. copies this worktree's custom_components/zeekr_ev over it (no deletes
         of unrelated files),
      4. clears the integration's __pycache__ so no stale bytecode is run,
      5. unmaps the share.

    It does NOT restart Home Assistant. After it finishes, tell Claude "restart"
    and Claude restarts HA over the connector and verifies the new button and
    the zeekr_ev.refresh_journey_owner service.

.PARAMETER HaHost
    HA hostname or IP serving the Samba share. Default: homeassistant

.PARAMETER User
    Samba username (as configured in the HA Samba add-on). You will be prompted
    for the password by `net use`.

.PARAMETER Drive
    Unused drive letter to map the share to temporarily. Default: Z

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File tools\deploy_to_haos.ps1 -User homeassistant
#>

[CmdletBinding()]
param(
    [string]$HaHost    = "homeassistant",
    [string]$Share     = "config",
    [Parameter(Mandatory = $true)][string]$User,
    [string]$Workgroup = "WORKGROUP",
    [string]$Drive     = "Z"
)

# Native commands (net use, robocopy) write to stderr even on success; under
# "Stop" PowerShell 5.1 promotes that to a terminating error. Use "Continue" and
# gate every native call on its explicit exit code instead.
$ErrorActionPreference = "Continue"

# Source = this worktree's integration folder (tools\.. \custom_components\...)
$source = Join-Path $PSScriptRoot "..\custom_components\zeekr_ev"
$source = [System.IO.Path]::GetFullPath($source)
if (-not (Test-Path (Join-Path $source "manifest.json"))) {
    throw "Source integration not found or incomplete at: $source"
}

$unc        = "\\$HaHost\$Share"
$driveRoot  = "${Drive}:"
$targetRoot = "${driveRoot}\custom_components"
$target     = "${targetRoot}\zeekr_ev"
$stamp      = Get-Date -Format "yyyyMMdd-HHmmss"
$backup     = "${driveRoot}\zeekr_ev_backup_$stamp"

Write-Host "Source (this worktree): $source"
Write-Host "Target (HA config)    : $unc\custom_components\zeekr_ev"
Write-Host ""

# Clear any stale mapping on that drive letter, then map with the user's creds.
# `*` makes net use PROMPT for the password interactively (never on the command
# line, never stored by this script).
# Clear any stale mapping on the drive letter AND any existing session to this
# share (an Explorer/discovery connection can pin a bad cached credential and
# cause "password not correct"). Redirect inside cmd so "nothing mapped"
# messages never come back to PowerShell as errors.
cmd /c "net use ${driveRoot} /delete /y >nul 2>nul"
cmd /c "net use `"$unc`" /delete /y >nul 2>nul"

# A Samba username containing '@' (e.g. an email) would be parsed by Windows as
# user@domain (UPN) and the wrong name sent to the server. Prefixing it with a
# backslash-separated workgroup disables that split; a standalone Samba server
# matches the local user and ignores/validates the workgroup. Skip the prefix if
# the caller already passed DOMAIN\user.
if ($User -match '\\') { $authUser = $User } else { $authUser = "$Workgroup\$User" }

Write-Host "Connecting to $unc as '$User' (you'll be prompted for the password)..."
cmd /c "net use ${driveRoot} `"$unc`" /user:`"$authUser`" *"
if ($LASTEXITCODE -ne 0) {
    throw "Could not connect to $unc (net use exit $LASTEXITCODE). Check the host, the Samba add-on, and the username."
}

try {
    # Sanity: a real HA config share has a custom_components folder (the
    # integration we are updating already lives there).
    if (-not (Test-Path $targetRoot)) {
        throw "No custom_components folder on $unc - is this really the HA config share?"
    }

    if (Test-Path $target) {
        Write-Host "Backing up current integration to $backup ..."
        robocopy $target $backup /E /NFL /NDL /NJH /NJS /NP | Out-Null
        if ($LASTEXITCODE -ge 8) { throw "Backup failed (robocopy exit $LASTEXITCODE)." }
    } else {
        Write-Host "No existing zeekr_ev on the share; this will be a fresh copy."
    }

    Write-Host ""
    Write-Host "About to copy the branch integration into:"
    Write-Host "  $target"
    $answer = Read-Host "Proceed? (y/N)"
    if ($answer -ne "y" -and $answer -ne "Y") {
        Write-Host "Aborted. Nothing was copied. Backup (if any) left at $backup."
        return
    }

    # /E copies all subdirs (overwriting) WITHOUT deleting unrelated files.
    robocopy $source $target /E /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "Copy failed (robocopy exit $LASTEXITCODE)." }

    # Drop stale compiled bytecode so HA loads the new .py files.
    $pycache = Join-Path $target "__pycache__"
    if (Test-Path $pycache) { Remove-Item $pycache -Recurse -Force }

    Write-Host ""
    Write-Host "Deploy complete."
    Write-Host "  Backup of the previous version: $unc\zeekr_ev_backup_$stamp"
    Write-Host ""
    Write-Host "Next: tell Claude 'restart' - Claude will restart Home Assistant"
    Write-Host "and verify the new Pull Journey Log button + refresh_journey_owner"
    Write-Host "service. Then set the owner creds in the integration options."
}
finally {
    cmd /c "net use ${driveRoot} /delete /y >nul 2>nul"
}
