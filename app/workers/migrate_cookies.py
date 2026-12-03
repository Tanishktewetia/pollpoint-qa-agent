"""Explicit, resumable plaintext-cookie migration; defaults to a count-only preview.

Run with the database service-role credentials and COOKIE_ENCRYPTION_KEY. Each
row uses compare-and-swap so concurrent cookie replacements cannot be overwritten.
Plaintext/ciphertext are never printed. Existing backups still need normal secure
retention/rotation; this cannot remove historical database backups or WAL.
"""

import argparse
import asyncio

from app.services.secrets import CookieEncryptionError, encrypt_cookies, validate_cookie_encryption
from app.services.supabase import client as db


async def migrate(*, apply: bool = False) -> dict[str, int]:
    client = await db.get_supabase()
    if apply:
        validate_cookie_encryption()
    totals = {"found": 0, "migrated": 0, "conflicts": 0}
    last_id = None
    while True:
        query = (
            client.table("survey_accounts")
            .select("id,cookies,cookies_ciphertext")
            .order("id")
            .limit(100)
        )
        if last_id:
            query = query.gt("id", last_id)
        rows = (await query.execute()).data or []
        if not rows:
            break
        for row in rows:
            if not row.get("cookies"):
                continue
            totals["found"] += 1
            if not apply:
                continue
            if row.get("cookies_ciphertext"):
                totals["conflicts"] += 1
                continue
            encrypted = encrypt_cookies(row["cookies"])
            migrated = await db._rpc(
                "survey_migrate_cookies",
                {
                    "p_account_id": row["id"],
                    "p_expected_cookies": row["cookies"],
                    "p_ciphertext": encrypted,
                },
            )
            totals["migrated" if migrated else "conflicts"] += 1
        last_id = rows[-1]["id"]
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply", action="store_true", help="Encrypt and atomically clear legacy cookies"
    )
    args = parser.parse_args()
    try:
        result = asyncio.run(migrate(apply=args.apply))
    except CookieEncryptionError as exc:
        raise SystemExit(str(exc)) from None
    except Exception:
        raise SystemExit(
            "Migration failed. Check service-role access and apply the SQL migration first; retry is safe."
        ) from None
    print(result)
    if result["conflicts"]:
        raise SystemExit(
            "Concurrent changes or conflicting ciphertext found. Replace those accounts' cookies explicitly, then rerun."
        )


if __name__ == "__main__":
    main()
