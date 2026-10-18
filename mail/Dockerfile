FROM stalwartlabs/stalwart:v0.16.25@sha256:74e5a7d55303ba525d939c6bf97ed4e010df7521f52d80afc22a815b66bd53f3
USER root
# Keep the upstream mail binary/configuration; apply the distribution's security fixes.
RUN apt-get update && apt-get upgrade -y \
    && rm -rf /var/lib/apt/lists/*
USER stalwart
