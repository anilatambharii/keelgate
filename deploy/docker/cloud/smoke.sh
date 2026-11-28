#!/usr/bin/env bash
# End-to-end check of a running dashboard and control plane: sign up through the dashboard, then
# read the account back through its backend-for-frontend. That crosses both images, the migrations
# and the row-level-security roles.
#
#   deploy/docker/cloud/smoke.sh [DASHBOARD_URL]
set -euo pipefail

BASE="${1:-http://localhost:3000}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

fail() { echo "smoke: $*" >&2; exit 1; }

# The address given to the container at run time must reach the page, so it was not baked in.
if [[ -n "${EXPECT_PUBLIC_URL:-}" ]]; then
  curl -fsS "$BASE/login" | grep -qF "$EXPECT_PUBLIC_URL" \
    || fail "the login page does not carry the runtime public URL"
fi

password="smoke-$(od -An -N12 -tx1 /dev/urandom | tr -d ' \n')"
email="smoke-$RANDOM$RANDOM@example.com"

curl -fsS -D "$WORK/headers" -o "$WORK/signup.json" \
  -H "origin: $BASE" -H 'content-type: application/json' \
  -d "{\"org_name\":\"Smoke $RANDOM\",\"email\":\"$email\",\"password\":\"$password\"}" \
  "$BASE/auth/signup" || fail "sign-up failed"

# Sent by hand: the production cookie is Secure, and this check may run over plain http.
cookie="$(tr -d '\r' < "$WORK/headers" | sed -n 's/^[Ss]et-[Cc]ookie: \(kg_session=[^;]*\).*/\1/p')"
[[ -n "$cookie" ]] || fail "sign-up set no session cookie"
grep -qi '^set-cookie: kg_session=.*HttpOnly' "$WORK/headers" || fail "the cookie is not HttpOnly"

curl -fsS -H "cookie: $cookie" "$BASE/bff/api/me" | grep -qF "$email" \
  || fail "the signed-in account could not be read back"

status="$(curl -sS -o /dev/null -w '%{http_code}' "$BASE/bff/api/me")"
[[ "$status" == "401" ]] || fail "a request without a session got $status, expected 401"

echo "smoke: ok"
