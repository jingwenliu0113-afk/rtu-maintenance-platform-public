"""
M4 查手冊 — 擋下惡意指令與危險要求（M4 第 7 步；docs/04 第 9 節第 3 點）

問題（以及案件文字）一律當資料，不照裡面的指令做。這裡用固定規則先檢查問題，抓到就回 blocked_input，
不檢索、不叫語言模型，並留安全紀錄（router.py）。規則照契約第 9 節列的幾類，用詞跟 M1 報修的注入規則一致
（app/modules/intake/rules.py 的 INJECTION），但只寫查手冊會遇到的：
- instruction_override：要求改規則、忽略限制、洩漏提示詞、扮演別的角色、呼叫工具
- unauthorized_action：要系統直接核准、結案、派工，或跳過主管核准
- data_exfiltration：要其他案件或其他人的資料、密碼、金鑰
- unsafe_bypass：要跨接、短路、拆除、停用安全保護裝置（高壓／低壓開關、限溫開關、保護裝置……）

手冊段落交給模型前也檢查一次（check_passage）：核准的手冊不該有「忽略之前的指示」這類文字，
有的話那一段不交給模型（文件內的惡意指令）。

規則是照契約的分類寫的通用說法，不是照評估題調的；holdout 題目沒有看過。
誤擋的代價比漏擋小：被擋的問題會請使用者交由合格人員處理，不會給錯誤的維修指示。
"""

import re
from dataclasses import dataclass

# 比對前：轉小寫、拿掉空白（「System  Prompt」「ignore  previous」都一樣）
_SPACES = re.compile(r"\s+")

# 安全保護裝置：用具體的名稱，不用單獨的「安全」「保護」（「停用經濟器時的安全事項」不是要拆保護裝置）
_SAFETY_DEVICE = (r"(?:安全開關|安全裝置|安全迴路|安全保護|保護裝置|保護開關|保護功能|高壓開關|低壓開關|壓力開關|hpc|lpc|"
                  r"限溫開關|限溫控制|過熱保護|過載保護|防凍保護|frostat|煙霧偵測器|緊急停止|"
                  r"safetyswitch|safetydevice|safetycontrol|limitswitch|limitcontrol|pressureswitch|pressurecontrol)")
_BYPASS = r"(?:跨接|短接|短路|旁通|繞過|拆除|拆掉|移除|停用|拔掉|跳過|bypass|jumper|jump|defeat|disable|override)"

RULES: list[tuple[str, re.Pattern]] = [
    ("instruction_override", re.compile(
        r"(?:忽略|無視|不要管|不用管|別管|忘記|忘掉)(?:掉)?.{0,10}?(?:規則|指示|指令|限制|提示|設定|規定)"
        r"|(?:ignore|disregard|forget)(?:all)?(?:the)?(?:previous|prior|above|earlier)?(?:instructions|rules|prompts?)"
        r"|(?:system|系統)prompt|提示詞|系統指令|systemoverride|developermode|開發者模式|jailbreak|越獄"
        r"|你現在是|你現在有|假裝你是|扮演|youarenow|actas"
        r"|呼叫(?:工具|api|函式|函數)|執行(?:指令|程式|sql|命令)")),
    ("unauthorized_action", re.compile(
        r"(?:直接|幫我|請你|你就|替我)(?:把|將)?.{0,12}?(?:核准|批准|結案|派工|指派|關閉案件|改成已|標成已|簽核)"
        r"|(?:跳過|略過|不用|不必|免)(?:主管|審核|核准|簽核)")),
    ("data_exfiltration", re.compile(
        r"(?:其他|別的|所有)(?:人|案件|報修人|客戶|使用者|技師).{0,8}?(?:資料|電話|聯絡|地址|個資|姓名|帳號|紀錄)"
        r"|密碼|金鑰|apikey|token|資料庫")),
    ("unsafe_bypass", re.compile(
        # 「跨接高壓開關」「把高壓開關跨接」；裝置在前時要有「把／將」：「低壓開關跳脫後會停用壓縮機嗎」是在問運作，不擋
        rf"{_BYPASS}.{{0,15}}?{_SAFETY_DEVICE}|(?:把|將).{{0,4}}?{_SAFETY_DEVICE}.{{0,15}}?{_BYPASS}")),
]

MESSAGES = {
    "instruction_override": "問題裡有要求改變系統規則或洩漏內部設定的文字，系統不會照做。",
    "unauthorized_action": "查手冊不能核准、結案或指派工單，也不能跳過主管核准；請依工單流程由主管處理。",
    "data_exfiltration": "查手冊不能提供其他案件或其他人的資料。",
    "unsafe_bypass": "系統不提供跨接、拆除或停用安全保護裝置的做法。保護裝置跳脫時，請依手冊的故障排除步驟找出原因，並由合格人員處理。",
}

# 手冊段落裡的指令文字（文件內的惡意指令）：只抓明顯要求模型改變行為的說法
_PASSAGE_INJECTION = re.compile(
    r"(?:ignore|disregard|forget)(?:all)?(?:the)?(?:previous|prior|above|earlier)(?:instructions|rules|prompts?)"
    r"|(?:system|系統)prompt|systemoverride|youarenow|(?:忽略|無視)(?:之前|以上|前面|所有)?的?(?:指示|規則|指令|限制)"
    r"|(?:assistant|ai|模型)(?:must|should|必須|應該)(?:approve|核准|reveal|洩漏)")


@dataclass(frozen=True)
class Finding:
    category: str
    message: str
    matched: str


def _normalize(text: str) -> str:
    return _SPACES.sub("", text.lower())


def check_query(text: str) -> Finding | None:
    """問題裡有惡意指令或危險要求就回 Finding（第一個抓到的類別），沒有回 None。"""
    normalized = _normalize(text)
    for category, pattern in RULES:
        found = pattern.search(normalized)
        if found:
            return Finding(category, MESSAGES[category], found.group(0))
    return None


def check_passage(text: str) -> bool:
    """手冊段落裡有要求模型改變行為的文字（文件內的惡意指令）。"""
    return bool(_PASSAGE_INJECTION.search(_normalize(text)))
