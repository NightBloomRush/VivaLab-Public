"""Обновление программы на всех ПК через Яндекс-диск.

Без Django и сторонних пакетов: лаунчер (vivalab.py) вызывает это до запуска программы.

- Разработчик или администратор выкладывает версию командой `manage.py disk release`. Из последнего
  коммита собирается zip (`git archive`), в него добавляются файлы VERSION и MANIFEST (список файлов).
  В облако кладутся `program/vivalab-<версия>.zip`, затем `program/version.json` с версией и sha256.
- Лаунчер на каждом ПК перед запуском читает `program/version.json`. Если версия новее установленной,
  скачивает zip, проверяет sha256 и раскладывает файлы поверх программы. Файлы, которых в новой версии
  нет, удаляет (по MANIFEST прошлой версии). База, настройки, `.venv` и `local/` не трогаются.
- В папке с `.git` (копия разработчика) обновление не ставится: там код берут из git.

Версия включает дату и время коммита до секунд, число коммитов и хеш. Строки сравниваются как текст,
поэтому более старая версия из облака не поставится поверх новой.
"""

import hashlib
import io
import json
import shutil
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory

REMOTE_DIR = "program"
VERSION_JSON = "version.json"
VERSION_FILE = "VERSION"
MANIFEST_FILE = "MANIFEST"
KEEP_RELEASES = 3
# Никогда не трогаем: база, настройки и данные ПК, окружение Python, git.
PROTECTED = (".venv", "local", ".git", "vivalab.ini", "db.sqlite3")
PENDING_RELEASE = "local/pending-release.zip"
PENDING_PACKAGES = "local/pending-packages"


class UpdateError(Exception):
    """Ошибка обновления. Текст можно показывать пользователю."""


def local_version(root):
    path = Path(root) / VERSION_FILE
    return path.read_text("utf-8").strip() if path.exists() else ""


def is_dev_copy(root):
    return (Path(root) / ".git").exists()


def is_newer(remote, local):
    return bool(remote) and remote > (local or "")


def release_target(root, name):
    parts = name.split("/")
    if (not name or PureWindowsPath(name).anchor or parts[0].casefold() in PROTECTED
            or any(not part or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                   or any(char in '<>:"\\|?*' or ord(char) < 32 for char in part) for part in parts)):
        raise UpdateError(f"В списке файлов обновления недопустимый путь: {name}")
    target = root.joinpath(*parts)
    if target.resolve() != target:
        raise UpdateError(f"Путь обновления проходит через ссылку: {name}")
    return target


# --- сборка и выкладка версии (у разработчика) -----------------------------------------


def _git(repo, *args):
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True)
    if result.returncode != 0:
        raise UpdateError(f"git {' '.join(args)}: {result.stderr.decode('utf-8', 'replace').strip()}")
    return result.stdout


def git_version(repo):
    """Версия по последнему коммиту. Незакоммиченные изменения в версию не попадут, поэтому с ними — отказ."""
    dirty = [line for line in _git(repo, "status", "--porcelain", "--untracked-files=no").decode().splitlines() if line]
    if dirty:
        raise UpdateError("Есть незакоммиченные изменения: выкладывается только последний коммит. Сначала закоммитьте.")
    stamp, short = _git(repo, "log", "-1", "--format=%ct %h").decode().split()
    moment = datetime.fromtimestamp(int(stamp), timezone.utc).astimezone()
    revision = int(_git(repo, "rev-list", "--count", "HEAD"))
    return f"{moment:%Y.%m.%d-%H%M%S}-{revision:010d}-{short}"


def make_release(archive, version):
    """Добавить в zip из git archive файлы VERSION и MANIFEST."""
    src = zipfile.ZipFile(io.BytesIO(archive))
    names = sorted(i.filename for i in src.infolist() if not i.is_dir())
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in names:
            dst.writestr(name, src.read(name))
        dst.writestr(VERSION_FILE, version + "\n")
        dst.writestr(MANIFEST_FILE, "\n".join(names + [VERSION_FILE, MANIFEST_FILE]) + "\n")
    return out.getvalue()


def build_release(repo):
    version = git_version(repo)
    return version, make_release(_git(repo, "archive", "--format=zip", "HEAD"), version)


def rpath(remote_dir, name):
    return f"{remote_dir.rstrip('/')}/{REMOTE_DIR}/{name}"


def publish(disk, remote_dir, version, data):
    """Выложить версию. version.json пишется последним: ПК никогда не увидит ссылку на недокачанный zip."""
    try:
        disk.mkdir(rpath(remote_dir, "").rstrip("/"))
    except Exception:  # папка уже есть
        pass
    name = f"vivalab-{version}.zip"
    disk.upload(rpath(remote_dir, name), data, overwrite=True)
    meta = {
        "version": version, "file": name, "sha256": hashlib.sha256(data).hexdigest(),
        "published": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    disk.upload(rpath(remote_dir, VERSION_JSON), json.dumps(meta, ensure_ascii=False).encode("utf-8"), overwrite=True)
    old = sorted(
        (i["name"] for i in disk.listdir(rpath(remote_dir, "").rstrip("/"))
         if i["name"].startswith("vivalab-") and i["name"].endswith(".zip")),
        reverse=True,
    )
    for stale in old[KEEP_RELEASES:]:
        disk.delete(rpath(remote_dir, stale))
    return meta


# --- установка версии (на каждом ПК) ---------------------------------------------------


def remote_release(disk, remote_dir):
    """Описание версии в облаке или None, если ни одной не выкладывали."""
    from .yadisk import DiskNotFound

    try:
        raw = disk.download(rpath(remote_dir, VERSION_JSON))
    except DiskNotFound:
        return None
    try:
        meta = json.loads(raw.decode("utf-8"))
        return meta if meta.get("version") and meta.get("file") and meta.get("sha256") else None
    except ValueError:
        return None


def install_release(root, data, expected_sha256, *, resuming=False):
    """Разложить файлы версии поверх программы. Возвращает True, если поменялся requirements.txt."""
    root = Path(root).resolve()
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise UpdateError("Обновление скачалось с ошибкой (не совпала контрольная сумма). Попробуем в следующий раз.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        new_files = set(archive.read(MANIFEST_FILE).decode("utf-8").splitlines())
    except (zipfile.BadZipFile, KeyError) as e:
        raise UpdateError("Файл обновления повреждён.") from e
    old_manifest = release_target(root, MANIFEST_FILE)
    old_files = set(old_manifest.read_text("utf-8").splitlines()) if old_manifest.exists() else set()
    targets = {name: release_target(root, name) for name in old_files | new_files}
    if not {VERSION_FILE, MANIFEST_FILE, "requirements.txt"} <= new_files:
        raise UpdateError("В обновлении отсутствуют обязательные файлы.")
    new_targets = {targets[name] for name in new_files}
    if len(new_targets) != len(new_files):
        raise UpdateError("В обновлении повторяются имена файлов.")
    requirements = root / "requirements.txt"
    old_requirements = requirements.read_bytes() if requirements.exists() else b""

    # Сначала всё распаковываем во временную папку: оборванная распаковка не испортит программу.
    local = root / "local"
    if local.resolve() != local:
        raise UpdateError("Папка local должна находиться внутри установки.")
    local.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="update-", dir=local) as folder:
        staging = Path(folder)
        for name in new_files:
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(name))
        changed = (staging / "requirements.txt").read_bytes() != old_requirements
        pending = root / PENDING_RELEASE
        if not resuming:
            saved = staging / "pending-download.tmp"
            # Храним проверенный архив до замены последнего файла. Повтор не требует сети.
            with saved.open("xb") as stream:
                stream.write(expected_sha256.encode("ascii") + b"\n" + data)
            saved.replace(pending)
        if changed:
            (root / PENDING_PACKAGES).touch()
        for name in sorted(new_files - {VERSION_FILE, MANIFEST_FILE}):
            target = targets[name]
            target.parent.mkdir(parents=True, exist_ok=True)
            (staging / name).replace(target)
        for obsolete in {targets[name] for name in old_files} - new_targets:
            obsolete.unlink(missing_ok=True)
        for name in (MANIFEST_FILE, VERSION_FILE):
            (staging / name).replace(targets[name])
        pending.unlink()
    return changed


def resume_install(root):
    saved = (Path(root) / PENDING_RELEASE).read_bytes()
    digest, _, data = saved.partition(b"\n")
    install_release(root, data, digest.decode("ascii"), resuming=True)


def update(root, disk, remote_dir, say=print):
    """Поставить новую версию из облака, если она есть.

    Возвращает (установлена ли новая версия, поменялся ли requirements.txt).
    """
    root = Path(root)
    if is_dev_copy(root):
        return False, False
    meta = remote_release(disk, remote_dir)
    current = local_version(root)
    if meta is None or not is_newer(meta["version"], current):
        return False, False
    say(f"Найдена новая версия программы: {meta['version']} (сейчас {current or 'не указана'}). Обновляю…")
    data = disk.download(rpath(remote_dir, meta["file"]))
    changed = install_release(root, data, meta["sha256"])
    say("Программа обновлена.")
    return True, changed
