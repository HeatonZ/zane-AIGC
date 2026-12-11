' Hidden scheduled-task entrypoint for Zane Backend v2 watchdog (no console window flash).
' Usage: wscript.exe //nologo "<repo>\scripts\watchdog-v2-hidden.vbs" "<external-config-file.json>"
Option Explicit

Dim shell, fso, projectRoot, watchScript, cfgPath, pyExe, envPython, cmdLine, cfgText, re, matches
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

projectRoot = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
watchScript = projectRoot & "\scripts\watch_production_v2.py"
If Not fso.FileExists(watchScript) Then
  WScript.Quit 2
End If

cfgPath = ""
If WScript.Arguments.Count > 0 Then
  cfgPath = Trim(WScript.Arguments(0))
End If
If cfgPath = "" Then
  cfgPath = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\zane-workbench-v2\watchdog-v2.json"
End If

pyExe = ""
If fso.FileExists(cfgPath) Then
  cfgText = fso.OpenTextFile(cfgPath, 1, False).ReadAll()
  Set re = New RegExp
  re.IgnoreCase = True
  re.Global = False
  re.Pattern = """python""\s*:\s*""([^""]+)"""
  Set matches = re.Execute(cfgText)
  If matches.Count > 0 Then
    pyExe = Replace(matches(0).SubMatches(0), "\\", "\")
  End If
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
cmdLine = """" & pyExe & """ -B """ & watchScript & """"
If cfgPath <> "" And fso.FileExists(cfgPath) Then
  cmdLine = cmdLine & " --config-file """ & cfgPath & """"
End If

' 0 = hidden window; True = wait for exit code cleanly under task execution limit.
WScript.Quit shell.Run(cmdLine, 0, True)
