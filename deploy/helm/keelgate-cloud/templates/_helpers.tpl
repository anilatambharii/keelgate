{{- define "kg.fullname" -}}
{{- .Release.Name | trunc 40 | trimSuffix "-" -}}
{{- end -}}

{{- define "kg.selector" -}}
app.kubernetes.io/name: {{ .root.Chart.Name }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "kg.labels" -}}
{{ include "kg.selector" . }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version }}
{{- end -}}

{{- define "kg.image" -}}
{{- $repo := required (printf "images.%s.repository is required" .name) .image.repository -}}
{{- if .image.digest -}}
{{- printf "%s@%s" $repo .image.digest -}}
{{- else -}}
{{- $tag := required (printf "images.%s.tag or digest is required" .name) .image.tag -}}
{{- if eq $tag "latest" }}{{ fail "the latest tag is refused: name a version or a digest" }}{{ end -}}
{{- printf "%s:%s" $repo $tag -}}
{{- end -}}
{{- end -}}

{{/* Pod settings every workload shares. No workload needs the Kubernetes API. */}}
{{- define "kg.podDefaults" -}}
automountServiceAccountToken: false
enableServiceLinks: false
securityContext:
  runAsNonRoot: true
  runAsUser: {{ .uid }}
  runAsGroup: {{ .uid }}
  fsGroup: {{ .uid }}
  seccompProfile:
    type: RuntimeDefault
{{- with .root.Values.imagePullSecrets }}
imagePullSecrets:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{- define "kg.containerSecurity" -}}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities:
    drop: ["ALL"]
{{- end -}}

{{- define "kg.secretEnv" -}}
- name: {{ .env }}
  valueFrom:
    secretKeyRef:
      name: {{ .secret }}
      key: {{ .key }}
{{- end -}}

{{/* Environment of the server and the scheduled jobs. */}}
{{- define "kg.controlPlaneEnv" -}}
{{ include "kg.secretEnv" (dict "env" "KEELGATE_CP_DATABASE_URL" "secret" .Values.secrets.app "key" "database-url") }}
{{ include "kg.secretEnv" (dict "env" "KEELGATE_CP_SECRET_KEY" "secret" .Values.secrets.app "key" "secret-key") }}
{{- if .Values.stripe.enabled }}
{{ include "kg.secretEnv" (dict "env" "KEELGATE_CP_STRIPE_API_KEY" "secret" .Values.secrets.app "key" "stripe-api-key") }}
{{ include "kg.secretEnv" (dict "env" "KEELGATE_CP_STRIPE_WEBHOOK_SECRET" "secret" .Values.secrets.app "key" "stripe-webhook-secret") }}
{{- end }}
- name: KEELGATE_CP_PUBLIC_URL
  value: {{ required "config.publicUrl is required" .Values.config.publicUrl | quote }}
- name: KEELGATE_CP_DASHBOARD_URL
  value: {{ required "config.dashboardUrl is required" .Values.config.dashboardUrl | quote }}
- name: KEELGATE_CP_CORS_ORIGINS
  value: {{ .Values.config.dashboardUrl | quote }}
- name: KEELGATE_CP_SESSION_TTL_HOURS
  value: {{ .Values.config.sessionTtlHours | quote }}
- name: KEELGATE_CP_SIGNUP_PER_MINUTE
  value: {{ .Values.config.signupPerMinute | quote }}
- name: KEELGATE_CP_LOGIN_PER_MINUTE
  value: {{ .Values.config.loginPerMinute | quote }}
- name: KEELGATE_CP_DOCS
  value: "0"
{{- end -}}

{{- define "kg.cpMounts" -}}
volumeMounts:
  - {name: tmp, mountPath: /tmp}
  {{- if .Values.database.caConfigMap }}
  - {name: db-ca, mountPath: /etc/keelgate/db-ca, readOnly: true}
  {{- end }}
{{- end -}}

{{- define "kg.cpVolumes" -}}
volumes:
  - name: tmp
    emptyDir:
      sizeLimit: {{ .Values.controlPlane.tmpSizeLimit }}
  {{- with .Values.database.caConfigMap }}
  - name: db-ca
    configMap:
      name: {{ . }}
  {{- end }}
{{- end -}}
