from collections.abc import Iterator
from contextlib import contextmanager
from fcntl import LOCK_EX, flock
from pathlib import Path
from typing import List

MARKER = '# CONNECTION_ID: '


@contextmanager
def route_lock(path: Path) -> Iterator[None]:
    with (path.parent / '.connections.lock').open('a') as lock:
        flock(lock, LOCK_EX)
        yield


def ensure_unmanaged(path: Path) -> None:
    if path.is_symlink() or (
        path.is_file() and any(line.startswith(MARKER) for line in path.read_text(encoding='utf-8').splitlines())
    ):
        raise PermissionError('Managed route')


class ConfigsManager:
    def __init__(self, folder_name: str = 'configs'):
        self.root_path = Path(__file__).parent.parent.parent.resolve()
        self.folder_path = self.root_path / folder_name

    def list_files(self) -> List[str]:
        return [f.name for f in self.folder_path.iterdir() if not f.name.startswith('.connections.') and f.is_file()]

    def file_exists(self, filename: str) -> bool:
        return (self.folder_path / filename).is_file()

    def read_file(self, filename: str) -> str:
        file_path = self.folder_path / filename
        if not file_path.is_file():
            raise FileNotFoundError(f"File '{filename}' not found in folder '{self.folder_path.name}'")
        return file_path.read_text(encoding='utf-8')

    def write_file(self, filename: str, content: str) -> None:
        file_path = self.folder_path / filename
        with route_lock(file_path):
            ensure_unmanaged(file_path)
            file_path.write_text(content, encoding='utf-8')

    def remove_file(self, filename: str) -> None:
        file_path = self.folder_path / filename
        with route_lock(file_path):
            ensure_unmanaged(file_path)
            file_path.unlink(missing_ok=True)

    @property
    def folder_exists(self) -> bool:
        return self.folder_path.is_dir()
