# M2 第二次獨立驗收（acceptance-v002）：定案方案與執行方式

> 組長 2026-10-16 定案。本文件是方案本身與執行工具的說明，**不代表**照片已拍、驗收已跑，或 Paddle 已改成預設。
> 原 2026-10-13 Tesseract／holdout 首次正式結果（REPORT 第 9 節、`reports/holdout/`）保留，不重跑、不替換；
> 這次另建一批新照片，在同一批上比較兩個引擎。開發實測（`reports/paddle_mac_2026-10-16/`）也分開保留。

## 1. 資料：30 張（`data_factory/releases/acceptance-v002/m2/`，拍攝清單見那裡的 README）

| 類別 | 張數 | 內容與負責人 |
|---|---:|---|
| 乾淨可讀圖 | 10 | AI 助手用新種子、新的文字與版面組合產生（`generate_m2_acceptance.py`），閔暄核對；不重用原圖片 |
| 可讀手機照 | 10 | 閔暄拍新的拍攝目標，換拍攝日期／房間，依 CAPTURE.md 分散角度、遠近和光線；人眼要讀得清楚 |
| 不可讀／無關照片 | 10 | 閔暄實拍；嚴重模糊、過曝、截斷、反光蓋字、空白螢幕各至少一張，另至少兩張與設備無關 |

- 20 個可讀畫面各不相同、16 個有警報碼（至少 15 個）。既有設備代碼、單一讀值可以重複，整張內容組合不照搬。
- 每張照 docs/02 第 6.3 節標註：品質、警報碼、數值及單位、完整文字、螢幕四角。人也讀不出的內容不硬填答案。
- 用 `source_scene_id` 記拍攝目標／場景；同一畫面的連拍與拍壞的負例標同一個來源，不冒充不同設備的獨立證據。
  不拿既有照片做模糊、旋轉後充當新照片；不先跑 OCR 挑容易成功的照片，也不拿新照片調參。
- 拍攝目標、乾淨圖、標註骨架只用提交的檔案（組長另外打包 ZIP 給閔暄，附 SHA-256 清單），不重畫。
  `generate_m2_acceptance.py` 只能輸出到新的空資料夾：已有任何資料（照片、人工標註、固定或封存紀錄）或在 acceptance-v002 裡面就拒絕，原檔不動。

## 2. 拍照前固定方法與環境（`acceptance.py freeze-method`）

- 三種固定方法：baseline 原圖 Tesseract、Tesseract 改良版、Paddle 改良版。預設切換只比後兩者，baseline 留作對照。
- 方法基準：含 #104 已審修正（暖機錯誤保護 f0f1799、閔暄的讀字器並行鎖 105f7e7）的 main。工具／方案 PR 合併後、拍照前，
  在正式 Mac 執行 `freeze-method`，寫進 `METHOD_LOCK.json`（寫過就不能再寫）：
  - 程式：完整 Git SHA（只追溯）、M2 的 .py／門檻 .json 雜湊（不含測試、報告、說明文件）、`release_manifest.py`、版本清單、畫面產生器的 Git 雜湊；有未提交的程式修改就拒絕固定。之後提交 METHOD_LOCK、照片、標註、SEALED 會產生新 commit，但這些程式沒變就不算改方法；其他模組合併新程式不影響
  - 模型與門檻：兩條改良版管線的 model_version、門檻檔（thr-v5、thr-e9b-1）雜湊、Tesseract 版本、Paddle 套件版本、
    找字／認字模型資料夾雜湊（照 release manifest 同一套算法）
  - 環境：Python、硬體型號、cv2、numpy、所有已安裝套件清單雜湊、`requirements-paddle-server.txt` 雜湊
  - 五個方法（含人工框選參考欄）在固定合成暖機圖上的實際版本；Paddle 兩個讀字器 `warm_up()` 要成功
  - 本文件第 4 節的切換條件與契約門檻
- 沿用 thr-v5 及 thr-e9b-1，不重新 calibrate，不用新資料選設定；API／解析、品質檢查、重讀策略照固定版本。
- 正式 Mac 的 Paddle 伺服器環境：Python 3.13、Tesseract 5.5.3（brew pin）、`requirements-paddle-server.txt`（pip check 通過）。
- 執行前關掉明確會干擾量測的工作；不要為了驗收任意停掉展示或盲審服務，要停哪一項先問組長。
- 暖機用固定的合成暖機圖（`acceptance.warm_up_image()`，不在這批資料裡），不能先用正式新照片試讀；冷啟動另記，暖機後才開始正式照片。

## 3. 評分（`acceptance.score`，定義跟 evaluation.py、docs/02 第 9 節一樣）

- 指標：警報碼完全正確率、完整文字 CER、數值＋單位正確率、不可讀照片召回率、不可讀（拒收）精確率、高信心錯誤率、暖機後單張 p95。
- 每項指標的適用標註與分母先固定：拒答、可讀照片誤拒、程式出錯或中斷，都**不從原本的分母刪掉**；
  沒有有效輸出按沒答對算（失敗、中斷的照片沒有判斷品質，所以不算拒收，負例也不算擋下），另列原因與有效輸出張數。
- 不可讀／無關照片照契約的品質指標評分，不憑空補警報碼或文字答案。分母是 0 回 null（無法判定），不當成 0% 錯誤或自動達標。
- 另報：可讀照片誤拒比例、各方法失敗／中斷張數、輸出但錯數、Paddle 退回 Tesseract 的張數。
  Paddle 整段退回 Tesseract 是產品既定行為，結果和完整耗時都算在 Paddle 方法裡。
- 人工框選（用標註的螢幕四角）另列參考欄：不混進全自動成績、不用來判斷切換，也不把人工修正算成模型正確。
- p95 用 nearest-rank，耗時是工具量的整個方法呼叫（含正常重讀、重試、退回 Tesseract）。有照片因中斷沒有耗時，就標「無法完整判定」，
  不靠排除缺失宣稱速度達標。

## 4. 預先固定的 Paddle 切換條件（`acceptance.decide`）

下列五條**全部成立**，才把 Paddle 改成預設，Tesseract 保留作故障備援：

1. 高信心錯誤率 ≤ 5%
2. 不可讀照片召回率 ≥ 90%
3. 不可讀／拒收精確率 ≥ 80%
4. 正式 Mac 暖機後單張 p95 ≤ 5 秒
5. 警報碼正確率、完整文字 CER、數值＋單位正確率三項都不比同批 Tesseract 改良版差（正確率越高越好、CER 越低越好）

任何一條不成立或必要分母無法判定，就維持 Tesseract 預設、Paddle 選用，照實記原因。
比較用精確分數（成功數／分母），不用四捨五入後的比例，表格的小數只是顯示。

契約另外三個絕對門檻（警報碼 ≥ 90%、CER ≤ 12%、數值＋單位 ≥ 85%）照實列達標／未達標（`acceptance.contract_marks`）。
符合切換政策不等於契約七項全達標，報告分開寫。

## 5. 只跑一次與中斷續跑（`acceptance.run`）

- 每個「方法 × 照片」只正式開始一次。正式第一張前先建立批次紀錄、取得單一執行鎖；另一個程序不能同時跑，同一批資料也不能換批次名稱另開。
- 呼叫前寫 started（落盤），完成後馬上存原始輸出、版本、耗時（結果檔不能覆寫）再寫 completed；例外記 failed 和原因。
- 程序中斷後再執行（同一個批次名稱）：已完成的保留；started 沒結束的記 interrupted、按失敗算、不重新辨識；只接著做還沒開始的。
- 接續前再比對資料、標註、程式、設定、模型、環境指紋，不符就停，不能混合不同版本。
- 預檢在任何正式照片 started 之前失敗，可以修好再做；預檢不讀正式照片。
- 需要另外安排新批次的重大異常：先保留這批所有紀錄，由組長另外明確決定並揭露；不能拿新結果挑來替換這批失敗或不好的成績。

## 6. 執行順序

| 步驟 | 誰 | 指令／動作 |
|---|---|---|
| 1. 方案、工具、拍攝目標 PR | AI 助手 | 本 PR；合成測試驗證中斷、互斥、指紋、逐筆保存、失敗分母（`tests/test_acceptance_v002.py`），不試跑正式新照片 |
| 2. 審查、合併、固定方法 | 組長審查、合併 | 正式 Mac、Paddle 伺服器環境：`python -m app.modules.evidence_ocr.acceptance freeze-method --by 組長`，把 `METHOD_LOCK.json` 提交 |
| 3. 拍攝、標註、核對 | 閔暄 | 照 `data_factory/releases/acceptance-v002/m2/README.md` 拍 20 張、核對 10 張乾淨圖；label_app／label_sheet 加 `--labels` |
| 4. 封存 | 組長確認後 AI 助手執行 | `python -m app.modules.evidence_ocr.acceptance seal --by 組長`，把照片、標註和 `SEALED.json` 提交 |
| 5. 正式驗收（只跑一次） | AI 助手 | `python -m app.modules.evidence_ocr.acceptance run --batch acceptance-v002-run1` |
| 6. 報告與預設決定 | AI 助手整理、組長決定 | `python -m app.modules.evidence_ocr.acceptance report --batch acceptance-v002-run1`；REPORT 同時列原首次正式結果與「新批次獨立驗收」 |

批次紀錄（`journal.jsonl`、`results/`、`report.json`、`report.md`）在 `runtime/m2_acceptance/`，只留本機；報告確認後再另外提交彙總。

## 7. 成果與說法

交付：固定方案／方法及環境清單、資料及標註清單、三方法逐張結果、失敗／中斷／備援清單、完整指標表、預設決定與限制。
這是設備面板自製畫面／螢幕重拍的小批次產品驗收，不宣稱已證明真實工業現場或所有字型都適用。
原開發實測、原 holdout 正式結果與這次新驗收分開保留。
