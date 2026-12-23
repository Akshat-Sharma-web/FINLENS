
"""Centralized PostgreSQL connectivity for FINLENS."""

from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, URL

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def create_db_engine() -> Engine:
    """Create a configured SQLAlchemy database engine."""

    config = dotenv_values(
        PROJECT_ROOT / ".env",
        interpolate=False
    )

    required = (
        "DB_HOST",
        "DB_PORT",
        "DB_NAME",
        "DB_USER",
        "DB_PASSWORD",
    )

    missing = [
        key for key in required
        if not config.get(key)
    ]

    if missing:
        raise ValueError(
            f"Missing database configuration: {', '.join(missing)}"
        )

    if config["DB_PASSWORD"] == "replace_with_password":
        raise ValueError("Database password is not configured.")

    url = URL.create(
        drivername="postgresql+psycopg2",
        username=config["DB_USER"],
        password=config["DB_PASSWORD"],
        host=config["DB_HOST"],
        port=int(config["DB_PORT"]),
        database=config["DB_NAME"],
    )

    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        pool_recycle=1800,
        connect_args={"connect_timeout": 10},
    )


def test_connection() -> bool:
    """Verify database connectivity."""

    engine = create_db_engine()

    try:
        with engine.connect() as connection:
            result = connection.execute(
                text("SELECT 1")
            ).scalar_one()

            return result == 1

    finally:
        engine.dispose()


if __name__ == "__main__":
    if test_connection():
        print("FINLENS database connection: PASSED")
    else:
        raise RuntimeError("Database connection test failed.")
