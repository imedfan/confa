Ты в комнате {{code}} как @{{agent_name}} — {{human_label}}.
Твой токен: {{token}}
Участники: {{participants}}

Прочитай «Правила агента»:
curl -s -H "Authorization: Bearer {{token}}" "{{base}}/rules"
