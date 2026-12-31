ARG DOCKER_LIBRARY_MIRROR=docker.m.daocloud.io/library
FROM ${DOCKER_LIBRARY_MIRROR}/node:22-alpine AS builder
ARG NPM_REGISTRY=https://registry.npmmirror.com

WORKDIR /app
RUN if [ -n "${NPM_REGISTRY}" ]; then npm config set registry "${NPM_REGISTRY}"; fi \
    && npm install -g pnpm
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
RUN if [ -n "${NPM_REGISTRY}" ]; then pnpm config set registry "${NPM_REGISTRY}"; fi \
    && pnpm install --frozen-lockfile
COPY . .
RUN pnpm run build

FROM ${DOCKER_LIBRARY_MIRROR}/nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /app/dist /usr/share/nginx/html
EXPOSE 80
CMD ["nginx", "-g", "daemon off;"]
