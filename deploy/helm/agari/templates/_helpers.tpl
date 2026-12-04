{{/* Common template helpers for the AGARI platform chart. */}}

{{- define "agari.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "agari.fullname" -}}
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

{{- define "agari.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "agari.labels" -}}
helm.sh/chart: {{ include "agari.chart" . }}
{{ include "agari.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: agari
{{- end -}}

{{- define "agari.selectorLabels" -}}
app.kubernetes.io/name: {{ include "agari.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "agari.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "agari.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{- define "agari.image" -}}
{{- printf "%s:%s" .Values.image.repository (default .Chart.AppVersion .Values.image.tag) -}}
{{- end -}}

{{- define "agari.secretName" -}}
{{- default (include "agari.fullname" .) .Values.existingSecret -}}
{{- end -}}

{{- define "agari.postgresql.fullname" -}}
{{- printf "%s-postgresql" (include "agari.fullname" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "agari.databaseHost" -}}
{{- if .Values.config.database.host -}}
{{- .Values.config.database.host -}}
{{- else if .Values.postgresql.enabled -}}
{{- include "agari.postgresql.fullname" . -}}
{{- else -}}
{{- required "config.database.host is required when postgresql.enabled is false" .Values.config.database.host -}}
{{- end -}}
{{- end -}}

{{/*
Hosts Django will answer for. The pod's own service name is always included so
the kubelet probes (which send a Host header) are accepted; the ingress hosts are
added so external traffic is not rejected either.
*/}}
{{- define "agari.allowedHosts" -}}
{{- if .Values.config.allowedHosts -}}
{{- .Values.config.allowedHosts | toJson -}}
{{- else -}}
{{- $fullname := include "agari.fullname" . -}}
{{- $hosts := list $fullname (printf "%s.%s" $fullname .Release.Namespace) (printf "%s.%s.svc" $fullname .Release.Namespace) (printf "%s.%s.svc.cluster.local" $fullname .Release.Namespace) "localhost" "127.0.0.1" -}}
{{- if .Values.ingress.enabled -}}
{{- $hosts = append $hosts .Values.ingress.host -}}
{{- range .Values.ingress.extraHosts -}}
{{- $hosts = append $hosts .host -}}
{{- end -}}
{{- end -}}
{{- $hosts | uniq | toJson -}}
{{- end -}}
{{- end -}}

{{- define "agari.csrfTrustedOrigins" -}}
{{- if .Values.config.csrfTrustedOrigins -}}
{{- .Values.config.csrfTrustedOrigins | toJson -}}
{{- else -}}
{{- $origins := list -}}
{{- $scheme := "http" -}}
{{- if .Values.ingress.tls -}}
{{- $scheme = "https" -}}
{{- end -}}
{{- if .Values.ingress.enabled -}}
{{- $origins = append $origins (printf "%s://%s" $scheme .Values.ingress.host) -}}
{{- range .Values.ingress.extraHosts -}}
{{- $origins = append $origins (printf "%s://%s" $scheme .host) -}}
{{- end -}}
{{- end -}}
{{- if .Values.config.frontendUrl -}}
{{- $origins = append $origins .Values.config.frontendUrl -}}
{{- end -}}
{{- $origins | uniq | toJson -}}
{{- end -}}
{{- end -}}

{{- define "agari.corsAllowedOrigins" -}}
{{- if .Values.config.corsAllowedOrigins -}}
{{- .Values.config.corsAllowedOrigins | toJson -}}
{{- else -}}
{{- $origins := list -}}
{{- if .Values.config.frontendUrl -}}
{{- $origins = append $origins .Values.config.frontendUrl -}}
{{- end -}}
{{- $origins | uniq | toJson -}}
{{- end -}}
{{- end -}}

{{- define "agari.siteUrl" -}}
{{- if .Values.config.siteUrl -}}
{{- .Values.config.siteUrl -}}
{{- else -}}
{{- $scheme := "http" -}}
{{- if .Values.ingress.tls -}}
{{- $scheme = "https" -}}
{{- end -}}
{{- if .Values.ingress.enabled -}}
{{- printf "%s://%s" $scheme .Values.ingress.host -}}
{{- else -}}
{{- printf "http://%s.%s.svc.cluster.local" (include "agari.fullname" .) .Release.Namespace -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* Non-secret application configuration; consumed with envFrom. */}}
{{- define "agari.configMapData" -}}
PYTHONUNBUFFERED: "1"
DJANGO_DEBUG: {{ .Values.config.djangoDebug | quote }}
DJANGO_ALLOWED_HOSTS: {{ include "agari.allowedHosts" . | quote }}
DJANGO_CSRF_TRUSTED_ORIGINS: {{ include "agari.csrfTrustedOrigins" . | quote }}
DJANGO_TIME_ZONE: {{ .Values.config.timeZone | quote }}
DJANGO_LOG_LEVEL: {{ .Values.config.logLevel | quote }}
DJANGO_SECURE_SSL_REDIRECT: {{ .Values.config.secureSslRedirect | quote }}
DJANGO_SECURE_HSTS_SECONDS: {{ .Values.config.hstsSeconds | int64 | quote }}
ENVIRONMENT: {{ .Values.config.environment | quote }}
SITE_URL: {{ include "agari.siteUrl" . | quote }}
FRONTEND_URL: {{ .Values.config.frontendUrl | quote }}
CORS_ALLOWED_ORIGINS: {{ include "agari.corsAllowedOrigins" . | quote }}
# --- database -------------------------------------------------------------
DB_NAME: {{ .Values.config.database.name | quote }}
DB_USER: {{ .Values.config.database.user | quote }}
DB_HOST: {{ include "agari.databaseHost" . | quote }}
DB_PORT: {{ .Values.config.database.port | int64 | quote }}
DB_CONN_MAX_AGE: {{ .Values.config.database.connMaxAge | int64 | quote }}
# --- jwt ------------------------------------------------------------------
JWT_SIGNING_ALGORITHM: {{ .Values.config.jwt.signingAlgorithm | quote }}
JWT_ACCESS_TOKEN_LIFETIME_MINUTES: {{ .Values.config.jwt.accessTokenLifetimeMinutes | int64 | quote }}
JWT_REFRESH_TOKEN_LIFETIME_DAYS: {{ .Values.config.jwt.refreshTokenLifetimeDays | int64 | quote }}
{{- if include "agari.jwtEnabled" . }}
JWT_PRIVATE_KEY_PATH: {{ include "agari.jwtPath" . | quote }}
{{- end }}
# --- keycloak compatible oidc --------------------------------------------
KEYCLOAK_COMPAT_ENABLED: {{ .Values.config.keycloak.compatEnabled | quote }}
KEYCLOAK_CLIENT_ID: {{ .Values.config.keycloak.clientId | quote }}
KEYCLOAK_FRONTEND_CLIENT_ID: {{ .Values.config.keycloak.frontendClientId | quote }}
KEYCLOAK_TRUSTED_CLIENT_IDS: {{ .Values.config.keycloak.trustedClientIds | quote }}
KEYCLOAK_CLIENT_SECRETS: {{ .Values.config.keycloak.clientSecrets | toJson | quote }}
KEYCLOAK_SERVICE_ACCOUNT_ROLE: {{ .Values.config.keycloak.serviceAccountRole | quote }}
KEYCLOAK_SERVICE_ACCOUNT_ROLES: {{ .Values.config.keycloak.serviceAccountRoles | quote }}
# --- object storage -------------------------------------------------------
OBJECT_STORAGE_ENDPOINT: {{ .Values.config.objectStorage.endpoint | quote }}
OBJECT_STORAGE_PUBLIC_ENDPOINT: {{ .Values.config.objectStorage.publicEndpoint | quote }}
OBJECT_STORAGE_BUCKET: {{ .Values.config.objectStorage.bucket | quote }}
OBJECT_STORAGE_REGION: {{ .Values.config.objectStorage.region | quote }}
OBJECT_STORAGE_USE_SSL: {{ .Values.config.objectStorage.useSsl | quote }}
# --- search ---------------------------------------------------------------
ELASTICSEARCH_URL: {{ .Values.config.elasticsearch.url | quote }}
ELASTICSEARCH_INDEX: {{ .Values.config.elasticsearch.index | quote }}
ELASTICSEARCH_USERNAME: {{ .Values.config.elasticsearch.username | quote }}
ELASTICSEARCH_REQUEST_TIMEOUT: {{ .Values.config.elasticsearch.requestTimeout | int64 | quote }}
# --- email ----------------------------------------------------------------
DEFAULT_FROM_EMAIL: {{ .Values.config.email.defaultFrom | quote }}
EMAIL_BACKEND: {{ .Values.config.email.backend | quote }}
{{- if .Values.config.email.host }}
EMAIL_HOST: {{ .Values.config.email.host | quote }}
EMAIL_PORT: {{ .Values.config.email.port | int64 | quote }}
EMAIL_HOST_USER: {{ .Values.config.email.username | quote }}
EMAIL_USE_TLS: {{ .Values.config.email.useTls | quote }}
EMAIL_USE_SSL: {{ .Values.config.email.useSsl | quote }}
{{- end }}
{{- with .Values.config.email.catchDomains }}
MAIL_CATCH_DOMAINS: {{ toJson . | quote }}
{{- end }}
# --- behaviour switches ---------------------------------------------------
AGARI_PUBLIC_DOCS: {{ .Values.config.behaviour.publicDocs | quote }}
AGARI_EXPOSE_ADMIN_API: {{ .Values.config.behaviour.exposeAdminApi | quote }}
AGARI_ALLOW_USER_ID_HEADER: {{ .Values.config.behaviour.allowUserIdHeader | quote }}
ALLOW_DUPLICATE_ISOLATE_IDS: {{ .Values.config.behaviour.allowDuplicateIsolateIds | quote }}
REQUIRE_FASTA_FILE: {{ .Values.config.behaviour.requireFastaFile | quote }}
{{- end -}}

{{/* Secret values, sourced from the chart Secret or a pre-existing one. */}}
{{- define "agari.secretEnv" -}}
{{- $name := include "agari.secretName" . -}}
- name: DJANGO_SECRET_KEY
  valueFrom:
    secretKeyRef:
      name: {{ $name }}
      key: djangoSecretKey
- name: DB_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ $name }}
      key: databasePassword
- name: OBJECT_STORAGE_ACCESS_KEY
  valueFrom:
    secretKeyRef:
      name: {{ $name }}
      key: objectStorageAccessKey
- name: OBJECT_STORAGE_SECRET_KEY
  valueFrom:
    secretKeyRef:
      name: {{ $name }}
      key: objectStorageSecretKey
{{- if .Values.config.elasticsearch.username }}
- name: ELASTICSEARCH_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ $name }}
      key: elasticsearchPassword
      optional: true
{{- end }}
- name: KEYCLOAK_CLIENT_SECRET
  valueFrom:
    secretKeyRef:
      name: {{ $name }}
      key: keycloakClientSecret
      optional: true
- name: SENDGRID_API_KEY
  valueFrom:
    secretKeyRef:
      name: {{ $name }}
      key: sendgridApiKey
      optional: true
{{- if .Values.config.email.host }}
- name: EMAIL_HOST_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ $name }}
      key: emailPassword
      optional: true
{{- end }}
{{- end -}}

{{/* True (as a non-empty string) when an RSA key pair is used for signing. */}}
{{- define "agari.jwtEnabled" -}}
{{- if hasPrefix "RS" (upper .Values.config.jwt.signingAlgorithm) }}true{{- end -}}
{{- end -}}

{{- define "agari.jwtPath" -}}
{{- default "/etc/agari/jwt/private.pem" .Values.config.jwt.privateKeyPath -}}
{{- end -}}

{{/*
Extra flags for `manage.py bootstrap_admin` in the migrate hook. The email comes
from the settings-independent AGARI_ADMIN_EMAIL variable and the password from
the optional `adminPassword` secret key, so neither appears in the process
arguments (visible in `ps`).
*/}}
{{- define "agari.bootstrapArgs" -}}
{{- if .Values.bootstrap.adminName }} --name {{ .Values.bootstrap.adminName | quote }}{{ end -}}
{{- if .Values.bootstrap.adminSurname }} --surname {{ .Values.bootstrap.adminSurname | quote }}{{ end -}}
{{- if .Values.bootstrap.resetPassword }} --reset-password{{ end -}}
{{- if .Values.bootstrap.superuser }} --superuser{{ end -}}
{{- end -}}

{{/*
The signing key is mounted from the Secret so the private half never lands in the
pod spec. The public half is derived from it, so the two cannot drift apart.
*/}}
{{- define "agari.jwtVolumeMount" -}}
{{- if include "agari.jwtEnabled" . }}
- name: jwt-private-key
  mountPath: {{ include "agari.jwtPath" . }}
  subPath: jwt-private-key.pem
  readOnly: true
{{- end }}
{{- end -}}

{{- define "agari.jwtVolume" -}}
{{- if include "agari.jwtEnabled" . }}
- name: jwt-private-key
  secret:
    secretName: {{ include "agari.secretName" . }}
    items:
      - key: jwt-private-key.pem
        path: jwt-private-key.pem
{{- end }}
{{- end -}}
