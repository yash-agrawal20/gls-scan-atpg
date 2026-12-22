# E5: OpenSTA (Parallax static timing analyzer) built from source in a throwaway container,
# because WSL here has no sudo/compiler and OpenSTA has no Windows build.
#   docker build -t gls-opensta sta/          (from WSL, repo root)
#   docker run --rm -v "$PWD":/work -w /work gls-opensta sta -exit sta/run_sta.tcl
FROM ubuntu:24.04
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential cmake git ca-certificates tcl-dev swig bison flex libfl-dev \
      libeigen3-dev zlib1g-dev autoconf automake libtool && rm -rf /var/lib/apt/lists/*
# CUDD (BDD package OpenSTA links against)
RUN git clone --depth 1 https://github.com/ivmai/cudd.git /src/cudd && cd /src/cudd && \
    autoreconf -fi && ./configure --prefix=/opt/cudd && make -j"$(nproc)" && make install
RUN git clone --depth 1 https://github.com/parallaxsw/OpenSTA.git /src/OpenSTA && \
    cd /src/OpenSTA && cmake -B build -DCUDD_DIR=/opt/cudd -DCMAKE_BUILD_TYPE=Release && \
    cmake --build build -j"$(nproc)" && install -m 755 build/sta /usr/local/bin/sta && \
    git -C /src/OpenSTA log -1 --format='OpenSTA %h %cd' > /opt/opensta.version
CMD ["sta", "-version"]
