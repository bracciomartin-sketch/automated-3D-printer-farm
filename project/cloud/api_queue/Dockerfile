FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Runtime libs PrusaSlicer needs for headless CLI
RUN apt-get update && apt-get install -y --no-install-recommends \
    # you already had these:
    libgtk-3-0 libglib2.0-0 libx11-6 libxrender1 libxi6 libxext6 \
    libxcb1 libxfixes3 libxxf86vm1 libxcb-render0 libxcb-shm0 \
    libxcb-shape0 libxcb-xfixes0 libdbus-1-3 libgl1 libglu1-mesa zlib1g \
    ca-certificates \
    # add these (PrusaSlicer 2.8.x links against WebKitGTK 4.1 API):
    libwebkit2gtk-4.1-0 libsoup-3.0-0 libsecret-1-0 \
    libgdk-pixbuf-2.0-0 libpango-1.0-0 libharfbuzz0b fonts-dejavu \
 && rm -rf /var/lib/apt/lists/*
# Python deps for the queue service
COPY api_queue/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# Common backend code (database tables and functions)
COPY common /app/common

# App code
COPY api_queue/app /app

# Bring in and extract PrusaSlicer AppImage (no FUSE at runtime)
ARG PRUSASLICER_APPIMAGE=deps/prusaslicer/PrusaSlicer-2.8.1+linux-x64-newer-distros-GTK3-202409181416.AppImage
COPY ${PRUSASLICER_APPIMAGE} /opt/prusaslicer/PrusaSlicer.AppImage
RUN chmod +x /opt/prusaslicer/PrusaSlicer.AppImage && \
    cd /opt/prusaslicer && \
    ./PrusaSlicer.AppImage --appimage-extract && \
    mv squashfs-root AppDir && \
    ln -s /opt/prusaslicer/AppDir/usr/bin/prusa-slicer /usr/local/bin/prusa-slicer || true

# Non-root
RUN useradd -m appuser
USER appuser

ENV DB_PATH=/db/database.db \
    UPLOAD_DIR=/uploads \
    OUTPUT_DIR=/outputs \
    PROFILES_PATH=/profiles \
    SQLITE_JOURNAL_MODE=wal

EXPOSE 8000
# If your queue exposes an API keep uvicorn; if it's a worker, replace with your worker entrypoint
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]
