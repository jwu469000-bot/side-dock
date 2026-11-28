Option Explicit

Dim shell, fs, projectDir, pythonw, entryPoint
Set shell = CreateObject("WScript.Shell")
Set fs = CreateObject("Scripting.FileSystemObject")
projectDir = fs.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = projectDir

pythonw = fs.BuildPath(projectDir, ".venv\Scripts\pythonw.exe")
If Not fs.FileExists(pythonw) Then
    pythonw = "pythonw.exe"
End If
entryPoint = fs.BuildPath(projectDir, "main.py")
shell.Run """" & pythonw & """ """ & entryPoint & """", 0, False
