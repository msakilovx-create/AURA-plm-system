param([Parameter(Mandatory=$true)][string]$Output)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$scope = [Windows.Automation.TreeScope]::Descendants
$element = [Windows.Automation.AutomationElement]
$type = [Windows.Automation.ControlType]
$walker = [Windows.Automation.TreeWalker]::ControlViewWalker

function TreeItems($Parent) {
    $child = $walker.GetFirstChild($Parent)
    while ($null -ne $child) {
        if ($child.Current.ControlType -eq $type::TreeItem) {
            $child
        } elseif ($child.Current.ControlType -eq $type::Group) {
            TreeItems $child
        }
        $child = $walker.GetNextSibling($child)
    }
}

function RowValues($Item) {
    $Item.Current.Name
    $Item.Current.HelpText
    $child = $walker.GetFirstChild($Item)
    while ($null -ne $child) {
        if ($child.Current.ControlType -in $type::Text, $type::Edit, $type::DataItem, $type::Group) {
            $value = $null
            if ($child.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$value)) {
                $value.Current.Value
            }
            RowValues $child
        }
        $child = $walker.GetNextSibling($child)
    }
}

function Read-Item($Item, [int]$Depth) {
    if ($Depth -gt 40) { throw 'T-FLEX: assembly hierarchy exceeded 40 levels.' }
    $expand = $null
    $assembly = $false
    if ($Item.TryGetCurrentPattern([Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$expand)) {
        $state = $expand.Current.ExpandCollapseState
        $assembly = $state -ne [Windows.Automation.ExpandCollapseState]::LeafNode
        if ($state -eq [Windows.Automation.ExpandCollapseState]::Collapsed) {
            $expand.Expand()
            Start-Sleep -Milliseconds 80
        }
    }
    $children = @(foreach ($child in @(TreeItems $Item)) { Read-Item $child ($Depth+1) })
    if ($assembly -and !$children.Count) { throw 'T-FLEX: an assembly branch is not accessible.' }
    New-TreeNode ($Item.Current.Name) @(RowValues $Item) $children
}

function New-TreeNode([string]$Label, [object[]]$Values, [object[]]$Children) {
    $name = $Label.Trim()
    if (!$name) { throw 'T-FLEX: an assembly node has no accessible name.' }
    $path = ''
    # The Full Path column or the fragment label may expose a native path.
    foreach ($value in $Values) {
        foreach ($candidate in @($value, ($value -replace '^.*?\(((?:[A-Za-z]:\\|\\\\).+)\)\s*$', '$1'))) {
            if ($candidate -match '^(?:[A-Za-z]:\\|\\\\).+\.(?:grb|stp|step|igs|iges)$' -and
                [IO.File]::Exists($candidate)) {
                $path = $candidate
                $name = [IO.Path]::GetFileNameWithoutExtension($path)
                break
            }
        }
        if ($path) { break }
    }
    @{
        name=$name; file=$path; instanceName=$Label
        kind=if ($Children.Count) { 'assembly' } else { 'part' }
        children=$Children
    }
}

function Find-AssemblyPanels($Window) {
    foreach ($name in @('Структура сборки','Assembly Structure')) {
        if ($Window.Current.Name -eq $name) { $Window }
        $condition = [Windows.Automation.PropertyCondition]::new($element::NameProperty, $name)
        $Window.FindAll($scope, $condition) | Where-Object { !$_.Current.IsOffscreen }
    }
}

function Read-AssemblyTree($Panels) {
    $treeType = [Windows.Automation.PropertyCondition]::new($element::ControlTypeProperty, $type::Tree)
    $trees = @(
        foreach ($panel in $Panels) {
            if ($panel.Current.ControlType -eq $type::Tree) { $panel }
            else { $panel.FindAll($scope, $treeType) }
        }
    ) | Sort-Object { $_.GetRuntimeId() -join ',' } -Unique
    if (@($trees).Count -gt 1) {
        throw 'T-FLEX exposed multiple assembly trees. Leave a single Assembly Structure panel open.'
    }
    if (@($trees).Count -eq 1) {
        $tree = @($trees)[0]
        $roots = @(TreeItems $tree)
        if ($roots.Count -gt 1) { throw 'T-FLEX did not expose one unambiguous active assembly root.' }
        if ($roots.Count -eq 1) { $root = Read-Item $roots[0] 0 }
        else { $root = Read-NativeAssemblyTree $Panels }
    } else {
        $root = Read-NativeAssemblyTree $Panels
    }
    if (!$root.children.Count) { throw 'T-FLEX did not expose the assembly branches.' }
    $root.notes = 'Структура из окна T-FLEX CAD. Пути доступны только для узлов, которые публикуют полный путь.'
    $root
}

function Read-NativeAssemblyTree($Panels) {
    $native = @(
        foreach ($panel in $Panels) {
            if ($panel.Current.ClassName -like '*SysTreeView32*') { $panel }
            $panel.FindAll($scope, [Windows.Automation.Condition]::TrueCondition) |
                Where-Object { $_.Current.ClassName -like '*SysTreeView32*' }
        }
    ) | Sort-Object { $_.Current.NativeWindowHandle } -Unique
    if (@($native).Count -ne 1) {
        throw 'Open Assembly Structure (Alt+7) and leave the assembly tree visible. This connector requires an accessible tree.'
    }
    if (!('AuraAccessibleTree' -as [type])) {
        $source = Join-Path $PSScriptRoot 'tflex_msaa.cs'
        Add-Type -TypeDefinition ([IO.File]::ReadAllText($source)) -ReferencedAssemblies Accessibility.dll
    }
    $rows = [AuraAccessibleTree]::Read([IntPtr](@($native)[0].Current.NativeWindowHandle))
    if (!$rows.Count) { throw 'The native assembly tree has no accessible items.' }
    $stack = [Collections.Generic.List[object]]::new()
    $roots = [Collections.Generic.List[object]]::new()
    $base = $rows[0].Level
    foreach ($row in $rows) {
        $level = $row.Level - $base
        if ($level -lt 0 -or $level -gt 40 -or $level -gt $stack.Count) {
            throw 'The native assembly tree reports invalid nesting levels.'
        }
        while ($stack.Count -gt $level) { $stack.RemoveAt($stack.Count - 1) }
        $node = New-TreeNode $row.Name @($row.Name, $row.Description) @()
        $node.children = [Collections.Generic.List[object]]::new()
        if ($level -eq 0) { $roots.Add($node) }
        else {
            $parent = $stack[$level-1]
            $parent.children.Add($node)
            $parent.kind = 'assembly'
        }
        $stack.Add($node)
    }
    if ($roots.Count -ne 1) { throw 'The native assembly tree has more than one root.' }
    $roots[0]
}

try {
    $cad = @(Get-Process TFlex,T-FLEX -ErrorAction SilentlyContinue | Where-Object MainWindowHandle -ne 0)
    if ($cad.Count -ne 1) { throw 'Open one T-FLEX CAD window with the required active assembly.' }
    $window = $element::FromHandle($cad[0].MainWindowHandle)
    $panels = @(Find-AssemblyPanels $window)
    if (!$panels.Count) {
        $shell = New-Object -ComObject WScript.Shell
        if ($shell.AppActivate($cad[0].Id)) {
            $shell.SendKeys('%7')
            Start-Sleep -Milliseconds 500
            $panels = @(Find-AssemblyPanels $window)
        }
    }
    $root = Read-AssemblyTree $panels
    $dump = @{system='tflex'; root=$root}
} catch {
    $dump = @{system='tflex'; error=$_.Exception.Message}
}
[IO.File]::WriteAllText($Output, ($dump | ConvertTo-Json -Depth 100 -Compress), [Text.UTF8Encoding]::new($false))
