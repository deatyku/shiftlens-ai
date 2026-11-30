param(
  [Parameter(Mandatory)][string]$OriginalXml,
  [Parameter(Mandatory)][string]$OutputXml,
  [Parameter(Mandatory)][string]$TargetLauncher,
  [Parameter(Mandatory)][string]$LogPath,
  [Parameter(Mandatory)][string]$CoordinationRoot,
  [string]$TargetFlag,
  [datetime]$FirstRun = ((Get-Date).AddMinutes(1))
)
$ErrorActionPreference = 'Stop'
if ([IO.Path]::GetFullPath($OriginalXml) -eq [IO.Path]::GetFullPath($OutputXml)) {
    throw 'Keep the original XML intact.'
}
$xml = [xml](Get-Content -LiteralPath $OriginalXml -Raw)
$task = $xml.DocumentElement
$ns = [Xml.XmlNamespaceManager]::new($xml.NameTable)
$ns.AddNamespace('t', $task.NamespaceURI)
$exec = @($task.SelectNodes('t:Actions/t:Exec', $ns))
$triggers = $task.SelectSingleNode('t:Triggers', $ns)
if ($exec.Count -ne 1 -or $task.SelectSingleNode('t:Actions', $ns).ChildNodes.Count -ne 1 -or
    -not $triggers -or $triggers.SelectSingleNode('t:TimeTrigger', $ns) -or
    $task.SelectSingleNode('t:Settings/t:MultipleInstancesPolicy', $ns).InnerText -ne 'IgnoreNew') {
    throw 'Expected one executable, no existing time trigger, and IgnoreNew.'
}
if ([IO.Path]::GetFileName($exec[0].Command) -notin 'python.exe', 'pythonw.exe') {
    throw 'Expected the existing Python executable.'
}
if ($TargetFlag -and $TargetFlag -cnotmatch '^--[a-z0-9-]+$') {
    throw 'Expected a single non-secret launcher flag.'
}
$wrapper = Join-Path $PSScriptRoot 'recovery_launcher.py'
foreach ($argument in $wrapper, $TargetLauncher, $LogPath, $CoordinationRoot) {
    if (-not [IO.Path]::IsPathFullyQualified($argument) -or $argument -match '["\r\n]') {
        throw 'Launcher and log paths must be absolute and unambiguous.'
    }
}
function Add-Element($parent, [string]$name, [string]$value) {
    $node = $xml.CreateElement($name, $task.NamespaceURI)
    if ($value) { $node.InnerText = $value }
    [void]$parent.AppendChild($node)
    return $node
}
$arguments = $exec[0].SelectSingleNode('t:Arguments', $ns)
if (-not $arguments) { $arguments = Add-Element $exec[0] 'Arguments' '' }
$arguments.InnerText = ('-B "{0}" --log "{1}" --coordination-root "{2}" "{3}" {4}' -f $wrapper, $LogPath, $CoordinationRoot, $TargetLauncher, $TargetFlag).TrimEnd()
$trigger = Add-Element $triggers 'TimeTrigger' ''
$repetition = Add-Element $trigger 'Repetition' ''
$null = Add-Element $repetition 'Interval' 'PT1M'
$null = Add-Element $repetition 'StopAtDurationEnd' 'false'
$null = Add-Element $trigger 'StartBoundary' $FirstRun.ToString('yyyy-MM-ddTHH:mm:ss')
$null = Add-Element $trigger 'Enabled' 'true'
$xml.Save($OutputXml)
