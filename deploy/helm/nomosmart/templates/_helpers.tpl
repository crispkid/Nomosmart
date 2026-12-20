{{- define "nomosmart.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Legacy fallback with a copied, field-wise Beat override. Never mutate Worker. */}}
{{- define "nomosmart.beatResources" -}}
{{- $resources := deepCopy .Values.worker.resources -}}
{{- $override := .Values.beat.resources | default dict -}}
{{- mergeOverwrite $resources (deepCopy $override) | toYaml -}}
{{- end -}}

{{/* Explicit defaults also cover old releases upgraded with --reuse-values. */}}
{{- define "nomosmart.publicApiEnabled" -}}
{{- $enabled := true -}}
{{- if hasKey .Values.ingress "publicApi" -}}
{{- if hasKey .Values.ingress.publicApi "enabled" -}}
{{- $enabled = .Values.ingress.publicApi.enabled -}}
{{- end -}}
{{- end -}}
{{- $gateway := and .Values.gatewayApi .Values.gatewayApi.enabled -}}
{{- if and (or .Values.ingress.enabled $gateway) $enabled -}}true{{- else -}}false{{- end -}}
{{- end -}}

{{/* CHG-580 INGRESS580-001: which controller annotations the Ingress objects carry.
Omitted (also in older --reuse-values releases) means ingress-nginx, the earlier behavior. */}}
{{- define "nomosmart.ingressProfile" -}}
{{- default "ingress-nginx" .Values.ingress.profile -}}
{{- end -}}

{{/* Annotations for one Ingress: the operator's ingress.annotations, plus, for the
ingress-nginx profile only, the HTTPS redirect (unless the operator set it), the given
per-Ingress keys and the onboarding allowlist outside the operational phase.
Call with (dict "root" $ "nginx" (dict ...)). */}}
{{- define "nomosmart.ingressAnnotations" -}}
{{- $root := .root -}}
{{- $annotations := deepCopy ($root.Values.ingress.annotations | default dict) -}}
{{- if eq (include "nomosmart.ingressProfile" $root) "ingress-nginx" -}}
{{- if not (hasKey $annotations "nginx.ingress.kubernetes.io/ssl-redirect") -}}
{{- $_ := set $annotations "nginx.ingress.kubernetes.io/ssl-redirect" "true" -}}
{{- end -}}
{{- range $key, $value := .nginx -}}
{{- $_ := set $annotations $key $value -}}
{{- end -}}
{{- if ne $root.Values.bootstrap.deploymentPhase "operational" -}}
{{- $_ := set $annotations "nginx.ingress.kubernetes.io/whitelist-source-range" $root.Values.bootstrap.onboardingAdminAllowCidr -}}
{{- end -}}
{{- end -}}
{{- if $annotations -}}
{{- toYaml $annotations -}}
{{- end -}}
{{- end -}}

{{/* CHG-580 ALLOWLIST580-001: the chart enforces bootstrap.onboardingAdminAllowCidr only through
ingress-nginx annotations. Any other entry (generic Ingress profile or Gateway API routes) outside
the operational phase needs the operator to confirm the controller enforces it. */}}
{{- define "nomosmart.onboardingAllowlistGuard" -}}
{{- $gateway := and .Values.gatewayApi .Values.gatewayApi.enabled -}}
{{- $generic := and .Values.ingress.enabled (ne (include "nomosmart.ingressProfile" .) "ingress-nginx") -}}
{{- if and (ne .Values.bootstrap.deploymentPhase "operational") (or $gateway $generic) -}}
{{- if ne (default "chart" .Values.bootstrap.onboardingAllowlistEnforcedBy) "controller" -}}
{{- fail (printf "bootstrap.deploymentPhase %s restricts access to %s, which the chart enforces only with ingress.profile ingress-nginx; enforce it on your Ingress controller or Gateway and set bootstrap.onboardingAllowlistEnforcedBy=controller" .Values.bootstrap.deploymentPhase .Values.bootstrap.onboardingAdminAllowCidr) -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* Per-file settings are authoritative; the finite transport envelope is separate.
No values.yaml default for documentUpload: explicit null must fail schema validation,
and older --reuse-values releases must derive the same effective default. */}}
{{- define "nomosmart.documentUploadRequestMiB" -}}
{{- $file := "45" -}}
{{- if hasKey .Values.backend.env "NOMOSMART_DOCUMENT_MAX_UPLOAD_SIZE_MB" -}}
{{- $file = .Values.backend.env.NOMOSMART_DOCUMENT_MAX_UPLOAD_SIZE_MB -}}
{{- else if hasKey .Values.backend.env "MAX_UPLOAD_SIZE_MB" -}}
{{- $file = .Values.backend.env.MAX_UPLOAD_SIZE_MB -}}
{{- end -}}
{{- if not (kindIs "string" $file) -}}
{{- fail "document upload file limit must be an integer environment string" -}}
{{- end -}}
{{- if not (regexMatch "^[1-9][0-9]{0,4}$" $file) -}}
{{- fail "document upload file limit must be an integer in 1..10240 MiB" -}}
{{- end -}}
{{- if gt (int $file) 10240 -}}{{- fail "document upload file limit exceeds 10240 MiB" -}}{{- end -}}
{{- $minimum := add (int $file) 1 -}}
{{- $request := $minimum -}}
{{- if hasKey .Values.ingress "documentUpload" -}}
{{- if hasKey .Values.ingress.documentUpload "requestMaxSizeMiB" -}}
{{- $request = .Values.ingress.documentUpload.requestMaxSizeMiB -}}
{{- end -}}
{{- end -}}
{{- if or (lt (int $request) (int $minimum)) (gt (int $request) 10241) -}}
{{- fail "document upload request limit must be at least file limit + 1 MiB and at most 10241 MiB" -}}
{{- end -}}
{{- printf "%dm" (int $request) -}}
{{- end -}}

{{- define "nomosmart.postgresqlHost" -}}
{{- if and (eq .Values.postgresql.mode "bundled") .Values.postgresql.operator.enabled -}}
{{- printf "%s-postgresql-rw" (include "nomosmart.fullname" .) -}}
{{- else if eq .Values.postgresql.mode "bundled" -}}
{{- printf "%s-postgresql" (include "nomosmart.fullname" .) -}}
{{- else -}}
{{- .Values.postgresql.external.host -}}
{{- end -}}
{{- end -}}

{{/* R23: one validated source for both app processes; old reuse-values supported. */}}
{{- define "nomosmart.uploadSettings" -}}
{{- $request := include "nomosmart.documentUploadRequestMiB" . | trimSuffix "m" -}}
{{- $values := dict "DOCUMENT_UPLOAD_REQUEST_MAX_SIZE_MB" $request "NOMOSMART_UPLOAD_MAX_INFLIGHT" "2" "NOMOSMART_UPLOAD_IO_CHUNK_KIB" "64" "NOMOSMART_UPLOAD_METADATA_MAX_KIB" "1024" "NOMOSMART_UPLOAD_PART_HEADER_MAX_KIB" "16" "NOMOSMART_UPLOAD_IDLE_TIMEOUT_SECONDS" "60" "NOMOSMART_UPLOAD_TOTAL_TIMEOUT_SECONDS" "600" "NOMOSMART_UPLOAD_SCRATCH_MAX_MIB" "256" "NOMOSMART_UPLOAD_SCRATCH_DIR" "/var/lib/nomosmart-upload/private" -}}
{{- $ranges := dict "NOMOSMART_UPLOAD_MAX_INFLIGHT" (list 1 16) "NOMOSMART_UPLOAD_IO_CHUNK_KIB" (list 4 1024) "NOMOSMART_UPLOAD_METADATA_MAX_KIB" (list 64 4096) "NOMOSMART_UPLOAD_PART_HEADER_MAX_KIB" (list 4 64) "NOMOSMART_UPLOAD_IDLE_TIMEOUT_SECONDS" (list 5 600) "NOMOSMART_UPLOAD_TOTAL_TIMEOUT_SECONDS" (list 10 3600) "NOMOSMART_UPLOAD_SCRATCH_MAX_MIB" (list 18 163872) -}}
{{- range $key, $value := $values -}}
{{- if hasKey $.Values.backend.env $key -}}
{{- $configured := index $.Values.backend.env $key -}}
{{- if not (kindIs "string" $configured) -}}{{- fail (printf "%s must be an environment string" $key) -}}{{- end -}}
{{- if and (eq $key "DOCUMENT_UPLOAD_REQUEST_MAX_SIZE_MB") (ne $configured $request) -}}{{- fail "Upload request limit must match ingress.documentUpload.requestMaxSizeMiB" -}}{{- end -}}
{{- $_ := set $values $key $configured -}}
{{- end -}}
{{- end -}}
{{- range $key, $bounds := $ranges -}}
{{- $value := index $values $key -}}
{{- if or (not (regexMatch "^[0-9]{1,6}$" $value)) (lt (int $value) (index $bounds 0)) (gt (int $value) (index $bounds 1)) -}}
{{- fail (printf "%s is outside its bounded upload range" $key) -}}
{{- end -}}
{{- end -}}
{{- if lt (int $values.NOMOSMART_UPLOAD_SCRATCH_MAX_MIB) (int (add (mul (int $request) (int $values.NOMOSMART_UPLOAD_MAX_INFLIGHT)) 16)) -}}{{- fail "Upload scratch must cover all slots plus 16 MiB" -}}{{- end -}}
{{- if lt (int $values.NOMOSMART_UPLOAD_TOTAL_TIMEOUT_SECONDS) (int $values.NOMOSMART_UPLOAD_IDLE_TIMEOUT_SECONDS) -}}{{- fail "Upload total timeout must not be shorter than idle timeout" -}}{{- end -}}
{{- if gt (int $values.NOMOSMART_UPLOAD_PART_HEADER_MAX_KIB) (int $values.NOMOSMART_UPLOAD_METADATA_MAX_KIB) -}}{{- fail "Upload part header cannot exceed metadata budget" -}}{{- end -}}
{{- if not (regexMatch "^/var/lib/nomosmart-upload/[A-Za-z0-9_-]+$" $values.NOMOSMART_UPLOAD_SCRATCH_DIR) -}}{{- fail "Upload scratch must be a private child of its dedicated disk mount" -}}{{- end -}}
{{- range $key, $value := $.Values.frontend.env -}}
{{- if hasKey $values $key -}}
{{- if ne $value (index $values $key) -}}{{- fail (printf "%s must match the shared Backend upload configuration" $key) -}}{{- end -}}
{{- end -}}
{{- end -}}
{{- toJson $values -}}
{{- end -}}

{{- define "nomosmart.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "nomosmart.labels" -}}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version | replace "+" "_" }}
app.kubernetes.io/name: {{ include "nomosmart.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "nomosmart.selectorLabels" -}}
app.kubernetes.io/name: {{ include "nomosmart.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "nomosmart.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "nomosmart.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{- define "nomosmart.haAffinity" -}}
podAntiAffinity:
  requiredDuringSchedulingIgnoredDuringExecution:
    - labelSelector:
        matchLabels:
          app.kubernetes.io/name: {{ include "nomosmart.name" .root }}
          app.kubernetes.io/instance: {{ .root.Release.Name }}
          app.kubernetes.io/component: {{ .component }}
      topologyKey: {{ .root.Values.highAvailability.topologyKey }}
{{- end -}}

{{/* CHG-518 HELM518-001: image pull secrets for every Pod (application, Job and bundled data service). */}}
{{- define "nomosmart.imagePullSecrets" -}}
{{- with .Values.imagePullSecrets }}
imagePullSecrets:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{/* CHG-518 HELM518-001: global nodeSelector and tolerations for every Pod. A component's own
tolerations (passed as .tolerations, for example redis.tolerations) replace the global list. */}}
{{- define "nomosmart.podPlacement" -}}
{{- with .root.Values.nodeSelector }}
nodeSelector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with (default .root.Values.tolerations .tolerations) }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{/* CHG-518 HELM518-001: application Pods and Jobs use the component's HA anti-affinity when HA is on,
otherwise the global affinity. Bundled data services keep their own affinity (D518-04). */}}
{{- define "nomosmart.appAffinity" -}}
{{- if and .component .root.Values.highAvailability.enabled }}
affinity:
  {{- include "nomosmart.haAffinity" (dict "root" .root "component" .component) | nindent 2 }}
{{- else }}
{{- with .root.Values.affinity }}
affinity:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end }}
{{- end -}}

{{- define "nomosmart.secretName" -}}
{{- if .Values.secrets.existingSecret -}}
{{- .Values.secrets.existingSecret -}}
{{- else -}}
{{- printf "%s-secrets" (include "nomosmart.fullname" .) -}}
{{- end -}}
{{- end -}}

{{- define "nomosmart.runtimeSecretEnv" -}}
{{- range $key := list "AUTH_ENCRYPTION_KEY" "APP_ENCRYPTION_KEY" "DATABASE_URL" "REDIS_URL" "REDIS_SENTINEL_PASSWORD" "CELERY_BROKER_URL" "S3_ACCESS_KEY_ID" "S3_SECRET_ACCESS_KEY" "OPENSEARCH_PASSWORD" "NEO4J_PASSWORD" }}
{{- $secretKey := $key }}
{{- if and (eq $key "REDIS_SENTINEL_PASSWORD") (eq $.Values.redis.mode "bundled") (eq $.Values.redis.auth.username $.Values.redis.auth.replicationUsername) (eq $.Values.redis.auth.username $.Values.redis.auth.sentinelUsername) }}
{{- $secretKey = $.Values.redis.auth.passwordSecretKey }}
{{- end }}
- name: {{ $key }}
  valueFrom:
    secretKeyRef:
      name: {{ include "nomosmart.secretName" $ }}
      key: {{ $secretKey }}
      {{- if has $key (list "AUTH_ENCRYPTION_KEY" "CELERY_BROKER_URL") }}
      {{- /* CHG-579 SECRETS579-001: without CELERY_BROKER_URL the broker uses REDIS_URL. */}}
      optional: true
      {{- end }}
{{- end }}
{{- if include "nomosmart.postgresqlPooler" $ }}
- name: NOMOSMART_DATABASE_DIRECT_URL
  valueFrom:
    secretKeyRef:
      name: {{ include "nomosmart.secretName" $ }}
      key: NOMOSMART_DATABASE_DIRECT_URL
{{- end }}
{{- end -}}

{{- define "nomosmart.runtimeSecretVolumeMount" -}}
- name: runtime-secret
  mountPath: {{ printf "/var/run/nomosmart-secrets/%s" (include "nomosmart.secretName" .) | quote }}
  readOnly: true
{{- end -}}

{{- define "nomosmart.runtimeSecretVolume" -}}
- name: runtime-secret
  secret:
    secretName: {{ include "nomosmart.secretName" . }}
    defaultMode: 0400
{{- end -}}

{{/*
CHG-248 installer stage boundaries. "operational" preserves ordinary Helm
installs; the guided installer uses "foundation" before any application
workload, and "application" for the one-shot migration/bootstrap revision.
*/}}
{{- define "nomosmart.applicationStageEnabled" -}}
{{- $stage := default "operational" .Values.installer.deploymentStage -}}
{{- if or (eq $stage "application") (eq $stage "operational") -}}true{{- end -}}
{{- end -}}

{{- define "nomosmart.applicationJobsEnabled" -}}
{{- $stage := default "operational" .Values.installer.deploymentStage -}}
{{- if and (eq $stage "application") (not .Values.bootstrap.finalize.enabled) -}}true{{- end -}}
{{- end -}}

{{/* Optional per-Pod DNS settings; never changes cluster-wide resolution. */}}
{{- define "nomosmart.localPodDnsConfig" -}}
{{- with .Values.podHostAliases }}
hostAliases:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- if or .Values.podDnsOverTcp .Values.localDevelopment.dnsOverTcp }}
dnsConfig:
  options:
    - {name: ndots, value: "1"}
    - {name: use-vc}
{{- end }}
{{- end -}}


{{/* CHG-537 B6: the backend image reference shared by every backend-image container. */}}
{{- define "nomosmart.backendImage" -}}
image: "{{ .Values.image.backend.repository }}:{{ .Values.image.backend.tag }}"
imagePullPolicy: {{ .Values.image.backend.pullPolicy }}
{{- end -}}

{{/* CHG-537 B6: non-sensitive settings for application containers. */}}
{{- define "nomosmart.configEnvFrom" -}}
envFrom:
  - configMapRef:
      name: {{ include "nomosmart.fullname" . }}-config
{{- end -}}

{{/* CHG-537 B6: application Pod annotations; the release annotation rolls Pods on every upgrade. */}}
{{- define "nomosmart.appPodAnnotations" -}}
annotations:
  nomosmart.io/deployment-release: {{ printf "%s-%d" .Release.Name .Release.Revision | quote }}
{{- with .Values.podAnnotations }}
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{/* CHG-537 HELM537-009 (E68): init containers use the bounded Job resources, so a namespace
ResourceQuota without a LimitRange can still admit the Pod. The requests stay below every main
container's requests, so scheduling is unchanged. */}}
{{- define "nomosmart.initContainerResources" -}}
resources:
  {{- toYaml .Values.jobs.resources | nindent 2 }}
{{- end -}}

{{/* CHG-537 HELM537-002 (E61): with an HPA the Deployment leaves replicas to the autoscaler;
otherwise every upgrade would first scale back to replicaCount. */}}
{{- define "nomosmart.deploymentReplicas" -}}
{{- $autoscaling := index (.root.Values.autoscaling | default dict) .component | default dict -}}
{{- if not $autoscaling.enabled }}
replicas: {{ index .root.Values.replicaCount .component }}
{{- end }}
{{- end -}}

{{/* CHG-537 HELM537-001 (E10): bootstrap evidence identifies the release name and application
version, not the Helm revision, so a configuration-only `helm upgrade` (finalize, operational)
keeps finding the evidence the application-stage bootstrap Job wrote. A new application version
goes through the application stage (migration and bootstrap Jobs), which writes its evidence.
The installer sets bootstrap.evidenceRelease explicitly and is unchanged. */}}
{{- define "nomosmart.bootstrapEvidenceRelease" -}}
{{- if .Values.bootstrap.evidenceRelease -}}
{{- .Values.bootstrap.evidenceRelease -}}
{{- else -}}
{{- regexReplaceAll "[^A-Za-z0-9._:-]" (printf "%s-%s" .Release.Name .Chart.AppVersion) "-" | trunc 255 -}}
{{- end -}}
{{- end -}}

{{/* CHG-537 HELM537-008 (E67): verify bundled PostgreSQL TLS (hostname and CA) for every chart-built URL. */}}
{{/* CHG-614 PGTUNE614-001: postgresql.parameters, refusing the chart-managed security and replication settings. */}}
{{- define "nomosmart.postgresqlParameters" -}}
{{- $managed := list "ssl" "password_encryption" "wal_level" "synchronous_commit" "listen_addresses" "port" -}}
{{- range $name, $value := .Values.postgresql.parameters | default dict -}}
{{- if or (has $name $managed) (hasPrefix "ssl_" $name) -}}
{{- fail (printf "postgresql.parameters.%s is chart-managed and cannot be set" $name) -}}
{{- end -}}
{{- end -}}
{{- toJson (.Values.postgresql.parameters | default dict) -}}
{{- end -}}

{{/* CHG-614 POOLER614-001: whether the application connects through the CloudNativePG Pooler. */}}
{{- define "nomosmart.postgresqlPooler" -}}
{{- if and .Values.postgresql.pooler .Values.postgresql.pooler.enabled -}}
{{- if not (and (eq .Values.postgresql.mode "bundled") .Values.postgresql.operator.enabled) -}}
{{- fail "postgresql.pooler.enabled needs postgresql.mode=bundled and postgresql.operator.enabled" -}}
{{- end -}}
true
{{- end -}}
{{- end -}}

{{- define "nomosmart.postgresqlTlsQuery" -}}
sslmode=verify-full&sslrootcert=/etc/nomosmart/tls/postgresql-ca.crt
{{- end -}}
