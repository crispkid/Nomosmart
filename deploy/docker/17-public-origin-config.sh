#!/bin/sh
# Sourced by the official nginx entrypoint before envsubst, including on rerun.
set -eu
case "${EDGE_HTTPS_PORT:-}" in
  ''|*[!0-9]*) echo 'Invalid configured HTTPS port' >&2; exit 2 ;;
esac
test "$EDGE_HTTPS_PORT" -ge 1 && test "$EDGE_HTTPS_PORT" -le 65535
case "$NOMOSMART_PUBLIC_HOST" in
  ''|*[!a-z0-9.-]*) echo 'Invalid configured public hostname' >&2; exit 2 ;;
esac
NOMOSMART_PUBLIC_AUTHORITY="$NOMOSMART_PUBLIC_HOST"
if [ "$EDGE_HTTPS_PORT" -ne 443 ]; then
  NOMOSMART_PUBLIC_AUTHORITY="$NOMOSMART_PUBLIC_AUTHORITY:$EDGE_HTTPS_PORT"
fi
if [ "$NOMOSMART_PUBLIC_ORIGIN" != "https://$NOMOSMART_PUBLIC_AUTHORITY" ]; then
  echo 'Public origin and HTTPS port do not match; correct the configuration' >&2
  exit 2
fi
export NOMOSMART_PUBLIC_AUTHORITY NOMOSMART_PUBLIC_ORIGIN EDGE_HTTPS_PORT

# CHG-579 EDGE579-001: nginx upstream blocks take host[:port]; 15-public-api-config.sh validated both URLs.
FRONTEND_EDGE_AUTHORITY=${FRONTEND_EDGE_UPSTREAM#http://}
BACKEND_EDGE_AUTHORITY=${BACKEND_EDGE_UPSTREAM#http://}
export FRONTEND_EDGE_AUTHORITY BACKEND_EDGE_AUTHORITY

# CHG-631 EDGE631-003: nginx looks names up in DNS only. IP addresses and names from /etc/hosts
# (Compose extra_hosts) keep the lookup at start, which reads both.
edge_resolve_option() {
  case "$1" in '['*) return 0 ;; esac
  edge_host=${1%:*}
  case "$edge_host" in *[!0-9.]*) ;; *) return 0 ;; esac
  if awk -v name="$edge_host" '{ sub(/#.*/, ""); for (i = 2; i <= NF; i++) if (tolower($i) == tolower(name)) found = 1 } END { exit !found }' /etc/hosts; then
    return 0
  fi
  printf ' resolve'
}
FRONTEND_EDGE_RESOLVE=$(edge_resolve_option "$FRONTEND_EDGE_AUTHORITY")
BACKEND_EDGE_RESOLVE=$(edge_resolve_option "$BACKEND_EDGE_AUTHORITY")
# Set by the official image from /etc/resolv.conf (NGINX_ENTRYPOINT_LOCAL_RESOLVERS in docker-compose.yml).
if [ -z "${NGINX_LOCAL_RESOLVERS:-}" ]; then
  if [ -n "$FRONTEND_EDGE_RESOLVE$BACKEND_EDGE_RESOLVE" ]; then
    echo 'No DNS server is available to look up Backend and Frontend; check /etc/resolv.conf and the edge image' >&2
    exit 2
  fi
  NGINX_LOCAL_RESOLVERS=127.0.0.11
fi
export FRONTEND_EDGE_RESOLVE BACKEND_EDGE_RESOLVE NGINX_LOCAL_RESOLVERS

# Initial normal-admin sign-in is reachable only from the deployment allowlist.
NOMOSMART_ONBOARDING_ACCESS_RULES=''
if [ "${DEPLOYMENT_PHASE:-operational}" = onboarding ]; then
  rules='allow 127.0.0.1/32;'
  policy=${ONBOARDING_ADMIN_ALLOW_CIDR:-127.0.0.1/32}
  case "$policy" in ''|*[!0-9a-fA-F:./,]*) echo 'Invalid onboarding source policy' >&2; exit 64 ;; esac
  old_ifs=$IFS
  IFS=,
  for cidr in $policy; do
    case "$cidr" in 0.0.0.0/0|::/0) echo 'Unrestricted onboarding source is forbidden' >&2; exit 64 ;; esac
    rules="$rules allow $cidr;"
  done
  IFS=$old_ifs
  NOMOSMART_ONBOARDING_ACCESS_RULES="$rules deny all;"
fi
export NOMOSMART_ONBOARDING_ACCESS_RULES
