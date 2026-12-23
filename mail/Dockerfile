FROM stalwartlabs/stalwart:v1.3.2
USER root
# Keep the upstream Rust mail binary; apply Debian distribution security fixes.
RUN apt-get update && apt-get upgrade -y \
    && rm -rf /var/lib/apt/lists/*
USER stalwart
