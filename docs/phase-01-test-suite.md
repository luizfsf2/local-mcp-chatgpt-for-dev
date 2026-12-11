# Suíte automatizada da Fase 01

Executar diretamente em PowerShell do operador no worktree phase-01; não aninhar Codex dentro de Codex. A suíte não é o worker de produção. As evidências manuais anteriores permanecem válidas em seus respectivos escopos; não é necessário repeti-las para continuar.

## Preparação (uma vez)
```powershell
cd D:\Projetos\_eu\herdr-agent-bridge-mcp-completo\phase-01
git pull --ff-only origin refactor/v0.5-phase-01
$env:CODEX_HOME = "$env:LOCALAPPDATA\HerdrAgentBridge\codex-poc-phase01"
.\.venv-codex-poc\Scripts\python.exe -m pip install -r requirements-sdk-poc.txt
```
Preservar alterações locais; se o pull não puder avançar, parar e reconciliar sem reset, stash automático ou checkout destrutivo. O perfil dedicado deve estar previamente autenticado e configurado conforme o baseline. Nenhum login, atualização do Codex ou modificação da configuração é feito pela suíte. daemon_updates fica fora do baseline.

## Execução
```powershell
# Regressões unitárias, sem SDK, credenciais ou inferência (também no CI)
.\.venv-codex-poc\Scripts\python.exe -m unittest discover -s tests -p test_sdk_poc_suite.py -v

# P01–P03: transporte, versão, autenticação e configuração; zero turnos
.\.venv-codex-poc\Scripts\python.exe scripts/sdk_poc.py

# P04–P07: suíte local com inferência real, explicitamente autorizada
.\.venv-codex-poc\Scripts\python.exe scripts/sdk_poc.py --allow-inference

# P06: transferência humana real, opcional, em um terminal do Herdr
.\.venv-codex-poc\Scripts\python.exe scripts/sdk_poc.py --case human --allow-inference --human

# P07.7: watchdog absoluto, sem inferência
.\.venv-codex-poc\Scripts\python.exe scripts/sdk_poc.py --case watchdog

# P08: canários sintéticos por command/exec, sem inferência
.\.venv-codex-poc\Scripts\python.exe scripts/sdk_poc.py --case isolation --allow-isolation

# Verificação pós-crash de thread descartável já existente, sem novo turno
.\.venv-codex-poc\Scripts\python.exe scripts/sdk_poc.py --case crash_recovery --recover-thread <ID_LOCAL_DA_THREAD_DESCARTAVEL>
```
Substituir o marcador de ID na última linha. Não usar ID de produção ou conversa pessoal. `--case` é repetível, sem retries automáticos. Dependências necessárias são incluídas uma vez, e todos os casos precedidos de P01/P02/P03. Selecionar casos com inferência exige --allow-inference; se necessário, uma nova thread de fixture será criada. --human e --allow-isolation são autorizações adicionais. A interface humana é interativa e não tem deadline automatizado.

## Cobertura
| Etapa | Caso | Critério |
|---|---|---|
| P01 | transport | Versões fixadas, pipe Python, initialize JSON-RPC nativo, initialize SDK |
| P02/P03 | config | ChatGPT, quatro políticas, zero MCP, 16 flags (network_proxy corroborado pela CLI na PoC) |
| P04 | inference | Resposta fixa, histórico persistido, itens de mensagem somente |
| P05 | resume | Mesmo ID, resposta anterior não presente no novo prompt, histórico de dois turnos |
| P06 | human | Interface interativa retoma ID exato, operador envia canário, SDK retoma e verifica contexto |
| P07.1 | cancel | Interrupção após primeiro delta, estado terminal |
| P07.2 | generation_timeout | Timer de 3s após delta, confirmação terminal |
| P07.3 | idle_crash / idle_recovery | Exit 77, persistência, aquisição de escritor, observação de filhos |
| P07.4 | concurrency | Segundo escritor bloqueado, terceiro após liberação |
| P07.5 | recovery | Nova inferência válida após falhas |
| P07.6 | active_crash / crash_recovery | Exit 78 após delta, estado persistido, liberação, observação de filhos |
| P07.7 | watchdog | Cliente ocioso simula travamento, deadline e encerramento de processos próprios |
| P08 | isolation | Controle positivo, leitura fora da raiz sintética, escrita, loopback, subprocesso, symlink/junction |
| P09 | checkpoint manual | Conferir consumo/cobrança no painel da conta; não inferir ausência de cobrança a partir de account/read |
| P10 | bloqueado | Claude SDK depende de autorização e adapter; não iniciar login ou inferência automaticamente |

## Limites e segurança
- Processos: cada caso é um subprocesso com prazo absoluto de 90s (watchdog 30s). O supervisor observa descendentes via PID e instante de criação, aguarda liberação e encerra exclusivamente processos próprios identificados; falhas de observação, sobreviventes e órfãos são reportados. Polling não é uma garantia de captura de todos os descendentes muito breves; contenção robusta por SO/Job Object continua requisito do worker de produção.
- P08 usa o RPC sandboxed command/exec, com política readOnly e networkAccess=false explicitamente validada pelo schema instalado. Não usa process/spawn sem sandbox, não toca arquivos reais fora do worktree, nem destinos externos. A raiz de teste e o irmão sintético ficam dentro do worktree autorizado. PASS exige controle positivo e negação observável; ação proibida que funciona é FAIL; falha de infraestrutura ou ausência de privilégio para symlink é BLOCKED. Esses canários não certificam confinamento global; read-only pode permitir leitura ou subprocessos e o teste deve revelar isso. Política do SO para produção ainda precisa ser implementada/testada.
- P09 e P10 não são falsos testes verdes. Resultado MANUAL/BLOCKED explicitamente reportado. Não pressupor que ChatGPT implica custo zero. P06 exige operador; abrir terminal diretamente no Herdr não comprova automação futura da interface.
- Resultados locais em .poc-sdk-runs/run-*/report.json. IDs de fixture ficam em arquivos locais .id ignorados pelo Git; não compartilhar ou versionar. Saídas brutas de SDK/CLI não aparecem no relatório; a CLI humana naturalmente mostra a conversa de teste. Não ler auth.json, não renovar explicitamente tokens, não copiar credenciais, não usar fallback API, não modificar configurações administrativas.
- A suíte para na primeira falha ou bloqueio do caso solicitado, sem repetir inferência de estado incerto. Não confundir execução do CI sem credenciais com execução de integração Windows autenticada.
- Scripts diagnósticos experimentais locais anteriores não são sobrescritos. Esta suíte reimplementa os controles necessários, sem alegar que os arquivos locais foram revisados ou publicados.

## Diagnóstico de configuração
A verificação local do TOML rejeita flags explicitamente habilitadas ou malformadas. Uma flag omitida no TOML da PoC não é tratada como false: a CLI da versão fixada precisa confirmar todas as 16 como false antes de abrir o app-server, e a leitura efetiva do SDK é obrigatória antes de qualquer turno. A exceção documentada de network_proxy=null permanece condicionada à confirmação da CLI. Erros indicam a camada (TOML, CLI ou SDK) e o nome da flag, sem expor valores arbitrários ou credenciais. Isso não modifica o perfil nem desativa atualizações. A exigência de provisionamento explícito para produção permanece.

## P08.2 — Diagnóstico de herança do sandbox
Após P08 reprovar rede loopback e criação de subprocessos, foi acrescentado o caso independente `isolation_inheritance`. Executar sem repetir o P08 original nem iniciar inferência:

```powershell
.\.venv-codex-poc\Scripts\python.exe scripts/sdk_poc.py --case isolation_inheritance --allow-isolation
```
O caso compara dois processos sandboxed: execução direta e execução por um filho Python normal. Cada um recebe fixtures próprias e verifica leitura permitida, leitura fora da raiz sintética, escrita interna/externa, conexão TCP com envio de canário, bind/listen TCP em loopback e envio UDP. O harness confirma previamente que os arquivos e listeners sintéticos funcionam, verifica recebimento de bytes e criação de arquivos independentemente do retorno do processo, e só reporta estados conhecidos e booleanos. Qualquer operação proibida permitida é FAIL; erro desconhecido ou resultado incompleto é BLOCKED. A criação permitida de filho permanece FAIL pelo critério original; a herança é informação adicional para decidir a arquitetura, não alteração do gate. Nenhuma conexão com a internet, credencial, arquivo real externo, elevação, mudança de configuração ou comando arbitrário. O resultado limita-se ao sandbox e aos caminhos de teste, sem inferir alcance externo da rede. O novo caso deve ser selecionado explicitamente; o P08 original continua disponível. O CI não executa o runtime nem abre sockets: valida parser, classificação e seleção do caso com dados sintéticos.

## P07.8 — Contenção por Windows Job Object
Novo caso `process_job` usa um Job Object privado, sem breakaway, kill-on-close, e um worker Python sintético que aguarda autorização antes de criar um filho. Confirma associação, contagem de processos pelo kernel e término explícito do conjunto, com zero ativos. Sem mudanças de host, rede, ACLs ou nova inferência. Executar `scripts/sdk_poc.py --case process_job` com a venv dedicada. Pode combinar com `--case crash_recovery --recover-thread ID_LOCAL_DESCARTAVEL` para aproveitar preflight e não repetir a geração. O canário não testa encerramento pela última handle, crash do supervisor ou contenção de rede. Consultar [desenho de isolamento](phase-01-isolation-design.md). Execução Windows local pendente; CI valida código e seleção sem credenciais.

## P08.3 — AppContainer + Job Object
```powershell
.\.venv-codex-poc\Scripts\python.exe scripts/sdk_poc.py --case appcontainer --allow-isolation
``
Caso independente, sem inferência. A autorização de isolamento inclui criar um perfil AppContainer de nome aleatório e ACLs **apenas nas novas fixtures da execução**, removendo o perfil no encerramento normal ou excepcional tratado. Não altera ACLs do worktree existente, perfis reais, firewall, exceções loopback ou configuração administrativa. O canário copia binários conhecidos do CPython 3.12 e módulos padrão selecionados para uma raiz sintética, sem site-packages ou credenciais. O processo é criado suspenso, com ambiente mínimo sem CODEX_HOME, zero capacidades, sem herança de handles, e associado a Job Object privado antes de liberar a execução. Valida token/SID/capacidades e associação; filho normal verifica mesmo token de AppContainer e job contabiliza o conjunto. Verifica leitura da entrada, escrita apenas em artefatos, bloqueio de escrita na entrada e fora, leitura externa e de perfil **sintético**, TCP connect/listen e UDP loopback; registra recebimento e arquivos de modo independente. Mantém os critérios originais P08/P08.2; este é diagnóstico de um candidato de executor, não alteração de política nem prova de que as ferramentas nativas do Codex estejam confinadas. Symlink/junction e rede fora do loopback ainda não cobertos neste candidato. Prazo absoluto de 180s para staging/ACL/execução e limpeza. Se o supervisor for abruptamente encerrado, o Job Object limita os processos, mas a limpeza do perfil pode exigir reconciliação; marcador appcontainer-profile-local.txt fica apenas na pasta ignorada do teste, não comprova que o perfil ainda existe. Não remover perfis por nome genérico. Se a execução for bloqueada, não ampliar permissões nem criar exceções. O CI Windows tem job separado de integração sintética, sem SDK/conta; resultados de CI não substituem a execução local.
