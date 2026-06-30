Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
scriptPath = fso.BuildPath(fso.GetParentFolderName(WScript.ScriptFullName), "uninstall_startup_shortcut.ps1")
shell.Run "powershell -NoProfile -ExecutionPolicy Bypass -File " & Chr(34) & scriptPath & Chr(34), 1, True
MsgBox "MESアプリの自動起動を解除しました。", 64, "MESアプリ"
