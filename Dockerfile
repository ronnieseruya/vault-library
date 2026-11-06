FROM python:3.12-alpine
RUN apk add --no-cache git \
 && adduser -D -h /data -u 1000 library \
 && mkdir -p /vault /data && chown library:library /data
WORKDIR /app
COPY server.py topics.example.json ./
COPY public ./public
USER library
ENV LIBRARY_HOST=0.0.0.0 LIBRARY_PORT=8793 LIBRARY_VAULT=/vault PYTHONUNBUFFERED=1
EXPOSE 8793
HEALTHCHECK --interval=30s --timeout=3s CMD wget -qO- http://127.0.0.1:8793/healthz >/dev/null || exit 1
CMD ["python3", "/app/server.py"]
