import os

# Settings require DATABASE_URL. Unit tests never connect; the engine is created lazily.
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@127.0.0.1:1/test")
