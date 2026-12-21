FROM python:3.12-slim

WORKDIR /app
COPY app/ /app/app/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    DATA_DIR=/data

RUN mkdir -p /data

EXPOSE 8080

CMD ["python", "-m", "app"]
