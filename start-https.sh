#!/usr/bin/env sh
# HTTPS mode: same receiver over https://<this PC>:5443 with a self-signed certificate.
# Browser notifications then work from other PCs once they trust /certificate.
exec "$(dirname -- "$0")/start.sh" --https "$@"
