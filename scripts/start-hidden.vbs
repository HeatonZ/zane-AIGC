' Hidden Windows launcher for Zane Backend v2 (single direct start, no watchdog).
' Usage: wscript.exe //nologo "<repo>\scripts\start-hidden.vbs" ["<external-config-file.json>"]
Option Explicit

Dim shell, fso, projectRoot, startScript, cfgPath, pyExe, envPython, cmdLine, cfgText, re, matches
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

projectRoot = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
startScript = projectRoot & "\scripts\start.py"
If Not fso.FileExists(startScript) Then
  WScript.Quit 2
End If

cfgPath = ""
If WScript.Arguments.Count > 0 Then
  cfgPath = Trim(WScript.Arguments(0))
End If
If cfgPath = "" Then
  cfgPath = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\zane-workbench-v2\workbench.json"
End If
If Not fso.FileExists(cfgPath) Then
  WScript.Quit 2
End If

pyExe = ""
cfgText = fso.OpenTextFile(cfgPath, 1, False).ReadAll()
Set re = New RegExp
re.IgnoreCase = True
re.Global = False
re.Pattern = """python""\s*:\s*""([^""]+)"""
Set matches = re.Execute(cfgText)
If matches.Count > 0 Then
  pyExe = Replace(matches(0).SubMatches(0), "\\", "\")
End If

If pyExe = "" Then
  envPython = shell.ExpandEnvironmentStrings("%ZANE_V2_PYTHON%")
  If envPython <> "" And envPython <> "%ZANE_V2_PYTHON%" Then
    pyExe = envPython
  Else
    pyExe = "python.exe"
  End If
End If

shell.CurrentDirectory = projectRoot
cmdLine = """" & pyExe & """ -B """ & startScript & """ --config-file """ & cfgPath & """"

' 0 = hidden window; False = launch once and exit (no watchdog loop or restart).
shell.Run cmdLine, 0, False
WScript.Quit 0
