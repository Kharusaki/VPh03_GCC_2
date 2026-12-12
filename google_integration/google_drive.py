"""Google Drive module (service account + OAuth2 helpers).

Service account is used for reading/creating/deleting files on Drive.
OAuth2 (client secret JSON) is used for actions on behalf of a personal account
(e.g. creating Google Sheets/Docs owned by the user).

Credentials paths are taken from arguments or environment variables:
    GOOGLE_SERVICE_ACCOUNT_FILE / GOOGLE_APPLICATION_CREDENTIALS
    GOOGLE_OAUTH_CLIENT_SECRET_FILE
"""

from __future__ import annotations

import os
import socket
from pathlib import Path
from typing import Any, Optional

import requests
from google.auth.exceptions import GoogleAuthError
from google.oauth2.credentials import Credentials as OAuthCredentials
from google.oauth2.service_account import Credentials as ServiceAccountCredentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from .credentials import find_credentials_file, is_oauth_client_secret, is_service_account

DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive"]
SHEETS_SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
DOCS_SCOPES = ["https://www.googleapis.com/auth/documents"]
# Combined scopes for OAuth (create sheets/docs on Drive as user)
OAUTH_SCOPES = [
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/documents",
]

DEFAULT_SERVICE_ACCOUNT_FILE = "service_account.json"


class GoogleDriveError(RuntimeError):
    """Readable Drive error."""


class _TimeoutSession(requests.Session):
    """requests session with a sane default timeout (google-auth sets none)."""

    def __init__(self, timeout: float = 15.0) -> None:
        super().__init__()
        self._timeout = timeout

    def request(self, *args: Any, **kwargs: Any) -> requests.Response:
        kwargs.setdefault("timeout", self._timeout)
        return super().request(*args, **kwargs)


def _ensure_google_reachable(host: str = "oauth2.googleapis.com", port: int = 443, timeout: float = 4.0) -> None:
    """Fail fast when Google is unreachable instead of hanging on a socket timeout."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
    except OSError as exc:
        raise GoogleDriveError(
            "Google недоступен: нет соединения с oauth2.googleapis.com "
            "(нет интернета, прокси/VPN или доступ заблокирован). "
            "CRM работает без Google: данные хранятся локально, отчёты можно сохранять в CSV."
        ) from exc


def _resolve_service_account_path(credentials_path: str | Path | None) -> Path:
    return find_credentials_file(
        ("service_account.json", "*service*account*.json", "credentials*.json"),
        explicit=credentials_path,
        env_names=("GOOGLE_SERVICE_ACCOUNT_FILE", "GOOGLE_APPLICATION_CREDENTIALS"),
        description="JSON-ключ сервисного аккаунта",
        content_check=is_service_account,
    )


def _resolve_oauth_client_secret_path(path: str | Path | None) -> Path:
    return find_credentials_file(
        ("client_secret*.json", "client_secrets*.json"),
        explicit=path,
        env_names=("GOOGLE_OAUTH_CLIENT_SECRET_FILE",),
        description="OAuth client secret JSON",
        content_check=is_oauth_client_secret,
    )


def get_oauth_credentials(
    client_secret_path: str | Path | None = None,
    token_path: str | Path | None = None,
    scopes: Optional[list[str]] = None,
) -> OAuthCredentials:
    """Get OAuth2 user credentials. Reuses/refreshes token; runs local flow if needed."""
    scopes = scopes or OAUTH_SCOPES

    # Resolve the token first: a valid saved token is sufficient for export,
    # even when the client-secret file is not mounted (Docker use case).
    if token_path:
        token_file = Path(token_path)
    else:
        secret_path = _resolve_oauth_client_secret_path(client_secret_path)
        token_file = secret_path.parent / "config" / "google_oauth_token.json"
    token_file = token_file.resolve()
    token_file.parent.mkdir(parents=True, exist_ok=True)

    creds: Optional[OAuthCredentials] = None
    if token_file.is_file():
        try:
            creds = OAuthCredentials.from_authorized_user_file(str(token_file), scopes)
        except Exception:
            creds = None

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request(session=_TimeoutSession(15.0)))
        except Exception:
            creds = None

    if creds and creds.valid:
        # Refresh may have updated the token; persist it.
        try:
            token_file.write_text(creds.to_json(), encoding="utf-8")
        except Exception:
            pass
        return creds

    # No usable token: only now we need the client secret for the browser flow.
    secret_path = _resolve_oauth_client_secret_path(client_secret_path)
    _ensure_google_reachable()
    flow = InstalledAppFlow.from_client_secrets_file(str(secret_path), scopes)
    try:
        # Local server flow opens browser for user consent (bounded wait).
        # Inside a container set GOOGLE_OAUTH_TIMEOUT to fail fast.
        timeout_seconds = int(os.environ.get("GOOGLE_OAUTH_TIMEOUT", "180"))
        creds = flow.run_local_server(port=0, timeout_seconds=timeout_seconds)
    except Exception as exc:
        raise GoogleDriveError(
            "Не удалось завершить вход в Google (браузер закрыт, истекло время ожидания "
            "или нет доступа к googleapis.com). CRM продолжает работать локально без Google."
        ) from exc
    token_file.write_text(creds.to_json(), encoding="utf-8")
    return creds


class GoogleDriveClient:
    """Drive client using a service account (for read/create/delete files)."""

    def __init__(
        self,
        credentials_path: str | Path | None = None,
        scopes: Optional[list[str]] = None,
        service: Any | None = None,
    ) -> None:
        self.scopes = scopes or DRIVE_SCOPES
        self.credentials_path: Optional[Path] = None
        if service is not None:
            self.service = service
            return
        self.credentials_path = _resolve_service_account_path(credentials_path)
        self.service = self._build_service()

    def _build_service(self) -> Any:
        try:
            credentials = ServiceAccountCredentials.from_service_account_file(
                str(self.credentials_path), scopes=self.scopes
            )
            return build("drive", "v3", credentials=credentials, cache_discovery=False)
        except (GoogleAuthError, ValueError) as exc:
            raise GoogleDriveError(f"Failed to authorize service account: {exc}") from exc

    def _execute(self, request: Any, action: str) -> Any:
        try:
            return request.execute()
        except HttpError as exc:
            status = getattr(exc.resp, "status", None)
            raise GoogleDriveError(f"Drive API error during {action} (status={status}): {exc}") from exc

    def list_files(self, folder_id: Optional[str] = None, page_size: int = 100) -> list[dict[str, Any]]:
        q = "trashed = false"
        if folder_id:
            q = f"'{folder_id}' in parents and trashed = false"
        result = self._execute(
            self.service.files().list(
                q=q,
                pageSize=page_size,
                fields="files(id,name,mimeType,webViewLink,createdTime,modifiedTime)",
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            ),
            "list_files",
        )
        return list(result.get("files", []))

    def get_file(self, file_id: str) -> dict[str, Any]:
        return self._execute(
            self.service.files().get(
                fileId=file_id,
                fields="id,name,mimeType,webViewLink,parents,createdTime,modifiedTime",
                supportsAllDrives=True,
            ),
            "get_file",
        )

    def create_file(
        self,
        name: str,
        mime_type: str = "application/vnd.google-apps.spreadsheet",
        folder_id: Optional[str] = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"name": name, "mimeType": mime_type}
        if folder_id:
            body["parents"] = [folder_id]
        return self._execute(
            self.service.files().create(
                body=body,
                fields="id,name,mimeType,webViewLink,parents",
                supportsAllDrives=True,
            ),
            "create_file",
        )

    def delete_file(self, file_id: str) -> bool:
        self._execute(
            self.service.files().delete(fileId=file_id, supportsAllDrives=True),
            "delete_file",
        )
        return True


class GoogleOAuthDriveClient:
    """Drive client using OAuth2 user credentials (acts as the user)."""

    def __init__(self, credentials: OAuthCredentials) -> None:
        self.credentials = credentials
        self.service = build("drive", "v3", credentials=credentials, cache_discovery=False)

    def _execute(self, request: Any, action: str) -> Any:
        try:
            return request.execute()
        except HttpError as exc:
            status = getattr(exc.resp, "status", None)
            raise GoogleDriveError(f"Drive API error during {action} (status={status}): {exc}") from exc

    def create_file(
        self,
        name: str,
        mime_type: str,
        folder_id: Optional[str] = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"name": name, "mimeType": mime_type}
        if folder_id:
            body["parents"] = [folder_id]
        return self._execute(
            self.service.files().create(
                body=body,
                fields="id,name,mimeType,webViewLink,parents",
                supportsAllDrives=True,
            ),
            "create_file",
        )


class GoogleOAuthSheetsClient:
    """Sheets API client using OAuth2 user credentials (acts as the user)."""

    def __init__(self, credentials: OAuthCredentials) -> None:
        self.credentials = credentials
        self.service = build("sheets", "v4", credentials=credentials, cache_discovery=False)

    def _execute(self, request: Any, action: str) -> Any:
        try:
            return request.execute()
        except HttpError as exc:
            status = getattr(exc.resp, "status", None)
            raise GoogleDriveError(f"Sheets API error during {action} (status={status}): {exc}") from exc

    def create_spreadsheet(self, title: str, sheet_title: str = "Report") -> dict[str, Any]:
        body = {
            "properties": {"title": title},
            "sheets": [{"properties": {"title": sheet_title}}],
        }
        return self._execute(self.service.spreadsheets().create(body=body), "create_spreadsheet")


class GoogleOAuthDocsClient:
    """Docs API client using OAuth2 user credentials (acts as the user)."""

    def __init__(self, credentials: OAuthCredentials) -> None:
        self.credentials = credentials
        self.service = build("docs", "v1", credentials=credentials, cache_discovery=False)

    def _execute(self, request: Any, action: str) -> Any:
        try:
            return request.execute()
        except HttpError as exc:
            status = getattr(exc.resp, "status", None)
            raise GoogleDriveError(f"Docs API error during {action} (status={status}): {exc}") from exc

    def create_document(self, title: str) -> dict[str, Any]:
        return self._execute(self.service.documents().create(body={"title": title}), "create_document")
