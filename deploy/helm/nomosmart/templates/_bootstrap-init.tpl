{{- define "nomosmart.bootstrapInitContainer" -}}
- name: deployment-readiness
  {{- include "nomosmart.backendImage" . | nindent 2 }}
  command: ["python", "-m", "app.deployment.bootstrap"]
  args: ["--mode", "check", "--wait-seconds", {{ .Values.bootstrap.waitSeconds | quote }}]
  securityContext:
    {{- toYaml .Values.securityContext | nindent 4 }}
  {{- include "nomosmart.initContainerResources" . | nindent 2 }}
  {{- include "nomosmart.configEnvFrom" . | nindent 2 }}
  env:
    {{- include "nomosmart.runtimeSecretEnv" . | nindent 4 }}
  volumeMounts:
    {{- include "nomosmart.internalCaVolumeMount" . | nindent 4 }}
{{- end -}}

{{- define "nomosmart.bootstrapEvidenceInitContainer" -}}
- name: deployment-evidence
  {{- include "nomosmart.backendImage" . | nindent 2 }}
  command: ["python", "-c"]
  args:
    - |
      import json
      import time
      from app.deployment.bootstrap import (
          BootstrapFailure,
          DeploymentBootstrapSettings,
          _bootstrap_evidence_check,
      )
      settings = DeploymentBootstrapSettings()
      deadline = time.monotonic() + {{ int .Values.bootstrap.waitSeconds }}
      while True:
          try:
              check = _bootstrap_evidence_check(settings)
              print(json.dumps({"status": "ready", "check": check.name}))
              break
          except BootstrapFailure as error:
              if time.monotonic() >= deadline:
                  raise SystemExit(error.code)
              time.sleep(3)
  securityContext:
    {{- toYaml .Values.securityContext | nindent 4 }}
  {{- include "nomosmart.initContainerResources" . | nindent 2 }}
  {{- include "nomosmart.configEnvFrom" . | nindent 2 }}
  env:
    {{- include "nomosmart.runtimeSecretEnv" . | nindent 4 }}
  volumeMounts:
    {{- include "nomosmart.internalCaVolumeMount" . | nindent 4 }}
{{- end -}}

{{/* CHG-537 HELM537-010 (O20): the frontend waits with its own image (Node), not the backend
image. Same contract as before: Backend /api/v1/ready reports ready and its deployment.database
detail equals the release migration target computed from the shared MIGRATION_* settings
(Flyway version semantics as app.deployment.migration_gate.migration_target_detail). */}}
{{- define "nomosmart.backendReadyInitContainer" -}}
- name: backend-readiness
  image: "{{ .Values.image.frontend.repository }}:{{ .Values.image.frontend.tag }}"
  imagePullPolicy: {{ .Values.image.frontend.pullPolicy }}
  command: ["node", "-e"]
  args:
    - |
      const env = process.env;
      const version = env.MIGRATION_REQUIRED_VERSION || "";
      const checksum = env.MIGRATION_REQUIRED_CHECKSUM || "";
      const baseline = env.MIGRATION_BASELINE_CHECKSUM || "";
      const int32 = (value) => /^-?[0-9]{1,10}$/.test(value) && Number(value) >= -2147483648 && Number(value) <= 2147483647;
      if (version.length > 80 || !/^[0-9]+([._][0-9]+)*$/.test(version) || !int32(checksum) || (baseline !== "" && !int32(baseline))) {
        console.error("database_migration_configuration_invalid");
        process.exit(1);
      }
      const parts = version.split(/[._]/).map((part) => BigInt(part).toString());
      while (parts.length > 1 && parts[parts.length - 1] === "0") parts.pop();
      if (parts.length === 1 && parts[0] === "0") {
        console.error("database_migration_configuration_invalid");
        process.exit(1);
      }
      let expected = "migrated:" + parts.join(".") + ":" + String(Number(checksum));
      if (baseline !== "") expected += ":SQL_BASELINE:" + String(Number(baseline));
      const url = "http://{{ include "nomosmart.fullname" . }}-backend:{{ .Values.backend.service.port }}/api/v1/ready";
      const deadline = Date.now() + {{ int .Values.bootstrap.waitSeconds }} * 1000;
      const ready = async () => {
        try {
          const response = await fetch(url, {signal: AbortSignal.timeout(5000)});
          const content = await response.text();
          if (response.status !== 200 || content.length > 65536) return false;
          const payload = JSON.parse(content);
          const database = payload && payload.status === "ready" && payload.dependencies && payload.dependencies["deployment.database"];
          return Boolean(database && database.healthy === true && database.detail === expected);
        } catch {
          return false;
        }
      };
      (async () => {
        while (!(await ready())) {
          if (Date.now() >= deadline) {
            console.error("backend_readiness_timeout");
            process.exit(1);
          }
          await new Promise((resolve) => setTimeout(resolve, 3000));
        }
        console.log('{"status":"ready","check":"backend"}');
      })();
  securityContext:
    {{- toYaml .Values.securityContext | nindent 4 }}
  {{- include "nomosmart.initContainerResources" . | nindent 2 }}
  {{- include "nomosmart.configEnvFrom" . | nindent 2 }}
{{- end -}}
