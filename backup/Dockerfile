FROM alpine:3.24@sha256:294b683cb724975bec92580e1e685676bd4b50bda910ddb8c51d4cabeaec77e6

RUN apk upgrade --no-cache && apk add --no-cache \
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
