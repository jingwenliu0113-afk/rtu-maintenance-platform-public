# M2 實拍說明：30 張手機實拍＋6 張負例換實拍

對應 docs/02 第 6.1、6.3 節。拍完用 `label_app.py` 標螢幕範圍，再用 `label_sheet.py` 逐張核對。

## 拍之前（每次都要）

1. **關掉相機的位置標記**（docs/02 第 4.1 節）：iPhone 是「設定 → 隱私權 → 定位服務 → 相機 → 永不」；Android 是相機設定裡的「位置標籤」關掉。
2. **存成 JPEG**：iPhone 是「設定 → 相機 → 格式 →『最相容』」（HEIC 瀏覽器和 OCR 都讀不了）；Android 預設就是 JPEG。
3. 解析度用 12MP 左右就好（單張不要超過 10 MB；照片會進 Git）。用 1x 鏡頭，不要開閃光燈、濾鏡、人像模式。
4. 電腦關掉螢幕保護程式和夜間模式，避免拍到一半螢幕變暗或變色。

## 全螢幕顯示拍攝目標

```bat
python -m app.modules.evidence_ocr.label_app
```

瀏覽器打開 http://127.0.0.1:8766 →「全螢幕顯示拍攝目標」→ 點畫面或按 **F** 進入全螢幕，**←／→** 換張，**Esc** 離開。
全螢幕時左上角的編號會藏起來，拍進照片的只有拍攝目標。

## 30 張手機實拍怎麼拍

- 手機**橫拿**，點一下面板對焦，**面板的 4 個角都要拍進去**（標註時要點這 4 個角）。
- 「斜」是手機對螢幕的角度，不是把手機轉歪；字要看得清楚。拍糊了、反光蓋到字就重拍，**不要存看不清楚的**。
- 反光：開一盞檯燈或背對窗戶，讓螢幕上有一塊亮光，但不要蓋住字。
- **021～030 是 holdout**：要跟 001～020 分開，**換一天或換時段、換房間（燈光不同），可以的話換一台手機或螢幕**（docs/02 第 6.2 節）。
- 最後一欄「建議勾」是標註頁的品質問題，照實際照片判斷，不一定要照表。

| 編號 | split | 版面 | 角度 | 距離 | 光線 | 建議勾 | 檔名 |
|---|---|---|---|---|---|---|---|
| 001 | development | A1 | 正面 | 近（面板佔畫面約 80%） | 一般室內燈 | （不用勾） | `m2_phone_001.jpg` |
| 002 | development | A2 | 左斜約 20° | 中（約 50%） | 關大燈，只剩螢幕光 | skew | `m2_phone_002.jpg` |
| 003 | development | A0 | 右斜約 20° | 遠（約 30%） | 螢幕亮度調到約 30% | skew | `m2_phone_003.jpg` |
| 004 | development | A1 | 由下往上約 15° | 近（面板佔畫面約 80%） | 檯燈或窗光造成反光（不要蓋到字） | skew、glare | `m2_phone_004.jpg` |
| 005 | development | A2 | 由上往下約 15° | 中（約 50%） | 一般室內燈 | skew | `m2_phone_005.jpg` |
| 006 | development | A0 | 正面 | 遠（約 30%） | 關大燈，只剩螢幕光 | （不用勾） | `m2_phone_006.jpg` |
| 007 | development | A1 | 左斜約 20° | 近（面板佔畫面約 80%） | 螢幕亮度調到約 30% | skew | `m2_phone_007.jpg` |
| 008 | development | A2 | 右斜約 20° | 中（約 50%） | 檯燈或窗光造成反光（不要蓋到字） | skew、glare | `m2_phone_008.jpg` |
| 009 | development | A0 | 由下往上約 15° | 遠（約 30%） | 一般室內燈 | skew | `m2_phone_009.jpg` |
| 010 | development | A1 | 由上往下約 15° | 近（面板佔畫面約 80%） | 關大燈，只剩螢幕光 | skew | `m2_phone_010.jpg` |
| 011 | development | A2 | 正面 | 中（約 50%） | 螢幕亮度調到約 30% | （不用勾） | `m2_phone_011.jpg` |
| 012 | development | A0 | 左斜約 20° | 遠（約 30%） | 檯燈或窗光造成反光（不要蓋到字） | skew、glare | `m2_phone_012.jpg` |
| 013 | development | A1 | 右斜約 20° | 近（面板佔畫面約 80%） | 一般室內燈 | skew | `m2_phone_013.jpg` |
| 014 | development | A2 | 由下往上約 15° | 中（約 50%） | 關大燈，只剩螢幕光 | skew | `m2_phone_014.jpg` |
| 015 | development | A0 | 由上往下約 15° | 遠（約 30%） | 螢幕亮度調到約 30% | skew | `m2_phone_015.jpg` |
| 016 | validation | A1 | 正面 | 近（面板佔畫面約 80%） | 檯燈或窗光造成反光（不要蓋到字） | glare | `m2_phone_016.jpg` |
| 017 | validation | A2 | 左斜約 20° | 中（約 50%） | 一般室內燈 | skew | `m2_phone_017.jpg` |
| 018 | validation | A0 | 右斜約 20° | 遠（約 30%） | 關大燈，只剩螢幕光 | skew | `m2_phone_018.jpg` |
| 019 | validation | A1 | 由下往上約 15° | 近（面板佔畫面約 80%） | 螢幕亮度調到約 30% | skew | `m2_phone_019.jpg` |
| 020 | validation | A2 | 由上往下約 15° | 中（約 50%） | 檯燈或窗光造成反光（不要蓋到字） | skew、glare | `m2_phone_020.jpg` |
| 021 | holdout | B4 | 正面 | 遠（約 30%） | 一般室內燈 | （不用勾） | `m2_phone_021.jpg` |
| 022 | holdout | B3 | 左斜約 20° | 近（面板佔畫面約 80%） | 關大燈，只剩螢幕光 | skew | `m2_phone_022.jpg` |
| 023 | holdout | B4 | 右斜約 20° | 中（約 50%） | 螢幕亮度調到約 30% | skew | `m2_phone_023.jpg` |
| 024 | holdout | B3 | 由下往上約 15° | 遠（約 30%） | 檯燈或窗光造成反光（不要蓋到字） | skew、glare | `m2_phone_024.jpg` |
| 025 | holdout | B4 | 由上往下約 15° | 近（面板佔畫面約 80%） | 一般室內燈 | skew | `m2_phone_025.jpg` |
| 026 | holdout | B3 | 正面 | 中（約 50%） | 關大燈，只剩螢幕光 | （不用勾） | `m2_phone_026.jpg` |
| 027 | holdout | B4 | 左斜約 20° | 遠（約 30%） | 螢幕亮度調到約 30% | skew | `m2_phone_027.jpg` |
| 028 | holdout | B3 | 右斜約 20° | 近（面板佔畫面約 80%） | 檯燈或窗光造成反光（不要蓋到字） | skew、glare | `m2_phone_028.jpg` |
| 029 | holdout | B4 | 由下往上約 15° | 中（約 50%） | 一般室內燈 | skew | `m2_phone_029.jpg` |
| 030 | holdout | B3 | 由上往下約 15° | 遠（約 30%） | 關大燈，只剩螢幕光 | skew | `m2_phone_030.jpg` |

照片放到 `data_factory/releases/draft-v001/m2/images/phone/`（資料夾要自己建），**檔名全小寫、編號跟拍攝目標一樣**。

改名前先讓檔案總管顯示副檔名（「檢視 → 顯示 → 副檔名」打勾），只改前面的名字、保留原本的 `.jpg` 或 `.jpeg`。
否則很容易改成 `m2_phone_001.jpg.jpeg`，標註網頁會找不到照片。

## 6 張重複負例換實拍

`draft-v001` 的這 6 張跟別張一模一樣（正式放行檢查會擋）：010、015、020、025、030 都跟 005（非設備畫面）一樣，019 跟 004（空白螢幕）一樣。

| 編號 | split | 種類 | 怎麼拍 | 檔名 |
|---|---|---|---|---|
| 010 | development | 非設備畫面 | 例如門牌或指示牌 | `m2_negative_010.jpg` |
| 015 | development | 非設備畫面 | 例如白板（不要有個人資料） | `m2_negative_015.jpg` |
| 020 | validation | 非設備畫面 | 例如桌面、鍵盤、文具 | `m2_negative_020.jpg` |
| 025 | holdout | 非設備畫面 | 例如走廊、樓梯（跟 holdout 手機實拍同一個時段，換地點） | `m2_negative_025.jpg` |
| 030 | holdout | 非設備畫面 | 例如海報、窗外（同上） | `m2_negative_030.jpg` |
| 019 | validation | 空白螢幕 | 全螢幕顯示 M2-NEG-019（全螢幕頁的最後一張，黑色面板），拍法同手機實拍：4 個角都要拍進去 | `m2_negative_019.jpg` |

- 非設備畫面：每張拍不同的東西；**不要拍到人臉、車牌、螢幕上的個人資料**（docs/02 第 10 節）。
- 照片放到 `images/negative/`，**一定要用 .jpg**（原本的合成圖是 .png，副檔名不同工具才分得出來是實拍）。
- 標註頁會自動改這幾個欄位，不用手動改 labels.jsonl：
  `file_path`（改成 .jpg）、`file_status`（ready）、`synthetic`（false）、`origin`（手機實拍負例）、
  `capture_batch`（holdout 的是 holdout，其他是 development）、`ground_truth.screen_region`（空白螢幕存 4 個角；非設備畫面存 null）。
  `quality_status`、`quality_issues`、`negative_kind`、`split`、`source_scene_id` 都不變。
- 標完後刪掉舊的 PNG（Git 會留紀錄，要的話找得回來）：

  ```bat
  git rm data_factory/releases/draft-v001/m2/images/negative/m2_negative_010.png
  ```

  015、019、020、025、030 也一樣。

## 標完之後

1. `python -m app.modules.evidence_ocr.label_sheet export` → 用 Excel 打開 `data_factory/releases/draft-v001/m2/review/` 裡的 3 個 Excel 檔（核對表會跟著提交，換電腦也能接著核對），逐張核對。
2. 核對完：在「核對者」填名字，「已確認」選 V，按 Ctrl+S 存檔。
3. `python -m app.modules.evidence_ocr.label_sheet import data_factory\releases\draft-v001\m2\review\影像標註_development.xlsx ...`
4. `python -m data_factory.validators.validate_release --release draft-v001 --mode draft` 看還剩什麼。

## 在 iPad 上核對 60 張乾淨圖

1. `python -m app.modules.evidence_ocr.label_sheet ipad` → 產生 `review/影像標註_乾淨圖_iPad.xlsx`（圖直接嵌在表格裡，約 100 KB）。
2. 把這個檔案放到 Google 雲端硬碟，iPad 用 Excel App（9.7 吋 iPad 用免費微軟帳號就能改）或 Google 試算表打開。
3. 看圖核對，「核對者」填名字、「已確認」選 V，存檔。
4. 回到電腦，把檔案下載放回 `review/`（同一個檔名），然後
   `python -m app.modules.evidence_ocr.label_sheet import data_factory\releases\draft-v001\m2\review\影像標註_乾淨圖_iPad.xlsx`

沒改過的列轉回時會略過，所以 iPad 版和 development／validation／holdout 核對表可以各自轉回，不會互相把已確認的退回 pending。
