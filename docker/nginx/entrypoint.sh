#!/bin/sh
# Generate a self-signed TLS certificate on first start when none is mounted.
# docker/nginx/ssl is mounted read-write so the generated pair persists on the
# host; replace it with real certificates for anything beyond local use.
set -eu

CERT=/etc/nginx/ssl/cert.pem
KEY=/etc/nginx/ssl/key.pem

if [ ! -s "$CERT" ] || [ ! -s "$KEY" ]; then
    echo "nginx: no TLS certificate found in /etc/nginx/ssl — generating a self-signed one." >&2
    echo "nginx: replace docker/nginx/ssl/cert.pem and key.pem before exposing this stack." >&2
    mkdir -p /etc/nginx/ssl
    openssl req -x509 -nodes -newkey rsa:2048 -days 365 \
        -keyout "$KEY" -out "$CERT" \
        -subj "/CN=ares-ai.local" \
        -addext "subjectAltName=DNS:ares-ai.local,DNS:localhost,IP:127.0.0.1"
fi

exec nginx -g 'daemon off;'
