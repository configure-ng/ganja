# Checks which graphics cards the Windows installer gives AMD's PyTorch, by
# running its own function with made-up cards.

$ErrorActionPreference = "Stop"

$installer = Join-Path $PSScriptRoot "..\install\install.ps1"
$ast = [System.Management.Automation.Language.Parser]::ParseFile($installer, [ref]$null, [ref]$null)
$function = $ast.Find({ $args[0].Name -eq "Get-RadeonTarget" }, $true)
Invoke-Expression $function.Extent.Text

# Stands in for Windows' own.
function Get-CimInstance { $cards | ForEach-Object { [pscustomobject]@{ Name = $_ } } }

$expected = @(
    @("gfx1201", "AMD Radeon RX 9070 XT"),
    @("gfx1201", "AMD Radeon(TM) Graphics", "AMD Radeon RX 9070"),
    @("gfx1200", "AMD Radeon RX 9060 XT"),
    @("gfx1100", "AMD Radeon RX 7900 XTX", "Microsoft Basic Display Adapter"),
    @("gfx1101", "AMD Radeon RX 7800 XT"),
    @("gfx1102", "AMD Radeon RX 7600"),
    @("gfx1030", "AMD Radeon PRO W6800"),
    # Not covered: laptop chips, older cards and a processor's own graphics.
    @("", "AMD Radeon RX 7700S"),
    @("", "AMD Radeon RX 7600M XT"),
    @("", "AMD Radeon RX 6700 XT"),
    @("", "AMD Radeon(TM) Graphics"),
    # NVIDIA's goes first.
    @("", "AMD Radeon RX 9070 XT", "NVIDIA GeForce RTX 4070"),
    @("", "Intel(R) UHD Graphics 770"),
    @("")
)
foreach ($case in $expected) {
    $target, $cards = $case
    $found = Get-RadeonTarget
    if ($found -ne $target) { throw "'$($cards -join ', ')' gave '$found' instead of '$target'" }
    Write-Host "ok: '$($cards -join ', ')' -> '$target'"
}
