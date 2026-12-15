{{/*
Expand the name of the chart.
*/}}
{{- define "tod.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Fully qualified app name (truncated to 63 chars for DNS compliance).
*/}}
{{- define "tod.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Chart name and version for the chart label.
*/}}
{{- define "tod.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels applied to all resources.
*/}}
{{- define "tod.labels" -}}
helm.sh/chart: {{ include "tod.chart" . }}
{{ include "tod.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels (used in Deployments/Services to match pods).
*/}}
{{- define "tod.selectorLabels" -}}
app.kubernetes.io/name: {{ include "tod.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Component labels — call with: include "tod.componentLabels" (dict "context" . "component" "api")
*/}}
{{- define "tod.componentLabels" -}}
{{ include "tod.labels" .context }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{/*
Component selector labels — call with: include "tod.componentSelectorLabels" (dict "context" . "component" "api")
*/}}
{{- define "tod.componentSelectorLabels" -}}
{{ include "tod.selectorLabels" .context }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{- define "tod.apiTokenSecret" -}}
{{- default (printf "%s-openbao-api" (include "tod.fullname" .)) .Values.openbao.apiTokenSecret }}
{{- end }}

{{- define "tod.pollerTokenSecret" -}}
{{- default (printf "%s-openbao-poller" (include "tod.fullname" .)) .Values.openbao.pollerTokenSecret }}
{{- end }}

{{/* Require explicit, distinct login roles. Never include DSNs in validation errors. */}}
{{- define "tod.validateExternalDatabase" -}}
{{- $roles := dict }}
{{- range $key := list "externalUrl" "externalServiceUrl" "externalAppUrl" "externalPollerUrl" }}
  {{- $url := index $.Values.postgres $key | default "" }}
  {{- $scheme := ternary "postgres(ql)?" "postgresql[+]asyncpg" (eq $key "externalPollerUrl") }}
  {{- $pattern := printf "^%s://[a-zA-Z0-9_.-]+(:[^@/?#[:space:]]*)?@[^@/?#[:space:]]+/[^?#[:space:]]+" $scheme }}
  {{- if or (not (regexMatch $pattern $url)) (regexMatch "(?i)[?&](user|role)=" $url) }}
    {{- fail (printf "postgres.%s must specify a PostgreSQL URL with a login role, host and database. See chart README." $key) }}
  {{- end }}
  {{- $role := regexFind "^[a-zA-Z0-9_.-]+" (regexReplaceAll "^[^:]+://" $url "") }}
  {{- if hasKey $roles $role }}
    {{- fail "External PostgreSQL requires distinct migration, service, application and poller roles" }}
  {{- end }}
  {{- $_ := set $roles $role true }}
{{- end }}
{{- end }}

{{/* Query escaping uses '+' for spaces, while URL userinfo needs '%20'. */}}
{{- define "tod.urlPassword" -}}
{{- . | urlquery | replace "+" "%20" }}
{{- end }}

{{/*
Database URL (superuser, async — migration container only).
*/}}
{{- define "tod.databaseUrl" -}}
{{- if .Values.postgres.enabled }}
{{- printf "postgresql+asyncpg://%s:%s@%s-postgres:%d/%s" .Values.postgres.auth.username (include "tod.urlPassword" .Values.secrets.dbPassword) (include "tod.fullname" .) (int .Values.postgres.service.port) .Values.postgres.auth.database }}
{{- else }}
{{- .Values.postgres.externalUrl }}
{{- end }}
{{- end }}

{{/* Database URL for the cross-tenant DML service login. */}}
{{- define "tod.serviceDatabaseUrl" -}}
{{- if .Values.postgres.enabled }}
{{- printf "postgresql+asyncpg://tod_service:%s@%s-postgres:%d/%s" (include "tod.urlPassword" .Values.secrets.dbServicePassword) (include "tod.fullname" .) (int .Values.postgres.service.port) .Values.postgres.auth.database }}
{{- else }}
{{- .Values.postgres.externalServiceUrl }}
{{- end }}
{{- end }}

{{- define "tod.appUserDatabaseUrl" -}}
{{- if .Values.postgres.enabled }}
{{- printf "postgresql+asyncpg://%s:%s@%s-postgres:%d/%s" .Values.postgres.auth.appUsername (include "tod.urlPassword" .Values.secrets.dbAppPassword) (include "tod.fullname" .) (int .Values.postgres.service.port) .Values.postgres.auth.database }}
{{- else }}
{{- .Values.postgres.externalAppUrl }}
{{- end }}
{{- end }}

{{/*
Database URL (poller_user, bypasses RLS — uses postgres:// not postgresql+asyncpg://).
*/}}
{{- define "tod.pollerDatabaseUrl" -}}
{{- if .Values.postgres.enabled }}
{{- printf "postgres://poller_user:%s@%s-postgres:%d/%s" (include "tod.urlPassword" .Values.secrets.dbPollerPassword) (include "tod.fullname" .) (int .Values.postgres.service.port) .Values.postgres.auth.database }}
{{- else }}
{{- .Values.postgres.externalPollerUrl }}
{{- end }}
{{- end }}

{{/*
Redis URL.
*/}}
{{- define "tod.redisUrl" -}}
{{- if .Values.redis.enabled }}
{{- printf "redis://%s-redis:%d/0" (include "tod.fullname" .) (int .Values.redis.service.port) }}
{{- else }}
{{- .Values.redis.externalUrl | default "redis://localhost:6379/0" }}
{{- end }}
{{- end }}

{{/*
NATS URL.
*/}}
{{- define "tod.natsUrl" -}}
{{- if .Values.nats.enabled }}
{{- printf "nats://api:%s@%s-nats:%d" (include "tod.urlPassword" (required "nats.apiPassword is required" .Values.nats.apiPassword)) (include "tod.fullname" .) (int .Values.nats.service.port) }}
{{- else }}
{{- required "nats.externalUrl is required" .Values.nats.externalUrl }}
{{- end }}
{{- end }}

{{- define "tod.pollerNatsUrl" -}}
{{- if .Values.nats.enabled }}
{{- printf "nats://poller:%s@%s-nats:%d" (include "tod.urlPassword" (required "nats.pollerPassword is required" .Values.nats.pollerPassword)) (include "tod.fullname" .) (int .Values.nats.service.port) }}
{{- else }}
{{- required "nats.externalPollerUrl is required" .Values.nats.externalPollerUrl }}
{{- end }}
{{- end }}

{{/*
OpenBao address.
*/}}
{{- define "tod.openbaoAddr" -}}
{{- if .Values.openbao.enabled }}
{{- printf "http://%s-openbao:%d" (include "tod.fullname" .) 8200 }}
{{- else }}
{{- .Values.openbao.externalAddr | default "http://localhost:8200" }}
{{- end }}
{{- end }}
