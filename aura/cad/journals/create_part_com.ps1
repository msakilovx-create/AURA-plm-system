param(
    [Parameter(Mandatory=$true)][string]$System,
    [Parameter(Mandatory=$true)][string]$Request
)

[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$ErrorActionPreference = 'Stop'

function Get-CadApplication([string]$ProgId) {
    try { [Runtime.InteropServices.Marshal]::GetActiveObject($ProgId) }
    catch { New-Object -ComObject $ProgId }
}

try {
    $data = Get-Content -LiteralPath $Request -Raw -Encoding UTF8 | ConvertFrom-Json
    $path = [string]$data.path
    $part = $data.part
    $properties = $data.properties.PSObject.Properties
    if (Test-Path -LiteralPath $path) { throw "File already exists: $path" }

    switch ($System) {
        'kompas' {
            $app = Get-CadApplication 'KOMPAS.Application.7'
            $app.Visible = $true
            $doc = $app.Documents.Add(4, $true)
            $model = $doc.TopPart
            $model.Name = $part.name
            if ($part.designation) { $model.Marking = $part.designation }
            $model.Update() | Out-Null
            $doc.SaveAs($path) | Out-Null
        }
        'inventor' {
            $app = Get-CadApplication 'Inventor.Application'
            $app.Visible = $true
            $doc = $app.Documents.Add(12290, $app.FileManager.GetTemplateFile(12290), $true)
            $custom = $doc.PropertySets.Item('{D5CDD505-2E9C-101B-9397-08002B2CF9AE}')
            foreach ($property in $properties) { $custom.Add([string]$property.Value, $property.Name) | Out-Null }
            $tracking = $doc.PropertySets.Item('{32853F0F-3444-11D1-9E93-0060B03C1CA6}')
            $tracking.ItemByPropId(5).Value = $part.designation
            $tracking.ItemByPropId(29).Value = $part.name
            $doc.SaveAs($path, $false)
        }
        'catia' {
            $app = Get-CadApplication 'CATIA.Application'
            $app.Visible = $true
            $doc = $app.Documents.Add('Part')
            if ($part.designation) { $doc.Product.PartNumber = $part.designation }
            $doc.Product.Nomenclature = $part.name
            foreach ($property in $properties) {
                $doc.Part.Parameters.CreateString($property.Name, [string]$property.Value) | Out-Null
            }
            $doc.SaveAs($path)
        }
        'autocad' {
            $app = Get-CadApplication 'AutoCAD.Application'
            $app.Visible = $true
            $doc = $app.Documents.Add()
            $info = $doc.SummaryInfo
            $info.Title = $part.name
            foreach ($property in $properties) { $info.AddCustomInfo($property.Name, [string]$property.Value) }
            $doc.SaveAs($path)
        }
        default { throw "Unsupported CAD system: $System" }
    }
    exit 0
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
