ARG DOCKER_LIBRARY_MIRROR=docker.m.daocloud.io/library
FROM ${DOCKER_LIBRARY_MIRROR}/golang:1.27-alpine AS builder
ARG GOPROXY=https://goproxy.cn,direct
ENV GOPROXY=${GOPROXY}

WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -o /out/gateway ./cmd/gateway

FROM ${DOCKER_LIBRARY_MIRROR}/alpine:3.21
RUN apk add --no-cache git ca-certificates && mkdir -p /var/lib/knowai
WORKDIR /app
COPY --from=builder /out/gateway /app/gateway
EXPOSE 8080
ENTRYPOINT ["/app/gateway"]
