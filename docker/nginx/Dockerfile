FROM nginx:1.27-alpine

RUN apk add --no-cache tzdata openssl

COPY nginx.conf /etc/nginx/nginx.conf
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 80 443

# /healthz is served on plain HTTP without the HTTPS redirect so the check
# does not have to trust the (possibly self-signed) certificate.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD wget --no-verbose --tries=1 --spider http://localhost:80/healthz || exit 1

ENTRYPOINT ["/entrypoint.sh"]
