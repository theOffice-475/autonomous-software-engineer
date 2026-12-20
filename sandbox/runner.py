"""Entrypoint for the isolated, disposable Python test container."""

import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath

MAX_FILES = 4000
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024


class InvalidArchive(Exception):
    pass


def extract_snapshot(archive_path: Path, destination: Path) -> None:
    root = None
    seen = set()
    total = 0
    with tarfile.open(archive_path, mode="r|gz") as archive:
        for count, member in enumerate(archive, start=1):
            if count > MAX_FILES:
                raise InvalidArchive("The snapshot has too many entries.")
            name = member.name
            path = PurePosixPath(name)
            if (
                not name
                or "\\" in name
                or path.is_absolute()
                or any(part in (".", "..") for part in name.split("/"))
                or not path.parts
            ):
                raise InvalidArchive("The snapshot contains an unsafe path.")
            if root is None:
                root = path.parts[0]
            if path.parts[0] != root:
                raise InvalidArchive("The snapshot has multiple root directories.")
            relative = path.parts[1:]
            if not relative:
                if not member.isdir():
                    raise InvalidArchive("The snapshot root is not a directory.")
                continue
            if ".git" in (part.lower() for part in relative):
                raise InvalidArchive("The snapshot contains Git metadata.")
            if relative in seen:
                raise InvalidArchive("The snapshot contains duplicate paths.")
            seen.add(relative)
            target = destination.joinpath(*relative)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                total += member.size
                if member.size < 0 or member.size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
                    raise InvalidArchive("The snapshot exceeds extraction limits.")
                target.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    raise InvalidArchive("A snapshot file could not be read.")
                with source, target.open("xb") as output:
                    shutil.copyfileobj(source, output, length=64 * 1024)
            else:
                raise InvalidArchive("The snapshot contains a link or unsupported entry.")
    if not seen:
        raise InvalidArchive("The snapshot is empty.")


def main() -> int:
    try:
        extract_snapshot(Path("/input/snapshot.tar.gz"), Path("/workspace"))
    except (InvalidArchive, OSError, tarfile.TarError) as exc:
        print(f"Snapshot rejected: {exc}", flush=True)
        return 10

    patch = subprocess.run(
        ["git", "apply", "--check", "/input/proposal.diff"],
        cwd="/workspace",
        check=False,
    )
    if patch.returncode != 0:
        print("The proposal does not apply to this snapshot.", flush=True)
        return 11
    patch = subprocess.run(
        ["git", "apply", "/input/proposal.diff"],
        cwd="/workspace",
        check=False,
    )
    if patch.returncode != 0:
        print("The proposal could not be applied.", flush=True)
        return 11

    print("Running pytest in the isolated container.", flush=True)
    result = subprocess.run(
        [sys.executable, "-I", "-m", "pytest", "-q"],
        cwd="/workspace",
        check=False,
    )
    if result.returncode == 0:
        return 0
    if result.returncode == 5:
        print("No tests were collected.", flush=True)
        return 13
    return 12 if result.returncode == 1 else 14


if __name__ == "__main__":
    sys.exit(main())
