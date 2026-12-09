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

## Evidências esperadas
Registrar PASS/FAIL/BLOCKED, versão, duração, modo de autenticação sem identificadores pessoais, estado terminal, resultados de canários e confirmação de continuidade humana. Relatórios locais; IDs nativos somente no registro protegido do backend. Não declarar segurança ou ausência de custo com base em documentação. Sem gate aprovado, manter runtime legado e restringir capacidades.

## Estado atual
P01-P10 pendentes. Fase 00 requer regressão verde e teste real do Herdr App. A PoC ainda não foi executada e não representa migração aprovada.
