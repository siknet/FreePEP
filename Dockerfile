FROM mcr.microsoft.com/playwright/python:v1.52.0-noble

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && playwright install chromium

COPY pep_core.py webui.py cli.py download_all.py pep_catalog.json ./

EXPOSE 8000

VOLUME ["/app/downloads"]

CMD ["uvicorn", "webui:app", "--host", "0.0.0.0", "--port", "8000"]
