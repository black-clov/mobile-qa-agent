# mqa dashboard in a container: Python + adb (Android platform-tools) + gmsaas + ffmpeg.
FROM python:3.12-slim

# libglib2.0-0: needed by gmsaas's adb tunnel (gmadbtunneld)
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl unzip ca-certificates libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*

# adb for Linux. gmsaas finds the SDK root from adb's location (<sdk>/platform-tools/adb).
RUN curl -fsSL -o /tmp/platform-tools.zip https://dl.google.com/android/repository/platform-tools-latest-linux.zip \
 && unzip -q /tmp/platform-tools.zip -d /opt/android-sdk \
 && rm /tmp/platform-tools.zip
ENV ANDROID_HOME=/opt/android-sdk \
    PATH=/opt/android-sdk/platform-tools:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
# Editable install: templates and static files are read from /app/src (mounted by docker-compose).
RUN pip install --no-cache-dir -e ".[dashboard,video,cloud]"

EXPOSE 8010
# 0.0.0.0 inside the container only; docker-compose publishes the port on 127.0.0.1 of the host.
CMD ["mqa", "dashboard", "--host", "0.0.0.0", "--port", "8010", "--no-browser", "--data", "mqa_data"]
