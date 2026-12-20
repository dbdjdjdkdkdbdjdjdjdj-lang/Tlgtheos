# Bot de Telegram: ZIP de Theos → .dylib

Recibes un `.zip` con un proyecto Theos y el bot te devuelve el `.dylib` compilado. Si la compilación falla, te envía `build.log`.

## Despliegue en Railway

1. Sube el contenido de esta carpeta a un repositorio de GitHub, con los archivos en la raíz del repositorio.
2. En Railway: **New Project → Deploy from GitHub repo** y elige el repositorio. Railway detecta el `Dockerfile` solo.
3. En **Variables** del servicio agrega:
   - `BOT_TOKEN`: el token de @BotFather.
   - `ALLOWED_USERS`: tus IDs de Telegram separados por comas (los obtienes con @userinfobot).
4. No necesita dominio público: el bot usa polling.

El primer build tarda porque descarga el toolchain y los SDKs de iOS. Si falla en el paso de verificación, el log dice qué falta.

## Uso

Escribe `/start` al bot y envíale el ZIP (máximo 20 MB). El proyecto puede estar en una subcarpeta: el bot busca el `Makefile` de Theos más cercano a la raíz.

## Seguridad

El `Makefile` de cada ZIP ejecuta comandos arbitrarios. Por eso:

- Solo responden los usuarios de `ALLOWED_USERS`; no agregues a nadie en quien no confíes.
- El contenedor corre como usuario sin privilegios y el bot no hereda `BOT_TOKEN` en el entorno de `make`.
- Nunca subas el token al repositorio (`.env` está en `.gitignore`).

## Comportamiento

- Las compilaciones son de una en una; los ZIP que lleguen mientras tanto quedan "en cola".
- Si el `Makefile` no define `TARGET`, se usa `iphone:clang:latest:14.0` (cámbialo con `DEFAULT_TARGET`).
- Tiempo máximo por compilación: 300 s (`BUILD_TIMEOUT`).

## Ejecución local

Requiere Linux o macOS con Theos, su toolchain y los SDKs de iOS instalados.

```bash
pip install -r requirements.txt
cp .env.example .env   # rellena BOT_TOKEN y ALLOWED_USERS
set -a; . ./.env; set +a
python3 theos_bot.py
```
