"""
地點與設備名冊（docs/01 第 4.2 節：site_code、asset_id 只能用名冊裡有的，不由規則或 AI 創造）。

內容跟共用資料庫的 sites、assets 一樣（db/seed.sql：3 個地點，每個地點 RTU-01～RTU-10）。
名冊裡沒有的一律拒絕，不猜最接近的。

第 8 步起：
- 「在不在名冊裡」的檢查（修改欄位、送出前）讀共用資料庫：from_database()
- 規則抽取用的別名（「一廠」→ TY-PLANT-01）是 M1 自己的知識，照舊放這裡
- 離線工具（評估、審查表、Gemma 比較）用程式裡這一份 SEED，不用連資料庫
"""

from dataclasses import dataclass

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


@dataclass(frozen=True)
class Roster:
    """一份地點與設備名冊。SEED 是程式裡那份（跟 db/seed.sql 一樣），from_database() 讀共用資料表。"""
    sites: dict[str, str]
    assets: dict[str, frozenset[str]]

    def is_valid_site(self, site_code: str | None) -> bool:
        return site_code in self.sites

    def is_valid_asset(self, asset_id: str | None, site_code: str | None = None) -> bool:
        """設備在名冊裡。不知道地點時，只要任何一個地點有這台就算。"""
        if site_code is not None:
            return asset_id in self.assets.get(site_code, frozenset())
        return any(asset_id in assets for assets in self.assets.values())


SEED = Roster(SITES, ASSETS)


def from_database() -> Roster:
    """讀共用的 sites、assets（tasks/M1 第 8 步：地點、設備改讀共用名冊；不在名冊裡的一律拒絕）。"""
    from app.common import db  # 離線工具（評估、審查頁）不用連資料庫，所以用到才 import

    with db.connect() as conn:
        sites = dict(conn.execute("SELECT site_code, site_name FROM sites").fetchall())
        assets: dict[str, set[str]] = {}
        for site_code, asset_id in conn.execute("SELECT site_code, asset_id FROM assets"):
            assets.setdefault(site_code, set()).add(asset_id)
    return Roster(sites, {code: frozenset(ids) for code, ids in assets.items()})
