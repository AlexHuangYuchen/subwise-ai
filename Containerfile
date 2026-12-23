FROM docker.io/library/python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY src/ ./
COPY tests/ ./tests/
COPY evaluation/ ./evaluation/
RUN mkdir -p /app/instance
EXPOSE 5000
# Threads keep the site responsive while the local model is generating.
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "1", "--threads", "4", "--timeout", "300", "wsgi:app"]
