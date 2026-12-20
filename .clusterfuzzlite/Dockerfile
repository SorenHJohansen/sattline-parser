FROM gcr.io/oss-fuzz-base/base-builder-python@sha256:62215c08c04ea0ecbcde2fce8ec7f841953914a6213d7c424613d94352f06195

# Compile Python 3.12 from source (the base image has Ubuntu 20.04 with Python
# 3.11; the project requires >=3.12).
RUN apt-get update && apt-get install -y --no-install-recommends \
    wget build-essential zip libssl-dev zlib1g-dev libncurses5-dev \
    libncursesw5-dev libreadline-dev libsqlite3-dev libgdbm-dev \
    libdb5.3-dev libbz2-dev libexpat1-dev liblzma-dev tk-dev libffi-dev \
    && wget -q https://www.python.org/ftp/python/3.12.10/Python-3.12.10.tar.xz \
    && echo "07ab697474595e06f06647417d3c7fa97ded07afc1a7e4454c5639919b46eaea  Python-3.12.10.tar.xz" | sha256sum -c - \
    && tar -xf Python-3.12.10.tar.xz \
    && cd Python-3.12.10 \
    && ./configure --enable-shared \
    && make -j"$(nproc)" \
    && make altinstall \
    && cd .. && rm -rf Python-3.12.10 Python-3.12.10.tar.xz \
    && ldconfig \
    && /usr/local/bin/python3.12 -m ensurepip --upgrade \
    && /usr/local/bin/python3.12 -m pip install --no-cache-dir \
        pip==26.3.1 setuptools==82.0.1 \
        atheris==3.1.0 pyinstaller==6.22.3 \
        "lark[interegular]==1.3.1" regex==2026.11.25 \
    && rm -rf /var/lib/apt/lists/*

COPY . $SRC/sattline-parser
WORKDIR $SRC/sattline-parser
COPY ./.clusterfuzzlite/build.sh $SRC/
