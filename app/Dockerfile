# 4.0 dropped library.xml, which this app and kiwix-serve share. Keep in step with docker-compose.yml.
FROM ghcr.io/kiwix/kiwix-tools:3.8.2
# zimwriterfs from openzim/zim-tools turns uploaded EPUBs into ZIM files
ARG ZIM_TOOLS=3.8.0
RUN apk add --no-cache python3 ca-certificates \
 && case "$(uname -m)" in \
      x86_64) zt=x86_64-musl ;; aarch64) zt=aarch64-musl ;; armv7l|armv6l) zt=armv6 ;; \
      *) echo "no zim-tools build for $(uname -m)"; exit 1 ;; esac \
 && wget -qO- "https://download.openzim.org/release/zim-tools/zim-tools_linux-${zt}-${ZIM_TOOLS}.tar.gz" | tar xz -C /tmp \
 && cp /tmp/zim-tools_linux-*/zimwriterfs /usr/local/bin/ && rm -rf /tmp/zim-tools_linux-* \
 && zimwriterfs --version \
 && python3 -m venv /venv \
 && /venv/bin/pip install --no-cache-dir libzim==4.1.0 pillow==11.3.0
WORKDIR /app
COPY app.py podcasts.py epub.py folders.py links.py maps.py library.html home.html podcasts.html maps.html reader.html books.css books.js epubfolders.js /app/
ENTRYPOINT []
CMD ["/venv/bin/python3", "-u", "/app/app.py"]
