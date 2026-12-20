from __future__ import annotations

import json
from pathlib import Path

from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.store import LocalAutologinStore
from app.modules.autologin.migration import AutologinMigration


def test_invalid_free_sms_link_is_not_migrated(tmp_path: Path) -> None:
    source = tmp_path / "legacy"
    (source / "creds").mkdir(parents=True)
    (source / "auto").mkdir()
    (source / "accounts.list").write_text("1\tone@example.org\n", encoding="utf-8")
    (source / "creds" / "acc1.json").write_text(
        json.dumps(
            {
                "email": "one@example.org",
                "password": "not-a-real-password",
                "totp_secret": "JBSWY3DPEHPK3PXP",
            }
        ),
        encoding="utf-8",
    )
    (source / "auto" / "sms_links.json").write_text(
        json.dumps({"links": [{"code": "invalid/code", "status": "free"}]}),
        encoding="utf-8",
    )
    store = LocalAutologinStore(tmp_path / "store", TokenEncryptor(key=Fernet.generate_key()))

    result = AutologinMigration(source, store).apply()

    assert result["sms_links_added"] == 0
    assert result["sms_links_skipped"] == 1
    assert store.sms_link_counts()["total"] == 0
