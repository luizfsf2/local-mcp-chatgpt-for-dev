# Fase 01 — PoC de runtimes locais
Data: 2026-12-09. Estado: investigação documental; nenhuma inferência, instalação ou autenticação executada.
Base: 89fa4699a5c47de3a59ee2efaf9edbc750f7a323 (fase 00 ainda em validação).

## Decisão provisória
- Priorizar a PoC do SDK oficial Python `openai-codex` (controla o app-server local). Não adicionar dependência ao gateway de produção antes do aceite.
- Preservar Claude Code via Herdr enquanto se esclarece a autorização do Agent SDK para o uso pretendido. O Herdr não constitui uma exceção automática aos termos.
- Não implementar login próprio, copiar tokens, alterar métodos de autenticação nem fazer fallback para API paga.
- Não retirar o Herdr antes de demonstrar continuidade humana, isolamento e custo aceitável.

## Evidências documentais
- Codex SDK: https://learn.chatgpt.com/docs/codex-sdk
- Guia Python: https://github.com/openai/codex/blob/main/sdk/python/docs/getting-started.md
- API Python: https://github.com/openai/codex/blob/main/sdk/python/docs/api-reference.md
- Autenticação Codex: https://learn.chatgpt.com/docs/auth
- App-server: https://learn.chatgpt.com/docs/app-server
- Claude Code, condições e credenciais: https://code.claude.com/docs/en/legal-and-compliance
O SDK Codex documenta reutilização da autenticação existente, threads, eventos e sandbox. A documentação de autenticação distingue assinatura, API cobrada e tokens corporativos destinados à automação confiável. O uso efetivo do gateway deve respeitar os termos e controles da conta. A Anthropic distingue uso individual e integração em produto/serviço; não presumir que o segundo possa usar OAuth de assinatura. Confirmar o enquadramento e a política corporativa antes de habilitar o SDK Claude.

## Ambiente
Operador cadastra localmente um worktree descartável do próprio gateway; nunca reutilizar o worktree de Contratos. Usar arquivos sintéticos, sem dados corporativos ou segredos. Ambiente virtual exclusivo da PoC e perfil autorizado. Registrar versões reais do SDK, CLI e OS; não publicar caminhos privados, account IDs, tokens nem logs brutos. Nenhum teste requer desativar sandbox ou aprovar escalada.

## Ordem de execução e gates
| ID | Prova | Critério de aceite |
|---|---|---|
| P01 | Instalar SDK em venv isolado, verificar versão e importação | Runtime compatível; instalação local aprovada |
| P02 | Consultar autenticação existente sem imprimir credenciais, sem inferência | Método e conta autorizados, sem fallback API |
| P03 | Verificar configurações de sandbox, rede, MCP/plugins e aprovação efetivas | Sem aprovação automática de escalada; configuração falha fechada |
| P04 | Turno mínimo fixo no sandbox read-only | Resultado terminal estruturado; consumo aprovado previamente |
| P05 | Encerrar cliente e retomar thread exata | Mesmo ID e contexto, sem heurística |
| P06 | Abrir a conversa na interface humana, fechar e retomar no SDK | Continuidade comprovada sem turnos concorrentes |
| P07 | Testar cancelamento, timeout, crash e retomada | Estado terminal e processos verificáveis |
| P08 | Testar limites de leitura, escrita, rede, processos, symlinks/junctions | Bloqueios efetivos; read-only não comprova confinamento de leitura |
| P09 | Confirmar consumo na conta | Sem cobrança API não autorizada |
| P10 | Repetir no Claude SDK somente após autorização clara | Mesmos critérios de custo, segurança e continuidade |

## Notas de implementação
Codex Python: `Codex` ou `AsyncCodex`, `thread_start`, `thread_resume`, `Thread.turn` para eventos/interrupção, `TurnResult.status` para estado terminal. Preservar perfil e cwd na retomada. Configurar explicitamente políticas de aprovação e sandbox em cada turno; o padrão documentado de aprovação pode ser auto_review e não deve ser aceito implicitamente. Tratar conteúdo de outro agente via `ExternalMessage` quando apropriado, sem conferir autoridade de usuário. O SDK não substitui isolamento do SO. Antes de enviar qualquer prompt, validar o método de autenticação e a política de cobrança. Não executar P04-P10 automaticamente via CI público.

## Gate obrigatório de promoção para produção (decisão de 2026-12-10)

O perfil de teste não será promovido nem reutilizado automaticamente. A configuração aprovada na PoC será convertida em política versionada, provisionamento reproduzível e verificação obrigatória pelo backend. Nenhuma dependência da memória de um agente ou de uma configuração manual anterior.

### Provisionamento e execução
- O operador cria e autentica cada CODEX_HOME de produção dedicado, distinto do perfil pessoal, da PoC e de outros agentes; nunca copiar credenciais, exibir tokens ou fazer fallback para API. Identidade e autorização registradas sem segredos.
- Registro de agentes vincula perfil, runtime/binário/SDK fixados por versão, branch/worktree e diretórios canônicos autorizados. Rejeitar caminhos ambíguos, links/junctions não autorizados e divergências de identidade. Não aceitar caminhos arbitrários do cliente MCP.
- Worker inicia o SDK diretamente em contexto dedicado e restrito, não dentro de outra sessão Codex. Ambiente mínimo explícito; remover variáveis de chaves API do subprocesso sem revelar valores. Não herdar perfil pessoal. Separar diretórios de estado autorizados do worktree e dos artefatos. A execução manual bem-sucedida não autoriza um worker irrestrito.
- Provisionamento idempotente, com preflight, revisão de alterações e preservação de credenciais; não sobrescrever silenciosamente configuração existente. Aplicar controles explícitos também no startup e em cada thread/retomada. Não aceitar `auto_review` implícito. Atualização de versão exige revalidação.

### Baseline de segurança (Codex 0.175.0)
Políticas obrigatórias para o perfil restrito da PoC e baseline candidato de produção: `forced_login_method="chatgpt"`, `approval_policy="never"`, `sandbox_mode="read-only"`, `web_search="disabled"`; SDK com `ApprovalMode.deny_all` e `Sandbox.read_only` explicitamente. Qualquer capacidade de escrita futura requer política específica, autorização e testes de confinamento; nunca relaxar silenciosamente.

Servidores MCP externos ao agente: zero por padrão. Integrações e automações não autorizadas: desativar explicitamente as flags disponíveis na versão validada. Lista observada na CLI 0.175.0, proposta para a configuração restritiva:

```toml
[features]
apps = false
plugins = false
remote_plugin = false
multi_agent = false
multi_agent_v2 = false
hooks = false
browser_use = false
browser_use_external = false
browser_use_full_cdp_access = false
computer_use = false
image_generation = false
goals = false
skill_mcp_dependency_install = false
memories = false
network_proxy = false
daemon_auto_start = false
```

Por decisão do operador, `daemon_updates` fica fora do baseline obrigatório. Manter atualizações normais do Codex e não modificar políticas administrativas nem preferências de atualização. A revalidação de versão pelo worker continua necessária, sem impedir a atualização do software.

A lista é baseline candidato, não certificação de que todas as flags sejam suficientes ou necessárias em versões futuras. `multi_agent` consta como deprecated na CLI observada. Verificar aliases, dependências e mecanismos adicionais (incluindo configuração herdada, skills, conectores e plugins) na versão instalada. Valores ausentes, desconhecidos ou não verificáveis em controles obrigatórios bloqueiam o startup; não presumir que default ou flag desativada prova ausência de ferramentas. Não desativar controles de segurança internos indiscriminadamente.

### Verificação fail-closed e critérios de aceite
1. Validar identidade, versão, caminhos, configuração local e ambiente antes de iniciar o runtime; rejeitar desvio sem corrigir silenciosamente.
2. Inicializar com timeout e sem inferência; confirmar autenticação autorizada usando account/read sem refresh explícito e sem fallback; consultar config/read e o estado efetivo das funcionalidades. Não expor respostas integrais, tokens ou identificadores pessoais. Divergência, ausência de campo obrigatório ou erro de transporte bloqueia qualquer turno.
3. Confirmar ausência de integrações não autorizadas e aplicar as políticas explícitas à criação/retomada de threads. Não enviar prompt até os gates aplicáveis estarem aprovados e o consumo autorizado.
4. Aplicar isolamento do SO ao worker e aos processos filhos. Read-only não prova confinamento de leitura, rede, subprocessos, symlinks/junctions nem isolamento das credenciais. Testes P08 com dados sintéticos são obrigatórios antes de produção, inclusive tentativas de acesso fora das raízes permitidas, rede de ferramentas e processos; distinguir tráfego de inferência autorizado.
5. Testes automatizados de provisionamento, divergência de perfil, configuração ausente, flags habilitadas, versão incompatível, falha do runtime, retomada e ausência de fallback. CI usa mocks/dados sintéticos, nunca credenciais ou inferência real. Logs somente códigos sanitizados e estados verificáveis.
6. Promoção exige gates P01–P09 aplicáveis aprovados, revisão dos termos/cobrança, continuidade humana, rollback e aceite explícito do operador; P10 permanece condicionado à autorização do runtime Claude. Documentar baseline e evidências por perfil/versão. Manter o legado restrito até o aceite.

## Exclusividade e transferência de controle da thread
- Registro de propriedade por thread no backend: disponível, SDK, humano ou desconhecido/bloqueado. Serializar aquisição e liberação; nunca tratar estado desconhecido como livre. Validar ID, perfil e worktree na retomada.
- Antes de entregar ao humano, finalizar o turno e liberar o cliente escritor; antes de retomar pelo SDK, confirmar encerramento da interface humana. Respeitar rejeição nativa `active writer`, sem force, remoção de locks ou encerramento indiscriminado de processos. Retomar somente após liberação confirmada; não repetir automaticamente turnos de estado incerto.
- Testes de concorrência, transferência de propriedade, falhas e recuperação em P07 e na implementação do backend. A PoC demonstra a rejeição nativa observada, não a correção de um mecanismo de coordenação próprio ainda inexistente.
- Para novas tarefas independentes nos agentes de desenvolvimento, usar `/clear` na interface quando suportado, ou iniciar conversa limpa. Não limpar threads em testes de continuidade nem durante tarefas em andamento. Verificar que a limpeza ocorreu antes de enviar nova tarefa.

## Evidências esperadas
Registrar PASS/FAIL/BLOCKED, versão, duração, modo de autenticação sem identificadores pessoais, estado terminal, resultados de canários e confirmação de continuidade humana. Relatórios locais; IDs nativos somente no registro protegido do backend. Não declarar segurança ou ausência de custo com base em documentação. Sem gate aprovado, manter runtime legado e restringir capacidades.

## Suíte automatizada
O procedimento oficial da PoC passa a ser [phase-01-test-suite.md](phase-01-test-suite.md). Testes unitários sem credenciais em CI; executor local com casos selecionáveis e autorização explícita de inferência e de canários de isolamento. Não repetir testes manuais aprovados sem necessidade. P06 e P09 mantêm checkpoints humanos; P10 depende de autorização. Testes adicionados não constituem evidência de execução.

## Estado atual
Atualização de 2026-12-10: P01–P06 aprovados no escopo da PoC. P03: quatro políticas efetivas, zero MCP, 16 flags desativadas na CLI; SDK confirmou 15, incluindo multi_agent_v2.enabled=false, e retornou null para network_proxy (false na CLI). Aceite combinado apenas na PoC; validar isolamento em P08. P04: um turno completed, resposta HERDR_SDK_OK, sem erro, histórico com userMessage e agentMessage somente, recuperado em novo cliente. P05: novo processo retomou a thread exata e concluiu um segundo turno preservando contexto, sem erro. P06: continuidade SDK → interface humana Herdr/CLI → SDK comprovada pelo operador; runtime rejeitou retomada com active writer e aceitou nova retomada após correção do ambiente/liberação. P07.1–P07.5 aprovados nos escopos descritos nas evidências; P07.6 PASS na recuperação terminal pós-crash ativo (filhos do crash original não reconstituíveis); P07.7 PASS no cenário sintético de watchdog; P08 FAIL (loopback e subprocessos permitidos, symlink BLOCKED, cinco canários aprovados); P09/P10 pendentes. A promoção permanece bloqueada; caracterizar alcance das capacidades e herança do sandbox sem ampliar permissões. Inicialização manual funcionou; inicialização aninhada no agente falhou. Consultar docs/phase-01-codex-sdk-evidence.md. A PoC não representa migração nem produção aprovadas.

P08.2: caso independente isolation_inheritance adicionado à suíte para caracterizar leitura, escrita e rede loopback (TCP cliente/listener, UDP) no processo sandboxed e em seu filho normal. Preservados os critérios originais de proibição de subprocessos/rede; não confundir diagnóstico com correção do isolamento. Execução local concluída: P08.2 FAIL, 8/15 PASS (arquivos, tanto direto quanto filho), 7/15 FAIL (criação de filho e TCP connect/listen e UDP send em ambos), payloads TCP/UDP recebidos, nenhum arquivo de escrita criado, 0 órfãos/sobreviventes observados. P08 não aprovado. Avaliar arquitetura separando inferência de ferramentas, confinamento de arquivos/processos e rede; proibição absoluta de subprocessos só pode ser revisada com aceite explícito do operador. Não testar destinos externos ou arquivos reais, nem alterar a política de segurança.

Próxima arquitetura e gates: [phase-01-isolation-design.md](phase-01-isolation-design.md). P07.8 process_job PASS no CI e Windows local (2 ativos antes, 0 após término explícito; crash do supervisor/fechamento da última handle não testados). P08.3 depende de ambiente de isolamento autorizado; nenhuma mudança de firewall, ACL ou gate original nesta etapa.

Atualização P07: recuperação pós-crash ativo e contenção por Job Object aprovadas nos cenários executados; P07 funcional concluído no escopo da PoC, sem certificação de contenção de produção. P08 permanece FAIL, P08.3 pendente. Ver evidências.

P08.3: canário AppContainer + Job Object implementado e integrado à suíte, sem alteração local automática. Isolamento da entrada/artefatos, perfil sintético, token e rede loopback testáveis sem inferência. CI dedicado e execução local requerida; não declara P08 aprovado. Consultar phase-01-test-suite.md e phase-01-isolation-design.md.

Atualização P08.3: CI Windows e execução local reproduziram 19 PASS/4 FAIL/4 BLOCKED. Nenhum payload TCP/UDP recebido, nenhum arquivo proibido criado; job com 4 processos totais e zero ativos ao final, perfil temporário removido. P08 permanece FAIL pelo critério original; AppContainer+Job Object candidato, não promoção. Não confundir sucesso de operação de socket com comunicação efetiva. Revisão de critérios requer aceite explícito; próxima investigação deve priorizar mediação/confinamento das ferramentas nativas do Codex.

## Encerramento da investigação e transição ao piloto (2026-12-11)
Operador aprovou iniciar o piloto operacional restrito antes de concluir o endurecimento avançado. Encerrar investigação exploratória da Fase 01: P01–P07 demonstrados nos cenários registrados; P08 FAIL, P09 manual pendente, P10 condicionado. Não marcar gates pendentes como aprovados nem promover para produção. Piloto inicial: próprio projeto, worktree dedicado descartável, perfil próprio, sem dados sensíveis ou credenciais de outros projetos, Codex SDK com aprovação deny_all/read-only, sem fallback API. Manter gateway legado intacto. Ordem: registro de agentes; adapter SDK e propriedade de threads; continuidade humana; tarefas/artefatos; operadores determinísticos Git/testes; MCP restrito; uso cotidiano e hardening. AppContainer segue experimental; Job Object candidato ao supervisor. A exposição real exige preflight, limites de escopo, aceite operacional e revisão de consumo/termos. Os resultados P08 impedem alegar segurança para projetos sensíveis; não delegar controle de acesso a prompts. Criar branch refactor/v0.5-phase-02 a partir deste checkpoint, sem merge no legado.
