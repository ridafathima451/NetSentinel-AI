from contextlib import contextmanager
from io import BytesIO
import os
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Iterator
from urllib.parse import quote

import httpx

from app.core.config import Settings, settings


class StorageError(RuntimeError):
    pass


class StorageNotFoundError(StorageError):
    pass


class StoragePathError(StorageError):
    pass


class FileStorage:
    """Local filesystem storage for development and private Supabase Storage for production."""

    def __init__(self, config: Settings = settings):
        self.settings = config

    def validate_configuration(self) -> None:
        if self.is_remote:
            self._credentials()

    @property
    def is_remote(self) -> bool:
        return self.settings.STORAGE_BACKEND == "supabase"

    def _credentials(self) -> tuple[str, str, str]:
        url = self.settings.SUPABASE_URL
        key = self.settings.SUPABASE_SERVICE_ROLE_KEY
        bucket = self.settings.SUPABASE_STORAGE_BUCKET
        if not url or not key or not bucket:
            raise StorageError(
                "Supabase storage requires SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, "
                "and SUPABASE_STORAGE_BUCKET."
            )
        return url.rstrip("/"), key, bucket

    def _headers(self, key: str) -> dict[str, str]:
        return {
            "apikey": key,
            "Authorization": f"Bearer {key}",
        }

    def _object_url(self, url: str, bucket: str, object_key: str, access: str = "") -> str:
        prefix = f"/storage/v1/object/{access}" if access else "/storage/v1/object/"
        return f"{url}{prefix}{quote(bucket, safe='')}/{quote(object_key, safe='/')}"

    @staticmethod
    def _parse_location(location: str) -> tuple[str, str] | None:
        if not location.startswith("supabase://"):
            return None
        bucket, separator, object_key = location[len("supabase://"):].partition("/")
        object_parts = object_key.replace("\\", "/").split("/")
        if (
            not separator
            or not bucket
            or not object_key
            or any(part in {"", ".", ".."} for part in object_parts)
        ):
            raise StoragePathError("Stored file is outside configured storage.")
        return bucket, object_key

    def _local_path(self, object_key: str) -> Path:
        normalized_key = object_key.replace("\\", "/")
        raw_parts = normalized_key.split("/")
        parts = PurePosixPath(normalized_key).parts
        if (
            not normalized_key
            or len(parts) < 2
            or any(part in {"", "..", "."} for part in raw_parts)
        ):
            raise StorageError("Invalid local storage key.")
        roots = {
            "uploads": self.settings.UPLOAD_DIR,
            "models": self.settings.MODELS_DIR,
            "reports": self.settings.REPORTS_DIR,
            "samples": self.settings.SAMPLES_DIR,
        }
        root = roots.get(parts[0])
        if root is None:
            raise StorageError("Unsupported local storage key.")
        return self._resolve_under_root(root.joinpath(*parts[1:]), root)

    @staticmethod
    def _resolve_under_root(path: Path, root: Path) -> Path:
        try:
            absolute_root = Path(os.path.abspath(root))
            absolute_path = Path(os.path.abspath(path))
            relative_parts = absolute_path.relative_to(absolute_root).parts
            if absolute_root.is_symlink():
                raise StoragePathError("Stored file is outside configured storage.")
            current_path = absolute_root
            for part in relative_parts:
                current_path = current_path / part
                if current_path.is_symlink():
                    raise StoragePathError("Stored file is outside configured storage.")

            resolved_root = absolute_root.resolve(strict=False)
            resolved_path = absolute_path.resolve(strict=False)
            resolved_path.relative_to(resolved_root)
            if resolved_path == resolved_root:
                raise StoragePathError("Stored file is outside configured storage.")
            return resolved_path
        except StoragePathError:
            raise
        except (OSError, RuntimeError, ValueError) as exc:
            raise StoragePathError("Stored file is outside configured storage.") from exc

    def _local_roots(self, area: str | None = None) -> tuple[Path, ...]:
        area_roots = {
            "uploads": Path(self.settings.UPLOAD_DIR),
            "models": Path(self.settings.MODELS_DIR),
            "reports": Path(self.settings.REPORTS_DIR),
            "samples": Path(self.settings.SAMPLES_DIR),
        }
        if area is not None:
            root = area_roots.get(area)
            if root is None:
                raise StoragePathError("Stored file is outside configured storage.")
            return (root,)
        return (Path(self.settings.DATA_DIR), *area_roots.values())

    def _local_location(self, location: str, area: str | None = None) -> Path:
        candidate = Path(location)
        normalized_location = location.replace("\\", "/")
        if (
            not candidate.is_absolute()
            or any(part in {".", ".."} for part in normalized_location.split("/"))
        ):
            raise StoragePathError("Stored file is outside configured storage.")
        for root in self._local_roots(area):
            try:
                return self._resolve_under_root(candidate, root)
            except StoragePathError:
                continue
        raise StoragePathError("Stored file is outside configured storage.")

    def _remote_location(
        self, location: str, area: str | None = None
    ) -> tuple[str, str] | None:
        remote = self._parse_location(location)
        if remote is None:
            return None
        bucket, object_key = remote
        _, _, configured_bucket = self._credentials()
        if bucket != configured_bucket or (
            area is not None and object_key.split("/", 1)[0] != area
        ):
            raise StoragePathError("Stored file is outside configured storage.")
        return bucket, object_key

    def ensure_available(self, location: str, area: str | None = None) -> None:
        remote = self._remote_location(location, area)
        if remote is not None:
            bucket, object_key = remote
            url, service_key, _ = self._credentials()
            try:
                response = httpx.head(
                    self._object_url(url, bucket, object_key, "authenticated/"),
                    headers=self._headers(service_key),
                    timeout=30.0,
                )
            except httpx.HTTPError as exc:
                raise StorageError(
                    "Could not check the file in Supabase Storage."
                ) from exc
            if response.status_code == 404:
                raise StorageNotFoundError("Stored file was not found.")
            if not 200 <= response.status_code < 300:
                raise StorageError(
                    f"Supabase Storage could not check the file (HTTP {response.status_code})."
                )
            return
        if self.is_remote:
            raise StoragePathError("Stored file is outside configured storage.")
        path = self._local_location(location, area)
        if not path.is_file():
            raise StorageNotFoundError("Stored file was not found.")

    def dataset_availability(self, location: str) -> tuple[bool, str | None]:
        try:
            self.ensure_available(location)
        except StorageNotFoundError:
            return False, "Dataset file is missing from configured storage."
        except StoragePathError:
            return False, "Dataset file is outside the configured storage root."
        except StorageError:
            return False, "Dataset file is unavailable from configured storage."
        return True, None

    def persist_file(self, source: Path, object_key: str) -> str:
        if not self.is_remote:
            path = self._local_location(str(source))
            if not path.is_file():
                raise StorageNotFoundError("Stored file was not found.")
            return str(path)
        url, service_key, bucket = self._credentials()
        try:
            with source.open("rb") as content:
                response = httpx.post(
                    self._object_url(url, bucket, object_key),
                    headers={
                        **self._headers(service_key),
                        "Content-Type": "application/octet-stream",
                        "x-upsert": "false",
                    },
                    content=content,
                    timeout=120.0,
                )
        except httpx.HTTPError as exc:
            raise StorageError("Could not store the file in Supabase Storage.") from exc
        if response.status_code not in {200, 201}:
            raise StorageError(
                f"Supabase Storage rejected the upload (HTTP {response.status_code})."
            )
        return f"supabase://{bucket}/{object_key}"

    def persist_bytes(self, content: bytes, object_key: str) -> str:
        if not self.is_remote:
            path = self._local_path(object_key)
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                with path.open("xb") as destination:
                    destination.write(content)
            except FileExistsError as exc:
                raise StorageError("A file already exists at the requested storage key.") from exc
            return str(path)
        url, service_key, bucket = self._credentials()
        try:
            response = httpx.post(
                self._object_url(url, bucket, object_key),
                headers={
                    **self._headers(service_key),
                    "Content-Type": "application/octet-stream",
                    "x-upsert": "false",
                },
                content=content,
                timeout=120.0,
            )
        except httpx.HTTPError as exc:
            raise StorageError("Could not store the file in Supabase Storage.") from exc
        if response.status_code not in {200, 201}:
            raise StorageError(
                f"Supabase Storage rejected the upload (HTTP {response.status_code})."
            )
        return f"supabase://{bucket}/{object_key}"

    def read_bytes(self, location: str, area: str | None = None) -> bytes:
        remote = self._remote_location(location, area)
        if remote is None:
            if self.is_remote:
                raise StoragePathError("Stored file is outside configured storage.")
            path = self._local_location(location, area)
            try:
                return path.read_bytes()
            except (FileNotFoundError, IsADirectoryError) as exc:
                raise StorageNotFoundError("Stored file was not found.") from exc
            except OSError as exc:
                raise StorageError("Could not retrieve the file from local storage.") from exc
        bucket, object_key = remote
        url, service_key, _ = self._credentials()
        try:
            response = httpx.get(
                self._object_url(url, bucket, object_key, "authenticated/"),
                headers=self._headers(service_key),
                timeout=120.0,
            )
        except httpx.HTTPError as exc:
            raise StorageError("Could not retrieve the file from Supabase Storage.") from exc
        if response.status_code == 404:
            raise StorageNotFoundError("Stored file was not found.")
        if response.status_code >= 400:
            raise StorageError(
                f"Supabase Storage could not retrieve the file (HTTP {response.status_code})."
            )
        return response.content

    @contextmanager
    def open_binary(self, location: str) -> Iterator[BinaryIO]:
        remote = self._remote_location(location)
        if remote is None:
            if self.is_remote:
                raise StoragePathError("Stored file is outside configured storage.")
            path = self._local_location(location)
            try:
                with path.open("rb") as source:
                    yield source
            except FileNotFoundError as exc:
                raise StorageNotFoundError("Stored file was not found.") from exc
            except OSError as exc:
                raise StorageError("Could not retrieve the file from local storage.") from exc
            return
        content = BytesIO(self.read_bytes(location))
        try:
            yield content
        finally:
            content.close()

    def delete(self, location: str) -> None:
        remote = self._remote_location(location)
        if remote is None:
            if self.is_remote:
                raise StoragePathError("Stored file is outside configured storage.")
            path = self._local_location(location)
            path.unlink(missing_ok=True)
            return
        bucket, object_key = remote
        url, service_key, _ = self._credentials()
        try:
            response = httpx.delete(
                f"{url}/storage/v1/object/{quote(bucket, safe='')}",
                headers=self._headers(service_key),
                json={"prefixes": [object_key]},
                timeout=30.0,
            )
        except httpx.HTTPError as exc:
            raise StorageError("Could not delete the file from Supabase Storage.") from exc
        if response.status_code >= 400:
            raise StorageError(
                f"Supabase Storage rejected the delete request (HTTP {response.status_code})."
            )


storage = FileStorage()
