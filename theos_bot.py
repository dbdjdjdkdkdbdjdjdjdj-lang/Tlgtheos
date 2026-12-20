import asyncio
import logging
import os
import re
import signal
import stat
import tempfile
import time
import zipfile
from pathlib import Path

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
# httpx registra cada petición a la Bot API con la URL completa, y esa URL contiene el token
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
log = logging.getLogger("theosbot")


def require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"Falta la variable de entorno {name}")
    return value


TOKEN = require_env("BOT_TOKEN")
try:
    ALLOWED_USERS = {int(x) for x in require_env("ALLOWED_USERS").replace(" ", "").split(",") if x}
except ValueError:
    raise SystemExit("ALLOWED_USERS debe ser una lista de IDs numéricos separados por comas")

THEOS = os.environ.get("THEOS") or str(Path.home() / "theos")
BUILD_TIMEOUT = int(os.environ.get("BUILD_TIMEOUT", "300"))
DEFAULT_TARGET = os.environ.get("DEFAULT_TARGET", "iphone:clang:latest:14.0")

MAX_ZIP = 20 * 1024 * 1024  # límite de descarga de la Bot API
MAX_UPLOAD = 50 * 1024 * 1024  # límite de subida de la Bot API
MAX_UNZIPPED = 300 * 1024 * 1024
MAX_FILES = 10_000
MAX_LOG = 256 * 1024

HAS_TARGET = re.compile(r"^\s*(?:export\s+)?TARGET\s*[:?+]?=", re.M)
# Variables que make necesita; el resto (BOT_TOKEN incluido) no se hereda a propósito
ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "PREFIX", "LD_PRELOAD", "LD_LIBRARY_PATH")
ENV_PREFIXES = ("TERMUX", "ANDROID")  # en Termux, sin LD_PRELOAD (termux-exec) make no puede ejecutar sh

BUILD_LOCK = asyncio.Lock()


def safe_extract(zip_path: Path, dest: Path) -> None:
    dest = dest.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_UNZIPPED:
            raise ValueError("el ZIP excede los límites de tamaño")
        for info in infos:
            if not (dest / info.filename).resolve().is_relative_to(dest):
                raise ValueError(f"ruta insegura: {info.filename}")
            if stat.S_ISLNK(info.external_attr >> 16):
                raise ValueError(f"symlink no permitido: {info.filename}")
            if info.flag_bits & 0x1:
                raise ValueError("el ZIP está cifrado")
        zf.extractall(dest)
        # extractall descarta los permisos; los scripts del proyecto necesitan conservar el bit de ejecución
        for info in infos:
            mode = (info.external_attr >> 16) & 0o777
            if mode and not info.is_dir():
                (dest / info.filename).chmod(mode | 0o600)


def find_project(root: Path) -> Path:
    candidates = sorted(
        (p for p in root.rglob("Makefile") if "__MACOSX" not in p.parts),
        key=lambda p: len(p.parts),
    )
    for mf in candidates:
        if "THEOS" in mf.read_text(errors="ignore"):
            return mf.parent
    raise ValueError("no encontré un Makefile de Theos")


async def drain(stream: asyncio.StreamReader) -> bytes:
    # Conserva solo el final de la salida: un make descontrolado no debe agotar la memoria
    tail = bytearray()
    while chunk := await stream.read(65536):
        tail += chunk
        if len(tail) > MAX_LOG:
            del tail[:-MAX_LOG]
    return bytes(tail)


async def run_build(project: Path) -> tuple[int, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k in ENV_KEYS or k.startswith(ENV_PREFIXES)
    }
    env["THEOS"] = THEOS

    args = ["make", "clean", "all", "FINALPACKAGE=1"]
    # En Linux Theos no define target por defecto; se pasa por línea de comandos solo si el Makefile no trae el suyo
    if not HAS_TARGET.search((project / "Makefile").read_text(errors="ignore")):
        args.append(f"TARGET={DEFAULT_TARGET}")

    proc = await asyncio.create_subprocess_exec(
        *args,
        cwd=project,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,  # permite matar make junto con clang/ld hijos
    )
    try:
        out, _ = await asyncio.wait_for(asyncio.gather(drain(proc.stdout), proc.wait()), BUILD_TIMEOUT)
    except asyncio.TimeoutError:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await proc.wait()
        return -1, f"Timeout tras {BUILD_TIMEOUT}s"
    return proc.returncode, out.decode(errors="replace")


def find_dylibs(project: Path) -> list[Path]:
    obj = project / ".theos" / "obj"
    # los .dylib dentro de subcarpetas de arquitectura son intermedios; el final está en obj/ u obj/debug/
    return sorted(p for p in obj.rglob("*.dylib") if p.parent in (obj, obj / "debug"))


async def start(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text("Envíame un .zip con un proyecto Theos y te devuelvo el .dylib.")


async def build_and_reply(msg, doc, status) -> None:
    with tempfile.TemporaryDirectory(prefix="theosbot_") as tmp_str:
        tmp = Path(tmp_str)
        zip_path, src = tmp / "in.zip", tmp / "src"
        src.mkdir()

        await (await doc.get_file()).download_to_drive(zip_path)
        try:
            await asyncio.to_thread(safe_extract, zip_path, src)
            project = await asyncio.to_thread(find_project, src)
        except (ValueError, zipfile.BadZipFile, NotImplementedError) as e:
            await status.edit_text(f"ZIP inválido: {e}")
            return

        started = time.monotonic()
        code, build_log = await run_build(project)
        elapsed = time.monotonic() - started

        dylibs = find_dylibs(project) if code == 0 else []
        if not dylibs:
            if code == 0:
                build_log += "\nmake terminó sin errores pero no generó ningún .dylib en .theos/obj"
            log_path = tmp / "build.log"
            log_path.write_text(build_log)
            await status.edit_text(f"La compilación falló (exit {code}).")
            with log_path.open("rb") as f:
                await msg.reply_document(f, filename="build.log")
            return

        for dylib in dylibs:
            size = dylib.stat().st_size
            if size > MAX_UPLOAD:
                await msg.reply_text(f"{dylib.name} supera los 50 MB y no se puede enviar.")
                continue
            with dylib.open("rb") as f:
                await msg.reply_document(f, filename=dylib.name, caption=f"{size / 1024:.0f} KB · {elapsed:.0f}s")
        await status.delete()


async def handle_zip(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    doc = msg.document
    if (doc.file_size or 0) > MAX_ZIP:
        await msg.reply_text("El ZIP supera los 20 MB.")
        return

    queued = BUILD_LOCK.locked()
    status = await msg.reply_text("En cola…" if queued else "Compilando…")
    try:
        async with BUILD_LOCK:
            if queued:
                await status.edit_text("Compilando…")
            await build_and_reply(msg, doc, status)
    except Exception:
        log.exception("Fallo inesperado procesando %s", doc.file_name)
        await status.edit_text("Error interno del bot. Revisa los logs.")


async def on_error(_: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Error no controlado", exc_info=context.error)


def main() -> None:
    if not (Path(THEOS) / "makefiles" / "common.mk").is_file():
        log.warning("No encuentro Theos en %s: las compilaciones van a fallar", THEOS)

    app = (
        Application.builder()
        .token(TOKEN)
        .concurrent_updates(True)  # /start responde mientras hay una compilación en curso
        .connect_timeout(30)
        .read_timeout(60)
        .write_timeout(300)
        .build()
    )
    allowed = filters.ChatType.PRIVATE & filters.User(user_id=ALLOWED_USERS)
    app.add_handler(CommandHandler(["start", "help"], start, filters=allowed))
    app.add_handler(MessageHandler(allowed & filters.Document.FileExtension("zip"), handle_zip))
    app.add_error_handler(on_error)
    # drop_pending_updates evita reprocesar ZIPs viejos tras un reinicio
    app.run_polling(allowed_updates=["message"], drop_pending_updates=True)


if __name__ == "__main__":
    main()
