FROM alpine:3.20

RUN apk add --no-cache \
    postgresql16-client \
    aws-cli \
    curl \
    gzip \
    tzdata \
    ca-certificates

ENV TZ=Europe/Moscow

COPY backup.sh /backup.sh
COPY entrypoint.sh /entrypoint.sh

RUN chmod +x /backup.sh /entrypoint.sh

VOLUME ["/backups"]

ENTRYPOINT ["/entrypoint.sh"]
