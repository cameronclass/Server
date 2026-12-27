FROM ghcr.io/stalwartlabs/cli:2.0.2 AS stalwart-cli

FROM stalwartlabs/stalwart:v1.3.2
USER root
# Keep the upstream Rust mail binary; apply Debian security fixes and add official stalwart-cli.
RUN apt-get update && apt-get upgrade -y \
    && rm -rf /var/lib/apt/lists/*
COPY --from=stalwart-cli --chmod=0755 /usr/local/bin/stalwart-cli /usr/local/bin/stalwart-cli
USER stalwart
