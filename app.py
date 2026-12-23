import os

from shopitnear.config import Settings
from shopitnear.main import create_app

vercel_hosts = tuple(
    os.environ[key]
    for key in ("VERCEL_URL", "VERCEL_BRANCH_URL", "VERCEL_PROJECT_PRODUCTION_URL")
    if os.environ.get(key)
)

app = create_app(
    Settings(_env_file=None, local_demo=False),
    allowed_hosts=vercel_hosts or ("localhost", "127.0.0.1"),
    secure_cookie=True,
)
