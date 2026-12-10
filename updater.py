"""Проверка и установка обновлений из GitHub Releases (только стандартная библиотека)."""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from urllib.parse import urlparse

REPO = "yunicoin/QuikDraw"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
ASSET_NAME = "QuickDraws.exe"
USER_AGENT = "QuickDraws-Updater"


class NoRelease(Exception):
    """В репозитории ещё нет опубликованных релизов."""


def parse_version(text: str) -> tuple:
    nums = re.findall(r"\d+", str(text))[:3]
    if not nums:
        raise ValueError(f"не удалось разобрать версию: {text!r}")
    return tuple(int(n) for n in nums) + (0,) * (3 - len(nums))


def is_newer(remote: str, local: str) -> bool:
    return parse_version(remote) > parse_version(local)


def _host_allowed(url: str) -> bool:
    u = urlparse(url)
    h = (u.hostname or "").lower()
    return u.scheme == "https" and (
        h in ("github.com", "api.github.com") or h.endswith(".githubusercontent.com"))


def parse_release(data: dict) -> dict:
    """Достаёт из ответа GitHub нужное: версию, описание, файл для скачивания."""
    tag = data.get("tag_name") or ""
    assets = data.get("assets") or []
    asset = next((a for a in assets
                  if str(a.get("name", "")).lower() == ASSET_NAME.lower()), None)
    if asset is None:
        asset = next((a for a in assets
                      if str(a.get("name", "")).lower().endswith(".exe")), None)
    digest = (asset or {}).get("digest") or ""
    sha = digest.split(":", 1)[1].lower() if digest.lower().startswith("sha256:") else ""
    return {
        "tag": tag,
        "version": ".".join(str(n) for n in parse_version(tag)),
        "notes": (data.get("body") or "").strip(),
        "page": data.get("html_url") or f"https://github.com/{REPO}/releases",
        "url": (asset or {}).get("browser_download_url", ""),
        "size": int((asset or {}).get("size") or 0),
        "sha256": sha,
    }


def fetch_latest(timeout: float = 10) -> dict:
    req = urllib.request.Request(API_URL, headers={
        "Accept": "application/vnd.github+json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as ex:
        if ex.code == 404:
            raise NoRelease() from ex
        raise
    return parse_release(data)


# ---------------------------------------------------------------- установка
def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def exe_path() -> str:
    return sys.executable


def can_write_dir(path: str) -> bool:
    try:
        fd, tmp = tempfile.mkstemp(dir=path, prefix=".qd_")
        os.close(fd)
        os.remove(tmp)
        return True
    except OSError:
        return False


def new_file_path() -> str:
    """Куда качать обновление: рядом с exe (тот же диск — замена будет атомарной)."""
    return exe_path() + ".new"


def download(info: dict, dest: str, progress_cb=None, timeout: float = 30) -> str:
    url = info.get("url", "")
    if not _host_allowed(url):
        raise RuntimeError("Недопустимый адрес загрузки.")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    sha = hashlib.sha256()
    written = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, "wb") as f:
            if not _host_allowed(r.geturl()):
                raise RuntimeError("Загрузка перенаправлена на недопустимый адрес.")
            total = int(r.headers.get("Content-Length") or info.get("size") or 0)
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                f.write(chunk)
                sha.update(chunk)
                written += len(chunk)
                if progress_cb and total:
                    progress_cb(min(100, written * 100 // total))
        if info.get("size") and written != info["size"]:
            raise RuntimeError("Файл скачан не полностью.")
        if info.get("sha256") and sha.hexdigest().lower() != info["sha256"]:
            raise RuntimeError("Контрольная сумма не совпала — файл не установлен.")
        if written < 1024 * 100:
            raise RuntimeError("Скачанный файл слишком мал.")
    except Exception:
        try:
            os.remove(dest)
        except OSError:
            pass
        raise
    return dest


def apply_update(new_path: str, target: str = None):
    """Работающий exe нельзя перезаписать, но можно переименовать."""
    target = target or exe_path()
    old = target + ".old"
    if os.path.exists(old):
        os.remove(old)
    os.replace(target, old)
    try:
        os.replace(new_path, target)
    except Exception:
        os.replace(old, target)       # откат
        raise


def restart(target: str = None):
    """Запускает новую версию через пару секунд, когда эта уже закроется
    (иначе новая не сможет занять горячие клавиши)."""
    target = target or exe_path()
    env = dict(os.environ)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    subprocess.Popen(f'ping -n 3 127.0.0.1 >nul & start "" "{target}"',
                     shell=True, env=env, close_fds=True,
                     creationflags=0x08000000)      # CREATE_NO_WINDOW


def cleanup_old():
    """Удаляет файлы прошлого обновления."""
    if not is_frozen():
        return
    for suffix in (".old", ".new"):
        try:
            os.remove(exe_path() + suffix)
        except OSError:
            pass
