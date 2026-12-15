# LINE 檔案自動備份

這是 **v2.1.0 的離線預覽版**。專題目標是在 LINE 附件失效前保留一份可取用的文件副本。預覽版用內建的範例聊天室與合成檔案，示範選取來源、依日期與聊天室歸檔，以及查看備份紀錄。

## 在 Windows 試用

1. 安裝包含 Tcl/Tk 的 Python 3.10 以上版本，建議 Python 3.12。
2. 解壓下載的 ZIP，進入 `line-file-backup` 資料夾，雙擊 `START_DEMO_WINDOWS.cmd`。
3. 選擇備份位置與範例聊天室，按開始備份。短暫等待範例檔案出現，再開啟備份資料夾或查看程式紀錄。

也可以在專案資料夾的 PowerShell 執行以下指令。

```powershell
py -3.12 main.py --demo
```

預設輸出位置是 Windows「文件」下的 `LINE備份_示範`，可在畫面上更改。程式會建立一份範例文字檔。預覽模式只跑本機示範流程，Python 隨附的 tkinter 即可啟動。

## 版本範圍

這一版的啟動入口使用範例資料。真實 LINE 帳號登入與附件下載屬於後續發布範圍，需完成第三方元件散布確認與 Windows 實機驗收。相依元件背景見 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)。

## 開發與測試

- `main.py` 是預覽版入口。
- `linebackup/` 包含操作介面、備份核心、資料儲存及原專題的相關模組。
- `tests/` 包含可在這份預覽原始碼上執行的離線測試。

```powershell
py -3.12 main.py --self-test
```

測試使用本機檔案與模擬資料，涵蓋備份寫入、分類、去重、同名檔案及部分介面相容性。若要發布此專案，請看 [PUBLISH_GITHUB.md](PUBLISH_GITHUB.md)。

作者　鍾紹彬
