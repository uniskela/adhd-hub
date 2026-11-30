from __future__ import annotations

import json
from pathlib import Path

import pytest

from adhd_hub.backup import (
    decrypt_backup,
    encrypted_backup_meta,
    export_data_dir,
    import_data_dir,
    is_encrypted_backup,
)

_LEGACY_V1 = Path(__file__).parent / "fixtures" / "encrypted_backup_v1.enc"
_LEGACY_PASSPHRASE = "legacy-v1-passphrase"


def _enc_meta(archive: bytes) -> dict:
    assert archive.startswith(b"ADHDHUB1")
    meta_len = int.from_bytes(archive[8:12], "big")
    return json.loads(archive[12 : 12 + meta_len].decode())


def _tiny_data(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    data.mkdir()
    (data / "prefs.json").write_text('{"timezone":"UTC"}', encoding="utf-8")
    (data / "hub.sqlite3").write_bytes(b"sqlite-placeholder")
    return data


def test_new_encrypted_export_uses_v2_scrypt_envelope(tmp_path: Path) -> None:
    archive = export_data_dir(_tiny_data(tmp_path), passphrase="correct horse")
    assert is_encrypted_backup(archive)
    meta = encrypted_backup_meta(archive)
    assert meta == _enc_meta(archive)
    assert meta["format"] == "adhd-hub-backup-encrypted"
    assert meta["version"] == 2
    assert meta["kdf"] == "scrypt"
    assert meta["salt"]
    assert int(meta["n"]) >= 2**14
    dest = tmp_path / "restored"
    result = import_data_dir(dest, archive, passphrase="correct horse")
    assert "prefs.json" in result["restored"]
    assert (dest / "prefs.json").read_text(encoding="utf-8") == '{"timezone":"UTC"}'


def test_new_encrypted_exports_use_distinct_salts(tmp_path: Path) -> None:
    data = _tiny_data(tmp_path)
    a = export_data_dir(data, passphrase="same")
    b = export_data_dir(data, passphrase="same")
    assert _enc_meta(a)["salt"] != _enc_meta(b)["salt"]
    assert a != b


def test_decrypt_legacy_v1_fixture(tmp_path: Path) -> None:
    archive = _LEGACY_V1.read_bytes()
    meta = _enc_meta(archive)
    assert meta["version"] == 1
    assert "kdf" not in meta
    dest = tmp_path / "restored"
    result = import_data_dir(dest, archive, passphrase=_LEGACY_PASSPHRASE)
    assert "prefs.json" in result["restored"]
    text = (dest / "prefs.json").read_text(encoding="utf-8")
    assert "encrypted-backup-v1" in text


def test_wrong_passphrase_fails_for_new_and_legacy(tmp_path: Path) -> None:
    archive = export_data_dir(_tiny_data(tmp_path), passphrase="correct horse")
    with pytest.raises(ValueError, match="wrong passphrase"):
        decrypt_backup(archive, "not the passphrase")
    with pytest.raises(ValueError, match="wrong passphrase"):
        decrypt_backup(_LEGACY_V1.read_bytes(), "not the passphrase")


def test_legacy_v1_digest_matches_historical_sha256() -> None:
    import hashlib
    import os

    from adhd_hub.backup_v1 import _sha256, fernet_raw_key

    assert _sha256(b"").hex() == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert _sha256(b"abc").hex() == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    sample = b"sample-keying-value"
    assert fernet_raw_key(sample) == hashlib.sha256(b"adhd-hub-backup-v1:" + sample).digest()
    for size in (0, 1, 31, 32, 55, 56, 63, 64, 65, 127, 128, 1000):
        blob = os.urandom(size)
        assert _sha256(blob) == hashlib.sha256(blob).digest()


def test_legacy_sha256_helper_is_not_on_the_write_path() -> None:
    import inspect

    from adhd_hub import backup

    export_src = inspect.getsource(backup.export_data_dir)
    assert "_legacy_v1_decrypt_cipher" not in export_src
    assert "fernet_raw_key" not in export_src
    assert "backup_v1" not in export_src
    cipher_src = inspect.getsource(backup._cipher_from_meta)
    assert "_legacy_v1_decrypt_cipher" in cipher_src


def test_unknown_envelope_version_rejected() -> None:
    meta = json.dumps({"format": "adhd-hub-backup-encrypted", "version": 99}).encode()
    archive = b"ADHDHUB1" + len(meta).to_bytes(4, "big") + meta + b"not-a-fernet-token"
    with pytest.raises(ValueError, match="unsupported encrypted backup version"):
        decrypt_backup(archive, "any")


def test_oversized_scrypt_params_rejected() -> None:
    meta = json.dumps(
        {
            "format": "adhd-hub-backup-encrypted",
            "version": 2,
            "kdf": "scrypt",
            "salt": "AAAAAAAAAAAAAAAAAAAAAA==",
            "n": 2**30,
            "r": 8,
            "p": 1,
        }
    ).encode()
    archive = b"ADHDHUB1" + len(meta).to_bytes(4, "big") + meta + b"not-a-fernet-token"
    with pytest.raises(ValueError, match="KDF parameters"):
        decrypt_backup(archive, "any")


def test_backup_cli_prompts_without_putting_passphrase_in_arguments(monkeypatch):
    import getpass
    import sys

    from adhd_hub.cli import _backup_passphrase, build_parser

    parser = build_parser()
    commands = [("export",), ("import", "archive.enc")]
    for command in commands:
        args = parser.parse_args([*command, "--prompt-passphrase"])
        assert args.passphrase is None
        monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
        with pytest.raises(SystemExit, match="requires an interactive terminal"):
            _backup_passphrase(args)
        monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
        monkeypatch.setattr(getpass, "getpass", lambda _: "disposable archive passphrase")
        assert _backup_passphrase(args) == "disposable archive passphrase"
