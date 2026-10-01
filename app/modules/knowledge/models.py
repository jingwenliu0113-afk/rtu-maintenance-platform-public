"""
M4 AI 版的 embedding／reranker 模型（M4 第 6 步；docs/04 第 6 節。組長 2026-10-01 核准）

- embedding：BAAI/bge-m3（MIT），1024 維，中文問題也找得到英文手冊的段落。
- reranker：BAAI/bge-reranker-v2-m3（Apache-2.0），把候選段落重新排序，分數 0～1。
- 都在這台電腦上跑，不連網。版本固定在 Hugging Face 的 commit，每個檔案的 SHA-256 寫在下面，
  載入前會核對；對不上就不用（跟 PDF 的做法一樣）。這些資訊也寫進 rag_manifest.yaml。
- 套件（sentence-transformers、torch）在 requirements-m4-models.txt，等真的要用才載入；
  沒裝、或模型檔不在，就丟 ModelUnavailable，AI 版退回規則版並標示 fallback（docs/04 第 9 節）。

下載模型檔（只下載需要的檔，約 4.6 GB，放 data_factory/work/m4_models/，不進 git）：

    python -m app.modules.knowledge.models download

只檢查模型檔在不在、雜湊對不對、套件能不能載入：

    python -m app.modules.knowledge.models check
"""

import hashlib
import os
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

MODELS_DIR = Path(__file__).resolve().parents[3] / "data_factory" / "work" / "m4_models"
EMBEDDING_DIM = 1024
MAX_TOKENS = 512  # 每段最多讀幾個 token（段落最長 1200 字，夠用）


@dataclass(frozen=True)
class ModelSpec:
    """一個模型：Hugging Face 的名稱、固定的 commit、要下載的檔案和各自的 SHA-256。"""
    role: str
    repo_id: str
    revision: str
    license: str
    files: dict[str, str] = field(default_factory=dict)

    @property
    def folder(self) -> Path:
        return MODELS_DIR / self.repo_id.replace("/", "--")

    @property
    def version(self) -> str:
        return f"{self.repo_id}@{self.revision[:8]}"

    def manifest(self) -> dict[str, Any]:
        """寫進 rag_manifest.yaml 的內容。"""
        return {"model": self.repo_id, "revision": self.revision, "license": self.license, "files": dict(self.files)}


# bge-m3 的 main 只有 pytorch_model.bin。不要讓 transformers 自己去抓 model.safetensors：
# 它會從還沒合併的 PR（refs/pr/130）下載，那不是官方版本（10/01 實驗時發生過）。所以只從本機資料夾載入。
EMBEDDING = ModelSpec(
    role="embedding", repo_id="BAAI/bge-m3", revision="5617a9f61b028005a4858fdac845db406aefb181", license="MIT",
    files={
        "1_Pooling/config.json": "e54c164a07274f2eb45bb724f54a79d1efcc90c41573887cd9a29aeee0597352",
        "config.json": "26159e7ad065073448460117eb24b7a4572f6f4e78eadff65dc0a11c052449fa",
        "config_sentence_transformers.json": "1eef72430e7194a1e59680e635aed81ffa083f05668dbc5bb1c56c04c0999c38",
        "modules.json": "84e40c8e006c9b1d6c122e02cba9b02458120b5fb0c87b746c41e0207cf642cf",
        "pytorch_model.bin": "b5e0ce3470abf5ef3831aa1bd5553b486803e83251590ab7ff35a117cf6aad38",
        "sentence_bert_config.json": "eb9b44b13c0f52a3b3685c3b1cbdea1ba8b04bea123b98f61610048940776eb1",
        "sentencepiece.bpe.model": "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865",
        "special_tokens_map.json": "8c785abebea9ae3257b61681b4e6fd8365ceafde980c21970d001e834cf10835",
        "tokenizer.json": "21106b6d7dab2952c1d496fb21d5dc9db75c28ed361a05f5020bbba27810dd08",
        "tokenizer_config.json": "a62b2b6784f990259fddef5f16388693a8043be4f69179e6a5257eeb3f9abac4",
    })
RERANKER = ModelSpec(
    role="reranker", repo_id="BAAI/bge-reranker-v2-m3", revision="953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e",
    license="Apache-2.0",
    files={
        "config.json": "13dcd6c31d9fec9d1d8e158702072f62d7fa7d312a64b9fe057bec9a08cfe41a",
        "model.safetensors": "d9e3e081faff1eefb84019509b2f5558fd74c1a05a2c7db22f74174fcedb5286",
        "sentencepiece.bpe.model": "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865",
        "special_tokens_map.json": "8c785abebea9ae3257b61681b4e6fd8365ceafde980c21970d001e834cf10835",
        "tokenizer.json": "69564b696052886ed0ac63fa393e928384e0f8caada38c1f4864a9bfbf379c15",
        "tokenizer_config.json": "7e4c1cc848840aeccdd763458c18dd525eb0f795c992e00ebe9c28554e7db2d4",
    })


class ModelUnavailable(Exception):
    """embedding／reranker 不能用（沒裝套件、沒下載模型檔、雜湊不對、載入失敗）。訊息寫怎麼修。"""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.message, self.code = message, code


class Embedder(Protocol):
    version: str

    def encode(self, texts: list[str]) -> list[list[float]]: ...  # 段落；回傳已正規化的向量


class Reranker(Protocol):
    version: str

    def score(self, query: str, texts: list[str]) -> list[float]: ...  # 每段跟問題有多相關，0～1


# ---------- 核對模型檔 ----------

_sha256_cache: dict[tuple[str, int, int], str] = {}


def _sha256(path: Path) -> str:
    stat = path.stat()
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in _sha256_cache:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(8 * 1024 * 1024), b""):
                digest.update(block)
        _sha256_cache[key] = digest.hexdigest()
    return _sha256_cache[key]


def verify(spec: ModelSpec) -> Path:
    """模型檔都在、SHA-256 都對，回傳資料夾；否則丟 ModelUnavailable。"""
    for name, expected in spec.files.items():
        path = spec.folder / name
        if not path.is_file():
            raise ModelUnavailable(f"找不到 {spec.repo_id} 的 {name}：請先執行 python -m app.modules.knowledge.models download",
                                   "MODEL_FILES_MISSING")
        if _sha256(path) != expected:
            raise ModelUnavailable(f"{spec.repo_id} 的 {name} 跟記錄的 SHA-256 不一樣：請重新下載", "MODEL_HASH_MISMATCH")
    return spec.folder


# ---------- 載入（等真的要用才載入，載入一次就留著） ----------

_lock = threading.Lock()
_loaded: dict[str, Any] = {}


def _import_sentence_transformers():
    # 只從本機資料夾載入，不連網（是程式自己設定的，不是讓人在 .env 裡改的設定）
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    try:
        import sentence_transformers
        import torch
    except ImportError:
        raise ModelUnavailable("這台電腦沒有安裝 M4 的模型套件：pip install -r requirements-m4-models.txt",
                               "MODEL_PACKAGES_MISSING") from None
    return sentence_transformers, torch


def _device(torch) -> str:
    if torch.backends.mps.is_available():
        return "mps"   # 正式 Mac（Apple 晶片）
    if torch.cuda.is_available():
        return "cuda"
    return "cpu"


class _BgeEmbedder:
    version = EMBEDDING.version

    def __init__(self) -> None:
        sentence_transformers, torch = _import_sentence_transformers()
        folder = verify(EMBEDDING)
        self.model = sentence_transformers.SentenceTransformer(str(folder), device=_device(torch),
                                                               local_files_only=True)
        self.model.max_seq_length = MAX_TOKENS

    def encode(self, texts: list[str]) -> list[list[float]]:
        return self.model.encode(texts, batch_size=16, normalize_embeddings=True, show_progress_bar=False).tolist()


class _BgeReranker:
    version = RERANKER.version

    def __init__(self) -> None:
        sentence_transformers, torch = _import_sentence_transformers()
        folder = verify(RERANKER)
        self.model = sentence_transformers.CrossEncoder(str(folder), device=_device(torch), max_length=MAX_TOKENS,
                                                        local_files_only=True)

    def score(self, query: str, texts: list[str]) -> list[float]:
        if not texts:
            return []
        return [float(value) for value in self.model.predict([(query, text) for text in texts], batch_size=16)]


def _load(role: str, factory) -> Any:
    with _lock:
        if role not in _loaded:
            try:
                _loaded[role] = factory()
            except ModelUnavailable:
                raise
            except Exception as error:  # 載入失敗（檔案壞掉、記憶體不夠……）也當成不能用
                raise ModelUnavailable(f"{role} 模型載入失敗：{type(error).__name__}: {error}", "MODEL_LOAD_FAILED") \
                    from error
        return _loaded[role]


def embedder() -> Embedder:
    return _load("embedding", _BgeEmbedder)


def reranker() -> Reranker:
    return _load("reranker", _BgeReranker)


# ---------- 下載與檢查（指令） ----------

def download(spec: ModelSpec) -> None:
    """只下載 spec 列出的檔案（固定 commit），下載完核對 SHA-256。需要連網，只做一次。"""
    try:
        from huggingface_hub import hf_hub_download
    except ImportError:
        raise ModelUnavailable("請先安裝 M4 的模型套件：pip install -r requirements-m4-models.txt",
                               "MODEL_PACKAGES_MISSING") from None
    spec.folder.mkdir(parents=True, exist_ok=True)
    for name, expected in spec.files.items():
        path = spec.folder / name
        if path.is_file() and _sha256(path) == expected:
            continue
        hf_hub_download(spec.repo_id, name, revision=spec.revision, local_dir=spec.folder)
    verify(spec)


def main(argv: list[str] | None = None) -> int:
    command = (argv if argv is not None else sys.argv[1:] or ["check"])[0]
    if command not in ("download", "check"):
        print("用法：python -m app.modules.knowledge.models download|check", file=sys.stderr)
        return 2
    try:
        for spec in (EMBEDDING, RERANKER):
            if command == "download":
                print(f"下載 {spec.repo_id}（commit {spec.revision[:8]}）……", flush=True)
                download(spec)
            verify(spec)
            size = sum((spec.folder / name).stat().st_size for name in spec.files) / 1024 ** 3
            print(f"{spec.role}：{spec.repo_id}@{spec.revision[:8]}，{len(spec.files)} 個檔案（{size:.2f} GB），SHA-256 都對")
        if command == "check":
            vector = embedder().encode(["outdoor air damper"])[0]
            score = reranker().score("外氣風門卡住", ["Fault detection of the outdoor air damper"])[0]
            print(f"載入成功：向量 {len(vector)} 維，reranker 分數 {score:.3f}")
    except ModelUnavailable as error:
        print(f"沒有完成：{error.message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
