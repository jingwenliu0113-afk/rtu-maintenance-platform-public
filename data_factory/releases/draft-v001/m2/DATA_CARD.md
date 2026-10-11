# M2 設備畫面影像｜資料卡（draft-v001）

對應：docs/02 第 6 節（資料集與標註）、第 11 節（必交物：data card、來源／授權、防資料洩漏說明）。
標註檔：`labels.jsonl`（一張一行）；圖片：`images/`；拍攝目標：`capture_targets/`；人工核對表：`review/`。

## 一句話

**120 個獨立來源，另產生 0 張變化圖。** 全部是本專題自製：產生器畫的 RTU 控制面板畫面，加上把畫面顯示在螢幕上用手機實拍。
資料以自製合成和有限的手機實拍為主，**不能代表其他廠牌、字型、面板或現場光線**；用它算出的分數只代表本專題的測試條件。

## 1. 組成

| 種類（`kind`） | 張數 | 怎麼來的 | 格式 |
|---|---:|---|---|
| `clean_generated` 乾淨畫面 | 60 | `data_factory/generators/generate_m2.py` 直接畫出 | PNG |
| `phone_recapture` 手機實拍畫面 | 30 | 把產生器做的 30 張拍攝目標（`capture_targets/`）全螢幕顯示在電腦螢幕上，用手機實拍 | JPEG |
| `negative` 負例 | 30 | 應重拍（模糊、反光、過曝、裁切、傾斜）或無關（空白、非設備畫面）；合成 12、手機實拍 18 | PNG／JPEG |
| 合計 | 120 | 合成 72、實拍 48 | PNG 72、JPEG 48 |

- 每張照片都是獨立來源（`source_scene_id` 不重複），沒有用程式另外做模糊、旋轉、反光的變化圖（`augmentation` 全部是空的）。
- 以後如果要加變化圖：要跟來源留在同一個切分，不算新樣本（`data_factory/README.md`）。
- 畫面上有：機型標題、設備編號、警報列（`ALARM Exx` 或沒有警報）、三個讀值（SAT、RAT 溫度 °C，OAD 外氣風門開度 %）、狀態列。
  有畫面的 90 張每張都標了 3 個讀值。字型是 5×7 點陣字（0 寫成 Ø）。

## 2. 來源與授權

| 項目 | 說明 |
|---|---|
| 合成畫面、合成負例 | 專題自己寫的產生器畫的，沒有第三方圖片、商標或版權內容 |
| 手機實拍 | 專題成員自己拍：拍的是自己電腦螢幕上的合成畫面；負例是自行拍攝的物品或場景。提交前依 `app/modules/evidence_ocr/IMAGE_RULES.md` 的檢查清單逐張確認沒有人臉、車牌、個資和第三方版權內容 |
| 位置資料 | 拍攝前關掉相機的定位（`CAPTURE.md`），照片不含 GPS 位置 |
| 授權 | 本專題自製，供本專題教學與評估使用 |

每一筆的 `origin` 欄寫了它是哪一種來源，`synthetic` 標是不是合成的。

## 3. 標註

每筆標註（docs/02 第 6.3 節）：

| 欄位 | 內容 |
|---|---|
| `image_id`、`source_scene_id`、`split` | 編號、來源、切分 |
| `origin`、`synthetic`、`augmentation` | 來源與授權說明、是否合成、增強參數（全部沒有） |
| `quality_status`、`quality_issues` | `readable`／`needs_recapture`／`unrelated`；`blur`、`glare`、`overexposed`、`skew`、`cropped`、`blank` 等 |
| `ground_truth.screen_region` | 螢幕四個角（找不到時明確標示） |
| `ground_truth.normalized_text`、`text_regions` | 完整可見文字與每一區的位置 |
| `ground_truth.alarm_code` | 警報碼；沒有警報時是 `null` |
| `ground_truth.readings` | 每個讀值的名稱、數值、單位、bbox |
| `manual_review` | 誰在什麼時候核對、結果 |

**怎麼標、怎麼核對**：

- 合成畫面的答案由產生器直接寫出（畫什麼就標什麼）。
- 手機實拍用 `app/modules/evidence_ocr/label_app.py` 點出螢幕四個角，系統把拍攝目標的文字和框映射到照片上，再人工逐張調整。
- owner 用 `label_sheet.py` 匯出的核對表（`review/`）**逐張核對全部 120 張**，120 筆都是 `approved`（2026-10-04～10-09）；有疑義的由組長決定。

## 4. 切分與防止資料洩漏（docs/02 第 6.2 節）

| 切分 | 乾淨 | 手機 | 負例 | 合計 | 畫面版面與配色 | 警報碼組 | 手機拍攝批次 |
|---|---:|---:|---:|---:|---|---|---|
| development | 40 | 15 | 15 | 70 | A 版面（A0～A2） | 無、E07、E12、E23 | development |
| validation | 10 | 5 | 5 | 20 | A 版面（A0～A2） | 無、E07、E12、E23 | development |
| holdout | 10 | 10 | 10 | 30 | **B 版面（B3、B4）** | **無、E05、E18、E31** | **holdout（另一批）** |

- 切分在產生資料時就固定（`generate_m2.py` 的 `_split_for`、`_template_for`），寫在每筆的 `split`，之後沒有改過。
- holdout 用開發和驗證都沒出現過的版面、配色、警報碼，手機照片是另一個拍攝批次：測的是方法遇到沒見過的畫面還能不能用。
- development 用來設計方法和定品質門檻；validation 只用來選信心門檻；holdout 只給組長正式評分（契約第 9 節）。
- 讀資料的程式先用文字挑出指定切分的那幾行才解析，不會把其他切分讀進來。
- holdout 的使用揭露（owner 在資料準備期核對過 holdout 的照片和標註）寫在 `app/modules/evidence_ocr/REPORT.md` 第 1 節。

development＋validation 的負例（20 張）：應重拍 16、無關 4；問題種類 blur 4、blank 4、overexposed 2、cropped 2、skew 2、glare 2。

## 5. 限制

- **字型和版面是自己做的**：只有一種點陣字型、兩種版面；辨識方法裡的點陣模板也是抄這個字型，換廠牌一定要重新驗證。
- **手機實拍是拍電腦螢幕**，不是拍真的設備面板：沒有真實現場的油汙、刮痕、外殼反光、強光直射。
- 張數少：每個切分的負例只有 5～15 張，品質門檻的代表性有限（REPORT.md 第 8 節）。
- 讀值只有 SAT、RAT、OAD 三種，警報碼只有 E 加兩位數字的格式。

## 6. 怎麼重建

```
python -m data_factory.generators.generate_m2 --output runtime\m2_regenerated
```

合成圖片、拍攝目標和標註骨架由產生器重建，**輸出到別的資料夾比對，不要直接蓋掉這個資料夾**：
手機實拍的照片和人工核對過的標註（`manual_review`、實拍的螢幕範圍和文字框）只存在這裡，不能重新產生。
