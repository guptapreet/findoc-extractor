"""Settings. Each one comes from an environment variable called FINDOC_<name>, or else from this
folder's own .env, or else the default below. The FINDOC_ prefix means a GEMINI_API_KEY that
happens to be in your shell for another project is never picked up by accident."""
import os
from pathlib import Path

from dotenv import dotenv_values

BASE_DIR = Path(__file__).resolve().parent.parent
_env = dotenv_values(BASE_DIR / ".env")  # an empty dict if the file doesn't exist


def setting(name: str, default: str = "") -> str:
    return os.environ.get(f"FINDOC_{name}") or _env.get(name) or default


GEMINI_API_KEY = setting("GEMINI_API_KEY")
GEMINI_MODEL = setting("GEMINI_MODEL", "gemini-3.5-flash-lite")

DATA_DIR = Path(setting("DATA_DIR", str(BASE_DIR / "data")))

# Set to 1 when visitors reach the app over https: cookies are then never sent over plain http.
HTTPS = setting("HTTPS") == "1"
# How many proxies stand in front of the app. 0 = none, use the address of the connection.
PROXY_HOPS = int(setting("PROXY_HOPS", "0"))

RETENTION_HOURS = int(setting("RETENTION_HOURS", "24"))  # uploads are deleted after this
UPLOADS_PER_HOUR = int(setting("UPLOADS_PER_HOUR", "10"))  # per client address
MODEL_CALLS_PER_DAY = int(setting("MODEL_CALLS_PER_DAY", "100"))  # for everyone together, retries included
UPLOADS_AT_ONCE = 3  # each one holds page images in memory

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_PAGES = 5
MAX_IMAGE_PIXELS = 25_000_000  # a small file can unpack into a huge image ("decompression bomb")

REVIEW_THRESHOLD = 0.8  # any field below this sends the document to a human
