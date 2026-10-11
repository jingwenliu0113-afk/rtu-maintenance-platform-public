# M2 設備畫面與警報碼 OCR

契約：`docs/02_設備畫面與警報碼OCR.md`

## 文件

| 文件 | 內容 |
|---|---|
| [IMAGE_RULES.md](IMAGE_RULES.md) | 圖片安全與授權規則：收什麼圖、誰能看、怎麼存、EXIF、資料集來源與授權、提交前的檢查清單 |
| [CAPTURE.md](CAPTURE.md) | 資料集的拍攝說明：手機實拍、負例替換、iPad 核對流程 |

## 第 5 步：改良版（docs/02 第 7.2 節）

OCR 端點（`POST /api/v1/evidence/{evidence_id}/ocr`）現在用改良版；baseline 保留給評估比較。

| 檔案 | 做什麼 |
|---|---|
| `screen.py` | 找螢幕：多層門檻＋Canny 邊緣找四邊形，挑「裡面最像一排排字」的；透視轉換、框映回原圖 |
| `quality.py` | 品質檢查：空白、模糊、過曝、反光、傾斜、裁切、字太小、非設備畫面；不合格給重拍建議 |
| `preprocess.py` | 轉正、字高統一 40 像素、選灰階通道、必要時去雜訊、拉開對比 |
| `improved.py` | 串起整個流程，套信心門檻；讀不懂的代碼不猜，alarm_code 給 null 並標 needs_review |
| `improved_thresholds.json` | 信心門檻（`calibrate.py` 只用驗證組選出來的，要一起提交） |
| `calibrate.py` | 用驗證組選信心門檻 |
| `evaluation.py` | baseline、改良版、改良版（未套門檻）跑同一批照片，算契約第 9 節的指標 |

指令（Windows 命令提示字元，在專案根目錄、已啟用 `.venv`）：

```
python -m app.modules.evidence_ocr.improved data_factory\releases\draft-v001\m2\images\clean\m2_clean_001.png
python -m app.modules.evidence_ocr.calibrate
python -m app.modules.evidence_ocr.evaluation --split development
python -m app.modules.evidence_ocr.evaluation --split validation
```

- holdout 只在最後由組長正式評分時跑（`--split holdout --final-holdout`），跑過就不能再調任何規則或門檻。
- 評估報告：逐張輸出存在 `runtime\m2_evaluation\`（只留自己電腦）；加 `--publish` 另存要提交的版本到 `reports\<split>\`。
- 第 5 步評估報告：[REPORT.md](REPORT.md)
- 已知限制：面板的點陣字型把 0 寫成 Ø，Tesseract 常讀成 8，讀錯的信心跟讀對的差不多，所以讀值門檻很高、大多不輸出。

安裝、啟動、測試與限制的完整說明，第 8 步再補齊。
