import io
import json
import zipfile
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import DateTime, Table

from app.core.database import Base
from app.services.storage import storage_service

# Топологічний порядок таблиць за зовнішніми ключами
BACKUP_TABLE_ORDER: tuple[str, ...] = (
    "users",
    "products",
    "checklists",
    "requirements",
    "test_protocols",
    "measurements",
    "evidences",
    "document_versions",
    "approvals",
    "dossiers",
    "llm_review_logs",
    "audit_logs",
)


def _get_fernet(encryption_key: str) -> Fernet:
    if not encryption_key:
        raise RuntimeError(
            "BACKUP_ENCRYPTION_KEY не задано у змінних середовища (.env)"
        )
    try:
        return Fernet(encryption_key.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise RuntimeError(
            "Некоректний формат BACKUP_ENCRYPTION_KEY (очікується ключ Fernet)"
        ) from exc


def serialize_value(value: Any) -> Any:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    return value


def deserialize_row(table: Table, raw_row: dict[str, Any]) -> dict[str, Any]:
    parsed: dict[str, Any] = {}
    for col in table.columns:
        if col.name not in raw_row:
            continue
        val = raw_row[col.name]
        if val is not None and isinstance(col.type, DateTime) and isinstance(val, str):
            dt = datetime.fromisoformat(val)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            val = dt
        parsed[col.name] = val
    return parsed


def build_encrypted_backup(
    tables_data: dict[str, list[dict[str, Any]]],
    encryption_key: str,
) -> tuple[bytes, str, str]:
    """Повертає (encrypted_bytes, sha256_encrypted, sha256_plain_zip)."""
    fernet = _get_fernet(encryption_key)
    tables_bytes = json.dumps(tables_data, ensure_ascii=False, indent=2).encode("utf-8")
    tables_sha256 = storage_service.compute_sha256(tables_bytes)

    meta = {
        "format_version": 2,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "tables_sha256": tables_sha256,
        "counts": {name: len(rows) for name, rows in tables_data.items()},
    }
    meta_bytes = json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("backup_meta.json", meta_bytes)
        zf.writestr("tables.json", tables_bytes)

    plain_zip = buf.getvalue()
    plain_sha256 = storage_service.compute_sha256(plain_zip)
    encrypted = fernet.encrypt(plain_zip)
    encrypted_sha256 = storage_service.compute_sha256(encrypted)
    return encrypted, encrypted_sha256, plain_sha256


def parse_encrypted_backup(
    encrypted_bytes: bytes,
    encryption_key: str,
) -> tuple[dict[str, list[dict[str, Any]]], str]:
    """Розшифровує ZIP-копію, перевіряє цілісність tables_sha256 та повертає (tables_data, plain_sha256)."""
    fernet = _get_fernet(encryption_key)
    try:
        plain_zip = fernet.decrypt(encrypted_bytes)
    except InvalidToken as exc:
        raise ValueError(
            "Не вдалося розшифрувати резервну копію: невірний ключ або пошкоджений файл"
        ) from exc

    plain_sha256 = storage_service.compute_sha256(plain_zip)
    try:
        with zipfile.ZipFile(io.BytesIO(plain_zip), mode="r") as zf:
            names = set(zf.namelist())
            if "backup_meta.json" not in names or "tables.json" not in names:
                raise ValueError(
                    "Некоректна структура архіву: відсутні backup_meta.json або tables.json"
                )
            meta = json.loads(zf.read("backup_meta.json").decode("utf-8"))
            tables_bytes = zf.read("tables.json")
    except zipfile.BadZipFile as exc:
        raise ValueError("Розшифрований файл не є коректним ZIP-архівом") from exc

    actual_tables_hash = storage_service.compute_sha256(tables_bytes)
    if meta.get("tables_sha256") != actual_tables_hash:
        raise ValueError(
            "Порушення цілісності резервної копії: SHA-256 tables.json не збігається"
        )

    tables_data = json.loads(tables_bytes.decode("utf-8"))
    if not isinstance(tables_data, dict):
        raise ValueError("Некоректний формат tables.json")

    for name in tables_data:
        if name not in Base.metadata.tables:
            raise ValueError(f"Невідома таблиця в резервній копії: {name}")

    return tables_data, plain_sha256
