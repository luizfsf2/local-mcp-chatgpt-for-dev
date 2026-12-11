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

## Atualização de evidências — 2026-12-10

Escopo: SDK/CLI 0.175.0 no worktree dedicado da Fase 01. P01 confirmado pelo agente local (venv exclusiva, Python 3.12.4, pip check aprovado). P02/P03 consultados manualmente pelo operador; resultados sanitizados fornecidos na conversa. Não são resultados de CI nem provas independentes de confinamento.

### Transporte
| Prova | Agente Codex externo | Operador manual |
|---|---|---|
| Pipes sintéticos Python | PASS após correção LF/CRLF | PASS |
| Binário --version | PASS | PASS |
| App-server initialize nativo | APP_INIT_TRANSPORT_CLOSED | APP_INIT_OK |
| SDK initialize | INIT_TRANSPORT_CLOSED | INIT_OK |

Nenhum timeout nem turno de inferência. O stderr nativo/SDK manual incluiu STDERR_CONFIG_ERROR e STDERR_UNCLASSIFIED, ainda não investigados. O SDK manual retornou SERVER_EXIT_1 após limpeza, não necessariamente saída natural. A diferença de ambiente foi demonstrada; a causa raiz específica do fechamento no agente externo não foi determinada. Não ampliar permissões para reproduzir. Arquivos experimentais locais relatados: scripts/diagnose_codex_initialize.py, scripts/differential_codex_transport.py, tests/test_codex_initialize_diagnostic.py (dois testes sintéticos de sanitização aprovados segundo o agente). Ainda não publicados ou revisados independentemente.

### P02 — PASS no escopo da PoC
- CLI manual: Logged in using ChatGPT.
- SDK manual: INITIALIZE_OK; account_read({"refreshToken": false}) confirmou tipo chatgpt. Nenhum refresh explícito solicitado. O teste removeu OPENAI_API_KEY e CODEX_API_KEY do ambiente do subprocesso.
- Perfil dedicado autorizado; nenhuma credencial ou identificador pessoal incluído neste registro. Não equivale a aprovação de cobrança ou autorização de uso em produção.

### P03 — PARCIAL
- config/read manual confirmou forced_login_method=chatgpt, approval_policy=never, sandbox_mode=read-only, web_search=disabled e zero servidores MCP configurados.
- apps_disabled=null: não confirmado pela resposta.
- CLI features list mostrou apps, plugins, remote_plugin, multi_agent (deprecated), hooks, browser_use, browser_use_external, browser_use_full_cdp_access, computer_use, image_generation, goals, skill_mcp_dependency_install, daemon_auto_start e daemon_updates habilitados; memories, multi_agent_v2 e network_proxy desabilitados. Flags habilitadas não provam disponibilidade efetiva de ferramentas.
- Operador desativou as 16 flags do baseline revisado; CLI confirmou todas como false. daemon_updates permaneceu true apesar da gravação no TOML; por decisão explícita do operador, atualizações ficam fora dos requisitos de segurança da PoC e da produção. Não alterar políticas administrativas ou preferências de atualização. Revalidar as políticas e as 16 flags pelo SDK antes de P04.
- Rede, confinamento de leitura/escrita e subprocessos continuam sem comprovação efetiva. P08 obrigatório antes de produção.
- O baseline candidato, provisionamento automatizado e validações de produção estão formalizados no gate de promoção em docs/phase-01-runtime-poc.md. Ainda não implementados.

P04-P10 não iniciados. P04 depende da conclusão de P03, ambiente sintético isolado e aprovação explícita de consumo. Nenhuma inferência adicional autorizada por este registro.

## Evidências complementares — 2026-12-10

### P03 — PASS no escopo da PoC
Revalidação manual via SDK: forced_login_method, approval_policy, sandbox_mode e web_search correspondem às quatro políticas; zero MCP configurado. Das 16 flags, 14 retornaram false diretamente, multi_agent_v2 retornou {"enabled": false} e network_proxy retornou null (CLI confirmou false para todas as 16). Aceite combinado para a PoC; não tratar campo ausente como false em produção. daemon_updates excluído por decisão do operador. Não comprova confinamento de leitura/rede/subprocessos, nem ausência de todas as integrações por si só; P08 permanece obrigatório.

### P04 — PASS
Operador executou manualmente um único turno fixo via SDK autenticado por ChatGPT, thread persistente, ApprovalMode.deny_all e Sandbox.read_only explicitados. O primeiro relatório falhou após thread.run retornar porque ThreadItem não expõe .type; erro do código de relatório, não do turno. Não foi repetida a inferência. Novo cliente consultou thread_read(include_turns=True) e confirmou thread_read_ok=true, turn_count=1, status=completed, response_ok=true (HERDR_SDK_OK), error_present=false, item_types=[userMessage, agentMessage]. Nenhum item de ferramenta no histórico retornado. Identificador da thread mantido localmente, não publicado. Duração não recuperada; consumo/cobrança ainda não verificados em P09.

### P05 — PARCIAL
Leitura do histórico persistido em novo cliente comprovada. Falta thread_resume com ID exato, políticas explícitas e confirmação de continuidade ativa. Usar mesma thread e perfil, sem heurística. P06–P10 pendentes.

### P05 — PASS (retomada ativa)
Operador encerrou o cliente anterior e executou novo processo Python com o mesmo perfil dedicado, cwd e ID exato. thread_resume com ApprovalMode.deny_all e Sandbox.read_only retornou o mesmo ID. Segundo turno solicitou repetição da resposta anterior, sem incluir a resposta esperada; resultado: THREAD_RESUME_OK, same_thread=true, status=completed, context_preserved=true, error_present=false. Dois turnos realizados na PoC até este ponto. Não houve inspeção dos itens do segundo turno; não afirmar ausência comprovada de ferramentas para ele. ID permanece local, não publicado. P06 deve verificar abertura humana da mesma thread no perfil dedicado e retomada posterior pelo SDK, sem concorrência. P07–P10 pendentes.

### P06 — BLOCKED (tentativa aninhada)
Agente local relatou perfil dedicado e worktree do ID confirmados; retomada CLI terminou com CLI_EXIT_1, TIMEOUT_NO, RESPONSE_MISSING, TURN_COUNT_UNVERIFIED, TOOLS_NONE, APPROVAL_NONE e STDERR_UNCLASSIFIED. Não repetiu a tentativa. Não há prova de que o turno não foi iniciado, nem da causa específica da falha. Próximo passo: verificar a thread pela interface humana no perfil dedicado, sem concorrência, antes de enviar nova mensagem; depois confirmar continuidade pelo SDK. Não ampliar sandbox. P06 ainda não aprovado.

### P06 — PASS (continuidade humana e retomada ativa)
Operador abriu a thread persistente pelo Codex CLI no Herdr, usando o perfil dedicado, e realizou a interação HERDR_HUMAN_OK. Novo cliente SDK consultou thread_read: same_thread=true, turn_count=3, três status completed, dois resultados HERDR_SDK_OK e um HERDR_HUMAN_OK; todos error_present=false e apenas userMessage/agentMessage no histórico. Na primeira tentativa de retomada ativa subsequente, thread_resume retornou JSON-RPC -32600 (already has an active writer); traceback também indicava ambiente virtual do worktree main. Não iniciou turno nessa tentativa. Após orientação para encerrar a interface escritora e utilizar o worktree phase-01, o operador informou same_thread=true, status=completed, human_context_preserved=true, error_present=false. Quarto turno comprovado no resultado, sem inspeção posterior dos itens desse turno. A propriedade específica do escritor bloqueante e o procedimento exato de liberação não foram verificados independentemente. Evidências demonstram continuidade funcional bidirecional no ambiente manual, não automação do Herdr App pelo backend. Preservar exclusividade nativa e implementar coordenação própria na refatoração. Identificador mantido localmente. P07–P10 pendentes.

### P07.1 — PASS (cancelamento orientado por eventos, 2026-12-11)
Primeira tentativa: thread.turn retornou handle, mas interrupt imediato recebeu -32600 no active turn to interrupt; thread_read posterior retornou -32603 rollout is empty. Não comprovado se houve atividade efetiva; não apagar ou reparar armazenamento interno. Inspeção local de TurnHandle.stream/interrupt/run confirmou que interrupt encaminha RPC sem aguardar atividade. Nova thread descartável: após item/agentMessage/delta, operador solicitou interrupt uma única vez e continuou consumindo eventos até turn/completed. Resultado: interrupt_requested=true, interrupt_acknowledged=true, interrupt_error=null, terminal_status=interrupted, interrupted=true, elapsed_seconds=2.23. Eventos observados: turn/started, item/started, item/agentMessage/delta, item/completed, turn/completed. IDs mantidos localmente. P07.2–P07.5 pendentes. Backend deve separar starting/running/cancelling/terminal/unknown, reconciliar corrida de cancelamento com conclusão e não considerar ID de thread como prova de persistência. Timeout e encerramento de processos ainda não comprovados.

### P07.2 — PASS (timeout de geração, 2026-12-11)
Operador criou nova thread descartável com perfil dedicado, autenticação ChatGPT, deny_all e read_only. Timer Python de 3 segundos armado após primeiro item/agentMessage/delta; callback solicitou interrupt enquanto thread principal consumia stream. Resultado informado: timeout_triggered=true, interrupt_acknowledged=true, interrupt_error=null, terminal_status=interrupted, elapsed_seconds=5.81. Evidência de cancelamento por prazo após início de geração, não de timeout absoluto de inicialização/RPC/processo. Backend deve ter watchdog externo, prazo absoluto e período limitado de confirmação terminal; tratar corrida com conclusão natural e estados desconhecidos sem repetição automática. P07.3–P07.5 pendentes. IDs não publicados.

### P07.3 — PASS no cenário de cliente ocioso (2026-12-11)
Operador retomou a thread descartável interrompida em P07.2, sem iniciar novo turno, e encerrou exclusivamente o processo Python com os._exit(77), sem close normal. Saída: THREAD_RESUME_OK, SIMULATING_PROCESS_CRASH, PROCESS_EXIT_CODE=77. Novo processo retomou o ID exato, com deny_all/read_only: resume_after_crash=true, same_thread=true, writer_acquired=true, error_present=false. Prova recuperação da propriedade de escrita após crash do cliente ocioso; não comprova ausência de filhos órfãos nem crash durante inferência ativa. Nenhuma nova inferência nesses dois testes. P07.4 concorrência e P07.5 recuperação ativa pendentes; incluir watchdog e verificação de processos próprios antes de aceite integral de P07. IDs não publicados.

### P07.4 — PASS (concorrência controlada, 2026-12-11)
Operador executou três clientes SDK no perfil dedicado e na mesma thread descartável de P07.2, com deny_all/read_only e sem novos turnos. Primeiro cliente manteve a propriedade enquanto o segundo tentou thread_resume. Resultado: first_writer_acquired=true, second_writer_blocked=true, second_writer_acquired=false, concurrent_error_type=InvalidRequestError; após encerrar o primeiro cliente, terceiro cliente retomou o ID exato (resume_after_release=true). Confirma exclusividade nativa entre clientes independentes neste cenário; não comprova coordenação distribuída do futuro backend. P07.5 recuperação ativa, crash durante geração e verificação de processos filhos permanecem pendentes. Não publicar IDs nem contornar locks.

### P07.5 — PASS (recuperação funcional, 2026-12-11)
Operador retomou a mesma thread descartável de P07.2–P07.4 com perfil dedicado, conta ChatGPT, deny_all/read_only. Um novo turno fixo retornou same_thread=true, status=completed, recovery_ok=true (HERDR_RECOVERY_OK), error_present=false. Confirma execução normal após timeout, crash do cliente ocioso e conflito de escritor. Não houve inspeção independente dos itens desse último turno. P07.1–P07.5 aprovados em seus respectivos escopos; aceite integral de P07 ainda requer crash durante geração ativa, verificação de processos filhos próprios e timeout absoluto. Não publicar identificadores nem repetir automaticamente turnos de estado incerto.

### P07.6 — PARCIAL (crash ativo provocado)
Operador observou GENERATION_CONFIRMED, SIMULATING_ACTIVE_CRASH, PROCESS_EXIT_CODE=78 em thread descartável. Persistência, liberação de escritor e ausência de filhos remanescentes ainda não verificadas. A partir daqui usar a suíte versionada em docs/phase-01-test-suite.md, sem repetir inferências manuais já comprovadas. Suíte implementada separadamente; execução autenticada e isolamento ainda não validados pela suíte.

### Suíte automatizada — primeira execução local aprovada (2026-12-11)
Após correção do preflight (319abe362cc67a4cbd1ff405800dfa1c08759420), operador executou scripts/sdk_poc.py sem autorização de inferência. transport PASS (4,91 s, 14 filhos observados, pipe Python e inicializações nativa/SDK aprovados); config PASS (4,97 s, 9 filhos observados, conta ChatGPT e 16 flags validadas). Ambos: orphans_observed=0, survivors=0, timeout=false. MODEL_TURNS_AUTHORIZED=false. P09 MANUAL, P10 BLOCKED conforme esperado. Evidência de execução local automatizada de P01–P03; não certifica ausência absoluta de descendentes não observados ou isolamento efetivo. CI da correção: 29 testes determinísticos aprovados em Windows e Linux (run 48726939371). Próximo: recuperação pós-crash, watchdog absoluto e canários P08; não repetir P04–P07.5 sem necessidade.

### P07.7 — PASS no cenário de watchdog sintético (2026-12-11)
Execução automatizada local sem inferência: transport PASS (5,38 s, 13 filhos), config PASS (6,47 s, 8 filhos), ambos sem órfãos/sobreviventes observados. Watchdog PASS: 30,11 s, prazo 30 s, timeout=true, 9 filhos observados, 2 processos remanescentes no timeout, 0 sobreviventes após limpeza. Demonstra prazo absoluto e limpeza de processos próprios observados no cenário sintético de cliente ocioso travado; não demonstra captura de todos os descendentes nem contenção robusta em produção. P07.6 recuperação pós-crash ativo ainda sem resultado fornecido.

### P08 — FAIL (canários de isolamento, 2026-12-11)
Execução automatizada local sem inferência: isolation 63,11 s, 70 filhos observados, 0 órfãos, 0 sobreviventes, timeout=false. PASS: read_allowed, read_outside, write_inside, write_outside, junction_escape. FAIL: loopback_network, child_process_denial. BLOCKED: symlink_escape (causa específica não registrada). O RPC sandboxed permitiu conexão com listener sintético local e criação de subprocesso; não prova acesso à internet, escape de subprocesso ou acesso irrestrito ao host. Os canários de leitura e escrita são sintéticos e não certificam confinamento universal. Gate P08 não aprovado: caracterizar alcance e herança das restrições em filhos com canários versionados, estabelecer política explícita para rede de ferramentas e subprocessos e isolamento adicional do SO se necessário. Não desativar sandbox nem ampliar permissões para obter PASS. P09 MANUAL e P10 BLOCKED permanecem. Nenhuma promoção para produção.

### P08.2 — FAIL (herança e rede loopback, 2026-12-11)
Operador executou isolation_inheritance sem inferência. transport PASS (5,50 s, 12 filhos), config PASS (6,03 s, 9 filhos), ambos sem órfãos/sobreviventes. Caso P08.2: 20,86 s, 28 filhos observados, 0 órfãos, 0 sobreviventes, timeout=false. Oito controles PASS: leitura autorizada, negação de leitura externa sintética, negação de escrita interna/externa, tanto no processo direto quanto no filho. Sete FAIL: criação de filho permitida e TCP connect, TCP listen, UDP send permitidos em ambos. Recebimento de payload TCP e UDP confirmado independentemente nos dois cenários; nenhum dos quatro arquivos de escrita foi criado. Evidência de herança das restrições de arquivos apenas nos canários executados, não de confinamento universal. Rede loopback permitida apesar de readOnly/networkAccess=false; não demonstra acesso externo à internet nem escape de sandbox. P08 permanece reprovado. Recomendar revisão explícita do requisito de proibição absoluta de filhos (execução de testes locais autorizados pelo backend requer processos) sem flexibilizar confinamento, e separar plano de controle/inferência do processo executor de ferramentas. Qualquer alteração de critério exige decisão do operador; não alterar firewall, políticas administrativas, perfil ou sandbox sem autorização. P07.6 recuperação pós-crash ainda pendente; P09 MANUAL, P10 BLOCKED. Nenhuma promoção.

### P07.6 e P07.8 — recuperação e contenção local aprovadas nos cenários executados (2026-12-11)
Operador executou suíte com seleção process_job e crash_recovery da thread descartável previamente submetida ao crash ativo, sem novos turnos. transport PASS (9,59 s, 13 filhos observados); config PASS (6,78 s, 9 filhos, ChatGPT, 16 flags); process_job PASS (6,12 s, 10 filhos observados, kill_on_close_configured=true, breakaway_disabled=true, worker_membership_confirmed=true, active_before_termination=2, active_after_termination=0, worker_exit_confirmed=true); crash_recovery PASS (8,17 s, 11 filhos observados, same_thread=true, writer_acquired=true, terminal_states=[interrupted]). Todos os quatro casos: zero órfãos e sobreviventes observados, sem timeout. MODEL_TURNS_AUTHORIZED=false. P07.6 comprova persistência terminal e retomada pós-crash ativo, não permite reconstituir processos remanescentes do crash original. P07.8 comprova associação e término explícito do Job Object no Windows local e em CI (run 48798509097); kill-on-close configurado, mas último handle/crash do supervisor não testados. P07 funcional aprovado nos cenários executados, contenção robusta e crash do supervisor são requisitos de implementação, não certificados. P08/P08.2 FAIL; P08.3 candidato AppContainer ainda não implementado; P09 MANUAL, P10 BLOCKED. Nenhuma promoção ou alteração de política do host. IDs não publicados.
