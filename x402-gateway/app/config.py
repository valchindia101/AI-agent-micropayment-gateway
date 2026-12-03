import os
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL: str = os.getenv(
    "DATABASE_URL",
    "postgresql://postgres:admin@localhost:5432/payment_db",
)
X402_DOMAIN_NAME: str = os.getenv("X402_DOMAIN_NAME", "x402 Micropayment Gateway")
X402_DOMAIN_VERSION: str = os.getenv("X402_DOMAIN_VERSION", "2")
X402_VERIFYING_CONTRACT: str = os.getenv(
    "X402_VERIFYING_CONTRACT",
    "0x0000000000000000000000000000000000000000",
)