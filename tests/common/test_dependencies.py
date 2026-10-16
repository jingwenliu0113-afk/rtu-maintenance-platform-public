"""
套件版本鎖定｜測試（docs/06 第 10 節：release manifest 要有 Python lockfile；組員、GitHub 自動檢查、正式 Mac 裝到一樣的版本）

- requirements.txt 列「要裝什麼」；constraints.txt 寫死每個套件的版本
- requirements.txt 裡有 -c constraints.txt，所以大家還是只要打 pip install -r requirements.txt
- constraints.txt 每一行都是「名稱==版本」；requirements.txt 的每個套件都寫死了
- 這台電腦裝的版本要跟 constraints.txt 一樣（不一樣就重新執行 pip install -r requirements.txt）
- M2 Paddle 伺服器環境（裝了 paddlex）照 requirements-paddle-server.txt：跟 constraints.txt 只差 numpy、PyYAML 兩個（組長 10/16）

不需要資料庫。
    pytest tests/common/test_dependencies.py -q
"""

import re
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[2]


def lines(name):
    """檔案裡有內容的行（去掉註解和空白）。"""
    text = (ROOT / name).read_text(encoding="utf-8")
    return [line.split("#")[0].strip() for line in text.splitlines() if line.split("#")[0].strip()]


def pinned(name="constraints.txt"):
    return {canonicalize_name(line.split("==")[0]): line.split("==")[1] for line in lines(name)
            if not line.startswith("-")}


PADDLE_LOCK = "requirements-paddle-server.txt"


def in_paddle_env():
    """這個環境是不是 M2 Paddle 伺服器環境（裝了 paddlex）。"""
    try:
        metadata.version("paddlex")
        return True
    except metadata.PackageNotFoundError:
        return False


def test_requirements_use_the_lock():
    """requirements.txt 會自動套用 constraints.txt，安裝指令不用改。"""
    assert "-c constraints.txt" in lines("requirements.txt")


def test_every_package_has_an_exact_version():
    """constraints.txt 每一行都是「名稱==版本」，不能是 >=、~= 這種會跑掉的寫法。"""
    for line in lines("constraints.txt"):
        assert re.fullmatch(r"[A-Za-z0-9._-]+==[A-Za-z0-9.+!-]+", line), line


def test_direct_requirements_are_pinned():
    """requirements.txt 列的每個套件，constraints.txt 都寫死了版本。"""
    direct = [Requirement(line) for line in lines("requirements.txt") if not line.startswith("-")]
    assert direct
    missing = [req.name for req in direct if canonicalize_name(req.name) not in pinned()]
    assert not missing, f"constraints.txt 少了：{missing}"


def test_paddle_lock_differs_only_in_numpy_and_pyyaml():
    """
    Paddle 伺服器環境的完整清單：每一行都寫死版本；跟 constraints.txt 都有的套件，只有 numpy、PyYAML 不一樣
    （paddlex 3.7.2 要求 numpy<2.4、PyYAML==6.0.2）。OpenCV 兩個都列：paddlex 要看到 opencv-contrib-python 4.10 才肯建立讀字器，
    實際用的 cv2 是最後強制重裝的 opencv-python-headless（跟主程式同一版，見下一個測試）。
    """
    for line in lines(PADDLE_LOCK):
        assert re.fullmatch(r"[A-Za-z0-9._-]+==[A-Za-z0-9.+!-]+", line), line
    main, paddle = pinned(), pinned(PADDLE_LOCK)
    assert {name for name in main.keys() & paddle.keys() if main[name] != paddle[name]} == {"numpy", "pyyaml"}
    assert paddle["opencv-contrib-python"] == "4.10.0.84"
    assert paddle["opencv-python-headless"] == main["opencv-python-headless"]
    assert (paddle["paddlepaddle"], paddle["paddleocr"], paddle["paddlex"]) == ("3.3.1", "3.7.0", "3.7.2")


def test_paddle_env_uses_the_main_opencv():
    """
    Paddle 伺服器環境裡 cv2 一定要是主程式那一版（opencv-python-headless 5.0.0）：裝完清單後沒有「最後強制重裝 headless」，
    cv2 會變成 opencv-contrib 的 4.10，86 組開發照片有 3 組結果跟閔暄 Windows、10/15 Mac 不同（10/16 實測）。不是 Paddle 環境就不用檢查。
    """
    if not in_paddle_env():
        return
    import cv2

    assert cv2.__version__ == pinned()["opencv-python-headless"].rsplit(".", 1)[0], (
        "cv2 不是主程式那一版：請照 requirements-paddle-server.txt 開頭第 3 行強制重裝 opencv-python-headless")


def test_paddle_lock_keeps_m4_model_packages():
    """Paddle 伺服器也要能跑 M4 AI 版：requirements-m4-models.txt 寫死的版本，Paddle 清單裡都一樣。"""
    m4, paddle = pinned("requirements-m4-models.txt"), pinned(PADDLE_LOCK)
    assert m4 and {name: paddle.get(name) for name in m4} == m4


def test_installed_versions_match_the_lock():
    """
    這台電腦裝的版本跟 constraints.txt 一樣（這台電腦用不到的套件，例如 Windows 上的 uvloop，不用裝）。
    M2 Paddle 伺服器環境改對照 requirements-paddle-server.txt。
    """
    lock = PADDLE_LOCK if in_paddle_env() else "constraints.txt"
    wrong = []
    for name, version in pinned(lock).items():
        try:
            installed = metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
        if installed != version:
            wrong.append(f"{name}：裝的是 {installed}，應該是 {version}")
    assert not wrong, f"版本跟 {lock} 不一樣，請照那份檔案開頭的方式重新安裝：\n" + "\n".join(wrong)
