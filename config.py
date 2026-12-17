"""Settings, read from environment variables (or a local .env file)."""
import os
from pathlib import Path

try:
    # Use the operating system's certificate store (needed on machines where
    # antivirus/proxy software adds its own root certificate). Verification stays on.
    import truststore

    truststore.inject_into_ssl()
except ImportError:
    pass

ROOT = Path(__file__).resolve().parent


def _load_dotenv() -> None:
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


_load_dotenv()

BASE_URL = os.environ.get("BH_BASE_URL", "https://analyst-assessment-production.up.railway.app").rstrip("/")
API_URL = f"{BASE_URL}/api/v1"
CRM_BROWSER_URL = os.environ.get("CRM_BROWSER_URL", "")

# The parent company we are syncing. Looked up by exact name, so the id is never hard-coded.
PARENT_NAME = "Bellhaven Senior Living (Parent Account)"

DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "state.db"
SNAPSHOT_DIR = DATA_DIR / "snapshots"


def api_token() -> str:
    token = os.environ.get("BH_API_TOKEN")
    if not token:
        raise RuntimeError("BH_API_TOKEN is not set (put it in .env or the environment)")
    return token
