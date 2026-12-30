# WPF exposes a button and its nested text. Two separate labels must stay distinct.
param([string]$title)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName PresentationFramework
$w = New-Object Windows.Window
$w.Title=$title
$w.Topmost=$true
$w.Width=380
$w.Height=220
$w.WindowStartupLocation='CenterScreen'
$panel = New-Object Windows.Controls.StackPanel
$w.Content=$panel
$box = New-Object Windows.Controls.TextBox
[Windows.Automation.AutomationProperties]::SetName($box,'Forecast')
[void]$panel.Children.Add($box)
$btn = New-Object Windows.Controls.Button
$btn.Content='Preview'
$btn.IsEnabled=$false
[void]$panel.Children.Add($btn)
$box.add_TextChanged({ $btn.IsEnabled = ($box.Text -eq 'Aurora') })
1..2 | ForEach-Object {
    $label = New-Object Windows.Controls.TextBlock
    $label.Text = 'Repeated'
    [void]$panel.Children.Add($label)
}
$btn.add_Click({ [void][Windows.MessageBox]::Show($w,'Aurora',$title + '-check',[Windows.MessageBoxButton]::OK) })
$w.add_ContentRendered({[void]$w.Activate()})
[void]$w.ShowDialog()
