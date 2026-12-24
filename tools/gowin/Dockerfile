# Gowin EDA (Linux, x86-64) for the ZeroHazard vendor-flow comparison.
# Runs under emulation on Apple Silicon (Docker Desktop, --platform linux/amd64).
#
# The Gowin installer is not redistributable and needs a free Gowin account, so it
# is not downloaded here: put the tarball in tools/gowin/dl/ (see README.md) and run
#   docker build --platform linux/amd64 -t zh-gowin:1.9.11.03 tools/gowin
FROM --platform=linux/amd64 ubuntu:22.04
ARG GOWIN_TGZ=Gowin_V1.9.11.03_Education_Linux.tar.gz
ENV DEBIAN_FRONTEND=noninteractive
# gw_sh is command-line but links the bundled Qt libraries, which need these.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libglib2.0-0 libfontconfig1 libfreetype6 libx11-6 libx11-xcb1 libxext6 libxrender1 \
        libxkbcommon0 libxkbcommon-x11-0 libdbus-1-3 libgl1 libegl1 libsm6 libice6 \
        libnss3 libxcomposite1 libxcursor1 libxi6 libxtst6 libxrandr2 libasound2 \
        locales ca-certificates python3 && \
    locale-gen en_US.UTF-8 && rm -rf /var/lib/apt/lists/*
ENV LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 QT_QPA_PLATFORM=offscreen
COPY dl/${GOWIN_TGZ} /tmp/gowin.tgz
RUN mkdir -p /opt/gowin && tar -xzf /tmp/gowin.tgz -C /opt/gowin && rm /tmp/gowin.tgz && \
    test -x /opt/gowin/IDE/bin/gw_sh
ENV PATH=/opt/gowin/IDE/bin:$PATH
WORKDIR /work
