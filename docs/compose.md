# Verify a Docker Compose service without a registry

Use this workflow when the existing build loads an image into Docker and Compose runs that local image. The verifier works with the Docker build's image **configuration** SHA-256, ordered uncompressed layer digests (DiffIDs), target platform and the instance that served each response. The registry-based workflow uses a different digest, the image **manifest** or index SHA-256. Keep the two binding types distinct. [OCI image configuration](https://github.com/opencontainers/image-spec/blob/v1.1.1/config.md)

## Capture the build and identify the running container

Run the following steps in the trusted build and deployment jobs, with their ordinary Docker permissions. Use the same frozen build inputs and Gargli target selection throughout. The commands assume POSIX shell, Docker with Compose v2, `jq` and Gargli. Select the appropriate build and deployment contexts explicitly if they are different. Keep the QA configuration and permanent records on the operator's workstation. Store Docker archives and raw job inputs in a private temporary directory outside the Docker build context. Exclude local QA records from copied product sources and from the Docker build context.

1. Before building, run the capture in the [build integration guide](qa.md#record-the-source-used-by-a-deployment). Save the capture under `.gargli/builds/` and retain the returned `capture_sha256` in a protected job output.
2. Make the existing build record its immutable result. For a single-platform build that loads into the local engine, collect the raw image archive from that exact image. Keep using the project's usual Compose configuration and deployment procedure. If a separate host runs the image, use the normal delivery process and collect runtime evidence on the daemon that actually serves traffic.

```sh
docker buildx build --load --platform "$PLATFORM" --provenance=false \
  --metadata-file "$PRIVATE/build.json" --tag "$LOCAL_TAG" "$CONTEXT"
jq -er '."containerimage.config.digest" | select(test("^sha256:[0-9a-f]{64}$"))' \
  "$PRIVATE/build.json" > "$PRIVATE/build.iid"
docker image save --output "$PRIVATE/image.tar" "$LOCAL_TAG"
```

The IID file must contain the build job's image **config** digest. If your builder's `--iidfile` already returns that config digest, its file can be supplied directly. Some build modes return a manifest or index digest instead. Use the build metadata field above for those modes. Gargli checks the saved archive against the selected digest even if the local tag moved before the save.

3. After Compose starts the service, identify the running container in the reviewed project. A single-replica example follows. Run with shell error checking enabled (`set -eu`). If there are multiple possible backends, select the one that handled the request using trusted routing evidence; an arbitrary first match cannot identify the serving instance. Read the image by the container's actual immutable `Image` field.

```sh
ids=$(docker compose -p "$PROJECT" ps --status running --quiet "$COMPOSE_SERVICE")
test "$(printf '%s\n' "$ids" | awk 'NF {n++} END {print n+0}')" = 1
cid=$ids
docker container inspect "$cid" | jq '[.[] | {
  Id, Image, RestartCount, State: (.State | {Running, Status, Paused, Restarting, Dead, StartedAt}),
  Config: {Labels: (.Config.Labels | with_entries(select(
    .key == "com.docker.compose.project" or .key == "com.docker.compose.service" or .key == "com.docker.compose.oneoff"
  )))}
}]' > "$PRIVATE/container.json"
image_id=$(jq -er '.[0].Image' "$PRIVATE/container.json")
docker image inspect "$image_id" | jq '[.[] | {Id, Os, Architecture, Variant: (.Variant // ""), RootFS}]' \
  > "$PRIVATE/image.json"
```

4. Bind the build capture to the delivered image and initial running instance. Supply `PLATFORM` in Docker's `os/arch[/variant]` form, such as `linux/amd64`. The capture and resulting binding can live in the [local project's evidence directories](qa.md#keep-the-records-on-the-qa-workstation).

```sh
gargli --config "$QA_CONFIG" compose-bind \
  --service "$SERVICE" --environment "$ENVIRONMENT" --platform "$PLATFORM" \
  --compose-project "$PROJECT" --compose-service "$COMPOSE_SERVICE" \
  --capture "$BUILD_RECORD" --capture-sha256 "$CAPTURE_SHA256" \
  --iidfile "$PRIVATE/build.iid" --artifact "$PRIVATE/image.tar" \
  --image-inspect "$PRIVATE/image.json" --container-inspect "$PRIVATE/container.json" \
  --output "$BINDING_RECORD"
```

Retain the returned `binding_sha256` in the protected deployment job output. The published binding records the ordered DiffIDs, platform, Compose selection, capture digest and initial service identity. Keep its permissions private. Review the identity and configure the external `cases-json` checker with its service, environment, deployment and instance, plus `deployment_kind: "docker-compose-image-config"` and a probe timeout. The deployment value is the configuration digest, with its 64 lowercase hexadecimal digits. A tag can move between builds. Registry publication, a new daemon and a resident monitoring service are unnecessary for this workflow.

The verifier accepts a single-image, uncompressed Docker save archive with plain or gzip-compressed layers. The archive and total expanded layer bytes each have an 8 GiB limit, with at most 128 layers. Each inspect input is limited to 4 MiB. A different archive format or a platform mismatch requires fresh evidence in a supported format.

## Attribute a check to a release and an instance

On every identity probe, repeat the read-only Docker observations against the running deployment. Pass the fresh observations to the CLI. Supply the reviewed release binding and its digest from the protected operator configuration.

```sh
gargli --config "$QA_CONFIG" compose-observe \
  --binding "$BINDING_RECORD" --binding-sha256 "$BINDING_SHA256" \
  --image-inspect "$PRIVATE/image.json" --container-inspect "$PRIVATE/container.json"
```

Use the JSON output in the checker's identity phase. The binding file from deployment time alone is historical evidence. The instance digest reflects the full container ID, start time and restart count. If a container restarts between the two probes, the checker loses its product verdicts even if the image is unchanged. The underlying post-probe codes are `SERVICE_SNAPSHOT_INSTANCE_CHANGED` for a restarted or replaced instance of the same image and `SERVICE_SNAPSHOT_CHANGED` for a different image in the same service and environment. If the new image has no reviewed source mapping, `compose-observe` can report a `service_observation` containing the observed image and instance without a snapshot. This identifies a conflict or swap and can never certify a passing case. Missing evidence leaves the affected cases unverified.

To attach a six-field `service_identity` to a case, establish which container produced the **actual business response**. One option for a container-local check is a request made through `docker exec` targeting the full observed container ID and its loopback service with no proxy. Verify its instance before and after the request. That observation covers the container-local route only. To check a public gateway, CDN or load balancer, obtain trustworthy per-response backend and instance evidence from that route. Inspecting a container next to an unrelated HTTP request cannot prove where the request went. When several requests contribute to a case, all of them need attributable evidence. Do not attach the binding's expected identity to an unattributed response.

Compose access belongs in a reviewed operator adapter. Access to the Docker socket is privileged. Keep it out of the product container and avoid granting it to a model or an untrusted checker. A trusted deployment-side process can collect the necessary read-only fields and deliver fresh, request-correlated evidence. Persist the filtered binding and official run export locally. Image archives and unfiltered Docker inspect results can contain private source, environment settings and other deployment material. [Docker image save](https://docs.docker.com/reference/cli/docker/image/save/) · [Docker Compose ps](https://docs.docker.com/reference/cli/docker/compose/ps/)

After reviewing the contract, run [offline preflight](qa.md#inspect-readiness-before-submission) and submit through the existing MCP. For a Compose-bound item the evidence file's `service_identity` also includes the reviewed `deployment_kind` and `instance`. Write the result to `.gargli/exports/<run-id>.json` with `export-run`. No execution history needs to be written to the application server.
