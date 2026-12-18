import hashlib
import os
import tomllib
from pathlib import Path

CFG = tomllib.loads(Path("config/agent.toml").read_text(encoding="utf-8"))
MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")
PROVIDER = os.getenv("LLM_PROVIDER", "mock")
CONFIG = os.getenv("AGENT_CONFIG", "baseline")
_deepseek_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
# Do not forward Basic credentials pasted into the wrong variable to DeepSeek.
KEY = _deepseek_key if _deepseek_key.startswith("sk-") else ""
GIGA_KEY = os.getenv("GIGACHAT_CREDENTIALS", "").strip().removeprefix("Basic ").strip()
GIGA_MODEL = "GigaChat-2-Max"
GIGA_SCOPE = os.getenv("GIGACHAT_SCOPE", "GIGACHAT_API_PERS")
MODELS = {"gigachat": GIGA_MODEL, "deepseek": MODEL, "mock": "mock-v1"}
BASE_URL = "https://api.deepseek.com"
PROMPTS = {p.stem: p.read_text(encoding="utf-8") for p in Path("config").glob("*.txt")}


def digest(*paths):
    h = hashlib.sha256()
    for path in sorted(map(Path, paths)):
        h.update(path.as_posix().encode() + b"\0" + path.read_bytes())
    return h.hexdigest()[:16]


VERSIONS = {
    "app": digest(*Path("app").rglob("*.py"), *Path("domain").glob("*.py"),
                  *Path("app/db").glob("*.sql"), *Path("domain").glob("*.sql"), "requirements.txt"),
    "agent": digest("config/agent.toml"),
    "prompt": digest(*Path("config").glob("*.txt")),
    "tools": digest("app/tools/schemas.py", "app/tools/registry.py"),
    "corpus": digest("data/knowledge.jsonl"),
    "domain": digest("data/service_state.json"),
    "index": digest("config/rag.toml", "app/db/rag.py"),
}
