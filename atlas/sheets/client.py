"""
atlas.sheets.client — thin wrapper over the Google Sheets API.

Exposes the four primitives the rest of the codebase needs:
  - values_get(cell)            → str
  - values_get_range(range_a1)  → list[list[Any]]
  - values_update(cell, value)  → None
  - values_append(range, rows)  → None

Authentication uses a service account JSON key whose path is in
GOOGLE_APPLICATION_CREDENTIALS. The SA must have edit access to the
master workbook.
"""

from __future__ import annotations

import logging
from typing import Any

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build

from atlas import config

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


class SheetsClient:
    """Wraps the Sheets API. One instance per process is fine."""

    def __init__(self, file_id: str | None = None):
        self.file_id = file_id or config.sheets_file_id()
        self._service = self._build_service()

    @classmethod
    def default(cls) -> "SheetsClient":
        """Convenience factory used by SheetsOperations."""
        return cls()

    # ----------------------------------------
    # Primitives
    # ----------------------------------------

    def values_get(self, cell: str) -> str:
        """Read a single cell. Returns the cell's value as a string."""
        result = (
            self._service.spreadsheets()
            .values()
            .get(spreadsheetId=self.file_id, range=cell)
            .execute()
        )
        values = result.get("values", [])
        if not values or not values[0]:
            return ""
        return values[0][0]

    def values_get_range(self, range_a1: str) -> list[list[Any]]:
        """Read a range. Returns a list of rows (each row is a list of cells)."""
        result = (
            self._service.spreadsheets()
            .values()
            .get(spreadsheetId=self.file_id, range=range_a1)
            .execute()
        )
        return result.get("values", [])

    def values_update(self, cell: str, value: Any) -> None:
        """Write a single cell. Caller is responsible for verify-on-use."""
        (
            self._service.spreadsheets()
            .values()
            .update(
                spreadsheetId=self.file_id,
                range=cell,
                valueInputOption="USER_ENTERED",
                body={"values": [[value]]},
            )
            .execute()
        )

    def values_append(self, range_a1: str, rows: list[list[Any]]) -> None:
        """Append rows to the bottom of a sheet range."""
        (
            self._service.spreadsheets()
            .values()
            .append(
                spreadsheetId=self.file_id,
                range=range_a1,
                valueInputOption="USER_ENTERED",
                insertDataOption="INSERT_ROWS",
                body={"values": rows},
            )
            .execute()
        )

    # ----------------------------------------
    # Internal
    # ----------------------------------------

    def _build_service(self):
        creds = Credentials.from_service_account_file(
            self._cred_path(), scopes=SCOPES
        )
        return build("sheets", "v4", credentials=creds, cache_discovery=False)

    @staticmethod
    def _cred_path() -> str:
        import os
        path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
        if not path:
            raise config.ConfigError(
                "GOOGLE_APPLICATION_CREDENTIALS env var is required"
            )
        return path
