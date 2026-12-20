FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    THEOS=/opt/theos

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential fakeroot git curl ca-certificates perl rsync unzip xz-utils \
        libplist-utils python3 python3-pip \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m bot \
    && mkdir "$THEOS" \
    && chown bot:bot "$THEOS"

# El Makefile de cada ZIP se ejecuta aquí dentro: nunca como root
USER bot
WORKDIR /app

RUN yes | bash -c "$(curl -fsSL https://raw.githubusercontent.com/theos/theos/master/bin/install-theos)"

# Si el script no dejó los SDKs, se clonan; si falta Theos o el toolchain, el build falla aquí y no en producción
RUN [ -n "$(ls -A "$THEOS/sdks" 2>/dev/null)" ] \
        || { rm -rf "$THEOS/sdks" && git clone --depth=1 https://github.com/theos/sdks "$THEOS/sdks"; } \
    && test -f "$THEOS/makefiles/common.mk" \
    && find "$THEOS/toolchain" -name clang -type f | grep -q .

COPY --chown=bot:bot requirements.txt .
RUN pip3 install --no-cache-dir -r requirements.txt

COPY --chown=bot:bot theos_bot.py .

CMD ["python3", "theos_bot.py"]
