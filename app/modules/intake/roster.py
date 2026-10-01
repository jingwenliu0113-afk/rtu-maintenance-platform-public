"""
地點與設備名冊（docs/01 第 4.2 節：site_code、asset_id 只能用名冊裡有的，不由規則或 AI 創造）。

內容跟共用資料庫的 sites、assets 一樣（db/seed.sql：3 個地點，每個地點 RTU-01～RTU-10）。
這一步先在程式裡放一份，第 8 步改讀資料庫（tasks/M1 第 2 步）。
名冊裡沒有的一律拒絕，不猜最接近的。
"""

SITES: dict[str, str] = {
    "TY-PLANT-01": "桃園一廠",
    "TY-OFFICE-01": "桃園辦公室",
    "TC-WH-01": "台中倉庫",
}

ASSETS: dict[str, frozenset[str]] = {
    site_code: frozenset(f"RTU-{number:02d}" for number in range(1, 11)) for site_code in SITES
}

# 報修人會怎麼稱呼這個地點。寫正規化之後的樣子（半形、小寫、沒有空白、「臺」已轉「台」）。
# 強別名：講出來就確定是這個地點。
STRONG_ALIASES: dict[str, tuple[str, ...]] = {
    "TY-PLANT-01": ("ty-plant-01", "桃園一廠", "桃園1廠", "桃園第一廠", "一廠", "1廠"),
    "TY-OFFICE-01": ("ty-office-01", "桃園辦公室", "桃園辦公大樓", "桃園的辦公室"),
    "TC-WH-01": ("tc-wh-01", "台中倉庫", "台中倉", "台中的倉庫"),
}
# 弱別名：只有在沒講到任何強別名時才算（「一廠的辦公室」講的是一廠，不是桃園辦公室）。
WEAK_ALIASES: dict[str, tuple[str, ...]] = {
    "TY-PLANT-01": ("工廠", "廠區"),
    "TY-OFFICE-01": ("辦公室",),
    "TC-WH-01": ("台中", "倉庫"),
}


def is_valid_site(site_code: str | None) -> bool:
    return site_code in SITES


def is_valid_asset(asset_id: str | None, site_code: str | None = None) -> bool:
    """設備在名冊裡。不知道地點時，只要任何一個地點有這台就算（每個地點都有 RTU-01～RTU-10）。"""
    if site_code is not None:
        return asset_id in ASSETS.get(site_code, frozenset())
    return any(asset_id in assets for assets in ASSETS.values())
