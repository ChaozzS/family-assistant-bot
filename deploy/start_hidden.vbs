' Starts Family Assistant Bot without a console window. Output goes to logs\bot.log.
' Stop: deploy\stop_bot.bat. Watch the log: deploy\show_log.bat.
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
' 0 = hidden window, False = do not wait
sh.Run """" & dir & "\start_bot.bat"" log", 0, False
