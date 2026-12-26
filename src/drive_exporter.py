"""Export atomic Markdown/JSON snapshots and synchronize fixed files onto Google Drive."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import random
import tempfile
import time
from pathlib import Path
from typing import Any

import google_auth_httplib2
import httplib2
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from src.config import Settings
from src.models import WeeklySnapshot
from src.report_renderer import render_markdown_report

logger = logging.getLogger(__name__)

DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive"]
DRIVE_RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})


def atomic_write_text(target_path: Path, content: str, encoding: str = "utf-8") -> None:
    """Write text atomically via a same-directory temporary file and `os.replace`."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target_path.name}.",
        suffix=".tmp",
        dir=str(target_path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as fh:
            fh.write(content)
            fh.flush()
        os.replace(str(tmp_path), str(target_path))
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def export_snapshot_locally(
    snapshot: WeeklySnapshot,
    export_dir: Path,
    md_filename: str,
    json_filename: str,
) -> tuple[Path, Path]:
    """Write clean Markdown and JSON snapshot files atomically to local disk."""
    export_dir.mkdir(parents=True, exist_ok=True)
    md_path = export_dir / md_filename
    json_path = export_dir / json_filename

    md_content = render_markdown_report(snapshot)
    json_content = snapshot.model_dump_json(indent=2)

    atomic_write_text(md_path, md_content, encoding="utf-8")
    atomic_write_text(json_path, json_content, encoding="utf-8")

    logger.info("Saved local Markdown report to %s", md_path)
    logger.info("Saved local JSON snapshot to %s", json_path)
    return md_path, json_path


def _load_service_account_info(settings: Settings) -> dict[str, Any]:
    """Parse Google Service Account dictionary from raw/base64 JSON env or file path."""
    raw_secret = settings.gdrive_service_account_json.get_secret_value().strip()
    if raw_secret:
        if raw_secret.startswith("{"):
            return json.loads(raw_secret)
        decoded = base64.b64decode(raw_secret).decode("utf-8")
        return json.loads(decoded)

    if settings.gdrive_service_account_file:
        sa_path = settings.gdrive_service_account_file.expanduser()
        if sa_path.is_file():
            return json.loads(sa_path.read_text(encoding="utf-8"))

    raise ValueError("Unable to load Google Service Account credentials.")


class GoogleDriveExporter:
    """Uploads and overwrites fixed report files in a target Google Drive folder."""

    def __init__(
        self,
        settings: Settings,
        drive_service: Any | None = None,
        sleep_fn: Any = time.sleep,
    ) -> None:
        self.settings = settings
        self.folder_id = settings.gdrive_folder_id.strip()
        self.max_retries = settings.intervals_max_retries
        self._sleep = sleep_fn
        if drive_service is not None:
            self._service = drive_service
        else:
            sa_info = _load_service_account_info(settings)
            creds = service_account.Credentials.from_service_account_info(
                sa_info, scopes=DRIVE_SCOPES
            )
            authed_http = google_auth_httplib2.AuthorizedHttp(
                creds,
                http=httplib2.Http(timeout=settings.intervals_timeout_sec),
            )
            self._service = build(
                "drive", "v3", http=authed_http, cache_discovery=False
            )

    def _execute_with_retry(self, request_obj: Any, operation_desc: str) -> dict[str, Any]:
        """Execute a Google Drive API request with exponential backoff on 429/5xx & socket timeouts."""
        for attempt in range(self.max_retries + 1):
            try:
                return dict(request_obj.execute())
            except HttpError as exc:
                status = getattr(exc.resp, "status", 0)
                if status in DRIVE_RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                    delay = (1.0 * (2**attempt)) + random.uniform(0.05, 0.35)
                    logger.warning(
                        "Google Drive API HTTP %d on %s (attempt %d/%d). Retrying in %.2fs...",
                        status,
                        operation_desc,
                        attempt + 1,
                        self.max_retries + 1,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                raise
            except (TimeoutError, OSError) as exc:
                if attempt < self.max_retries:
                    delay = (1.0 * (2**attempt)) + random.uniform(0.05, 0.35)
                    logger.warning(
                        "Transient network error '%s' on Google Drive %s (attempt %d/%d). Retrying in %.2fs...",
                        exc,
                        operation_desc,
                        attempt + 1,
                        self.max_retries + 1,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                raise RuntimeError(
                    f"Google Drive network timeout/error during {operation_desc}: {exc}"
                ) from exc
        raise RuntimeError(f"Exhausted retries during Google Drive {operation_desc}")

    def upload_or_overwrite(
        self, local_path: Path, remote_filename: str, mime_type: str
    ) -> str:
        """Overwrite existing file by name in target Drive folder, or create if absent."""
        escaped_name = remote_filename.replace("\\", "\\\\").replace("'", "\\'")
        query = (
            f"'{self.folder_id}' in parents and "
            f"name = '{escaped_name}' and trashed = false"
        )
        search_req = self._service.files().list(
            q=query,
            spaces="drive",
            fields="files(id, name)",
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        )
        search_resp = self._execute_with_retry(search_req, f"list('{remote_filename}')")
        existing_files = search_resp.get("files", [])
        local_md5 = hashlib.md5(local_path.read_bytes()).hexdigest()
        media = MediaFileUpload(str(local_path), mimetype=mime_type, resumable=False)

        if existing_files:
            target_id = existing_files[0]["id"]
            update_req = self._service.files().update(
                fileId=target_id,
                media_body=media,
                supportsAllDrives=True,
                fields="id, name, md5Checksum, size, modifiedTime",
            )
            updated = self._execute_with_retry(update_req, f"update('{remote_filename}')")
            remote_md5 = updated.get("md5Checksum")
            if remote_md5 and str(remote_md5).lower() != local_md5.lower():
                raise RuntimeError(
                    f"Google Drive MD5 mismatch for '{remote_filename}': "
                    f"local={local_md5} != remote={remote_md5}"
                )
            logger.info(
                "Overwrote existing Google Drive file '%s' (md5=%s verified).",
                remote_filename,
                local_md5 if remote_md5 else f"{local_md5} [unreported]",
            )
            return str(updated["id"])

        try:
            create_req = self._service.files().create(
                body={"name": remote_filename, "parents": [self.folder_id]},
                media_body=media,
                supportsAllDrives=True,
                fields="id, name, md5Checksum, size, modifiedTime",
            )
            created = self._execute_with_retry(create_req, f"create('{remote_filename}')")
            remote_md5 = created.get("md5Checksum")
            if remote_md5 and str(remote_md5).lower() != local_md5.lower():
                raise RuntimeError(
                    f"Google Drive MD5 mismatch for '{remote_filename}': "
                    f"local={local_md5} != remote={remote_md5}"
                )
        except HttpError as exc:
            raw_body = (
                exc.content.decode("utf-8", errors="ignore")
                if getattr(exc, "content", None)
                else ""
            )
            if exc.resp.status == 403 and (
                "storageQuotaExceeded" in str(exc) or "storageQuotaExceeded" in raw_body
            ):
                raise RuntimeError(
                    f"Google Drive từ chối tạo mới '{remote_filename}' do Service Account không có quota riêng trên My Drive cá nhân. "
                    f"Hãy tạo sẵn 1 file trống trùng tên '{remote_filename}' trong thư mục Drive được chia sẻ bằng tài khoản Google cá nhân "
                    f"của bạn để Service Account ghi đè (files.update) vĩnh viễn không tốn quota."
                ) from exc
            raise

        logger.info(
            "Created new Google Drive file '%s' in target folder (md5=%s verified).",
            remote_filename,
            local_md5 if remote_md5 else f"{local_md5} [unreported]",
        )
        return str(created["id"])

    def publish_snapshot_files(self, md_path: Path, json_path: Path) -> dict[str, str]:
        """Upload both Markdown and JSON reports to the configured Google Drive folder."""
        md_id = self.upload_or_overwrite(
            local_path=md_path,
            remote_filename=self.settings.gdrive_report_md_filename,
            mime_type="text/markdown",
        )
        json_id = self.upload_or_overwrite(
            local_path=json_path,
            remote_filename=self.settings.gdrive_report_json_filename,
            mime_type="application/json",
        )
        return {"markdown_file_id": md_id, "json_file_id": json_id}
