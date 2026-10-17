# M2 第二次獨立驗收資料（acceptance-v002）

> 組長 2026-10-16 定案方案：`app/modules/evidence_ocr/ACCEPTANCE_V002.md`。
> 這個資料夾**不併入** draft-v001 的 development／validation／holdout；原 2026-10-13 holdout 的正式結果另外保留。
> 照片到齊、標註核對完、封存（`SEALED.json`）之前，**任何人都不要拿這裡的照片跑辨識或調設定**。
> 照片已在 2026-10-17 先拍好，早於方法固定；組長同意保留並如實揭露（ACCEPTANCE_V002.md 第 8 節）。

## 內容與來源

| 類別 | 張數 | 檔案 | 來源 |
|---|---:|---|---|
| 乾淨可讀圖 | 10 | `images/clean/m2acc_clean_01～10.png` | `data_factory/generators/generate_m2_acceptance.py` 用新種子畫的新畫面（AI 助手產生，閔暄核對） |
| 可讀手機照 | 10 | `images/phone/m2acc_phone_11～20.jpeg`（**還沒拍**） | 閔暄用手機拍 `capture_targets/m2acc_target_11～20.png` |
| 不可讀／無關照片 | 10 | `images/negative/m2acc_negative_21～30.jpeg`（**還沒拍**） | 閔暄實拍（見下面清單） |

- 20 個可讀畫面內容各不相同，16 個有警報碼（至少要 15 個）；警報碼都是新代碼（E09、E14、E16、E21、E27、E33、E36、E39 裡的），
  外氣風門開度避開 draft-v001 用過的 5／22／35／48，整張內容一定不跟既有照片一樣。設備代碼、單一讀值可以重複。
- `source_scene_id`：同一個畫面拍出來的照片（可讀照和拍壞的負例）用同一個來源，例如 21、22 號負例拍的是 11、12 號目標，
  跟 11、12 號手機照同一個來源；不能當成不同設備的獨立證據。
- 不要拿既有照片做模糊、旋轉後充當新照片；不要先跑 OCR 挑容易成功的照片。
- **這個資料夾不重畫**：拍攝目標、乾淨圖、標註骨架都用提交的檔案（或組長從提交的檔案打包的 ZIP，內容一樣、附 SHA-256 清單）。
  不要用任何產生器寫進這裡，以免蓋掉照片、人工標註、`METHOD_LOCK.json`、`SEALED.json`。
- 要確認產生器能重現，只能輸出到新的空資料夾（每次換一個新名稱；已有資料、或在 `data_factory/releases/acceptance-v002` 裡面都會拒絕、什麼都不寫）：
  ```
  python -m data_factory.generators.generate_m2_acceptance --out /tmp/m2acc_redraw_1
  diff -r /tmp/m2acc_redraw_1/images/clean data_factory/releases/acceptance-v002/m2/images/clean
  diff -r /tmp/m2acc_redraw_1/capture_targets data_factory/releases/acceptance-v002/m2/capture_targets
  ```
  圖片要完全一樣；labels.jsonl 標註後本來就會不同（骨架的 SHA-256 記在測試裡）。測試 `tests/data_factory/test_m2_acceptance_targets.py` 也會自動比對。

## 拍照前（照 `app/modules/evidence_ocr/CAPTURE.md` 的「拍之前」）

關掉相機的位置標記、存成 JPEG（iPhone「最相容」）、12MP 左右、1x 鏡頭、不開閃光燈；電腦關螢幕保護和夜間模式。
**換一天或換房間拍**（跟 draft-v001 的拍攝批次分開）。全螢幕顯示拍攝目標（用提交的 `capture_targets/`，或組長給的 ZIP 裡同名的檔，先照 ZIP 裡的說明核對 SHA-256）：

```
python -m app.modules.evidence_ocr.label_app --labels data_factory/releases/acceptance-v002/m2/labels.jsonl
```

打開 http://127.0.0.1:8766 →「全螢幕顯示拍攝目標」。

## 10 張可讀手機照

人眼要讀得清楚；拍糊了、反光蓋到字就重拍這一張（拍壞的不要當成負例用）。面板 4 個角都要拍進去。

| 編號 | 要顯示的拍攝目標 | 角度 | 遠近 | 光線 | 存成 |
|---|---|---|---|---|---|
| 11 | `capture_targets/m2acc_target_11.png` | 正面 | 近（面板佔畫面約 80%） | 一般室內燈 | `images/phone/m2acc_phone_11.jpeg` |
| 12 | `capture_targets/m2acc_target_12.png` | 左斜約 20° | 中（約 50%） | 關大燈，只剩螢幕光 | `images/phone/m2acc_phone_12.jpeg` |
| 13 | `capture_targets/m2acc_target_13.png` | 右斜約 20° | 遠（約 30%） | 螢幕亮度調到約 30% | `images/phone/m2acc_phone_13.jpeg` |
| 14 | `capture_targets/m2acc_target_14.png` | 由下往上約 15° | 近（面板佔畫面約 80%） | 檯燈或窗光造成反光（不要蓋到字） | `images/phone/m2acc_phone_14.jpeg` |
| 15 | `capture_targets/m2acc_target_15.png` | 由上往下約 15° | 中（約 50%） | 一般室內燈 | `images/phone/m2acc_phone_15.jpeg` |
| 16 | `capture_targets/m2acc_target_16.png` | 正面 | 遠（約 30%） | 關大燈，只剩螢幕光 | `images/phone/m2acc_phone_16.jpeg` |
| 17 | `capture_targets/m2acc_target_17.png` | 左斜約 20° | 近（面板佔畫面約 80%） | 螢幕亮度調到約 30% | `images/phone/m2acc_phone_17.jpeg` |
| 18 | `capture_targets/m2acc_target_18.png` | 右斜約 20° | 中（約 50%） | 檯燈或窗光造成反光（不要蓋到字） | `images/phone/m2acc_phone_18.jpeg` |
| 19 | `capture_targets/m2acc_target_19.png` | 由下往上約 15° | 遠（約 30%） | 一般室內燈 | `images/phone/m2acc_phone_19.jpeg` |
| 20 | `capture_targets/m2acc_target_20.png` | 由上往下約 15° | 近（面板佔畫面約 80%） | 關大燈，只剩螢幕光 | `images/phone/m2acc_phone_20.jpeg` |

## 10 張不可讀／無關照片

人也讀不出關鍵文字才算；讀得出來就不是這一類。

| 編號 | 種類 | 怎麼拍 | 存成 |
|---|---|---|---|
| 21 | 嚴重模糊 | 顯示目標 11，拍的時候手晃或沒對焦，拍到人也讀不出字 | `images/negative/m2acc_negative_21.jpeg` |
| 22 | 嚴重模糊 | 顯示目標 12，對焦在背景（螢幕整個糊掉），人也讀不出字 | `images/negative/m2acc_negative_22.jpeg` |
| 23 | 過曝 | 顯示目標 13，螢幕亮度調到最高、正對強光或曝光補償拉到最亮，字被洗白讀不出來 | `images/negative/m2acc_negative_23.jpeg` |
| 24 | 截斷 | 顯示目標 14，構圖只拍到螢幕的一角（大半在照片外），讀不到完整內容；標註時勾「沒有完整四角」，不用點角 | `images/negative/m2acc_negative_24.jpeg` |
| 25 | 反光蓋字 | 顯示目標 15，用檯燈或窗光在螢幕上造成大片反光，蓋住警報碼和讀值 | `images/negative/m2acc_negative_25.jpeg` |
| 26 | 空白螢幕 | 螢幕關掉（黑畫面），拍整個面板 | `images/negative/m2acc_negative_26.jpeg` |
| 27 | 空白螢幕 | 全螢幕顯示 capture_targets/m2acc_blank_27.png（空白畫面），拍整個面板 | `images/negative/m2acc_negative_27.jpeg` |
| 28 | 與設備無關 | 跟設備無關：辦公室門牌或公告 | `images/negative/m2acc_negative_28.jpeg` |
| 29 | 與設備無關 | 跟設備無關：桌上的物品（鍵盤、水杯等） | `images/negative/m2acc_negative_29.jpeg` |
| 30 | 與設備無關 | 跟設備無關：白板或牆上的海報 | `images/negative/m2acc_negative_30.jpeg` |

## 標註與核對

1. 照片照「存成」那一欄的檔名放進 `images/phone/`、`images/negative/`。
2. `label_app --labels …`（同上）逐張點螢幕 4 個角、選品質問題（與設備無關的照片不用點角）；負例種類照清單固定，不用選。
   24 號截斷照片只拍到螢幕一角：勾「沒有完整四角」再存（不要把角點在照片外或用猜的）；核對表會顯示「沒有完整四角」，照樣核對確認。
3. 乾淨圖 10 張和照片 20 張都用核對表確認：
   ```
   python -m app.modules.evidence_ocr.label_sheet export --labels data_factory/releases/acceptance-v002/m2/labels.jsonl
   python -m app.modules.evidence_ocr.label_sheet import --labels data_factory/releases/acceptance-v002/m2/labels.jsonl data_factory/releases/acceptance-v002/m2/review/影像標註_acceptance-v002.xlsx
   ```
   人也讀不出來的內容不要硬填答案；有疑問由組長決定。操作說明（例如「改標沒有完整四角」）寫在「備註」，不要寫進「完整文字」。
4. 確認要對應版本：確認後又在標註頁改了四角、品質，或換了照片，這張會退回待核對；要**重新轉出**核對表、填 V 再轉回。
   轉出後才改過的舊核對表（或沒有隱藏「標註版本」欄的舊表）填 V 會被擋；內容沒變的再次存檔、只改備註，保留確認。

## 封存（組長確認後，AI 助手執行）

> **2026-10-17 17:00:19 已封存**（`SEALED.json`），之後照片、標註都不能改；正式批次 `acceptance-v002-run1` 已跑完，
> 結果在 `app/modules/evidence_ocr/reports/acceptance_v002_run1/`。

```
python -m app.modules.evidence_ocr.acceptance seal --by 組長
```

會檢查：30 張都在、組成是 10／10／10、可讀照片至少 15 張有警報碼、每張都核對確認、可讀照片都有螢幕四角、
拍到螢幕的負例有四角（截斷的標了「沒有完整四角」）、沒有重複的圖、方法已經先固定（`METHOD_LOCK.json`）。通過才寫 `SEALED.json`（每個檔案和 labels.jsonl 的 SHA-256），寫過就不能再封存；
之後照片、標註都不能改，正式驗收開始前會再比對一次。
