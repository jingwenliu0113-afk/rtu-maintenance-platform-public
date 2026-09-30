"""
中英術語對照（規則版的查詢展開；docs/04 第 6 節）

問題是中文、手冊是英文，PostgreSQL 的英文全文檢索拿中文去查，一段都找不到。
規則版先把問題裡的中文術語換成手冊用的英文說法（一個中文詞可以對到好幾個英文同義詞），再拿英文去查。
這是人工整理的固定清單，每次結果都一樣、查得出為什麼找到這段，不是 AI（契約：規則版不得用 embedding、reranker、LLM）。

整理原則：
- 英文說法取自三份手冊的章節標題和常用詞（ReliaTel、Precedent、LBNL），不是照評估題目湊的；
  鎖定測試（holdout）的題目不能拿來改這張表，否則等於先看過考題。
- 長的詞先比對（「外氣風門」先於「風門」），比對到的部分就不再重複比對。
- 問題裡本來就有的英文和代碼（RTRM、HPC、E-15、J6-10）也會拿去查。
"""

import re

GLOSSARY_VERSION = "glossary-v1"

# (中文說法, 英文說法)。一個中文詞可以對到好幾個英文說法；同一組的中文說法是同義詞
TERMS: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
    # 風門、經濟器、通風
    (("外氣風門", "外氣閘門", "新風風門", "新風閘門"), ("outdoor air damper", "outside air damper", "OA damper")),
    (("回風風門",), ("return air damper", "RA damper")),
    (("排風風門",), ("exhaust damper",)),
    (("風門", "閘門"), ("damper",)),
    (("經濟器", "節能器"), ("economizer",)),
    (("致動器", "執行器", "驅動器馬達"), ("actuator",)),
    (("最小開度", "最小位置"), ("minimum position",)),
    (("外氣", "新風", "室外空氣"), ("outdoor air", "outside air")),
    (("回風",), ("return air",)),
    (("送風溫度", "出風溫度"), ("supply air temperature", "discharge air temperature")),
    (("送風", "出風"), ("supply air", "discharge air")),
    (("混合空氣", "混風"), ("mixed air",)),
    (("需量控制通風", "二氧化碳"), ("demand controlled ventilation", "DCV", "CO2")),
    (("通風",), ("ventilation",)),
    (("排風",), ("exhaust",)),
    (("靜壓",), ("static pressure",)),
    (("風量",), ("airflow",)),
    # 狀態、故障
    (("卡住", "卡死", "不動作", "不會動"), ("stuck",)),  # 不放 not modulating：詞幹化後變成 modul，會跟到處都有的 module 混在一起
    (("故障偵測",), ("fault detection",)),
    (("故障", "異常", "失效"), ("fault", "failure")),
    (("診斷",), ("diagnostic", "diagnostics")),
    (("錯誤碼", "故障碼", "代碼"), ("error code", "protection code")),
    (("警報",), ("alarm", "diagnostic")),
    (("指示燈", "燈號", "閃爍", "閃燈"), ("LED", "blinking", "flashing")),
    (("鎖定", "鎖機"), ("lockout", "locked out")),
    (("復歸", "重置", "重設"), ("reset",)),
    (("跳脫", "跳機"), ("trip",)),
    (("保護",), ("protection",)),
    (("緊急停止", "緊急停機"), ("emergency stop",)),
    (("缺相",), ("phase loss",)),
    (("過熱",), ("overheat", "over heat")),
    (("通訊",), ("communication",)),
    # 冷凍循環
    (("壓縮機",), ("compressor",)),
    (("高壓開關",), ("high pressure cutout", "HPC")),
    (("低壓開關",), ("low pressure cutout", "LPC")),
    (("冷凝器",), ("condenser",)),
    (("蒸發器",), ("evaporator",)),
    (("盤管",), ("coil",)),
    (("冷媒",), ("refrigerant",)),
    (("充填", "填充", "灌冷媒"), ("charge",)),
    (("防凍", "結霜", "結冰"), ("frost", "freeze")),
    (("除霜",), ("defrost",)),
    (("變頻",), ("variable speed", "VFD", "drive")),
    (("熱泵",), ("heat pump",)),
    (("除濕",), ("dehumidification",)),
    (("再熱",), ("reheat",)),
    # 冷凝水
    (("冷凝水", "凝結水"), ("condensate",)),
    (("排水盤", "集水盤", "滴水盤"), ("drain pan", "condensate pan")),
    (("溢流", "滿水", "溢水"), ("overflow",)),
    # 暖氣、燃燒
    (("瓦斯", "燃氣"), ("gas",)),
    (("點火",), ("ignition", "spark")),
    (("燃燒器",), ("burner",)),
    (("火焰",), ("flame",)),
    (("限溫開關", "限溫", "過溫開關"), ("limit", "limit switch")),
    (("暖氣", "加熱", "制熱"), ("heating", "heat")),
    (("冷氣", "製冷", "冷卻"), ("cooling", "cool")),
    (("煙道",), ("flue",)),
    (("熱交換器",), ("heat exchanger",)),
    # 電氣、控制
    (("恆溫器", "溫控器"), ("thermostat",)),
    (("區域感測器", "溫度感測器面板"), ("zone sensor",)),
    (("感測器", "傳感器", "探頭"), ("sensor", "thermistor")),
    (("溫度",), ("temperature",)),
    (("濕度",), ("humidity",)),
    (("電壓",), ("voltage", "Vdc", "VAC")),
    (("電阻",), ("resistance", "ohm")),
    (("電流",), ("current",)),
    (("變壓器",), ("transformer",)),
    (("接觸器",), ("contactor",)),
    (("繼電器",), ("relay",)),
    (("電源", "斷電", "停電"), ("power", "disconnect")),
    (("電容",), ("capacitor",)),
    (("接線", "配線"), ("wiring",)),
    (("端子",), ("terminal",)),
    (("控制板", "主機板", "電路板"), ("module", "board", "RTRM")),
    (("測試模式", "服務測試"), ("test mode", "service test")),
    (("測試", "檢測"), ("test",)),
    (("設定值", "設定點"), ("setpoint",)),
    (("風扇", "送風機", "鼓風機"), ("fan", "indoor fan", "supply fan")),
    (("濾網", "過濾網", "過濾器"), ("filter",)),
    # 保養、安全
    (("保養", "維護"), ("maintenance", "service")),
    (("檢查", "檢修", "巡檢"), ("inspect", "check")),
    (("安全",), ("safety",)),
    (("啟動", "開機"), ("start-up", "start")),
    (("關機", "停機"), ("shutdown", "shut down")),
    # LBNL 資料集
    (("資料集",), ("data set", "dataset")),
    (("模擬",), ("simulated", "simulation")),
    (("實驗",), ("experimental",)),
    (("故障強度",), ("fault intensity",)),
    (("控制邏輯", "控制順序"), ("control sequence",)),
]

# 每個中文詞各自排序：長的先比對（同樣長的照清單順序）
_WORDS_LONGEST_FIRST = sorted(((word, english) for chinese, english in TERMS for word in chinese),
                              key=lambda item: -len(item[0]))
_ASCII_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[-/.][A-Za-z0-9]+)*|\d+(?:[-.]\d+)*[A-Za-z]*")


def expand(query: str) -> list[str]:
    """
    把問題轉成要拿去查的英文說法（去掉重複、保持順序）。
    例：「外氣風門卡住要先檢查什麼」→ ["outdoor air damper", "outside air damper", "OA damper", "stuck", ...]
    """
    remaining = query
    phrases: list[str] = []
    # 長的中文詞先比對；比對到的部分換成空白，短的詞就不會重複比對（「外氣風門」不會再算一次「風門」、「外氣」）
    for word, english in _WORDS_LONGEST_FIRST:
        if word in remaining:
            phrases.extend(english)
            remaining = remaining.replace(word, " ")
    # 問題裡本來就有的英文、代碼
    phrases.extend(token for token in _ASCII_TOKEN.findall(query) if len(token) >= 2 or token.isdigit())
    return list(dict.fromkeys(phrases))
