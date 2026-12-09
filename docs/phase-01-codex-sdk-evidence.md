# Fase 01 — Evidências do Codex Python SDK
Data: 2026-12-09. Evidência: relatório do agente local via MCP, não executor determinístico.

## P01 — PASS (instalação e introspecção)
- Python 3.12.4 AMD64; pip 24.0.
- openai-codex 0.175.0 e openai-codex-cli-bin 0.175.0; pip check aprovado.
- Instalação manual pelo operador resolveu a falha anterior de resolução de distribuição; causa da falha não comprovada.
- Base local: 89fa4699a5c47de3a59ee2efaf9edbc750f7a323, sem alterações rastreadas.
- CodexConfig.codex_bin permite selecionar executável; config_overrides e launch_args_override disponíveis.
- ApprovalMode: deny_all e auto_review; thread_start usa auto_review por padrão.
- Sandbox: read_only, workspace_write, full_access.
- account(refresh_token=False), thread_start e thread_resume; Thread.turn retorna TurnHandle; stream emite eventos até turn/completed; run retorna TurnResult com status, error e final_response.
- Nenhum cliente instanciado ou runtime iniciado. P02 e P03 bloqueados; P04-P09 pendentes.

## Controles candidatos, ainda não validados no runtime 0.175.0
Referências: https://learn.chatgpt.com/docs/config-file/config-reference e https://learn.chatgpt.com/docs/app-server ; https://github.com/openai/codex/blob/main/sdk/python/docs/api-reference.md.
- CODEX_HOME define o diretório de dados; perfil de configuração --profile é distinto da identidade de autenticação. Operador deve selecionar perfil dedicado e login autorizado; nunca copiar ou exibir tokens.
- forced_login_method="chatgpt" para restringir método; verificar resultado de account(refresh_token=False), sem fallback de API. Não assumir custo zero.
- ApprovalMode.deny_all e Sandbox.read_only explicitamente em cada thread/retomada; approval_policy="never" como configuração candidata. Não permitir aprovação automática ou escalada.
- web_search="disabled", features.apps=false, agents.enabled=false, desabilitar plugins/MCP/hook e demais capacidades externas. Não presumir que uma tabela vazia elimina configurações herdadas ou que flags de recursos substituem requisitos gerenciados.
- sandbox_workspace_write.network_access=false é específico de workspace-write, não comprova política para read-only. Rede de ferramentas e transporte de inferência são distintos. Verificar requisitos de rede e filesystem no Windows e aplicar controles externos se necessário.
- SDK CodexConfig.env e cwd candidatos para ambiente mínimo, explícito. Confirmar semântica do SDK instalado antes de usar.
- O App Server possui config/read e mcpServerStatus/list; não consultar servidores externos ou provocar inicialização de integrações desconhecidas. Verificar configuração efetiva antes de qualquer turno, usando perfil limpo previamente autorizado; não expor payloads de configuração/conta.
- Worktree separado não é sandbox. Para provas de violação, usar exclusivamente dados sintéticos e isolamento do sistema operacional. Não executar no worktree do túnel ou de contratos.

## Próximo gate operacional
Operador cria e autoriza worktree separado para a fase 01 e perfil de teste dedicado. Preparar dependências nesse ambiente sem reutilizar segredos ou alterar instalação atual. Validar configurações em duas etapas: primeiro checagem estática/CLI help sem inicializar App Server; depois inicialização controlada sem inferência, apenas quando ambiente e política forem aprovados. P02/P03 exigem confirmação de conta, configuração efetiva e ausência de capacidades externas não autorizadas. Se não verificável, parar. P04 exige aprovação de consumo e condições de isolamento compatíveis com dados sintéticos.
