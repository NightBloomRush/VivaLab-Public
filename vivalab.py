"""Запуск VivaLab на ПК лаборатории: ярлык «VivaLab» на рабочем столе или VivaLab.bat в папке программы.

В готовой программе (архив VivaLab.zip, tools/build_bundle.py) рядом лежит свой Python: его pythonw.exe
запускает этот файл без окна консоли. Тогда весь вывод идёт в local/vivalab.log, а ошибки при запуске
показываются окном Windows.

1. Если в облаке есть новая версия программы, ставит её (disksync/updater.py) и перезапускается.
2. Обновляет схему базы на этом ПК (migrate), если программа новее базы.
3. Запускает программу на свободном локальном порту, начиная с 8000, и открывает браузер. На новом ПК там страница первого
   запуска: подключить Яндекс-диск и завести администратора (disksync/firstrun.py).

Если эта копия уже запущена, только открывает браузер. Выключить — «Выключить программу» в меню.

Ключи: --no-browser (не открывать браузер), --no-update (не проверять обновления),
--shortcut (создать ярлык «VivaLab» на рабочем столе; так делает VivaLab.bat).
"""

import io
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from labasoft.instance import INSTANCE_PATH, installation_id

ROOT = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORTS = range(8000, 8010)
LOG = ROOT / "local" / "vivalab.log"
LOG_LIMIT = 1_000_000
SHORTCUT = "VivaLab"
ICON = ROOT / "vivarium" / "static" / "vivarium" / "vivalab.ico"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def windowless():
    return sys.stdout is None or sys.stderr is None


def start_log():
    """Под pythonw нет консоли: пишем вывод в файл, чтобы было что прочитать, если что-то не так."""
    LOG.parent.mkdir(parents=True, exist_ok=True)
    mode = "w" if LOG.exists() and LOG.stat().st_size > LOG_LIMIT else "a"
    stream = open(LOG, mode, encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = stream
    print(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} запуск", flush=True)


def tell(text, error=False):
    """Сообщение человеку: окно Windows, если консоли нет, иначе просто текст."""
    print(text, flush=True)
    if os.name == "nt" and windowless_start:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, "VivaLab", 0x10 if error else 0x40)


class LaunchError(Exception):
    pass


def listening(port):
    try:
        with socket.create_connection((HOST, port), timeout=0.15):
            return True
    except OSError:
        return False


def query(port, path):
    conn = HTTPConnection(HOST, port, timeout=0.5)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        if response.status == 200:
            return response.read(512).decode("utf-8")
    except (OSError, HTTPException, UnicodeDecodeError):
        pass
    finally:
        conn.close()
    return None


def legacy_port(ports):
    """Старый лаунчер узнаём по файлу, который сервер может прочитать только из этой папки."""
    token = secrets.token_hex(16)
    with tempfile.NamedTemporaryFile(dir=ICON.parent, prefix="_vivalab-probe-", suffix=".txt", delete=False) as file:
        marker = Path(file.name)
    try:
        marker.write_text(token, encoding="utf-8")
        return next((port for port in ports if query(port, f"/static/vivarium/{marker.name}") == token), None)
    finally:
        marker.unlink(missing_ok=True)


def server_url(port):
    return f"http://{HOST}:{port}/"


def outdated(port):
    return LaunchError(
        "В этой папке ещё работает предыдущая версия VivaLab. "
        f"Откройте её по адресу {server_url(port)} и нажмите «Выключить программу». "
        "Затем снова запустите VivaLab."
    )


def choose_server(identity):
    free = None
    other = []
    installation = identity.partition("/")[0]
    for port in PORTS:
        if not listening(port):
            if free is None:
                free = port
            continue
        running = query(port, INSTANCE_PATH)
        if running == identity:
            return port, True
        if running and running.partition("/")[0] == installation:
            raise outdated(port)
        if running is None:
            other.append(port)
    if other and (old_port := legacy_port(other)):
        raise outdated(old_port)
    if free is None:
        raise LaunchError("Все локальные порты VivaLab заняты. Закройте одну из запущенных копий и повторите запуск.")
    return free, False


@contextmanager
def launch_lock():
    """Один запускающийся процесс на папку, в том числе до ответа Django."""
    path = ROOT / "local" / "launcher.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            yield True


def open_instance(port, args):
    url = server_url(port)
    print(f"VivaLab уже запущена: {url}", flush=True)
    if "--no-browser" not in args:
        webbrowser.open(url)


def wait_for_instance(identity, args):
    until = time.monotonic() + 20
    installation = identity.partition("/")[0]
    while time.monotonic() < until:
        for port in PORTS:
            if not listening(port):
                continue
            running = query(port, INSTANCE_PATH)
            if running == identity:
                open_instance(port, args)
                return 0
            if running and running.partition("/")[0] == installation:
                raise outdated(port)
        time.sleep(0.2)
    raise LaunchError("Эта копия VivaLab уже запускается. Подождите немного и повторите запуск.")


def open_browser_when_ready(port, identity):
    for _ in range(150):
        if query(port, INSTANCE_PATH) == identity:
            webbrowser.open(server_url(port))
            return
        time.sleep(0.2)


def inside_archive():
    """Двойной щелчок прямо в zip: Windows распаковывает файл во временную папку, остального там нет."""
    try:
        inside = ROOT.relative_to(Path(tempfile.gettempdir()).resolve())
    except (OSError, ValueError):
        return False
    # Проводник: Temp\Temp1_VivaLab.zip\…; 7-Zip: Temp\7zO…; WinRAR: Temp\Rar$…
    return any(".zip" in part.lower() or part.startswith(("7z", "Rar$")) for part in inside.parts)


def make_shortcut():
    """Ярлык «VivaLab» на рабочем столе: запускает этот файл через pythonw.exe, без окна консоли."""
    if os.name != "nt":
        return
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    script = (
        "$d=[Environment]::GetFolderPath('Desktop');"
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d ($env:VL_NAME + '.lnk')));"
        "$s.TargetPath=$env:VL_TARGET; $s.Arguments=$env:VL_ARGS; $s.WorkingDirectory=$env:VL_DIR;"
        "if (Test-Path $env:VL_ICON) { $s.IconLocation=$env:VL_ICON };"
        "$s.Description='VivaLab – учёт вивария'; $s.Save()"
    )
    env = {
        **os.environ, "VL_NAME": SHORTCUT, "VL_TARGET": str(pythonw if pythonw.exists() else exe),
        "VL_ARGS": f'"{ROOT / "vivalab.py"}"', "VL_DIR": str(ROOT), "VL_ICON": str(ICON),
    }
    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                            env=env, creationflags=NO_WINDOW, capture_output=True)
    print("Ярлык на рабочем столе создан." if result.returncode == 0 else "Ярлык создать не удалось.", flush=True)


def try_update():
    """True — поставлена новая версия, программу надо перезапустить уже с ней."""
    from disksync import updater
    from disksync.config import load_config
    from disksync.yadisk import DiskError, YandexDisk

    if updater.is_dev_copy(ROOT):
        return False
    config = load_config(ROOT / "vivalab.ini", ROOT / "db.sqlite3", ROOT / "local")
    installed = False
    if (ROOT / updater.PENDING_RELEASE).exists():
        try:
            updater.resume_install(ROOT)
        except (OSError, ValueError, updater.UpdateError) as error:
            raise LaunchError("Обновление не завершено. Закройте файлы VivaLab и запустите программу снова.") from error
        installed = True
    elif config.enabled:
        try:
            installed, _ = updater.update(ROOT, YandexDisk(config.token), config.remote_dir)
        except (DiskError, updater.UpdateError, OSError) as e:
            if (ROOT / updater.PENDING_RELEASE).exists():
                raise LaunchError("Обновление прервано. Запустите VivaLab снова для завершения установки.") from e
            print(f"Обновление не проверено: {e}", flush=True)
    pending = ROOT / updater.PENDING_PACKAGES
    if pending.exists():
        print("Обновляю пакеты…", flush=True)
        result = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q",
                                 "-r", "requirements.txt"], cwd=ROOT, creationflags=NO_WINDOW)
        if result.returncode:
            raise LaunchError("Не удалось установить пакеты обновления. Проверьте связь и снова запустите VivaLab.")
        pending.unlink()
    return installed


def serve(port, identity, version, args):
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "labasoft.settings")
    os.environ["VIVALAB_QUIET_SERVER"] = "1"  # без строки на каждый запрос (labasoft/settings.py)
    os.environ["VIVALAB_LAUNCHER"] = "1"  # в меню появится «Выключить программу»
    os.environ["VIVALAB_INSTANCE"] = identity
    os.environ["VIVALAB_VERSION"] = version
    import django

    django.setup()
    from django.core.management import call_command
    from disksync.service import SyncError, get_service
    from disksync.yadisk import DiskError

    service = get_service()
    if service is not None:
        try:
            service.recover_before_first_run()
        except (SyncError, DiskError) as error:
            raise LaunchError(f"Не удалось открыть общую базу. {error}") from error
    call_command("migrate", interactive=False, verbosity=0)
    if listening(port):
        port, running = choose_server(identity)
        if running:
            open_instance(port, args)
            return 0
    print(f"VivaLab работает: {server_url(port)}", flush=True)
    if not windowless_start:
        print("Не закрывайте это окно, пока работаете с программой. Закрыть окно – выйти.", flush=True)
    if "--no-browser" not in args:
        threading.Thread(target=open_browser_when_ready, args=(port, identity), daemon=True).start()
    call_command("runserver", f"{HOST}:{port}", use_reloader=False, stdout=io.StringIO())
    return 0


def main(args):
    sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)
    if inside_archive():
        tell("Сначала распакуйте архив: щёлкните VivaLab.zip правой кнопкой мыши и выберите «Извлечь всё». "
             "Потом запустите VivaLab из распакованной папки.", error=True)
        return 1
    if "--shortcut" in args:
        make_shortcut()
    from disksync.updater import PENDING_RELEASE, local_version

    version = local_version(ROOT)
    identity = f"{installation_id(ROOT)}/{version}"
    with launch_lock() as acquired:
        if not acquired:
            return wait_for_instance(identity, args)
        port, running = choose_server(identity)
        if running:
            open_instance(port, args)
            return 0
        skip_update = "--no-update" in args and not (ROOT / PENDING_RELEASE).exists()
        if skip_update or not try_update():
            return serve(port, identity, version, args)

    rest = [a for a in args if a != "--shortcut"]
    return subprocess.call([sys.executable, str(ROOT / "vivalab.py"), *rest, "--no-update"], creationflags=NO_WINDOW)


windowless_start = windowless()

if __name__ == "__main__":
    if windowless_start:
        start_log()
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(0)
    except LaunchError as e:
        tell(str(e), error=True)
        sys.exit(1)
    except Exception as e:  # без консоли иначе никто не узнает, почему программа не открылась
        import traceback

        traceback.print_exc()
        tell(f"VivaLab не запустилась: {e}\n\nПодробности в файле {LOG}", error=True)
        sys.exit(1)
