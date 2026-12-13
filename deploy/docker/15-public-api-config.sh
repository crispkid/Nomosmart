#!/bin/sh
# Runs before the official nginx image's template envsubst step.
set -eu
# Compose supplies defaults. Do not default inside this child process: its
# exports cannot configure the later envsubst process, and empty values are bad.
: "${BACKEND_EDGE_UPSTREAM?Missing BACKEND_EDGE_UPSTREAM}"
: "${PUBLIC_API_READ_TIMEOUT_SECONDS?Missing PUBLIC_API_READ_TIMEOUT_SECONDS}"
: "${FRONTEND_EDGE_UPSTREAM?Missing FRONTEND_EDGE_UPSTREAM}"

fail() { printf '%s\n' "Invalid public API edge configuration: $1" >&2; exit 1; }
# Internal Compose HTTP origin only, no credentials, paths, query or directives.
# TLS terminates at the existing edge; this does not disable upstream TLS checks.
# CHG-579 EDGE579-001: both upstreams become nginx upstream servers, so both get the same check.
check_upstream() {
  value=$1; name=$2
  [ "$value" = "$(printf '%s' "$value" | tr -d '\r\n')" ] || fail "$name"
  printf '%s\n' "$value" | grep -Eq '^http://([A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:]+\])(:[0-9]{1,5})?$' || fail "$name"
  case "$value" in
    *]:*) port=${value##*:} ;;
    *]) port=80 ;;
    *) authority=${value#http://}; port=${authority##*:}; [ "$port" != "$authority" ] || port=80 ;;
  esac
  case "$port" in 0*|*[!0-9]*) fail "$name" ;; esac
  [ "$port" -ge 1 ] && [ "$port" -le 65535 ] || fail "$name"
}
check_upstream "$BACKEND_EDGE_UPSTREAM" BACKEND_EDGE_UPSTREAM
check_upstream "$FRONTEND_EDGE_UPSTREAM" FRONTEND_EDGE_UPSTREAM
case "$PUBLIC_API_READ_TIMEOUT_SECONDS" in ''|0*|*[!0-9]*|?????*) fail PUBLIC_API_READ_TIMEOUT_SECONDS ;; esac
[ "$PUBLIC_API_READ_TIMEOUT_SECONDS" -ge 1 ] && [ "$PUBLIC_API_READ_TIMEOUT_SECONDS" -le 3600 ] || fail PUBLIC_API_READ_TIMEOUT_SECONDS
