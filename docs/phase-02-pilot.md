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
Arquivo local dedicado-agents.json (ignorado pelo Git), exemplo vazio e desabilitado. Schema 1, pilot_enabled booleano, agents lista. Registro imutável carregado apenas pelo backend. Cada entrada contém id, runtime codex, sdk_version 0.175.0, enabled, branch dedicada, worktree vinculado, profile dedicado e artifacts separado; operations subconjunto de task, git_pull, run_tests. Exemplo de formato (caminhos fictícios; devem existir e ser canônicos):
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
Rejeita campos desconhecidos, IDs/branches duplicados, roots compartilhadas/sobrepostas, caminhos relativos/reparse points, checkout principal (marcador .git diretório), perfil pessoal padrão e operações não reconhecidas. Registro estrutural não comprova identidade Git, autorização do perfil, ACL ou confinamento; validação real obrigatória no adapter antes de iniciar. Não aceita diretório, executável, comandos ou perfil enviados pelo cliente MCP. O piloto não é executável ainda; nenhum adapter nem ferramenta MCP ligados ao registro. As operações enumeradas são identificadores para integração futura, não capacidades já implementadas. Nenhum fallback ao legado. O operador precisa provisionar perfil novo, distinto de PoC/pessoal, e aceitar consumo; runtime read-only e aprovação deny_all mantidos. Não alterar firewall, ACLs reais ou configurações administrativas.
