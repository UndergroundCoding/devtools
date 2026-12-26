# The agents' sandbox (sak/issues/sandbox.py): Claude Code and search tools, nothing
# else. No credentials: requests go through the proxy container, which adds them.
FROM node:22-trixie-slim
RUN apt-get update \
    && apt-get install -y --no-install-recommends ripgrep git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN npm install -g @anthropic-ai/claude-code@2.1.331
USER node
WORKDIR /work
