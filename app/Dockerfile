FROM ghcr.io/kiwix/kiwix-tools:latest
RUN apk add --no-cache python3
WORKDIR /app
COPY app.py library.html home.html books.css books.js /app/
ENTRYPOINT []
CMD ["python3", "-u", "/app/app.py"]
