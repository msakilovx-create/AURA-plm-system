param(
    [Parameter(Mandatory=$true)][ValidateSet('kompas','catia','nanocad')][string]$System,
    [Parameter(Mandatory=$true)][string]$Output
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Optional([scriptblock]$Read) {
    try { & $Read } catch { }
}

function New-Node([string]$Name, [string]$Path, [object[]]$Children, [bool]$Assembly) {
    @{
        name = $Name
        file = $Path
        kind = if ($Assembly -or $Children.Count) { 'assembly' } else { 'part' }
        children = $Children
    }
}

function Read-Kompas($Part, [int]$Depth) {
    if ($Depth -gt 40) { throw 'KOMPAS: component hierarchy exceeded 40 levels.' }
    $children = [Collections.Generic.List[object]]::new()
    $detail = [bool]$Part.Detail
    if (!$detail) {
        $parts = $Part.Parts
        for ($i = 0; $null -ne $parts -and $i -lt $parts.Count; $i++) {
            try { $child = $parts.Part($i) } catch { $child = $parts.Item($i) }
            $children.Add((Read-Kompas $child ($Depth + 1)))
        }
    }
    $file = [string](Optional { $Part.FileName })
    if ([bool](Optional { $Part.IsLocal })) { $file = '' }
    $name = [string](Optional { $Part.Name })
    if (!$name -and $file) { $name = [IO.Path]::GetFileNameWithoutExtension($file) }
    $node = New-Node $name $file ($children.ToArray()) (!$detail)
    $node.designation = [string](Optional { $Part.Marking })
    $node.material = [string](Optional { $Part.Material })
    $node.mass = [double](Optional { $Part.Mass })
    $node.instanceName = $name
    $node.configuration = $node.designation
    $node
}

function Read-Catia($Product, [int]$Depth) {
    if ($Depth -gt 40) { throw 'CATIA: product hierarchy exceeded 40 levels.' }
    $children = [Collections.Generic.List[object]]::new()
    $products = $Product.Products
    for ($i = 1; $null -ne $products -and $i -le $products.Count; $i++) {
        $children.Add((Read-Catia ($products.Item($i)) ($Depth + 1)))
    }
    $reference = Optional { $Product.ReferenceProduct }
    $file = [string](Optional { $reference.Parent.FullName })
    if (![IO.Path]::IsPathRooted($file)) { $file = '' }
    $name = [string](Optional { $reference.PartNumber })
    if (!$name) { $name = [string]$Product.Name }
    $node = New-Node $name $file ($children.ToArray()) ($file -match '\.catproduct$')
    $node.instanceName = [string]$Product.Name
    $node.designation = $name
    $node.revision = [string](Optional { $reference.Revision })
    if ($file) { $node.componentId = $file.ToLowerInvariant() + '|' + $name }
    $node
}

function Read-NanoBlocks($Entities, $Blocks, [string[]]$Ancestors, [string]$Directory) {
    foreach ($entity in $Entities) {
        if ($entity.ObjectName -notin 'AcDbBlockReference','AcDbMInsertBlock') { continue }
        $name = [string]$entity.Name
        if ($name -in $Ancestors -or $Ancestors.Count -ge 40) {
            throw "nanoCAD: circular or deeply nested block reference: $name"
        }
        $block = $Blocks.Item($name)
        $file = ''
        if ($block.IsXRef) {
            $file = [string]$block.Path
            if ($file -and $Directory -and ![IO.Path]::IsPathRooted($file)) {
                $file = [IO.Path]::GetFullPath([IO.Path]::Combine($Directory, $file))
            }
        }
        $children = @(Read-NanoBlocks $block $Blocks ($Ancestors + $name) $Directory)
        $node = New-Node $name $file $children $false
        $node.componentId = 'dwg-block:' + $name.ToLowerInvariant()
        $node.instanceName = [string]$entity.Handle
        if ($entity.ObjectName -eq 'AcDbMInsertBlock') { $node.qty = [int]$entity.Rows * [int]$entity.Columns }
        $node
    }
}

try {
    $progid = @{kompas='KOMPAS.Application.7'; catia='CATIA.Application'; nanocad='nanoCAD.Application'}[$System]
    $app = [Runtime.InteropServices.Marshal]::GetActiveObject($progid)
    $doc = $app.ActiveDocument
    if ($null -eq $doc) { throw 'Open a 3D model in the selected CAD first.' }
    switch ($System) {
        'kompas' {
            $root = Read-Kompas $doc.TopPart 0
            $file = [string](Optional { $doc.FullName })
            if ($file) { $root.file = $file }
        }
        'catia' {
            $root = Read-Catia $doc.Product 0
            $file = [string]$doc.FullName
            if ([IO.Path]::IsPathRooted($file)) { $root.file = $file }
        }
        'nanocad' {
            $file = [string]$doc.FullName
            if (![IO.Path]::IsPathRooted($file)) { $file = '' }
            $directory = if ($file) { [IO.Path]::GetDirectoryName($file) } else { '' }
            $children = @(Read-NanoBlocks $doc.ModelSpace $doc.Blocks @() $directory)
            if (!$children.Count) { throw 'The open drawing has no assembly blocks or external DWG references.' }
            $root = New-Node ([string]$doc.Name) $file $children $true
            $root.notes = 'Состав из блоков и внешних ссылок DWG.'
        }
    }
    $dump = @{system=$System; root=$root}
} catch {
    $dump = @{system=$System; error=$_.Exception.Message}
}
[IO.File]::WriteAllText($Output, ($dump | ConvertTo-Json -Depth 100 -Compress), [Text.UTF8Encoding]::new($false))
