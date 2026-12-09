FROM ghcr.io/kiwix/kiwix-tools:latest
RUN apk add --no-cache python3 \
 && python3 -m venv /venv \
 && /venv/bin/pip install --no-cache-dir libzim==4.1.0 pillow==11.3.0
WORKDIR /app
COPY app.py podcasts.py library.html home.html podcasts.html books.css books.js /app/
ENTRYPOINT []
CMD ["/venv/bin/python3", "-u", "/app/app.py"]
