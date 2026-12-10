#!/usr/bin/env bash
#
# check-mcp-oauth.sh — check the live GetWhys MCP sign-in metadata that
# Microsoft 365 Copilot relies on.
#
# The Microsoft 365 app's agent signs users in through a sign-in configuration
# that Microsoft made with dynamic client registration (DCR) from this
# metadata, and Copilot reads it again at sign-in. The release workflow runs
# this script; PR checks don't, so they don't depend on GetWhys being up.
# Read-only: it registers no client and changes nothing.

set -euo pipefail

TEMP_DIR="$(mktemp -d)"
HEADERS_FILE="$TEMP_DIR/mcp-headers"
BODY_FILE="$TEMP_DIR/mcp-body"
trap 'rm -rf "$TEMP_DIR"' EXIT

status="$(curl -sS --max-time 20 -D "$HEADERS_FILE" -o "$BODY_FILE" \
  -w '%{http_code}' https://api.getwhys.io/mcp/org)"
if [ "$status" != "401" ]; then
  echo "FAIL: unauthenticated MCP request returned HTTP $status, expected 401." >&2
  exit 1
fi
if ! tr -d '\r' < "$HEADERS_FILE" | grep -qi \
  'resource_metadata="https://api.getwhys.io/.well-known/oauth-protected-resource/mcp/org"'; then
  echo "FAIL: MCP 401 response does not advertise the expected protected-resource metadata." >&2
  exit 1
fi

protected_resource="$(curl -fsSL --max-time 20 \
  https://api.getwhys.io/.well-known/oauth-protected-resource/mcp/org)"
printf '%s' "$protected_resource" | jq -e '
  .resource == "https://api.getwhys.io/mcp/org" and
  (.authorization_servers | index("https://api.getwhys.io/mcp/org") != null) and
  (.scopes_supported | index("mcp:tools") != null)
' >/dev/null

authorization_server="$(curl -fsSL --max-time 20 \
  https://api.getwhys.io/.well-known/oauth-authorization-server/mcp/org)"
printf '%s' "$authorization_server" | jq -e '
  .issuer == "https://api.getwhys.io/mcp/org" and
  .registration_endpoint == "https://api.getwhys.io/mcp/org/oauth/register" and
  (.authorization_endpoint | type == "string") and
  (.token_endpoint | type == "string") and
  (.code_challenge_methods_supported | index("S256") != null) and
  (.grant_types_supported | index("authorization_code") != null) and
  (.token_endpoint_auth_methods_supported | index("none") != null) and
  (.token_endpoint_auth_methods_supported | index("client_secret_basic") != null) and
  (.token_endpoint_auth_methods_supported | index("client_secret_post") != null)
' >/dev/null

echo "GetWhys MCP sign-in metadata passed."
