FROM golang:1.25-alpine AS build
WORKDIR /src
COPY go.mod main.go index.html ./
RUN CGO_ENABLED=0 go build -trimpath -o /out/file-relay .
FROM alpine:3.23
RUN adduser -D -u 10001 app && mkdir -p /data && chown app:app /data
COPY --from=build /out/file-relay /usr/local/bin/file-relay
USER app
ENV DATA_DIR=/data LISTEN_ADDR=0.0.0.0:8080
EXPOSE 8080
ENTRYPOINT ["/usr/local/bin/file-relay"]
