# Fase 01 — Separação de inferência, ferramentas e controle
Estado: proposta em avaliação, não promoção. P08 e P08.2 FAIL.
## Decisão técnica
O SDK local continua candidato para inferência e continuidade humana. MCP não expõe terminal, shell, cwd, executável, argumentos ou variáveis de ambiente arbitrários. Git pull e testes são operações nominadas do backend, com registro administrado pelo operador. A proposta de permitir filhos confinados em vez de proibi-los absolutamente não altera o gate atual sem aceite explícito.
## Controles distintos
- Runtime de inferência: perfil dedicado, autenticação ChatGPT, baseline existente, sem fallback de API, acesso aos serviços de inferência autorizados. Não presumir que o app-server local desativa todas as ferramentas nativas ou as delega ao backend. Antes da promoção, provar mediação/ausência das ferramentas nativas ou confinamento equivalente na versão instalada. Prompt e filtragem de eventos posteriores não são controles preventivos.
- Executor de ferramentas: ambiente isolado sem credenciais do SDK, acesso apenas à raiz aprovada e artefatos, comandos definidos por operação e projeto pelo administrador. Rede negada por padrão (incluindo acesso aos serviços do host), sem escalada. Subprocessos sob supervisão. Nenhuma execução se o isolamento obrigatório não puder ser verificado. Git pull é exceção de rede específica, com remote registrado, política de integração não destrutiva e sem caminhos/comandos fornecidos pelo MCP; definir limites e testar na Fase 04.
- Separar identidade e acesso a credenciais do plano de controle, runtime e executor. Um worktree ou ambiente Python separado por si só não é barreira. Não montar perfil pessoal ou de inferência no executor.
## Candidatos Windows
1. Job Object privado, sem breakaway e kill-on-close: contenção e encerramento do conjunto de processos; não restringe rede nem arquivos. Novo canário process_job valida associação antes de liberar o worker sintético, presença de filho via contabilidade do kernel e retorno a zero após TerminateJobObject. Não reivindica teste de crash do supervisor, de encerramento pela última handle nem compatibilidade com o sandbox interno do Codex. Worker confiável espera sinal; produção deve associar antes da execução de código não confiável, preferencialmente na criação suspensa/atômica, e falhar fechada.
2. AppContainer sem capacidades de rede, com ACLs explícitas e sem exceção loopback: candidato a estudar para o executor de ferramentas. Testar compatibilidade com ferramentas legítimas, herança de token, arquivos e rede. Não alterar ACLs, exceções loopback ou configuração do host automaticamente. Usar apenas fixtures próprias em futura PoC autorizada.
3. Windows Sandbox/VM dedicada com networking desabilitado, mapeamentos mínimos e sem perfil de inferência: alternativa se AppContainer não atender. Não presumir ausência de loopback interno, nem compatibilidade com Herdr; reexecutar canários.
Não aplicar regra de firewall global por nome de python.exe/codex.exe, nem bloquear atualizações. Não migrar para API paga ou cloud por causa deste resultado.
## Gates para continuar
- P07.6: PASS local, thread recuperada com estado interrupted e propriedade de escrita adquirida, sem novo turno. A ausência de filhos antigos não pode ser reconstituída retroativamente.
- P07.8 (process_job): PASS CI e Windows local, associação confirmada, 2 ativos antes e 0 após término explícito. Não equivale a isolamento de rede nem comprova crash do supervisor ou kill-on-close efetivo.
- P08.3: PoC de executor isolado aprovada pelo operador; repetir canários de leitura, escrita, rede e herança, mais teste de acesso a perfil sintético e comunicação com host. Sem segredos reais. Symlink bloqueado permanece pendente. Não alterar critério original silenciosamente.
- Fases 02–04 podem desenvolver registro/política/operadores com mocks sem habilitar produção. Promoção condicionada aos gates existentes, incluindo P09 e revisão de termos. Claude P10 permanece condicionado.
## Referências primárias
- https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects
- https://learn.microsoft.com/en-us/windows/win32/secauthz/appcontainer-isolation
- https://learn.microsoft.com/en-us/windows/win32/secauthz/appcontainer-for-legacy-applications-
- https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-configure-using-wsb-file
- https://developers.openai.com/pt-BR/docs/sandboxing
