# Used by `gw` (black-hole next hop, ip_forward=0, `sleep infinity`) and by the
# one-shot `route-setup` sidecar (needs ip and iptables).
FROM alpine:3.20
RUN apk add --no-cache iproute2 iptables iptables-legacy
CMD ["sleep", "infinity"]
