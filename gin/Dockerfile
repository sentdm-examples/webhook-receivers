FROM golang:1.26-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/receiver ./cmd/receiver

FROM alpine:3.25
RUN adduser -D -u 10001 app && mkdir /data && chown app /data
COPY --from=build /out/receiver /usr/local/bin/receiver
USER app
ENV DATABASE_PATH=/data/events.db PORT=8080
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s CMD sh -c 'wget -qO- "http://127.0.0.1:${PORT}/healthz" >/dev/null || exit 1'
CMD ["receiver"]
