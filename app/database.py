import os
import sys
from pathlib import Path
from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import NullPool

# Anchor to project root
BASE_DIR = Path(__file__).resolve().parent.parent

# Automatically load variables from .env file if present locally
if (BASE_DIR / ".env").exists():
    load_dotenv(BASE_DIR / ".env")

# On Vercel / Linux Lambda, fallback SQLite must use /tmp (writable), never /var/task (read-only)
if sys.platform != "win32":
    DEFAULT_DB_FILE = Path("/tmp/sampark.db")
else:
    DEFAULT_DB_FILE = BASE_DIR / "sampark.db"

# Check if environment provides Supabase / PostgreSQL DATABASE_URL
DATABASE_URL = os.getenv("DATABASE_URL")
if DATABASE_URL:
    DATABASE_URL = DATABASE_URL.strip().strip("'").strip('"')

if os.getenv("VERCEL") == "1" and not (DATABASE_URL or "").startswith(
    ("postgres://", "postgresql://", "postgresql+")
):
    raise RuntimeError("Set DATABASE_URL to a PostgreSQL connection URL on Vercel.")

if DATABASE_URL:
    # Supabase provides 'postgres://...', but SQLAlchemy requires 'postgresql://'
    if DATABASE_URL.startswith("postgres://"):
        DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg2://", 1)
    elif DATABASE_URL.startswith("postgresql://"):
        DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg2://", 1)

    # Clean up any misplaced ssl=true from earlier
    DATABASE_URL = DATABASE_URL.replace("&ssl=true", "").replace("?ssl=true", "")

    # Ensure sslmode=require for cloud PostgreSQL (Supabase / Render)
    if "sslmode" not in DATABASE_URL and not DATABASE_URL.startswith("sqlite"):
        sep = "&" if "?" in DATABASE_URL else "?"
        DATABASE_URL = f"{DATABASE_URL}{sep}sslmode=require"

    # Keep warm connections on long-running servers and avoid idle pools on Vercel.
    if os.getenv("VERCEL") == "1" or DATABASE_URL.startswith("sqlite"):
        engine = create_engine(DATABASE_URL, poolclass=NullPool)
    else:
        engine = create_engine(DATABASE_URL, pool_size=3, max_overflow=2, pool_pre_ping=True)
else:
    # Local SQLite persistent file fallback
    DATABASE_URL = f"sqlite:///{DEFAULT_DB_FILE}"
    engine = create_engine(
        DATABASE_URL,
        connect_args={"check_same_thread": False}
    )

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def initialize_database():
    if engine.dialect.name != "sqlite":
        Base.metadata.create_all(bind=engine)
        return

    with engine.begin() as connection:
        # Serialize the schema check and updates across SQLite workers.
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        Base.metadata.create_all(bind=connection)
        user_columns = connection.exec_driver_sql("PRAGMA table_info(users)")
        if not any(column.name == "email" for column in user_columns):
            connection.exec_driver_sql("ALTER TABLE users ADD COLUMN email VARCHAR(120)")
        connection.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email ON users (email)")

        otp_columns = connection.exec_driver_sql("PRAGMA table_info(otp_verifications)")
        if not any(column.name == "email" for column in otp_columns):
            connection.exec_driver_sql("ALTER TABLE otp_verifications ADD COLUMN email VARCHAR(120)")
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_otp_verifications_email ON otp_verifications (email)"
        )


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
