from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import time

from .config import RunConfig, WatchConfig
from .models import LogObject
from .oci_client import ObjectStorageService


DEFAULT_LOG_SUFFIXES = (".log", ".txt", ".out", ".err", ".gz")


class LogWatchTimeoutError(TimeoutError):
    """Raised when no candidate log arrives in time."""


@dataclass(slots=True)
class LogWatcher:
    service: ObjectStorageService
    watch: WatchConfig

    def wait_for_log(self, run: RunConfig) -> LogObject:
        namespace = run.namespace or self.service.get_namespace()
        deadline = time.monotonic() + self.watch.timeout_seconds

        while time.monotonic() <= deadline:
            candidates = self.find_candidates(namespace, run)
            if candidates:
                return candidates[-1]
            time.sleep(self.watch.poll_interval_seconds)

        raise LogWatchTimeoutError(
            f"Timed out after {self.watch.timeout_seconds}s waiting for logs in {namespace}/{run.bucket}/{run.prefix}"
        )

    def find_candidates(self, namespace: str, run: RunConfig) -> list[LogObject]:
        objects = self.service.list_objects(namespace, run.bucket, run.prefix)
        filtered = [item for item in objects if self._is_candidate(item, run)]
        return sorted(filtered, key=self._sort_key)

    def download(self, run: RunConfig, log_object: LogObject) -> Path:
        if self.service.uses_bulk_download:
            return self._bulk_download_and_resolve(run, log_object)

        root = Path(self.watch.download_root).expanduser()
        destination = root / run.job_id / log_object.name
        downloaded = self.service.download_object(log_object.namespace, log_object.bucket, log_object.name, destination)
        log_object.local_path = downloaded
        return downloaded

    def _bulk_download_and_resolve(self, run: RunConfig, log_object: LogObject) -> Path:
        root = Path(self.watch.download_root).expanduser()
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        destination = root / run.job_id / "bulk-download" / timestamp
        self.service.bulk_download_prefix(log_object.namespace, log_object.bucket, run.prefix, destination)

        resolved = self._resolve_downloaded_file(destination, run, log_object)
        log_object.local_path = resolved
        return resolved

    @staticmethod
    def _sort_key(item: LogObject) -> tuple[datetime, str]:
        return (item.time_modified or datetime.min.replace(tzinfo=timezone.utc), item.name)

    @staticmethod
    def _is_candidate(item: LogObject, run: RunConfig) -> bool:
        filename = Path(item.name).name
        if run.expected_log_filename and filename != run.expected_log_filename:
            return False
        if run.name_contains and not all(token.lower() in item.name.lower() for token in run.name_contains):
            return False
        if run.expected_log_filename:
            return True
        return filename.lower().endswith(DEFAULT_LOG_SUFFIXES)

    def _resolve_downloaded_file(self, download_root: Path, run: RunConfig, log_object: LogObject) -> Path:
        exact_matches: list[tuple[int, float, Path]] = []
        fallback_matches: list[tuple[float, Path]] = []
        object_name = log_object.name
        object_basename = Path(object_name).name

        for path in download_root.rglob("*"):
            if not path.is_file():
                continue

            relative_name = path.relative_to(download_root).as_posix()
            modified = path.stat().st_mtime

            if relative_name == object_name:
                exact_matches.append((3, modified, path))
                continue
            if relative_name.endswith(object_name):
                exact_matches.append((2, modified, path))
                continue
            if path.name == object_basename:
                exact_matches.append((1, modified, path))
                continue
            if self._is_local_candidate(path, run):
                fallback_matches.append((modified, path))

        if exact_matches:
            return max(exact_matches, key=lambda item: (item[0], item[1]))[2]
        if fallback_matches:
            return max(fallback_matches, key=lambda item: item[0])[1]

        raise FileNotFoundError(
            f"Bulk download completed, but the expected log file for '{object_name}' was not found under {download_root}"
        )

    @staticmethod
    def _is_local_candidate(path: Path, run: RunConfig) -> bool:
        relative = path.as_posix().lower()
        name = path.name.lower()
        if run.expected_log_filename and path.name != run.expected_log_filename:
            return False
        if run.name_contains and not all(token.lower() in relative for token in run.name_contains):
            return False
        if run.expected_log_filename:
            return True
        return name.endswith(DEFAULT_LOG_SUFFIXES)
