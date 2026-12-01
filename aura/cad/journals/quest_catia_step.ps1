param(
    [Parameter(Mandatory=$true)][string]$Source,
    [Parameter(Mandatory=$true)][string]$Output
)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
try {
    try { $app = [Runtime.InteropServices.Marshal]::GetActiveObject('CATIA.Application') }
    catch { $app = New-Object -ComObject 'CATIA.Application' }
    $app.Visible = $true
    $selected = $null
    for ($i = 1; $i -le $app.Documents.Count; $i++) {
        $candidate = $app.Documents.Item($i)
        if ([string]::Equals($candidate.FullName, $Source, [StringComparison]::OrdinalIgnoreCase)) {
            $selected = $candidate
            break
        }
    }
    $opened = $null -eq $selected
    if ($opened) { $selected = $app.Documents.Open($Source) }
    try {
        $base = [IO.Path]::ChangeExtension($Output, $null)
        $selected.ExportData($base, 'stp')
        if (-not (Test-Path -LiteralPath $Output -PathType Leaf)) {
            throw 'CATIA did not export STEP. Check the STEP interface license and external references.'
        }
    } finally {
        if ($opened) { $selected.Close() }
    }
} catch {
    [Console]::Error.WriteLine($_.Exception.GetBaseException().Message)
    exit 1
}
