"""Windows toast with literal base64 XML. Filenames never become executable code."""
from __future__ import annotations

import base64
import os
import subprocess
import xml.etree.ElementTree as ET


def toast_payload(title: str, message: str) -> str:
    toast = ET.Element("toast")
    visual = ET.SubElement(toast, "visual")
    binding = ET.SubElement(visual, "binding", {"template": "ToastGeneric"})
    ET.SubElement(binding, "text").text = title
    ET.SubElement(binding, "text").text = message
    return ET.tostring(toast, encoding="unicode")


def windows_toast(title: str, message: str) -> None:
    if os.name != "nt":
        return
    import winreg
    app_id = "LineAutoBackup.Desktop"
    # User-level application identity, no elevation or scheduled task.
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{app_id}") as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "LINE 檔案自動備份")
    payload = base64.b64encode(toast_payload(title, message).encode("utf-8")).decode("ascii")
    script = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime] > $null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__PAYLOAD__')))
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('LineAutoBackup.Desktop').Show($toast)
""".replace("__PAYLOAD__", payload)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    powershell = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                              "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    result = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                            capture_output=True, timeout=12, creationflags=0x08000000)
    if result.returncode:
        raise RuntimeError("Windows 通知未送出；完整備份內容仍可在程式紀錄與提示視窗查看。")
