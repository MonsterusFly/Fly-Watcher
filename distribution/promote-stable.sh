#!/bin/sh
# Run ONLY after the audit, corresponding-source review, native install and CA preflight pass.
# Requires skopeo, jq and authenticated registry write access.
set -eu
repo=ghcr.io/monsterusfly/fly-watcher
digest="${1:?Supply approved sha256 manifest digest}"
printf '%s\n' "$digest" | grep -Eq '^sha256:[a-f0-9]{64}$'
report="${2:?Supply reviewed vulnerability JSON from audit}"
approval="${3:?Supply signed-off release approval JSON}"
jq -e --arg digest "$digest" '
  .digest == $digest and .revision == "816c363318adc3cc455c2372c1dd4584a7439dd4" and
  .security_review == true and .licence_review == true and .native_install == true and
  .regression == true and .remote_turn == true and .ca_preflight == true and
  (.reviewer | type == "string" and length > 0)
' "$approval" >/dev/null
jq -e --arg ref "$repo@$digest" '
  (.Metadata.RepoDigests // [] | index($ref)) != null and
  (.Results | type == "array" and length > 0) and
  ([.Results[] | .Vulnerabilities[]? | select(.Severity=="HIGH" or .Severity=="CRITICAL")] | length == 0)
' "$report" >/dev/null
source="$repo@$digest"
skopeo inspect --raw "docker://$source" | jq -e '.mediaType=="application/vnd.docker.distribution.manifest.v2+json"' >/dev/null
skopeo inspect "docker://$source" | jq -e '.Labels["org.opencontainers.image.revision"]=="816c363318adc3cc455c2372c1dd4584a7439dd4"' >/dev/null
# Manual approval is not a substitute for reviewing actual evidence.
printf 'Type PROMOTE %s to publish stable: ' "$digest"
read -r answer
[ "$answer" = "PROMOTE $digest" ] || exit 1
# Do not overwrite an existing beta tag with different content.
if old=$(skopeo inspect --format '{{.Digest}}' "docker://$repo:1.0.0-beta.1" 2>/dev/null); then
    [ "$old" = "$digest" ] || { echo "Beta tag already exists with different digest"; exit 1; }
fi
skopeo copy --preserve-digests "docker://$source" "docker://$repo:1.0.0-beta.1"
test "$(skopeo inspect --format '{{.Digest}}' "docker://$repo:1.0.0-beta.1")" = "$digest"
skopeo copy --preserve-digests "docker://$source" "docker://$repo:stable"
test "$(skopeo inspect --format '{{.Digest}}' "docker://$repo:stable")" = "$digest"
echo "Published exact approved digest; development tags unchanged."
