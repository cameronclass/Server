FROM alpine:3.22

RUN apk add --no-cache \
    postgresql16-client \
    redis \
    age \
    aws-cli \
    openssh-client \
    rsync \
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
