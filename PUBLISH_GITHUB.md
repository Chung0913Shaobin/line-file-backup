# 上傳到自己的 GitHub

## 1. 建立空的 repository

在 GitHub 建立 `line-file-backup`。整理階段可先設為 Private。建立時先將 README、.gitignore 與 License 初始化選項留空，這份資料夾已有 README 與 .gitignore。[建立 repository](https://github.com/new)

## 2. 推送資料夾裡的檔案

解壓 ZIP，在同時看得到 `main.py` 和 `README.md` 的資料夾開啟 PowerShell。安裝 Git 後執行以下指令。

```powershell
git init -b main
git add -- .gitattributes .gitignore README.md PUBLISH_GITHUB.md THIRD_PARTY_LICENSES.md START_DEMO_WINDOWS.cmd main.py linebackup tests
git diff --cached --name-only
```

確認上面列出的檔案後，把 `YOUR_USERNAME` 換成你的 GitHub 帳號，再執行以下指令。

```powershell
git commit -m "Publish v2.1.0 offline preview"
git remote add origin "https://github.com/YOUR_USERNAME/line-file-backup.git"
git push -u origin main
```

確認 repository 與作者資訊後，可在設定中改為 Public。如果要授權他人修改或再散布你自己的程式，可以在公開時選定適用的授權，並將 `LICENSE` 放在專案根目錄。[GitHub 授權說明](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository)

## 3. 發布可下載的示範 ZIP

推上去後，在 repository 的 **Releases** 選 **Draft a new release**，建立 `v2.1.0-preview.1` 標籤並選取 `main`。將這份乾淨 ZIP 上傳為附件，在說明註明「解壓後雙擊 START_DEMO_WINDOWS.cmd」與 Python 需求，再勾選 **This is a pre-release** 後發布。[GitHub Release 說明](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository)
