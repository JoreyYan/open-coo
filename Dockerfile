FROM python:3.9-slim

# WeasyPrint GTK system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    libglib2.0-0 \
    libcairo2 \
    libpango-1.0-0 \
    libpangocairo-1.0-0 \
    libgdk-pixbuf-xlib-2.0-0 \
    libffi-dev \
    shared-mime-info \
    fontconfig \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY . .
RUN pip install --no-cache-dir -r backend/requirements.txt

# Start from backend directory (WORKDIR already set above)
WORKDIR /app/backend
CMD ["python", "api.py"]
