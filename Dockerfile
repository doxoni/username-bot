# -*- coding: utf-8 -*-
# Контейнер username-bot для хостинга (Hugging Face Spaces и аналоги).
# Секреты (токен, ключи MTProto) берутся из переменных окружения, не из образа.
FROM python:3.12-slim

WORKDIR /app

# Системные библиотеки:
#  • build-essential — gcc и заголявки glibc (stdint.h и др.) для сборки
#    tgcrypto, C-расширения, которое требует opentele. Одного gcc мало:
#    без libc6-dev сборка падает на «stdint.h: No such file or directory».
#  • libglib2.0-0, libgl1 — нужны PyQt5 для конвертации tdata.
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential libglib2.0-0 libgl1 \
    && rm -rf /var/lib/apt/lists/*

# Зависимости — отдельным слоем, чтобы не переустанавливать при правках кода.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Код бота.
COPY bot.py .
COPY app/ app/

# Состояние (quota.db, sessions/, token.txt) в образ не кладём:
# на хостинге оно хранится в постоянном томе или переменных окружения.

CMD ["python", "bot.py"]