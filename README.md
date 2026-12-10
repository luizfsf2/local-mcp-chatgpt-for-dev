# Herdr Agent Bridge MCP — Windows

MCP **local** em Python que permite ao ChatGPT controlar sessões **Claude Code** e **Codex CLI** executadas no **Herdr Core (`hc`)**. Esta é uma nova implementação, independente da versão anterior baseada em `tmux`.

**Estado:** protótipo testável. O adaptador Herdr usa a CLI oficial, não a Socket API. Os testes automatizados usam uma simulação da CLI; **não** validam a execução real no Windows, no Herdr, em Claude/Codex nem no ChatGPT.


## Painel local (TUI)

Após atualizar a branch `dev`, execute `python -m pip install -e .` no ambiente virtual. Abra `herdr-bridge` ou `python -m herdr_bridge.tui`. O painel permite cadastrar worktrees registrados no Git, selecionar perfis locais de Claude e Codex, iniciar e autorizar sessões, acompanhar ou abrir o terminal via `hc attach`, e rodar diagnóstico. Use Ctrl+\ para voltar do terminal ao painel. O painel grava `config.json` localmente e as chamadas MCP recarregam esse arquivo. Não é necessário editar JSON manualmente.

O cadastro de projeto abre um explorador de diretórios na própria TUI. Selecione uma unidade (C:, D: etc.), navegue pelas pastas, suba um nível ou use o atalho para a home. Escolha **Selecionar esta pasta** quando chegar ao repositório/worktree. A digitação de um caminho absoluto continua disponível como atalho. O Git então lista os worktrees registrados para escolha explícita. Navegar não autoriza nem inicia agentes; a confirmação final do cadastro continua obrigatória. A lógica do explorador tem oito testes unitários (executados em Linux, seleção de unidade simulada); a interface e a enumeração de unidades reais ainda precisam de validação no Windows.

A TUI encontra automaticamente diretórios `~/.claude*` e `~/.codex*` (somente pastas no diretório home, sem ler credenciais). A existência de uma pasta não confirma login. Também é possível escolher o ambiente padrão do CLI ou informar outro diretório. A escolha é feita para cada agente autorizado, e pode ser alterada no menu **Configurar perfil Claude / Codex por projeto**. O perfil por projeto é salvo em `projects.<nome>.agent_commands.claude` ou `projects.<nome>.agent_commands.codex`. No Windows o launcher define `CLAUDE_CONFIG_DIR` ou `CODEX_HOME` apenas no PowerShell filho; se o Herdr não confirmar o agente, o MCP continua impedindo envio. A TUI permite interação humana direta no terminal, mas não contorna a autorização remota. Perfis, caminhos e credenciais reais não são versionados. A criação do túnel OpenAI continua sendo uma etapa separada. TUI e integração real ainda precisam de teste no Windows.

**Compatibilidade com hc 0.1.22:** o painel usa a listagem resumida e recupera o registro completo com `hc get` quando faltam labels. A identidade reportada `claude-code` é normalizada para `claude`, inclusive em `status.app`. Sessões sem autorização continuam ocultas; endereços remotos são rejeitados. O diagnóstico distingue terminais locais de sessões autorizadas. Ao iniciar outro agente no mesmo projeto, o painel avisa se já há sessões autorizadas ativas.

## Fluxo por projeto (v0.4.0)

Abra `herdr-bridge` e selecione um projeto. **Continuar conversa** reconecta a um processo ativo cuja identidade foi confirmada ou recupera a conversa salva pelo ID nativo exato. **Nova conversa** é uma ação explícita e preserva os registros anteriores. A mesma camada é usada pelo MCP; `start_agent` recupera por padrão e aceita `new_conversation=true` para iniciar outra. A trava do arquivo de configuração serializa decisões concorrentes.

As sessões finalizadas ficam no histórico, fora da lista principal. Ações locais permitem encerrar uma sessão ativa ou remover um registro finalizado, com confirmação e revalidação. Não são ferramentas MCP e não há encerramento automático de processos ativos ou exclusão automática de histórico. Perfis alterados valem apenas para novos processos; sessões já abertas mantêm a conta anterior. O painel ainda não tem atualização contínua em segundo plano nem gerenciamento do Secure MCP Tunnel.

### Diagnóstico e persistência de conversas

Use **Ver log e diagnóstico de persistência** no menu principal para consultar eventos, estado de recuperação, metadados do Herdr e registros de conversa. O log lifecycle.jsonl fica ao lado do config.json. O Bridge não registra saída de terminal, prompts ou credenciais. PID fica vazio quando hc não fornece esse campo. O arquivo conversations.json armazena somente projeto, worktree, agente, perfil efetivo, session ID nativo, terminal Herdr e estado.

Claude inicia com UUID explícito e recupera com `claude --resume <UUID>`; Codex é associado pelo ID do registro `session_meta` do rollout recém-criado, validado contra o worktree, e recupera com `codex resume <UUID>`. Se houver zero ou múltiplas correspondências Codex, o terminal pode iniciar, mas a recuperação fica indisponível em vez de atribuir um ID por suposição. O perfil original é obrigatório na recuperação. Conversas anteriores sem ID ficam marcadas como desconhecidas; elas podem ser reconectadas enquanto o processo estiver ativo, mas não são retomadas automaticamente depois de encerradas. Nenhum fallback usa `--continue` ou `--last`.

## Capacidades (9 ferramentas)

| MCP tool | Efeito |
|---|---|
| `list_projects()` | Lista projetos permitidos no `config.json` |
| `list_sessions()` | Lista somente sessões Herdr autorizadas, inclusive as finalizadas |
| `get_session(session)` | Retorna estado e status reportados pelo Herdr; `unknown` não significa `done` |
| `read_session(session, lines=60)` | Lê a tela/histórico até 200 linhas, limitadas a 24 mil caracteres |
| `start_agent(project, agent, new_conversation=false)` | Reconecta ou recupera conversa nativa; nova conversa somente quando solicitada |
| `send_message(session, message)` | Envia instrução via `hc send`, se o agente em primeiro plano for confirmado |
| `send_key(session, key, submission_id)` | Somente `enter`, para rascunho Codex pendente gerado pelo bridge; opt-in local e token descartável |
| `wait_session(session, seconds=8)` | Aguarda até 15 s por uma mudança; `timeout` é apenas um check-in |
| `interrupt_session(session)` | Pede interrupção do agente; **desabilitado por padrão** |

**Sem** ferramenta de shell genérico, teclado genérico, `hc kill`, `hc exec`, leitura arbitrária de arquivos, aprovações automáticas ou flag `hc send --force`.

### Submissão restrita (hotfix experimental)

O `hc send` já tenta pressionar Enter. O campo `submission_state` distingue `started` (reportado pelo Core), `unconfirmed`, `manual_required`, `pending`, `key_sent_unconfirmed` e `key_outcome_unknown`. Aceite não é confirmação de início nem conclusão. Não reenviar automaticamente após timeout.

#### Compatibilidade com launcher npm no Windows

O fallback reconhece, além de Codex nativo, o foreground `node.exe` somente com os dois argumentos absolutos da instalação observada: `C:\Program Files\nodejs\node.exe` e `C:\Program Files\nodejs\node_modules\@openai\codex\bin\codex.js`. O cwd do foreground deve coincidir com o cwd autorizado da sessão. Caminhos relativos, travessia, outros scripts, outros diretórios de instalação e argumentos extras não são aceitos. A identidade pendente inclui também o launcher, e as demais verificações continuam obrigatórias. Esta compatibilidade é deliberadamente específica à instalação observada; não valida assinatura, integridade ou procedência do binário e não é uma fronteira de segurança contra processos maliciosos.

#### Transições visuais observadas no Codex 0.175.0 (hotfix 4)

Somente para rascunho de uma linha integralmente visível e idêntico à mensagem enviada, a comparação antes/depois admite duas transições unidirecionais observadas: desaparecimento do logotipo completo e exato da tela inicial, na posição conhecida após o banner da versão 0.175.0 e o cwd Windows, e desaparecimento do texto exato de atalhos quando o aviso `⚠ 1 warning · f2 to view` permanece inalterado (exceto alinhamento horizontal). Todo o restante, incluindo o rodapé Context, o texto do rascunho, o banner e o cwd, deve coincidir. Não há remoção genérica de desenhos, menus, avisos ou texto. A regra não se aplica à colagem opaca. O hash da tela preenchida continua integral, sem essa normalização, na revalidação antes de Enter. Os testes reproduzem duas capturas reais sanitizadas, incluindo a tela vazia de outra sessão da mesma versão e a tela preenchida do canário; não equivalem à confirmação da execução real da tecla.

#### Submissão explícita em viewport estreito (hotfix 5)

Quando a prova estrita do hotfix 4 não corresponde, o bridge pode emitir um token `pending` com `draft_evidence: "visible_explicit"` e diagnóstico `visible_explicit_only`. Essa via nunca envia Enter automaticamente, mesmo com `auto_submit_pending=true`. Exige `allow_send` e `allow_submit_keys`, o composer vazio prévio, conteúdo integral de uma única linha idêntico à mensagem, identidade/turno/status inalterados e rodapé conhecido com o cwd Windows autorizado. A quebra de linha só é aceita dentro do caminho exato do cwd; o contexto, título, worktree, branch e aviso observado devem permanecer iguais. O texto de atalhos pode desaparecer. O histórico pode perder no máximo oito linhas iniciais não vazias, mantendo pelo menos três linhas finais idênticas; inserções, substituições e recaps novos não são aceitos. Nenhuma colagem opaca usa esta via.

O cliente deve chamar `send_key(session, "enter", submission_id)` uma única vez antes da expiração, após receber esse retorno. O identificador continua vinculado à sessão/projeto/processo e ao hash integral da tela preenchida, revalidado imediatamente antes de Enter. A regra não permite reaproveitar rascunhos anteriores ao restart, gerar tokens retroativos, aprovar menus ou enviar outras teclas. Os testes usam o rodapé e a mensagem observados no painel estreito de t1k, com histórico representativo sanitizado; não são uma captura integral pareada. Layouts desconhecidos continuam exigindo intervenção humana.

#### Diagnóstico estruturado (hotfix 2)

Os retornos de submissão de `send_message` e da tentativa autorizada de `send_key` incluem `submission_diagnostic`: `code` (código estável), `phase` (eligibility, before_send, after_send, pending, before_key ou after_key) e, quando aplicável, `fields` (somente nomes fixos de campos do esquema). Exemplo: `{"code":"metadata_missing","phase":"eligibility","fields":["status_ms"]}`. O diagnóstico indica a primeira condição impeditiva observada, não uma lista exaustiva de problemas. Não contém valores de metadados, conteúdo da tela, mensagens, identificadores de submissão ou exceções brutas. As regras de comparação específicas de cada hotfix estão descritas acima.

| Código | Significado |
| --- | --- |
| submit_disabled / agent_unsupported / message_ineligible | Fallback desabilitado ou agente/mensagem fora do escopo |
| foreground_unverified / metadata_missing | Identidade positiva do processo ou metadados exigidos não comprovados (campos ausentes, inválidos ou incompatíveis) |
| session_not_idle / status_kind_unverified | Estado incompatível com a submissão |
| authorization_unverified / authorization_revoked | Autorização não comprovada ou revogada |
| screen_read_failed / screen_unverified | Leitura falhou ou tela não é verificável |
| composer_mismatch / snapshot_changed | Composer não corresponde ou estado mudou |
| send_status_not_idle / turn_mismatch / send_result_unconfirmed | Retorno do Core não permite correlacionar submissão |
| opaque_disabled / pending_capacity | Colagem opaca desabilitada ou capacidade de pendências atingida |
| auto_submit_disabled / opaque_manual_only / visible_explicit_only / auto_submit_ready | Situação da tentativa automática para um rascunho pendente |
| submission_expired | Identificador expirado |
| started_by_hc / key_sent_unconfirmed / key_outcome_unknown | Início reportado pelo Core / Enter enviado sem confirmação de início / resultado da tecla incerto |

Um bloqueio antes do envio por composer ou snapshot não verificável retorna `accepted_by_hc: false`, `submission_state: "not_sent"` e diagnóstico, sem transmitir mensagem nem tecla. Isso substitui a exceção genérica nesses casos. As recusas de autorização inicial, argumentos inválidos e identificadores inválidos continuam sendo erros de ferramenta, sem expor detalhes sensíveis. `manual_required` após aceite não autoriza reenviar nem contornar a proteção. Nenhum desses códigos comprova conclusão da tarefa.

Opções locais em config.json (todas false por padrão):

- `allow_submit_keys`: habilita somente o fallback de Enter para Codex, com allow_send ativo; não permite teclado genérico.
- `auto_submit_pending`: tenta uma única vez Enter quando o conteúdo integral de uma linha está visível e o composer mudou do placeholder vazio conhecido para o texto enviado, admitindo apenas as transições visuais específicas acima. Não se aplica a colagens opacas.
- `allow_opaque_submit`: opt-in adicional, somente para chamada separada a send_key quando o composer muda exclusivamente para o marcador de colagem com comprimento esperado. O conteúdo escondido NÃO é verificado. Não habilitar em ambientes sensíveis; preferir interação humana. O modo automático nunca usa o marcador opaco.

O fallback exige identificação Codex, foreground Codex com PID, criação, turno, timestamp de status e tela exata reportados pelo Core, estado idle, ausência de tipo de bloqueio, autorização de worktree, composer vazio antes do envio e snapshot consistente. O token pendente é efêmero (60 s), de uso único, associado à sessão, projeto, identidade e hash do snapshot; não sobrevive ao restart do MCP. Chaves adicionais, menus, prompts de aprovação e estados desconhecidos são negados. Não libera Esc, setas, Tab ou Ctrl+C; interrupção permanece na ferramenta separada. Não há --force, logs de prompt ou tela. Auditoria registra apenas terminal e resultado.

Limitação: `hc keys` não oferece compare-and-submit atômico na interface CLI documentada. Existe uma janela de corrida com entrada humana/processos ou mudança de foreground entre validação e envio. Tela/OSC não são fronteira de segurança; metadados ausentes ou mudanças exigem intervenção local. O opt-in não é apropriado para uso concorrente com operador nem agentes não confiáveis. Testar em sessão descartável Windows antes de habilitar. Não altera o comportamento padrão de send_message quando o fallback está desabilitado.

### Herdr App: mesma sessão local e remota

Novos terminais iniciados ou recuperados pelo bridge recebem `herdr.space` e `herdr.tab` no próprio `hc run`. O espaço padrão é estável por caminho de worktree e cada lançamento recebe uma aba distinta. Para reutilizar um espaço existente do App, consulte `herdr-app ls` e configure `"herdr_space": "<ID local do espaço>"` no objeto do projeto em `config.json`. Use o mesmo ID para aliases do mesmo worktree.

Agentes ativos anteriores à mudança são associados automaticamente ao App ao reconectar uma sessão com `start_agent` ou antes de `send_message`, sem ferramenta MCP adicional. A operação interna preserva associações existentes, não inicia processos, exige `allow_launch=true` e confirma as labels no Core. Se a adoção não for confirmada, o backend registra um aviso sem expor diagnósticos brutos; o envio continua somente após nova validação da autorização. A visualização real precisa ser conferida no App. As ferramentas de leitura não modificam labels. Sessões finalizadas permanecem no histórico MCP, não são reativadas para exibição.

O App pode adotar terminais com essas labels mesmo quando aberto depois; a configuração do App e a recuperação de processos após encerramento do Core são independentes. A adoção pelo App pode ativar a política nativa de keep do Core.

Referência: https://github.com/herdrdev/herdr-app/blob/master/defaults/AGENTS.md

## 1. Pré-requisitos no Windows

- Windows 10/11 **x64** com PowerShell e Python **3.11+** (recomendado 3.12).
- Herdr **Core** instalado e visível como `hc` no PATH. Herdr TUI é um runtime separado e não compartilha sessões.
- Claude Code e/ou Codex CLI instalados, autenticados e visíveis no PATH usado pelo Herdr.
- Para templates e comandos de shell específicos do Herdr no Windows, pode ser necessário `sh` do Git for Windows.
- Workspace/organização OpenAI com permissão para conectar um MCP privado por Secure MCP Tunnel.

Comando oficial para instalar o Herdr Core (revise antes de executar scripts remotos):

```powershell
powershell -c "irm https://releases.herdr.dev/core/install.ps1 | iex"
```

Verifique:

```powershell
hc --version
hc server status
hc ls --json
Get-Command hc, claude, codex -ErrorAction SilentlyContinue
```

**Nota sobre status:** Herdr Core **não analisa a tela** para adivinhar se o agente concluiu. `idle`, `working`, `done`, `blocked`, `error` dependem do programa emitir eventos **OSC 7501**. Sem esse suporte, o MCP mostra `unknown`. `blocked` exige intervenção humana; não contorne aprovações pela CLI.

## 2. Instalar o MCP (pyproject.toml)

Extraia o ZIP e abra PowerShell na pasta `herdr-agent-bridge-mcp`:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
Copy-Item config.example.json config.json
notepad config.json
```

Se você só tiver outra versão 3.11+, use `py -3 -m venv .venv`.

Ajuste **obrigatoriamente** o caminho de exemplo `C:\dev\meu-projeto` para a pasta real de seu repositório. Em JSON, barras invertidas de Windows precisam ser escapadas: `C:\\dev\\repositorio`. Alternativamente, use `/`, como `C:/dev/repositorio`.

Exemplo resumido de `config.json`:

```json
{
  "hc_executable": "hc",
  "projects": {
    "harness": {
      "path": "C:/dev/hv-harness",
      "agents": ["claude", "codex"]
    }
  },
  "attached_sessions": {},
  "agent_commands": {"claude": ["claude"], "codex": ["codex"]},
  "allow_launch": true,
  "allow_send": true,
  "allow_interrupt": false
}
```

Se seu Windows instala os CLIs como `claude.cmd` ou `codex.cmd`, configure `agent_commands` com o executável reconhecido pelo seu `hc`. O `hc run` executa programas dentro da máquina local; **não** é um shell genérico desta integração.

### Repositórios com muitos Git worktrees

A versão atual **não descobre worktrees automaticamente**: cadastre cada worktree autorizado
como um projeto independente, com `path` apontando para a raiz daquele worktree.
Isso permite distinguir agentes que estão no mesmo repositório, mas em branches diferentes.

Use `config.worktrees.example.json` como modelo:

```powershell
Copy-Item config.worktrees.example.json config.json
notepad config.json
```

Substitua os caminhos pelos worktrees reais retornados por `git worktree list --porcelain`.
Use nomes únicos (`harness-main`, `harness-auth`, `harness-qa`) e associe sessões
existentes em `attached_sessions` apenas quando souber em qual worktree executam.
Não aponte todos os worktrees para a raiz de um mesmo repositório: o MCP confere o
`cwd` do terminal contra a raiz cadastrada antes de autorizar o acesso.
O arquivo local `config.json` fica fora do Git por `.gitignore`.

## 3. Criar ou associar sessões Herdr

### Criar uma sessão diretamente no Herdr (manual)

```powershell
hc run --bg --name meu-claude --cwd C:\dev\hv-harness claude
hc ls --json
hc get meu-claude --json
```

Para o MCP controlar esse terminal existente, inscreva-o **localmente** em `attached_sessions`:

```json
"attached_sessions": {
  "claude-harness": {
    "project": "harness",
    "terminal": "meu-claude",
    "agent": "claude"
  }
}
```

O MCP confere se `cwd` está dentro do projeto autorizado e se o Herdr realmente identifica o agente como `claude` antes de **enviar** mensagens. Quando o Herdr informa explicitamente que o processo em primeiro plano é PowerShell ou outro shell, a operação é bloqueada mesmo que haja um status antigo de agente. Se não confirmar a identidade, apenas leitura fica disponível; nenhum texto é enviado ao possível shell.

### Criar a sessão pelo MCP

Peça no ChatGPT `start_agent(project="harness", agent="codex")`. O MCP usa `hc run --bg --no-parent`, com `--cwd` e rótulos privados (`agent_bridge=yes`, `project=...`, `agent=...`). Esse tipo de sessão é reconhecido mesmo após reiniciar o MCP. Depois, use `list_sessions` e `get_session` para confirmar a identidade antes de enviar instruções.

Você também pode marcar localmente uma sessão existente em vez de cadastrá-la por alias:

```powershell
hc label meu-claude agent_bridge=yes project=harness agent=claude
```

**Importante:** marcação e path não são suficientes para autorizar envio a um `PowerShell` ou shell qualquer; é preciso o campo de identidade `agent` confirmado pelo Herdr. Nem toda instalação/versão dos CLIs fornece isso. Nesse caso, não afrouxe as verificações sem avaliar riscos.

## 4. Testar localmente

O teste da lógica exige apenas Python (não exige SDK MCP, hc ou Windows):

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Checagem **real de leitura** do Herdr e do seu `config.json`:

```powershell
.\.venv\Scripts\python.exe scripts\doctor.py
```

Teste interativo MCP (requer Node.js / `npx` para o Inspector):

```powershell
.\.venv\Scripts\mcp.exe dev server.py
```

O servidor stdio em si é iniciado por:

```powershell
.\.venv\Scripts\python.exe server.py
```

Esse processo não mostra uma interface de chat; ele aguarda mensagens JSON-RPC pelo stdin. **Não** digite comandos manualmente nesse console.

## 5. Conectar ao ChatGPT via Secure MCP Tunnel

O ChatGPT web não acessa seu `localhost` diretamente; a OpenAI oferece o túnel privado de saída para ligar a máquina ao ChatGPT **sem liberar uma porta inbound**.

1. Em `https://platform.openai.com/settings/organization/tunnels`, crie um túnel associado à organização Platform e ao workspace ChatGPT corretos; guarde seu `tunnel_id`.
2. Instale `tunnel-client` a partir da release oficial `https://github.com/openai/tunnel-client/releases/latest`.
3. Configure a chave de runtime **no ambiente local**, sem salvá-la no repositório. Ela requer permissão Tunnels Read + Use. Para criar o túnel, é preciso Read + Manage.
4. No PowerShell, a partir da pasta do MCP, configure o perfil (ajuste o ID):

```powershell
$root = (Resolve-Path .).Path
$python = Join-Path $root '.venv\Scripts\python.exe'
$server = Join-Path $root 'server.py'
$mcpCommand = "`"$python`" `"$server`""

tunnel-client help quickstart

tunnel-client init --sample sample_mcp_stdio_local `
    --profile herdr-bridge `
    --tunnel-id tunnel_SEU_ID `
    --mcp-command $mcpCommand

tunnel-client doctor --profile herdr-bridge --explain
tunnel-client run --profile herdr-bridge
```

5. No **ChatGPT web**: Plugins → `+` → **Add custom MCP server** → Connection: **Tunnel** → selecione o mesmo túnel → configure autenticação, aceite o aviso de risco e crie o plugin.
6. Teste `list_projects`, `list_sessions`, `get_session`, `read_session` **antes** de usar `send_message`.

O Secure MCP Tunnel tem **limite padrão de 120 s por requisição**. Por isso o MCP retorna rapidamente após `send_message` e oferece `wait_session` com limite de 15 s. Não confunda aceitar a mensagem com concluir a tarefa.

## 6. Exemplo de uso no ChatGPT

> Use Herdr Agent Bridge. Liste meus projetos e sessões autorizadas. No projeto `harness`, localize o Claude Code. Leia a tela antes de qualquer comando. Peça uma revisão **sem alterações** do último commit, não autorize prompts de permissão e me diga quando ele sinalizar conclusão. Se o estado for unknown, informe que não há confirmação estruturada.

## Segurança e limites

- **O próprio agente pode executar ferramentas e editar arquivos.** `send_message` não é sandbox; mantenha as permissões e aprovações do Claude/Codex ativas.
- `config.json` é local e não deve ser versionado. Só seus projetos e sessões explicitamente inscritos são acessíveis. Validação de caminho usa a raiz real do projeto (inclui subdiretórios), não prefixo de texto. **Isto não é um sandbox**: o agente pode acessar outros diretórios conforme suas permissões locais.
- Se um agente sair e devolver o terminal a um shell, o Herdr pode reter status antigo, especialmente no Windows. O MCP bloqueia quando identifica um shell em primeiro plano, mas essa verificação é uma barreira de segurança parcial, não uma garantia contra condições de corrida ou identificação incorreta.
- Saída do terminal pode conter **segredos ou informações confidenciais**, que serão enviados ao ChatGPT quando lidos. Não exponha tokens ou dumps de credenciais no terminal.
- O MCP **não** descobre e controla automaticamente toda sessão de qualquer pasta; isso é deliberado.
- Sessões bloqueadas por permissão não recebem novas instruções; nenhuma aprovação automática ou `--force` é implementada.
- Na primeira versão, leitura da tela **não é streaming de eventos semânticos**, e status depende do OSC 7501.
- O Herdr Core e o Herdr TUI original **não compartilham sessões**.
- Reiniciar o Windows encerra os processos ativos; o Core não promete retomar trabalho em andamento automaticamente após reboot.
- **Não foi feita validação fim a fim neste pacote.** Valide em sua máquina com Herdr e CLIs reais, depois com o plugin no ChatGPT.

## Evoluções planejadas (não implementadas)

- Cliente persistente para a API do Core (`hc connect` / `hc schema`) e stream de eventos.
- Histórico incremental por cursor, para evitar repetir trechos da tela.
- Monitor de execução e Git com evidências por tarefa.
- Operações de aprovação humana com confirmação externa auditável (não por envio de teclas).
- Testes de integração reais no Windows.

## Referências oficiais

- Herdr Core: https://herdr.dev/core/
- CLI: https://github.com/herdrdev/herdr-core/blob/master/docs/commands.md
- Herdr FAQ: https://herdr.dev/faq
- MCP Python SDK: https://github.com/modelcontextprotocol/python-sdk
- Secure MCP Tunnel: https://developers.openai.com/api/docs/guides/secure-mcp-tunnels
- Adicionar MCP ao ChatGPT: https://developers.openai.com/api/docs/guides/custom-mcp-server
