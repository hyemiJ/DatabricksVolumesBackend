"""Standalone `DatabricksVolumesBackend` for Unity Catalog Volumes.

Uses the Databricks SDK (`databricks-sdk`) FilesApi to perform file operations
on Unity Catalog Volumes via REST API. Designed for Model Serving containers
and other environments where `dbutils` is unavailable.

No external `deepagents` package dependency required.
All protocol types and utility functions are inlined.

Authentication:
    - Model Serving endpoints: automatic auth via built-in credentials
    - External environments: set DATABRICKS_HOST and DATABRICKS_TOKEN env vars
    - Or pass a pre-configured WorkspaceClient instance
"""

from __future__ import annotations

import abc
import base64
import io
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Final, Literal, NotRequired

import wcmatch.glob as wcglob
from typing_extensions import TypedDict

if TYPE_CHECKING:
    from databricks.sdk import WorkspaceClient

logger = logging.getLogger(__name__)


# ======================================================================
# Inlined protocol types (originally from deepagents.backends.protocol)
# ======================================================================

FileOperationError = Literal[
    "file_not_found", "permission_denied", "is_directory", "invalid_path",
]

FILE_NOT_FOUND: Final = "file_not_found"
PERMISSION_DENIED: Final = "permission_denied"
IS_DIRECTORY: Final = "is_directory"
INVALID_PATH: Final = "invalid_path"


class FileInfo(TypedDict):
    path: str
    is_dir: NotRequired[bool]
    size: NotRequired[int]
    modified_at: NotRequired[str]


class GrepMatch(TypedDict):
    path: str
    line: int
    text: str


class FileData(TypedDict):
    content: str
    encoding: str
    created_at: NotRequired[str]
    modified_at: NotRequired[str]


@dataclass
class ReadResult:
    error: str | None = None
    file_data: FileData | None = None


@dataclass
class WriteResult:
    error: str | None = None
    path: str | None = None


@dataclass
class EditResult:
    error: str | None = None
    path: str | None = None
    occurrences: int | None = None


@dataclass
class LsResult:
    error: str | None = None
    entries: list[FileInfo] | None = None


@dataclass
class GrepResult:
    error: str | None = None
    matches: list[GrepMatch] | None = None


@dataclass
class GlobResult:
    error: str | None = None
    matches: list[FileInfo] | None = None


@dataclass
class FileUploadResponse:
    path: str
    error: FileOperationError | None = None


@dataclass
class FileDownloadResponse:
    path: str
    content: bytes | None = None
    error: FileOperationError | None = None


class BackendProtocol(abc.ABC):
    """Minimal protocol for pluggable file-storage backends."""

    def ls(self, path: str) -> LsResult:
        raise NotImplementedError

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        raise NotImplementedError

    def write(self, file_path: str, content: str) -> WriteResult:
        raise NotImplementedError

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        raise NotImplementedError

    def grep(self, pattern: str, path: str | None = None, glob: str | None = None) -> GrepResult:
        raise NotImplementedError

    def glob(self, pattern: str, path: str = "/") -> GlobResult:
        raise NotImplementedError

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        raise NotImplementedError

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        raise NotImplementedError


# ======================================================================
# Inlined utility functions (originally from deepagents.backends.utils)
# ======================================================================

_EXTENSION_TO_FILE_TYPE: dict[str, str] = {
    ".png": "image", ".jpeg": "image", ".jpg": "image", ".webp": "image",
    ".gif": "image", ".heic": "image", ".heif": "image",
    ".mp4": "video", ".mpeg": "video", ".mov": "video", ".avi": "video",
    ".wav": "audio", ".mp3": "audio", ".aac": "audio", ".ogg": "audio", ".flac": "audio",
    ".pdf": "file", ".zip": "file", ".tar": "file", ".gz": "file",
    ".exe": "file", ".bin": "file", ".dll": "file", ".so": "file",
    ".whl": "file", ".jar": "file", ".class": "file",
}


def _get_file_type(file_path: str) -> str:
    _, ext = os.path.splitext(file_path)
    return _EXTENSION_TO_FILE_TYPE.get(ext.lower(), "text")


def check_empty_content(content: str) -> str | None:
    if not content or not content.strip():
        return "System reminder: File exists but has empty contents"
    return None


def perform_string_replacement(
    content: str, old_string: str, new_string: str, replace_all: bool,
) -> tuple[str, int] | str:
    if old_string == new_string:
        return "old_string and new_string are identical - no edit needed."
    count = content.count(old_string)
    if count == 0:
        return "old_string not found in file. Make sure it matches exactly."
    if not replace_all and count > 1:
        return (
            f"Found {count} occurrences of old_string. "
            "Use replace_all=True to replace all, or provide a more specific string."
        )
    new_content = content.replace(old_string, new_string) if replace_all else content.replace(old_string, new_string, 1)
    return (new_content, count if replace_all else 1)


# ======================================================================
# Constants
# ======================================================================

_WCMATCH_FLAGS = wcglob.BRACE | wcglob.GLOBSTAR


# ======================================================================
# DatabricksVolumesBackend
# ======================================================================


class DatabricksVolumesBackend(BackendProtocol):
    """Backend for Databricks Unity Catalog Volumes via SDK FilesApi.

    Examples:
        ```python
        from databricks_volumes import DatabricksVolumesBackend

        backend = DatabricksVolumesBackend(
            volume_path="/Volumes/my_catalog/my_schema/my_volume",
        )
        print(backend.ls("/"))
        ```
    """

    def __init__(
        self,
        volume_path: str,
        workspace_client: WorkspaceClient | None = None,
        max_file_size_mb: int = 10,
    ) -> None:
        if not volume_path.startswith("/Volumes/"):
            raise ValueError(f"volume_path must start with '/Volumes/': {volume_path}")
        parts = volume_path.strip("/").split("/")
        if len(parts) < 4:
            raise ValueError(f"volume_path must be '/Volumes/<catalog>/<schema>/<volume>', got: {volume_path}")

        self.volume_path = volume_path.rstrip("/")
        self.max_file_size_bytes = max_file_size_mb * 1024 * 1024

        if workspace_client is not None:
            self._client = workspace_client
        else:
            from databricks.sdk import WorkspaceClient
            self._client = WorkspaceClient()

    # ---------- path helpers ----------

    def _resolve_path(self, key: str) -> str:
        if ".." in PurePosixPath(key).parts or key.startswith("~"):
            raise ValueError("Path traversal not allowed")
        if key.startswith("/Volumes/"):
            if not key.startswith(self.volume_path):
                raise ValueError(f"Path '{key}' is outside volume: {self.volume_path}")
            return key
        clean = key.lstrip("/")
        return f"{self.volume_path}/{clean}" if clean else self.volume_path

    def _to_virtual_path(self, full_path: str) -> str:
        if full_path.startswith(self.volume_path):
            rel = full_path[len(self.volume_path):]
            return rel if rel.startswith("/") else ("/" + rel if rel else "/")
        return full_path

    # ---------- ls ----------

    def ls(self, path: str) -> LsResult:
        try:
            dir_path = self._resolve_path(path)
        except ValueError as e:
            return LsResult(error=str(e), entries=[])
        results: list[FileInfo] = []
        try:
            for item in self._client.files.list_directory_contents(dir_path):
                virt = self._to_virtual_path(item.path)
                is_dir = item.is_directory or False
                entry: FileInfo = {
                    "path": (virt + "/") if is_dir and not virt.endswith("/") else virt,
                    "is_dir": is_dir,
                }
                if item.file_size is not None:
                    entry["size"] = int(item.file_size)
                if item.last_modified is not None:
                    entry["modified_at"] = datetime.fromtimestamp(item.last_modified / 1000, tz=timezone.utc).isoformat()
                results.append(entry)
        except Exception as e:
            return LsResult(error=f"Error listing '{path}': {_friendly_error(e)}", entries=[])
        results.sort(key=lambda x: x.get("path", ""))
        return LsResult(entries=results)

    # ---------- read ----------

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        try:
            resolved = self._resolve_path(file_path)
        except ValueError as e:
            return ReadResult(error=f"Error reading '{file_path}': {e}")
        try:
            raw: bytes = self._client.files.download(resolved).contents.read()
        except Exception as e:
            return ReadResult(error=f"Error reading '{file_path}': {_friendly_error(e)}")
        try:
            if _get_file_type(file_path) != "text":
                return ReadResult(file_data=FileData(content=base64.standard_b64encode(raw).decode("ascii"), encoding="base64"))
            content = raw.decode("utf-8")
            empty_msg = check_empty_content(content)
            if empty_msg:
                return ReadResult(file_data=FileData(content=empty_msg, encoding="utf-8"))
            lines = content.splitlines(keepends=True)
            if offset >= len(lines):
                return ReadResult(error=f"Line offset {offset} exceeds file length ({len(lines)} lines)")
            return ReadResult(file_data=FileData(content="".join(lines[offset:min(offset + limit, len(lines))]), encoding="utf-8"))
        except UnicodeDecodeError as e:
            return ReadResult(error=f"Error reading '{file_path}': {e}")

    # ---------- write ----------

    def write(self, file_path: str, content: str) -> WriteResult:
        try:
            resolved = self._resolve_path(file_path)
        except ValueError as e:
            return WriteResult(error=f"Error writing '{file_path}': {e}")
        try:
            try:
                self._client.files.get_metadata(resolved)
                return WriteResult(error=f"Cannot write to {file_path} because it already exists. Read and then make an edit, or write to a new path.")
            except Exception:
                pass
            parent = resolved.rsplit("/", 1)[0]
            if parent != self.volume_path:
                try:
                    self._client.files.create_directory(parent)
                except Exception:
                    pass
            self._client.files.upload(resolved, io.BytesIO(content.encode("utf-8")), overwrite=False)
            return WriteResult(path=file_path)
        except Exception as e:
            return WriteResult(error=f"Error writing '{file_path}': {_friendly_error(e)}")

    # ---------- edit ----------

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        try:
            resolved = self._resolve_path(file_path)
        except ValueError as e:
            return EditResult(error=f"Error editing '{file_path}': {e}")
        try:
            content = self._client.files.download(resolved).contents.read().decode("utf-8")
        except Exception as e:
            return EditResult(error=f"Error editing '{file_path}': {_friendly_error(e)}")
        old_string = old_string.replace("\r\n", "\n").replace("\r", "\n")
        new_string = new_string.replace("\r\n", "\n").replace("\r", "\n")
        result = perform_string_replacement(content, old_string, new_string, replace_all)
        if isinstance(result, str):
            return EditResult(error=result)
        new_content, occurrences = result
        try:
            self._client.files.upload(resolved, io.BytesIO(new_content.encode("utf-8")), overwrite=True)
            return EditResult(path=file_path, occurrences=int(occurrences))
        except Exception as e:
            return EditResult(error=f"Error editing '{file_path}': {_friendly_error(e)}")

    # ---------- grep ----------

    def grep(self, pattern: str, path: str | None = None, glob: str | None = None) -> GrepResult:
        try:
            base_path = self._resolve_path(path or "/")
        except ValueError:
            return GrepResult(matches=[])
        matches: list[GrepMatch] = []
        try:
            self._grep_recursive(base_path, pattern, glob, matches)
        except Exception as e:
            return GrepResult(error=f"Error searching: {_friendly_error(e)}", matches=matches)
        return GrepResult(matches=matches)

    def _grep_recursive(self, dir_path: str, pattern: str, include_glob: str | None, matches: list[GrepMatch]) -> None:
        try:
            contents = list(self._client.files.list_directory_contents(dir_path))
        except Exception:
            return
        for item in contents:
            if item.is_directory:
                self._grep_recursive(item.path, pattern, include_glob, matches)
                continue
            if include_glob:
                rel = self._to_virtual_path(item.path).lstrip("/")
                if not wcglob.globmatch(rel, include_glob, flags=_WCMATCH_FLAGS):
                    continue
            if item.file_size and item.file_size > self.max_file_size_bytes:
                continue
            if _get_file_type(item.path) != "text":
                continue
            try:
                text = self._client.files.download(item.path).contents.read().decode("utf-8")
            except Exception:
                continue
            virt = self._to_virtual_path(item.path)
            for line_num, line in enumerate(text.splitlines(), 1):
                if pattern in line:
                    matches.append({"path": virt, "line": line_num, "text": line})

    # ---------- glob ----------

    def glob(self, pattern: str, path: str = "/") -> GlobResult:
        if pattern.startswith("/"):
            pattern = pattern.lstrip("/")
        if ".." in PurePosixPath(pattern).parts:
            return GlobResult(error="Path traversal not allowed in glob pattern", matches=[])
        try:
            search_path = self._resolve_path(path)
        except ValueError as e:
            return GlobResult(error=str(e), matches=[])
        results: list[FileInfo] = []
        try:
            self._glob_recursive(search_path, pattern, results)
        except Exception as e:
            return GlobResult(error=f"Error in glob: {_friendly_error(e)}", matches=results)
        results.sort(key=lambda x: x.get("path", ""))
        return GlobResult(matches=results)

    def _glob_recursive(self, dir_path: str, pattern: str, results: list[FileInfo]) -> None:
        try:
            contents = list(self._client.files.list_directory_contents(dir_path))
        except Exception:
            return
        for item in contents:
            if item.is_directory:
                self._glob_recursive(item.path, pattern, results)
                continue
            virt = self._to_virtual_path(item.path).lstrip("/")
            if wcglob.globmatch(virt, pattern, flags=_WCMATCH_FLAGS):
                entry: FileInfo = {"path": "/" + virt, "is_dir": False}
                if item.file_size is not None:
                    entry["size"] = int(item.file_size)
                if item.last_modified is not None:
                    entry["modified_at"] = datetime.fromtimestamp(item.last_modified / 1000, tz=timezone.utc).isoformat()
                results.append(entry)

    # ---------- upload / download ----------

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        responses: list[FileUploadResponse] = []
        for path, content in files:
            try:
                resolved = self._resolve_path(path)
                parent = resolved.rsplit("/", 1)[0]
                if parent != self.volume_path:
                    try:
                        self._client.files.create_directory(parent)
                    except Exception:
                        pass
                self._client.files.upload(resolved, io.BytesIO(content), overwrite=True)
                responses.append(FileUploadResponse(path=path, error=None))
            except Exception as e:
                responses.append(FileUploadResponse(path=path, error=_map_sdk_exception(e)))
        return responses

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        responses: list[FileDownloadResponse] = []
        for path in paths:
            try:
                resolved = self._resolve_path(path)
                content = self._client.files.download(resolved).contents.read()
                responses.append(FileDownloadResponse(path=path, content=content, error=None))
            except Exception as e:
                responses.append(FileDownloadResponse(path=path, content=None, error=_map_sdk_exception(e)))
        return responses


# ======================================================================
# Module helpers
# ======================================================================


def _map_sdk_exception(exc: Exception) -> FileOperationError:
    cls_name = type(exc).__name__.lower()
    if "notfound" in cls_name:
        return FILE_NOT_FOUND
    if "permission" in cls_name or "forbidden" in cls_name:
        return PERMISSION_DENIED
    msg = str(exc).lower()
    if "not_found" in msg or "does not exist" in msg or "404" in msg:
        return FILE_NOT_FOUND
    if "permission" in msg or "forbidden" in msg or "unauthorized" in msg or "403" in msg:
        return PERMISSION_DENIED
    if "is a directory" in msg:
        return IS_DIRECTORY
    return INVALID_PATH


def _friendly_error(exc: Exception) -> str:
    msg = str(exc)
    return msg[:300] + "..." if len(msg) > 300 else msg
