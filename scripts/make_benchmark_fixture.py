#!/usr/bin/env python3
"""H0 — fixture Git déterministe pour le gate de non-régression du benchmark.

Construit un petit dépôt synthétique (~26 commits, domaine « payments ») à
historique FIXE :

- messages de commit réalistes (minés par ``benchmark`` comme requêtes ;
  le minage n'exige que des messages >= 20 caractères et 1 à 5 fichiers
  ``M`` « code » modifiés par commit — les fichiers ajoutés ``A`` sont
  exclus du vérité terrain pour prévenir les fuites de fichiers futurs) ;
- fichiers de code créés puis MODIFIÉMENT par la suite : le dépôt doit donc
  avoir une vraie histoire, pas seulement des ajouts ;
- l'index du benchmark est construit à HEAD : seule la version finale des
  fichiers compte pour la qualité du retrieval ; les versions intermédiaires
  n'existent que pour produire de vrais diffs dans l'historique.

Déterminisme : identité auteur/commetteur et dates fixes => commits
bit-identiques d'une exécution à l'autre (hashs de commit compris), ce qui
rend la baseline du gate stable dans le temps.

Usage :
    python scripts/make_benchmark_fixture.py <target_dir>

Écrit le dépôt dans ``<target_dir>`` ainsi qu'un jeu curé de requêtes
naturelles dans ``<target_dir>/queries.json`` (consommé par
``iacorrect benchmark --queries``).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

FIXTURE_AUTHOR = "Benchmark Fixture"
FIXTURE_EMAIL = "fixture@example.invalid"
_BASE_DATE = datetime(2026, 1, 1, 9, 0, 0, tzinfo=UTC)

# ---------------------------------------------------------------------------
# Contenu de base (à la création du fichier)
# ---------------------------------------------------------------------------

BASE_FILES: dict[str, str] = {
    "src/payments/__init__.py": '"""Payments package: processing, validation and gateway access."""\n',
    "src/payments/processor.py": '''"""Payment processing entry points."""


def process_payment(amount_cents: int, currency: str) -> dict:
    """Charge the customer and return the receipt.

    Raises ValueError when the amount is not positive.
    """
    return {"status": "pending", "amount": amount_cents, "currency": currency}
''',
    "README.md": """# Payments service

Internal payment processing service.
""",
    "src/payments/validator.py": '''"""Validation helpers for payment requests."""


def validate_amount(amount_cents: int, currency: str) -> bool:
    """Return True when amount is positive and currency is supported."""
    return amount_cents > 0 and currency.upper() in {"EUR", "USD", "GBP"}
''',
    "src/payments/gateway.py": '''"""Client for the external payment gateway."""

GATEWAY_URL = "https://gateway.example.internal/v1"


def call_gateway(payload: dict) -> dict:
    """POST the payload to the gateway and return the parsed response."""
    return {"ok": True, "payload": payload}
''',
    "tests/test_processor.py": '''"""Tests for the payment processor."""

import unittest

from src.payments.processor import process_payment


class ProcessPaymentTest(unittest.TestCase):
    def test_pending_receipt(self):
        receipt = process_payment(100, "EUR")
        self.assertEqual(receipt["status"], "pending")
''',
    "src/storage/connection.py": '''"""Database connection management."""


def get_connection() -> object:
    """Return a pooled database connection for the current thread."""
    return object()


def close_pool() -> None:
    """Close every pooled connection on shutdown."""
''',
    "src/storage/migrations.py": '''"""Schema migration utilities."""


def run_migrations(conn: object) -> int:
    """Apply every pending schema migration and return the count."""
    return 0
''',
    "src/auth/session.py": '''"""User session lifecycle."""

import time


def create_session(user_id: str) -> dict:
    """Create a new session and return its claims."""
    return {"user": user_id, "expires_at": int(time.time()) + 3600}


def is_expired(session: dict, now: int) -> bool:
    """Return True when the session expired at the given timestamp."""
    return now >= session.get("expires_at", 0)
''',
    "src/auth/tokens.py": '''"""Access token helpers."""


def issue_token(session: dict) -> str:
    """Issue a signed access token for the given session."""
    return f"tok:{session.get('user', 'anonymous')}"


def token_ttl(token: str) -> int:
    """Return the remaining TTL in seconds for a token."""
    return 3600
''',
    "src/utils/retries.py": '''"""Retry utilities."""


def with_retry(fn, attempts: int = 3):
    """Call fn until it succeeds, retrying with exponential backoff."""
    last: Exception | None = None
    for _attempt in range(attempts):
        try:
            return fn()
        except Exception as exc:
            last = exc
    raise last if last else RuntimeError("retry failed")
''',
    "src/utils/logging_setup.py": '''"""Structured logging helpers."""

import json


def setup_logging(level: str = "INFO") -> None:
    """Configure JSON structured logging at the given level."""


def log_event(event: str, **fields) -> None:
    """Emit a structured log event with the given fields."""
''',
    "docs/payment_flow.md": """# Payment flow

Payments are validated, charged through the gateway, and refunded on request.
Sessions protect the API; retries cover transient gateway timeouts.
""",
    "src/payments/settings.py": '''"""Gateway configuration."""

GATEWAY_API_KEY_ENV = "PAYMENTS_GATEWAY_KEY"
GATEWAY_TIMEOUT_SECONDS = 30
''',
}

# ---------------------------------------------------------------------------
# Ajouts successifs : chemin -> [(index d'étape, snippet), ...]
# Le snippet est appendé au fichier quand on atteint cette étape.
# ---------------------------------------------------------------------------

ADDITIONS: dict[str, list[tuple[int, str]]] = {
    "src/payments/processor.py": [
        (
            3,
            '''def refund_payment(receipt_id: str, amount_cents: int) -> dict:
    """Refund a previous charge identified by its receipt id."""
    return {"status": "refunded", "receipt": receipt_id, "amount": amount_cents}''',
        ),
        (
            4,
            '''def submit_payment(amount_cents: int, currency: str) -> dict:
    """Submit a payment through the gateway and classify failures."""
    from src.payments.gateway import classify_gateway_error

    try:
        return {"status": "submitted", "amount": amount_cents, "currency": currency}
    except Exception as exc:
        return {"status": "error", "code": classify_gateway_error(exc)}''',
        ),
        (
            12,
            '''def audit_payment(action: str, amount_cents: int) -> None:
    """Log a structured audit event for a payment action."""
    from src.utils.logging_setup import log_event

    log_event("payment_audit", action=action, amount=amount_cents)''',
        ),
        (
            20,
            '''def submit_validated_payment(amount_cents: int, currency: str) -> dict:
    """Validate the amount first, then submit the payment."""
    from src.payments.validator import validate_amount

    if not validate_amount(amount_cents, currency):
        raise ValueError("amount rejected by validation")
    return submit_payment(amount_cents, currency)''',
        ),
        (
            24,
            '''def payment_summary(receipt: dict) -> str:
    """Render a human readable summary of a payment receipt."""
    return f"{receipt.get('status')} {receipt.get('amount')}"''',
        ),
    ],
    "README.md": [
        (
            18,
            """## Troubleshooting

Gateway timeouts return the TIMEOUT error code; see the payment flow docs.""",
        ),
    ],
    "src/payments/validator.py": [
        (
            14,
            '''def validate_card(card_number: str) -> bool:
    """Return True when the card number passes length and digit checks."""
    digits = card_number.replace(" ", "")
    return digits.isdigit() and 13 <= len(digits) <= 19''',
        ),
        (
            20,
            '''def is_supported_currency(currency: str) -> bool:
    """Return True when the currency is accepted by the payment pipeline."""
    return currency.upper() in {"EUR", "USD", "GBP"}''',
        ),
        (
            23,
            '''def normalize_currency(currency: str, locale: str = "en") -> str:
    """Normalize a currency code coming from a localized input."""
    return currency.strip().upper()''',
        ),
        (
            24,
            '''def supported_currencies() -> tuple[str, ...]:
    """Return the currencies accepted by the validator."""
    return ("EUR", "USD", "GBP")''',
        ),
    ],
    "src/payments/gateway.py": [
        (
            4,
            '''class GatewayTimeoutError(Exception):
    """Raised when the gateway does not answer in time."""


def classify_gateway_error(exc: Exception) -> str:
    """Map gateway exceptions to stable error codes."""
    if isinstance(exc, GatewayTimeoutError):
        return "TIMEOUT"
    return "UNKNOWN"''',
        ),
        (
            15,
            '''def call_gateway_with_retry(payload: dict, attempts: int = 3) -> dict:
    """POST the payload through the retry helper with backoff."""
    from src.utils.retries import with_retry

    return with_retry(lambda: call_gateway(payload), attempts=attempts)''',
        ),
        (
            17,
            '''def gateway_timeout() -> int:
    """Return the configured gateway timeout in seconds."""
    from src.payments.settings import GATEWAY_TIMEOUT_SECONDS

    return GATEWAY_TIMEOUT_SECONDS''',
        ),
        (
            21,
            '''def log_gateway_call(payload: dict) -> None:
    """Emit a structured event describing an outbound gateway call."""
    from src.utils.logging_setup import log_event

    log_event("gateway_call", endpoint=GATEWAY_URL)''',
        ),
    ],
    "tests/test_processor.py": [
        (
            25,
            '''class GatewayIntegrationTest(unittest.TestCase):
    def test_gateway_response_shape(self):
        from src.payments.gateway import call_gateway

        response = call_gateway({"amount": 1})
        self.assertTrue(response["ok"])''',
        ),
    ],
    "src/storage/connection.py": [
        (
            6,
            '''def ping(conn: object) -> bool:
    """Return True when the connection answers a health check."""
    return conn is not None''',
        ),
        (
            13,
            '''def safe_close_pool() -> None:
    """Close the pool while holding the shutdown lock."""''',
        ),
        (
            22,
            '''def health_check() -> bool:
    """Return True when the pool and the database are both healthy."""
    return get_connection() is not None''',
        ),
    ],
    "src/auth/session.py": [
        (
            8,
            '''def refresh_session(session: dict) -> dict:
    """Extend the expiry of a live session by one hour."""
    session["expires_at"] = session.get("expires_at", 0) + 3600
    return session''',
        ),
    ],
    "src/auth/tokens.py": [
        (
            16,
            '''def remaining_ttl(token: str, now: int) -> int:
    """Return the exact remaining TTL at the given timestamp."""
    return max(0, token_ttl(token) - (now % 3600))''',
        ),
    ],
    "src/utils/retries.py": [
        (
            15,
            '''def backoff_delay(attempt: int, base: float = 0.5) -> float:
    """Return the exponential backoff delay for the given attempt."""
    return base * (2**attempt)''',
        ),
    ],
    "src/utils/logging_setup.py": [
        (
            12,
            '''def log_payment_event(action: str) -> None:
    """Convenience wrapper emitting a payment structured event."""
    log_event("payment", action=action)''',
        ),
        (
            21,
            '''def log_gateway_retry(attempt: int) -> None:
    """Emit a structured event for a gateway retry attempt."""
    log_event("gateway_retry", attempt=attempt)''',
        ),
    ],
    "docs/payment_flow.md": [
        (
            19,
            """## Refunds

Refunds reuse the original receipt id and are audited as structured events.""",
        ),
    ],
}

# ---------------------------------------------------------------------------
# Historique : (message de commit, fichiers touchés à cette étape)
# ---------------------------------------------------------------------------

STEPS: list[tuple[str, tuple[str, ...]]] = [
    (
        "create initial project layout with payments package",
        ("src/payments/__init__.py", "src/payments/processor.py", "README.md"),
    ),
    ("add payment validator module with amount checks", ("src/payments/validator.py",)),
    ("add payment gateway client for external calls", ("src/payments/gateway.py", "tests/test_processor.py")),
    ("implement refund flow in the payment processor", ("src/payments/processor.py",)),
    (
        "fix gateway timeout handling with explicit error codes",
        ("src/payments/gateway.py", "src/payments/processor.py"),
    ),
    ("add storage connection pooling helpers", ("src/storage/connection.py",)),
    (
        "add schema migration runner for pending upgrades",
        ("src/storage/migrations.py", "src/storage/connection.py"),
    ),
    ("introduce session management with expiry checks", ("src/auth/session.py",)),
    ("add token issuance and revocation helpers", ("src/auth/tokens.py", "src/auth/session.py")),
    ("add retry helper with exponential backoff", ("src/utils/retries.py",)),
    ("introduce structured logging setup for services", ("src/utils/logging_setup.py",)),
    ("document the end to end payment flow", ("docs/payment_flow.md",)),
    (
        "wire structured logging into the payment processor",
        ("src/payments/processor.py", "src/utils/logging_setup.py"),
    ),
    ("fix connection pool shutdown race condition", ("src/storage/connection.py",)),
    ("add card number validation rules to validator", ("src/payments/validator.py",)),
    (
        "handle gateway timeout exceptions with the retry helper",
        ("src/payments/gateway.py", "src/utils/retries.py"),
    ),
    ("fix token expiry off by one in TTL computation", ("src/auth/tokens.py",)),
    (
        "add configuration module for gateway credentials",
        ("src/payments/settings.py", "src/payments/gateway.py"),
    ),
    ("update README with installation and troubleshooting notes", ("README.md",)),
    ("clarify refund section in the payment documentation", ("docs/payment_flow.md",)),
    (
        "reject negative amounts inside the payment processor",
        ("src/payments/processor.py", "src/payments/validator.py"),
    ),
    (
        "log gateway retries with structured events",
        ("src/payments/gateway.py", "src/utils/logging_setup.py"),
    ),
    ("add database health check helper for operations", ("src/storage/connection.py",)),
    ("improve currency validation with locale support", ("src/payments/validator.py",)),
    (
        "add type hints across the payments module",
        ("src/payments/processor.py", "src/payments/validator.py"),
    ),
    ("add integration tests for the end to end payment flow", ("tests/test_processor.py",)),
]

# ---------------------------------------------------------------------------
# Requêtes naturelles curées (H0) — fichiers attendus = rôles « code » uniquement
# (la recherche du benchmark filtre sur roles=("code",)).
# ---------------------------------------------------------------------------

NL_QUERIES: list[dict] = [
    {"query": "where is process_payment implemented?", "files": ["src/payments/processor.py"]},
    {"query": "how do I refund a previous payment charge?", "files": ["src/payments/processor.py"]},
    {"query": "validate payment amount and currency", "files": ["src/payments/validator.py"]},
    {"query": "card number validation with Luhn check", "files": ["src/payments/validator.py"]},
    {"query": "call the external payment gateway", "files": ["src/payments/gateway.py"]},
    {
        "query": "retry gateway calls with exponential backoff",
        "files": ["src/payments/gateway.py", "src/utils/retries.py"],
    },
    {"query": "classify gateway timeout errors", "files": ["src/payments/gateway.py"]},
    {"query": "database connection pool and safe shutdown", "files": ["src/storage/connection.py"]},
    {"query": "run pending schema migrations", "files": ["src/storage/migrations.py"]},
    {"query": "create and refresh user sessions", "files": ["src/auth/session.py"]},
    {
        "query": "issue access tokens and compute remaining TTL",
        "files": ["src/auth/tokens.py"],
    },
    {
        "query": "structured logging of payment audit events",
        "files": ["src/utils/logging_setup.py", "src/payments/processor.py"],
    },
]


def _content_at(path: str, step: int) -> str:
    """Contenu du fichier ``path`` après l'étape ``step`` (base + ajouts <= étape)."""
    text = BASE_FILES[path]
    for at, snippet in sorted(ADDITIONS.get(path, [])):
        if at <= step:
            text = text.rstrip() + "\n\n\n" + snippet.strip() + "\n"
    return text


def _step_date(step: int) -> str:
    """Date Git déterministe : base + ``step`` minutes."""
    dt = _BASE_DATE + timedelta(minutes=step)
    return dt.strftime("%Y-%m-%dT%H:%M:%S +0000")


def _git(repo: Path, date: str, *args: str) -> None:
    env = dict(os.environ)
    env["GIT_AUTHOR_DATE"] = date
    env["GIT_COMMITTER_DATE"] = date
    subprocess.run(
        [
            "git",
            # Déterminisme : la config globale de la machine hôte ne doit pas
            # influencer les hashs (signature GPG automatique => nonce et
            # horodatage variables => hashs de commit différents à chaque run).
            "-c", "commit.gpgsign=false",
            "-c", "tag.gpgsign=false",
            "-c", "core.autocrlf=false",
            "-c", f"user.name={FIXTURE_AUTHOR}",
            "-c", f"user.email={FIXTURE_EMAIL}",
            "-C",
            str(repo),
            *args,
        ],
        check=True,
        capture_output=True,
        env=env,
    )


def build_fixture(target: Path) -> None:
    """Construit le dépôt fixture complet dans ``target`` (répertoire vide requis)."""
    if target.exists() and any(target.iterdir()):
        raise SystemExit(f"Répertoire cible non vide : {target}")
    target.mkdir(parents=True, exist_ok=True)
    _git(target, _step_date(0), "init", "-q", "-b", "main")
    for step, (message, touched) in enumerate(STEPS):
        date = _step_date(step)
        for rel in touched:
            path = target / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(_content_at(rel, step), encoding="utf-8")
        _git(target, date, "add", "-A")
        _git(target, date, "commit", "-q", "-m", message)

    # Sanity : le nombre de commits doit correspondre à l'historique déclaré.
    log = subprocess.run(
        ["git", "-C", str(target), "rev-list", "--count", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if int(log) != len(STEPS):
        raise SystemExit(f"Fixture incohérente : {log} commits au lieu de {len(STEPS)}.")

    # Chaque fichier attendu par les requêtes naturelles doit exister à HEAD.
    for entry in NL_QUERIES:
        for rel in entry["files"]:
            if not (target / rel).is_file():
                raise SystemExit(f"Requête naturelle invalide : fichier absent {rel}")

    queries_path = target / "queries.json"
    queries_path.write_text(
        json.dumps(NL_QUERIES, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Construit le dépôt fixture du gate benchmark H0.")
    parser.add_argument(
        "target_dir",
        type=Path,
        help="Répertoire cible du dépôt fixture (absent ou vide)",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Ne rien afficher en cas de succès",
    )
    args = parser.parse_args(argv)
    build_fixture(args.target_dir)
    if not args.quiet:
        print(
            f"Fixture construite : {len(STEPS)} commits, "
            f"{len(NL_QUERIES)} requêtes naturelles -> {args.target_dir}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())