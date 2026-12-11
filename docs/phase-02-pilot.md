# Fase 02 — Piloto operacional restrito
## Escopo
Fase 01 exploratória encerrada por decisão do operador em 11/12/2026. P08 reprovado; P09 pendente e P10 condicionado. Não há promoção de produção. Gateway v0.4 e seus perfis permanecem intactos.
## Sequência
1. Registro dedicado de agentes (implementação inicial nesta branch).
2. Adapter SDK mínimo, preflight real de identidade Git/perfil/configuração/versão, sessão persistente, propriedade e cancelamento.
3. Herdr e transferência humana com ID exato.
4. Tarefa estruturada e artefatos.
5. Git pull e testes como operações específicas.
6. MCP restrito, opt-in e piloto em worktree descartável próprio.
7. Endurecimento iterativo, sem dados sensíveis enquanto P08 não for aprovado.
## Registro
Arquivo local dedicado-agents.json (ignorado pelo Git), exemplo vazio e desabilitado. Schema 1, pilot_enabled booleano, agents lista. Registro imutável carregado apenas pelo backend. Cada entrada contém id, runtime codex, sdk_version 0.175.0, enabled, branch dedicada, worktree vinculado, profile de conta selecionado e artifacts separado; operations subconjunto de task, git_pull, run_tests. Exemplo de formato (caminhos fictícios; devem existir e ser canônicos):
```json
{
  "schema_version": 1,
  "pilot_enabled": false,
  "agents": [{
    "id": "herdr-pilot",
    "runtime": "codex",
    "sdk_version": "0.175.0",
    "enabled": false,
    "branch": "pilot/herdr",
    "worktree": "D:/pilot/worktree",
    "profile": "D:/pilot/profile",
    "artifacts": "D:/pilot/artifacts",
    "operations": ["task"]
  }]
}
```
Rejeita campos desconhecidos, IDs/branches duplicados, roots de trabalho/artefatos compartilhadas ou sobrepostas, perfis aninhados, caminhos relativos/reparse points, checkout principal (marcador .git diretório) e operações não reconhecidas. Registro estrutural não comprova identidade Git, autorização do perfil, ACL ou confinamento; validação real obrigatória no adapter antes de iniciar. Não aceita diretório, executável, comandos ou perfil enviados pelo cliente MCP. O CLI local do piloto está implementado, sem ferramenta MCP nem integração Herdr ligadas ao registro. As operações enumeradas são identificadores para integração futura, não capacidades já implementadas. Nenhum fallback ao legado. O operador seleciona explicitamente um perfil existente compatível ou provisiona um novo por conta/runtime e aceita consumo; runtime read-only e aprovação deny_all mantidos. Não alterar firewall, ACLs reais ou configurações administrativas.

## Adapter e primeira execução local (implementado, integração pendente)
- Python 3.12 no Windows, dependências opcionais pinadas: `python -m pip install -e ".[pilot]"` no ambiente dedicado. Não instalar no ambiente do gateway ativo.
- Executar a partir do checkout da Fase 02 do próprio repositório. A origem Git precisa ser a do Herdr Agent Bridge, a branch deve corresponder ao cadastro e o Git common-dir deve ser idêntico ao do checkout do código. O worktree dedicado de tarefa deve ser outro worktree descartável; não cadastrar projetos reais ou sensíveis.
- Perfil selecionado entre diretórios imediatos `~/.codex*` (inclusive o padrão) ou `%LOCALAPPDATA%\HerdrAgentBridge\account-profiles\codex\<conta>`, autenticado pelo operador. Perfis `~/.claude*` e gerenciados Claude também são descobertos, sem habilitar Agent SDK. Não reutilizar o perfil da PoC nem copiar credenciais. O binário do SDK é resolvido pelo pacote pinado, não pela CLI global; descoberta do binário e retomada por cwd precisam ser confirmadas com instalação real. Git vem do PATH confiável do operador. Config local passa por verificações de compatibilidade; quatro políticas e 16 flags são aplicadas por overrides de processo, conferidas pela CLI e configuração efetiva. Conta ChatGPT e ausência de MCP são validadas; network_proxy null só com CLI false conforme PoC. Sem fallback de API.
- `python -m herdr_bridge.dedicated_pilot status herdr-pilot` informa propriedade persistente sem ID bruto; `check herdr-pilot` executa preflight sem turno; `run herdr-pilot --allow-inference --canary` inicia/retoma thread e grava resposta. `run herdr-pilot --allow-inference --message "Leia README.md e resuma a arquitetura"` permite tarefa local read-only, sem dados sensíveis. A mensagem na linha de comando pode ficar no histórico do shell. Antes de qualquer turno real, operador revisa consumo/termos e habilita registro e agente explicitamente.
- Supervisor Windows cria worker suspenso, associa Job Object privado com kill-on-close e sem breakaway, libera execução, aguarda até 180 s e exige zero ativos. Integração real com SDK ainda não comprovada. Não promete confinamento de arquivos/rede pelo Job Object; P08 continua FAIL. SDK preflight e writer são clientes separados, não uma verificação atômica; assumir perfil/checkout local confiável e não alterado durante tarefa.
- SQLite em `<artifacts>/.pilot-state/session.sqlite3` registra identidade e claim persistente, thread exata e estado idle/busy/blocked. Worker persiste ID antes de enviar turno. O supervisor só libera ownership após encerramento verificado e resultado consistente. Preflight rejeitado antes de abrir writer pode ser repetido; estado incerto, crash, timeout ou erro de writer bloqueiam a sessão, sem retry automático. Reconciliar posteriormente com operação local explícita; não editar/apagar DB como recuperação. Transferência humana e cancelamento cooperativo ainda não implementados; deadline encerra job, não confirma interrupção terminal. Artefatos locais em `<artifacts>/runs/<uuid>/response.txt`, resultado JSON sanitizado; request temporário removido em execução normal, crash abrupto pode deixá-lo. Não publicar artefatos, prompts, IDs ou logs. Não usar diretório de artefatos como área pública/escrita por terceiros.
- CI usa mocks de SDK e launch, sem modelo, autenticação ou instalação do SDK; não confundir com execução Windows real. Não expor MCP ainda; primeiro validar sessão local. Provisionamento automatizado/TUI e reconciliação são próximos itens.

## Decisão de 2026-12-11 — um perfil por conta e runtime
Registro schema 1 continua compatível com o campo profile; permite compartilhamento exato do mesmo caminho canônico, não perfis aninhados. Branch, worktree, artefatos e SessionStore são exclusivos por agente. Seleção pelo operador, não por heurística/última thread. O mesmo diretório representa um slot de conta; não se infere igualdade de contas a partir do nome nem se detecta troca de login por leitura de credenciais. Futuro provisionador/TUI mantém catálogo de contas e valida identidade por interface oficial quando disponível. Não afirmar que duas pastas sejam de contas distintas nem que concorrência real foi validada. Comando administrativo local `python -m herdr_bridge.dedicated_pilot profiles` lista diretórios candidatos e status de autenticação unverified, sem iniciar runtime, ler arquivos de autenticação ou modificar configurações. A descoberta não é autorização. Adapter Codex verifica que perfil registrado está entre candidatos e aplica mesmos overrides CLI/SDK; não reescreve config.toml, mas runtime pode atualizar seu próprio estado normal. Perfis com MCP configurado, endpoints/provedores customizados, hooks, perfis de configuração adicionais ou plugins ativos/desconhecidos são recusados antes do app-server, sem editar perfil; não garante ausência de configurações herdadas de outras camadas. Verificação efetiva continua obrigatória antes de inferência. A compatibilidade dos overrides no SDK 0.175.0 e simultaneidade real de agentes ainda precisam de teste local. Claude permanece no legado até autorização do SDK. Não há isolamento forte de credenciais/histórico por conta compartilhada: autorização de retomada é controlada pelo backend e P08 não aprovado. Piloto sem dados sensíveis, sem promoção ou alteração do gateway ativo. Provisionamento e seleção na TUI ainda pendentes.
