import os
import sys
import tempfile
from pathlib import Path

# Configure before the app is imported.
_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp) / 'test.db'}"
os.environ["DATABASE_URL_UNPOOLED"] = ""  # keep tests off the real Neon database in .env
os.environ["BOT_TOKEN"] = "123:test"
os.environ["DASHBOARD_PASSWORD"] = "pw"
os.environ.pop("RENDER_EXTERNAL_URL", None)
os.environ.pop("PUBLIC_URL", None)
os.environ.pop("ALLOWED_CHAT_IDS", None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
