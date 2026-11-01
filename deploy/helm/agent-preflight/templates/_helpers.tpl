{{- define "preflight.name" -}}
{{- printf "%s-preflight" .Release.Name | trunc 42 | trimSuffix "-" -}}
{{- end -}}

{{- define "preflight.oidc" -}}
{{- if not .Values.allowDemoIdentity }}
- {name: PREFLIGHT_OIDC_ISSUER, value: {{ required "oidc.issuer is required" .Values.oidc.issuer | quote }}}
- {name: PREFLIGHT_OIDC_AUDIENCE, value: {{ required "oidc.audience is required" .Values.oidc.audience | quote }}}
- {name: PREFLIGHT_OIDC_JWKS_URL, value: {{ required "oidc.jwksUrl is required" .Values.oidc.jwksUrl | quote }}}
- {name: PREFLIGHT_OIDC_CLIENT_ID, value: {{ required "oidc.clientId is required" .Values.oidc.clientId | quote }}}
- {name: PREFLIGHT_OIDC_SCOPE, value: {{ .Values.oidc.scope | quote }}}
- {name: PREFLIGHT_OIDC_GRANTS, value: {{ .Values.oidc.grants | mustToJson | quote }}}
{{- end }}
{{- end -}}
