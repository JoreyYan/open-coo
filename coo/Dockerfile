FROM node:24.10.0-bookworm-slim AS node
FROM python:3.12.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends git libstdc++6 ca-certificates tesseract-ocr tesseract-ocr-chi-sim tesseract-ocr-chi-tra \
    && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm
WORKDIR /app
COPY coo/requirements.txt /app/coo/requirements.txt
COPY dsh/requirements.txt /app/dsh/requirements.txt
RUN pip install --no-cache-dir -r coo/requirements.txt -r dsh/requirements.txt
COPY dsh/package.json dsh/package-lock.json /app/dsh/
RUN cd /app/dsh && npm ci --omit=dev --legacy-peer-deps && npm cache clean --force
COPY coo/ /app/coo/
COPY dsh/ /app/dsh/
ENV PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 SOAI_DSH_STATE=/data/soai-dsh
EXPOSE 8080
CMD ["python", "/app/dsh/production.py"]
