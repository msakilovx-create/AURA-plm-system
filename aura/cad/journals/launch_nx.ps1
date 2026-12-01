param([Parameter(Mandatory=$true)][string]$JournalPath)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
try {
    $journal = Get-Item -LiteralPath ($JournalPath)
    $nx = @(Get-Process ugraf -ErrorAction SilentlyContinue | Where-Object MainWindowHandle -ne 0)
    if ($nx.Count -eq 0) { throw 'Откройте Siemens NX и нужную сборку, затем снова нажмите «Импорт из CAD».' }
    if ($nx.Count -gt 1) { throw 'Открыто несколько окон Siemens NX. Оставьте сеанс с нужной сборкой и снова нажмите «Импорт из CAD».' }

    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Text;

public static class NxJournalWindow
{
    private delegate bool Enumerate(IntPtr window, IntPtr data);
    [DllImport("user32.dll")] private static extern bool EnumWindows(Enumerate callback, IntPtr data);
    [DllImport("user32.dll")] private static extern bool EnumChildWindows(IntPtr parent, Enumerate callback, IntPtr data);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowText(IntPtr window, StringBuilder text, int length);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassName(IntPtr window, StringBuilder text, int length);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern IntPtr SendMessageTimeout(IntPtr window, uint message, IntPtr wParam, string text, uint flags, uint timeout, out IntPtr result);
    [DllImport("user32.dll")] private static extern void keybd_event(byte key, byte scan, uint flags, UIntPtr extra);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] public static extern bool IsWindowEnabled(IntPtr window);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr window, int command);
    [DllImport("user32.dll")] private static extern bool PostMessage(IntPtr window, uint message, IntPtr wParam, IntPtr lParam);

    public static IntPtr FindDialog(int processId)
    {
        IntPtr found = IntPtr.Zero;
        EnumWindows((window, data) =>
        {
            uint owner;
            GetWindowThreadProcessId(window, out owner);
            if (owner != processId || !IsWindowVisible(window)) return true;
            var title = new StringBuilder(256);
            GetWindowText(window, title, title.Capacity);
            var className = new StringBuilder(32);
            GetClassName(window, className, className.Capacity);
            if (className.ToString() != "#32770" ||
                (title.ToString() != "Управление журналом" && title.ToString() != "Journal Manager"))
                return true;
            found = window;
            return false;
        }, IntPtr.Zero);
        return found;
    }

    public static IntPtr FindFileField(IntPtr dialog)
    {
        IntPtr found = IntPtr.Zero;
        EnumChildWindows(dialog, (window, data) =>
        {
            var className = new StringBuilder(32);
            GetClassName(window, className, className.Capacity);
            if (className.ToString() != "Edit") return true;
            found = window;
            return false;
        }, IntPtr.Zero);
        return found;
    }

    public static void OpenJournal()
    {
        keybd_event(0x12, 0, 0, UIntPtr.Zero);
        keybd_event(0x77, 0, 0, UIntPtr.Zero);
        keybd_event(0x77, 0, 2, UIntPtr.Zero);
        keybd_event(0x12, 0, 2, UIntPtr.Zero);
    }

    public static bool SetFile(IntPtr field, string path)
    {
        IntPtr result;
        return SendMessageTimeout(field, 0x000C, IntPtr.Zero, path, 2, 1500, out result) != IntPtr.Zero &&
            result != IntPtr.Zero;
    }

    public static bool Run(IntPtr button)
    {
        return PostMessage(button, 0x00F5, IntPtr.Zero, IntPtr.Zero);
    }
}
"@

    $dialog = [NxJournalWindow]::FindDialog($nx[0].Id)
    if ($dialog -eq [IntPtr]::Zero) {
        $main = $nx[0].MainWindowHandle
        if ([NxJournalWindow]::IsIconic($main)) {
            [NxJournalWindow]::ShowWindowAsync($main, 9) | Out-Null
            Start-Sleep -Milliseconds 300
        }
        [NxJournalWindow]::SetForegroundWindow($main) | Out-Null
        if ([NxJournalWindow]::GetForegroundWindow() -ne $main) {
            throw 'Не удалось активировать окно NX. Закройте открытые диалоги NX и нажмите «Импорт из CAD» снова.'
        }
        [NxJournalWindow]::OpenJournal()
        for ($i = 0; $i -lt 40 -and $dialog -eq [IntPtr]::Zero; $i++) {
            Start-Sleep -Milliseconds 150
            $dialog = [NxJournalWindow]::FindDialog($nx[0].Id)
        }
    }
    if ($dialog -eq [IntPtr]::Zero) {
        throw 'NX не открыл управление журналом. Проверьте, что открыта сборка и команда Alt+F8 доступна.'
    }

    $fileField = [NxJournalWindow]::FindFileField($dialog)
    $tree = [Windows.Automation.AutomationElement]::FromHandle($dialog)
    $buttonClass = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::ClassNameProperty, 'Button')
    $run = [IntPtr]::Zero
    foreach ($button in $tree.FindAll([Windows.Automation.TreeScope]::Descendants, $buttonClass)) {
        if ($button.Current.Name -in 'Выполнить','Run') {
            $run = [IntPtr]$button.Current.NativeWindowHandle
            break
        }
    }
    if ($fileField -eq [IntPtr]::Zero -or $run -eq [IntPtr]::Zero) {
        throw 'Не удалось найти поле имени файла или кнопку «Выполнить» в диалоге NX.'
    }
    if (![NxJournalWindow]::SetFile($fileField, $journal.FullName)) {
        throw 'Не удалось загрузить путь к журналу в NX.'
    }
    for ($i = 0; $i -lt 10 -and ![NxJournalWindow]::IsWindowEnabled($run); $i++) {
        Start-Sleep -Milliseconds 100
    }
    if (![NxJournalWindow]::IsWindowEnabled($run)) {
        throw 'NX не активировал кнопку «Выполнить». Проверьте настройки воспроизведения журналов в NX.'
    }
    [NxJournalWindow]::SetForegroundWindow($dialog) | Out-Null
    if (![NxJournalWindow]::Run($run)) { throw 'NX не принял команду запуска журнала.' }
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
