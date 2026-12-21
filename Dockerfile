# 说明：bili_ticket_gt_python 0.3.3 的 wheel 为 cp312 / manylinux_2_38，需 Ubuntu 24.04（glibc 2.39）基础镜像
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-venv python3-pip curl ca-certificates xz-utils \
    && rm -rf /var/lib/apt/lists/*

ARG NODE_VERSION=20.18.0
RUN curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.xz" \
      | tar -xJ -C /usr/local --strip-components=1

WORKDIR /app

COPY requirements.txt package.json package-lock.json ./
RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt \
    && npm ci \
    && npx playwright install --with-deps chromium

COPY . .

# Docker 版没有 install.sh，直接把仓库里的内核文件注册成一个版本并激活。
RUN /opt/venv/bin/python -c "import kernels; kernels.register('/app', 'docker', {'branch': 'docker', 'commit': ''}); kernels.activate('docker')"

ENV PORT=8880 \
    NODE_BIN=node \
    PYTHON_BIN=/opt/venv/bin/python \
    PATH="/opt/venv/bin:${PATH}"

EXPOSE 8880

CMD ["/opt/venv/bin/python", "-u", "host_app.py"]
