import secrets
from pathlib import Path


ENV_FILE = Path(__file__).resolve().parents[1] / ".env.demo"
DEMO_KEYS = (
    "POSTGRES_PASSWORD",
    "APP_DB_PASSWORD",
    "DOCS_DB_PASSWORD",
    "JWT_SECRET",
    "ANALYST_PASSWORD",
    "ADMIN_PASSWORD",
)


if __name__ == "__main__":
    try:
        with ENV_FILE.open("x", encoding="utf-8") as file:
            for key in DEMO_KEYS:
                file.write(f"{key}={secrets.token_hex(24)}\n")
    except FileExistsError:
        print(".env.demo already exists.")
    else:
        print("Created .env.demo.")
