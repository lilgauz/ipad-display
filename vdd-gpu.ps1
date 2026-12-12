# Chooses which graphics card draws the iPad's virtual screen (the Virtual
# Display Driver's "render adapter"), then restarts the virtual screen so the
# driver picks it up. Needs admin (screen-gpu.bat or the tray menu asks).
#
#   -Gpu intel    the Intel GPU: leaves the NVIDIA card's outputs and power to
#                 the laptop screen, monitors and games
#   -Gpu nvidia   the NVIDIA GPU
#   -Gpu auto     the driver's own choice (the card with the most video memory)
#   -Gpu show     only print the cards and the current choice
#
# Only the <gpu><friendlyname> line of vdd_settings.xml changes; a copy of
# the file as it was is kept next to it (vdd_settings.before-gpu.xml).
param([ValidateSet('intel', 'nvidia', 'amd', 'auto', 'show')][string]$Gpu = 'show')
$ErrorActionPreference = 'Stop'

$folder = 'C:\VirtualDisplayDriver'
try {
    $p = (Get-ItemProperty 'HKLM:\SOFTWARE\MikeTheTech\VirtualDisplayDriver' -Name VDDPATH -ErrorAction Stop).VDDPATH
    if ($p) { $folder = $p }
} catch {}
$xml = Join-Path $folder 'vdd_settings.xml'

# The real cards (not the virtual screen itself or Windows' basic driver).
$cards = @(Get-CimInstance Win32_VideoController | Where-Object {
    $_.Name -notmatch 'Virtual Display|Basic Display|Basic Render|Remote|Parsec|Indirect' })
"Graphics cards:"
foreach ($c in $cards) { "  $($c.Name)" }

if (-not (Test-Path $xml)) { throw "The Virtual Display Driver's settings file isn't at $xml. Is the driver installed?" }
$text = [IO.File]::ReadAllText($xml)
$rx = '(?s)(<gpu>\s*<friendlyname>)(.*?)(</friendlyname>)'
$m = [regex]::Match($text, $rx)
$current = if ($m.Success) { $m.Groups[2].Value.Trim() } else { 'default' }
"Now drawing the iPad's screen: $(if ($current -in '', 'default') { 'automatic (the card with the most video memory)' } else { $current })"
if ($Gpu -eq 'show') { exit 0 }

if ($Gpu -eq 'auto') { $name = 'default' }
else {
    $pick = @($cards | Where-Object { $_.Name -match @{ intel = 'Intel'; nvidia = 'NVIDIA'; amd = 'AMD|Radeon' }[$Gpu] })
    if (-not $pick) { throw "There's no $Gpu graphics card in this PC (see the list above)." }
    $name = $pick[0].Name.Trim()
}
if ($name -eq $current) { "Already set to $name. Nothing changed."; exit 0 }

$backup = Join-Path $folder 'vdd_settings.before-gpu.xml'
if (-not (Test-Path $backup)) { Copy-Item $xml $backup }
$safe = [Security.SecurityElement]::Escape($name)
if ($m.Success) {
    $text = ([regex]$rx).Replace($text, [Text.RegularExpressions.MatchEvaluator]{ param($x) $x.Groups[1].Value + $safe + $x.Groups[3].Value }, 1)
} elseif ($text -match '</monitors>') {
    $text = $text -replace '</monitors>', "</monitors>`r`n`r`n    <gpu>`r`n        <friendlyname>$safe</friendlyname>`r`n    </gpu>"
} else {
    throw "Couldn't find where to put the GPU in $xml (no <gpu> or <monitors> section)."
}
[IO.File]::WriteAllText($xml, $text, (New-Object Text.UTF8Encoding $false))
"Set: the iPad's screen is now drawn by $(if ($name -eq 'default') { 'the driver''s automatic choice' } else { $name })."

# The driver reads its settings when it starts: restart the virtual screen.
$dev = Get-PnpDevice -Class Display -ErrorAction SilentlyContinue | Where-Object { $_.FriendlyName -like '*Virtual Display*' }
if ($dev) {
    if ($dev.Status -contains 'OK') {
        "Restarting the virtual screen..."
        $dev | Disable-PnpDevice -Confirm:$false
        Start-Sleep -Seconds 2
        $dev | Enable-PnpDevice -Confirm:$false
        Start-Sleep -Seconds 3
        "Done."
    } else {
        "The virtual screen is off right now; it uses the new card the next time it turns on."
    }
} else {
    "No Virtual Display Driver device found to restart; restart the PC to apply."
}
