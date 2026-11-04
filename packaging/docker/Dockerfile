# TaskWeave in a container (review item 4.4): the HTTP transport, with Claude Code inside the container.
#
# Build from the repository root, after `python -m build` (the wheel must be in dist/):
#   docker build -f packaging/docker/Dockerfile -t taskweave:X.Y.Z .
# Run (docs/docker.md explains every flag):
#   docker run --rm -p 127.0.0.1:8080:8080 \
#     -e TASKWEAVE_AUTH_TOKEN -e ANTHROPIC_API_KEY \
#     -v "$PWD/workspace:/workspace:ro" -v taskweave-jobs:/data/jobs taskweave:X.Y.Z
#
# A container is the isolation the README recommends for untrusted callers and for full_repository jobs:
# Claude Code's tool limits are not an OS sandbox, but here they run as an unprivileged user that can
# only see the mounted folders.

FROM node:22-bookworm-slim

ARG CLAUDE_CODE_VERSION=2.1.317

# Python for TaskWeave, git for full_repository jobs, certificates for HTTPS. Nothing else.
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-venv git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Claude Code at a pinned version. Its npm package installs the native program for this system
# (TaskWeave runs that program directly, never a shell script).
RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
    && npm cache clean --force \
    && claude --version

# TaskWeave at the tested dependency versions, in its own virtual environment.
COPY constraints.txt /tmp/taskweave/constraints.txt
COPY dist/taskweave_mcp-*-py3-none-any.whl /tmp/taskweave/
RUN python3 -m venv /opt/taskweave \
    && /opt/taskweave/bin/pip install --no-cache-dir -c /tmp/taskweave/constraints.txt /tmp/taskweave/*.whl \
    && rm -rf /tmp/taskweave \
    && /opt/taskweave/bin/taskweave --version

# Never run as root. The workspace is mounted (read-only is enough for read_only jobs); job folders
# live on their own volume so they survive a new container.
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin taskweave \
    && mkdir -p /workspace /data/jobs && chown taskweave:taskweave /data/jobs
USER taskweave
ENV PATH="/opt/taskweave/bin:${PATH}" \
    TASKWEAVE_WORKSPACE=/workspace \
    TASKWEAVE_JOBS_DIR=/data/jobs \
    TASKWEAVE_MAX_PERMISSION_MODE=read_only \
    TASKWEAVE_MAX_COST_USD=2 \
    TASKWEAVE_DAILY_BUDGET_USD=10
VOLUME ["/data/jobs"]
EXPOSE 8080

# HTTP needs TASKWEAVE_AUTH_TOKEN (16+ characters); TaskWeave refuses to start without it on 0.0.0.0.
# No secret is baked into the image: pass the token and ANTHROPIC_API_KEY with -e at run time.
CMD ["taskweave", "--transport", "http", "--host", "0.0.0.0", "--port", "8080"]
