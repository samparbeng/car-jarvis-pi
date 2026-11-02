# Yocto build host for the AGL base image (Ubuntu 22.04 is a supported
# host for AGL unagi / Yocto scarthgap).
FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
        gawk wget git diffstat unzip texinfo gcc build-essential chrpath socat cpio \
        python3 python3-pip python3-pexpect python3-git python3-jinja2 python3-subunit \
        xz-utils zstd liblz4-tool lz4 bzip2 debianutils iputils-ping file locales libacl1 \
        curl ca-certificates rsync sudo bc \
    && rm -rf /var/lib/apt/lists/* \
    && locale-gen en_US.UTF-8 \
    && useradd -m -u 1000 -s /bin/bash builder
ENV LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8
