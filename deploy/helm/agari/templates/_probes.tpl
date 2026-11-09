{{/*
Renders one HTTP probe. The kubelet sends the pod IP as the Host header, which
Django would reject unless the service name is in ALLOWED_HOSTS, so the probe
uses the in-cluster DNS name explicitly.
*/}}
{{- define "agari.probe" -}}
{{- $root := .root -}}
{{- $probe := .probe -}}
httpGet:
  path: {{ $probe.path }}
  port: http
  httpHeaders:
    - name: Host
      value: {{ include "agari.fullname" $root }}
initialDelaySeconds: {{ $probe.initialDelaySeconds }}
periodSeconds: {{ $probe.periodSeconds }}
timeoutSeconds: {{ $probe.timeoutSeconds }}
failureThreshold: {{ $probe.failureThreshold }}
{{- end -}}

{{/*
Resolves a secret value: the explicit value wins, otherwise an existing Secret
key is reused so an upgrade never rotates a credential, otherwise a new random
value is generated.
*/}}
{{- define "agari.resolveSecret" -}}
{{- $value := .value -}}
{{- if not $value -}}
{{- $existing := lookup "v1" "Secret" .context.Release.Namespace (include "agari.secretName" .context) -}}
{{- if and $existing (hasKey (default dict $existing.data) .key) -}}
{{- $value = index $existing.data .key | b64dec -}}
{{- else -}}
{{- $value = randAlphaNum (int .length) -}}
{{- end -}}
{{- end -}}
{{- $value -}}
{{- end -}}

{{- define "agari.djangoSecretKey" -}}
{{- include "agari.resolveSecret" (dict "context" . "key" "djangoSecretKey" "value" .Values.secret.djangoSecretKey "length" 64) -}}
{{- end -}}

{{/* The database password, shared by the bundled PostgreSQL and the app. */}}
{{- define "agari.databasePassword" -}}
{{- $value := .Values.secret.databasePassword -}}
{{- if not $value -}}
{{- $value = .Values.postgresql.auth.password -}}
{{- end -}}
{{- include "agari.resolveSecret" (dict "context" . "key" "databasePassword" "value" $value "length" 32) -}}
{{- end -}}
