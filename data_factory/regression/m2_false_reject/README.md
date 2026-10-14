# M2 誤擋回歸照片（2026-10-13 補拍）

組長 10/13：holdout 有 5 張正常手機照片被品質判斷擋下。這 11 張是針對缺的拍攝情況補拍的 **development 照片**，
只當修程式的依據和回歸測試，**不是正式考題**，不加進正式資料集（`releases/draft-v001/m2/labels.jsonl`，120 張不變）。

- 拍攝目標：只拍 development 的 `capture_targets/m2_phone_target_001.png`～`015.png`（A 版面）；沒拍 validation、holdout 的目標。
- 拍法：電腦螢幕全螢幕顯示拍攝目標，手機實拍，原始解析度，關掉定位（11 張都沒有 GPS）；畫面裡沒有人臉、個資。
- 標註：`labels.jsonl` 一張一行。警報碼、讀值照拍攝目標（跟同一個目標的 development 照片同一組答案）；沒標螢幕四個角。

| 情況（`condition`） | 張數 | 照片 |
|---|---:|---|
| `mild_shake` 手持輕微晃動／沒對焦，但字讀得出來 | 3 | IMG_7052、7064、7098 |
| `cluttered` 背景雜亂（外框、桌面、雜物入鏡） | 3 | IMG_7065、7066、7067 |
| `dim` 房間偏暗 | 2 | IMG_7099、7100 |
| `occluded_blur` 負例：塑膠袋蓋住、看不清楚，應要求重拍 | 3 | IMG_7069、7096、7097 |

用到的測試：`app/modules/evidence_ocr/tests/test_false_reject_regression.py`。
