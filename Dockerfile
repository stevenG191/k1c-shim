FROM python:3.12-slim
RUN pip install --no-cache-dir aiohttp==3.10.11
WORKDIR /app
COPY shim.py .
ENV UPSTREAM=http://192.168.1.11:7125 \
    LISTEN_PORT=7125 \
    PYTHONUNBUFFERED=1
EXPOSE 7125
CMD ["python", "shim.py"]
