"""Local interactive administration. No new remote MCP permissions."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from prompt_toolkit.shortcuts import (
    checkboxlist_dialog, input_dialog, message_dialog, radiolist_dialog, yes_no_dialog,
)

from .core import Bridge, BridgeError, _path_is_allowed, run_hc
from .audit import LifecycleAudit
from .profiles import discover_profiles, profile_command
from .browser import browse_directory
from .lifecycle import (
    open_agent, project_sessions, close_local, remove_finished_local,
    attach_local, lifecycle_diagnostics, close_failed_startup_local,
)


TITLE = "Herdr Agent Bridge"
CONFIG = Path(os.environ.get(
    "HERDR_BRIDGE_CONFIG", str(Path(__file__).resolve().parents[1] / "config.json")
))


def choose(title, options, text="Selecione uma opção"):
    if not options:
        notice("Nenhum item disponível.")
        return None
    return radiolist_dialog(title=title, text=text, values=options).run()


def choose_many(title, options, text="Selecione uma ou mais opções"):
    if not options:
        notice("Nenhum item disponível.")
        return None
    return checkboxlist_dialog(title=title, text=text, values=options).run()


def ask(title, text, default=""):
    return input_dialog(title=title, text=text, default=default).run()


def notice(text, title=TITLE):
    message_dialog(title=title, text=str(text)).run()


def confirm(text):
    return yes_no_dialog(title=TITLE, text=text).run() is True


def load_config(path):
    if not path.exists():
        return {
            "hc_executable": "hc", "projects": {}, "attached_sessions": {},
            "agent_commands": {"claude": ["claude"], "codex": ["codex"]},
            "allow_launch": True, "allow_send": True, "allow_interrupt": False,
        }
    cfg = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(cfg, dict) or not isinstance(cfg.get("projects"), dict):
        raise BridgeError("config.json inválido. Nenhuma alteração realizada.")
    return cfg


def save_config(path, cfg):
    """Validate before replacing; never save an incomplete or invalid config."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(cfg, out, ensure_ascii=False, indent=2)
            out.write("\n")
        Bridge(Path(temp))
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def worktrees(path):
    """Git supplies actual registered worktree paths; no recursive directory scan."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(path), "worktree", "list", "--porcelain", "-z"],
            capture_output=True, check=False, timeout=10, shell=False,
        )
    except FileNotFoundError:
        return []
    if proc.returncode:
        return []
    rows, current = [], None
    for field in proc.stdout.decode("utf-8", errors="replace").split("\0"):
        if field.startswith("worktree "):
            if current:
                rows.append(current)
            current = {"path": field[9:], "branch": "detached"}
        elif current and field.startswith("branch "):
            current["branch"] = field[7:].removeprefix("refs/heads/")
        elif current and field in ("bare",) or current and field.startswith("prunable"):
            current["skip"] = True
        elif not field and current:
            rows.append(current)
            current = None
    if current:
        rows.append(current)
    return [r for r in rows if not r.get("skip") and Path(r["path"]).is_dir()]


def pick_profile(agent):
    """Return argv for a chosen profile, or None on cancellation."""
    options = [("default", "Padrão do CLI (ambiente atual)")]
    for folder in discover_profiles(agent):
        options.append(("path:" + str(folder), f"{folder.name} | {folder}"))
    options.append(("manual", "Outro diretório..."))
    selected = choose(
        f"Perfil {agent}", options,
        f"Pastas ~/.{agent}* encontradas. A existência não confirma login.",
    )
    if selected is None:
        return None
    if selected == "default":
        return profile_command(agent, None)
    if selected == "manual":
        profile = ask(f"Perfil {agent}", "Diretório de configuração já existente:")
        if not profile or not profile.strip():
            return None
        return profile_command(agent, profile.strip())
    return profile_command(agent, selected.removeprefix("path:"))


def pick_project(cfg):
    return choose("Projetos autorizados", [
        (name, f"{name} | {spec['path']}")
        for name, spec in cfg["projects"].items()
    ])


def pick_agent(spec):
    return choose("Agente", [(a, a) for a in spec.get("agents", ["claude", "codex"])])


def add_project(path, cfg):
    # Prefer a nearby directory from an existing project, or the user's home.
    start = Path.home()
    for spec in reversed(list(cfg["projects"].values())):
        candidate = Path(os.path.expandvars(os.path.expanduser(spec["path"])))
        if candidate.is_dir():
            start = candidate.parent
            break
    root = browse_directory(choose, ask, notice, start)
    if root is None:
        return
    found = worktrees(root)
    if found:
        selected = choose("Worktrees registrados no Git", [
            (r["path"], f"{r['branch']} | {r['path']}") for r in found
        ], "Escolha o worktree que deseja autorizar.")
        if not selected:
            return
        root = Path(selected).resolve()
    elif not confirm(f"Git não retornou worktrees. Autorizar exatamente esta pasta?\n{root}"):
        return
    default = re.sub(r"[^a-z0-9_-]", "-", root.name.lower())[:32]
    if not default or not default[0].isalpha():
        default = ("projeto-" + default)[:32]
    name = ask("Identificador", "Nome curto do projeto (a-z, 0-9, -, _):", default)
    if not name:
        return
    if name in cfg["projects"]:
        raise BridgeError("Nome já cadastrado. Use outro identificador.")
    agents = choose("Agentes permitidos", [
        (["claude"], "Claude Code"), (["codex"], "Codex"),
        (["claude", "codex"], "Claude Code e Codex"),
    ])
    if not agents:
        return
    spec = {"path": str(root), "agents": agents}
    commands = {}
    for agent in agents:
        argv = pick_profile(agent)
        if argv is None:
            return
        commands[agent] = argv
    spec["agent_commands"] = commands
    if confirm(f"Autorizar {name} para {', '.join(agents)}?\n{root}"):
        cfg["projects"][name] = spec
        save_config(path, cfg)
        notice("Projeto autorizado. A alteração vale para as próximas chamadas MCP.")


def configure_profile(path, cfg, project=None):
    project = project or pick_project(cfg)
    if not project:
        return
    spec = cfg["projects"][project]
    agent = pick_agent(spec)
    if not agent:
        return
    argv = pick_profile(agent)
    if argv is None:
        return
    if not confirm(f"Alterar o perfil {agent} de {project} para novas sessões?"):
        return
    spec.setdefault("agent_commands", {})[agent] = argv
    save_config(path, cfg)
    notice("Perfil salvo para novas sessões deste projeto.\n"
           "Sessões abertas não mudam de conta.")


def project_panel(path, project):
    """One project, with current sessions and contextual actions."""
    while True:
        cfg = load_config(path)
        bridge = Bridge(path)
        spec = cfg["projects"][project]
        rows = [r for r in bridge.list_sessions() if r["project"] == project]
        live = [r for r in rows if r["state"] == "live"]
        finished = [r for r in rows if r["state"] == "finished"]
        options = []
        for agent in spec.get("agents", ["claude", "codex"]):
            count = sum(r["agent"] == agent for r in live)
            label = (f"Continuar {agent} ({count} ativo(s))" if count
                     else f"Continuar conversa {agent}")
            options.append(("agent:" + agent, label))
            options.append(("new:" + agent, f"Nova conversa {agent}…"))
        open_claudes = [r for r in live if r["agent"] == "claude"]
        if open_claudes:
            options.append(("close_claude", f"Encerrar Claude aberto(s)… ({len(open_claudes)})"))
        options.extend(("session:" + r["address"],
                        f"{r['agent']} | {r['alias']} | {r['status']}") for r in live)
        if finished:
            options.append(("history", f"Histórico ({len(finished)} finalizadas)"))
        options.extend([("authorize", "Associar terminal existente"),
                        ("profile", "Configurar perfis"),
                        ("back", "Voltar")])
        action = choose(project, options,
                        f"{spec['path']}\n{len(live)} agente(s) ativo(s) · "
                        f"{len(finished)} finalizada(s) (ocultas)")
        if not action or action == "back":
            return
        if action.startswith(("agent:", "new:")):
            is_new = action.startswith("new:")
            agent = action.split(":", 1)[1]
            if is_new and not confirm(f"Criar uma conversa nova de {agent}?\nAs conversas anteriores serão preservadas."):
                continue
            result = open_agent(bridge, project, agent, new_conversation=is_new)
            if result["action"] == "unavailable" and result.get("failure"):
                startup_failure_panel(path, project, agent, result)
                continue
            if result["action"] in ("created", "recovered", "reconnected", "unavailable"):
                state_labels = {
                    "created": "Conversa criada",
                    "recovered": "Conversa recuperada pelo ID nativo exato",
                    "reconnected": "Processo reconectado",
                    "unavailable": "Conversa indisponível",
                }
                notice(f"{state_labels[result['action']]}\n"
                       f"Estado: {result.get('recovery_state', 'unknown')}\n"
                       f"Terminal: {result.get('session') or 'não identificado'}\n"
                       f"ID da conversa: {result.get('conversation_id') or 'desconhecido'}\n"
                       f"{result.get('message', '')}")
                if result.get("session") and result["action"] in ("created", "recovered", "reconnected"):
                    session_panel(path, result["session"])
                continue
            candidates = result["sessions"]
            if len(candidates) == 1:
                address = candidates[0]["address"]
            else:
                address = choose("Escolher agente existente", [
                    (r["address"], f"{r['alias']} | {r['status']}") for r in candidates
                ], "Há várias sessões. Nenhuma será encerrada automaticamente.")
            if address:
                session_panel(path, address)
        elif action.startswith("session:"):
            session_panel(path, action.removeprefix("session:"))
        elif action == "history":
            address = choose("Sessões finalizadas", [
                (r["address"], f"{r['alias']} | {r['status']}") for r in finished
            ])
            if address:
                session_panel(path, address)
        elif action == "close_claude":
            close_claude_panel(path, project)
        elif action == "authorize":
            authorize_existing(path, cfg, project=project)
        elif action == "profile":
            configure_profile(path, cfg, project=project)


def close_claude_panel(path, project):
    """Select and close authorized live Claude terminals in this project."""
    bridge = Bridge(path)
    candidates = [row for row in bridge.list_sessions()
                  if row["project"] == project and row["agent"] == "claude"
                  and row["state"] == "live"]
    if not candidates:
        notice("Não há sessões Claude ativas neste projeto.")
        return
    selected = choose_many("Claude abertos", [
        ("__all__", f"Todos os Claude ativos ({len(candidates)})"),
        *((row["address"], f"{row['alias']} | {row['status']} | {row['address']}")
          for row in candidates),
    ], "Marque um ou mais terminais; escolha Todos para selecionar todos.")
    if not selected:
        return
    selected = set(selected)
    addresses = ({row["address"] for row in candidates}
                 if "__all__" in selected else selected)
    chosen = [row for row in candidates if row["address"] in addresses]
    if not chosen:
        return
    names = "\n".join(f"• {row['alias']} ({row['address']})" for row in chosen)
    if not confirm(f"Encerrar {len(chosen)} terminal(is) Claude?\n{names}\n"
                   "O processo será terminado. Trabalho não salvo pode ser perdido."):
        return
    results = []
    for row in chosen:
        try:
            close_local(bridge, row["address"], row.get("name"))
            results.append(f"Encerramento solicitado: {row['alias']} ({row['address']})")
        except BridgeError as exc:
            results.append(f"Não encerrado: {row['alias']} ({row['address']}) — {exc}")
    notice("\n".join(results), title="Encerramento de Claude")


def startup_failure_panel(path, project, agent, result):
    """Show sanitized startup evidence and offer only identity-safe recovery."""
    failure = result.get("failure") or {}
    address = failure.get("terminal") or result.get("session")
    terminal_name = failure.get("terminal_name") or result.get("name")
    while True:
        code = failure.get("exit_code")
        code_text = str(code) if isinstance(code, int) else "não informado pelo Herdr"
        brief = (f"Inicialização indisponível\nCódigo de saída: {code_text}\n"
                 f"Motivo provável: {failure.get('probable_reason') or result.get('message', 'Não identificado')}\n"
                 f"Terminal: {address or 'não identificado'}")
        if failure.get("reason") == "returned_to_shell" and not result.get("retry_safe"):
            brief += ("\nO shell do terminal ainda está aberto. Encerre-o nesta tela; "
                      "depois escolha Continuar conversa para repetir com o mesmo ID e perfil.")
        options = [("details", "Ver detalhes do erro original")]
        shell_retry = (failure.get("reason") == "returned_to_shell"
                       and agent == "claude" and bool(result.get("conversation_id")))
        if result.get("retry_safe") or shell_retry:
            label = ("Encerrar shell falho e tentar novamente…" if shell_retry
                     else "Tentar novamente com segurança (mesmo ID e perfil)")
            options.append(("retry", label))
        if address:
            try:
                bridge = Bridge(path)
                info = bridge.get_session(address)
                if info.get("state") == "finished":
                    options.append(("remove", "Remover terminal finalizado"))
                elif info.get("state") == "live":
                    options.append(("close", "Encerrar terminal falho…"))
            except BridgeError:
                pass
        options.append(("back", "Voltar ao projeto"))
        selected = choose("Falha ao iniciar agente", options, brief)
        if not selected or selected == "back":
            return
        if selected == "details":
            notice(f"Código de saída: {code_text}\nMotivo provável: {failure.get('probable_reason', 'não identificado')}\n"
                   f"Motivo técnico: {failure.get('reason', result.get('recovery_state', 'desconhecido'))}\n\n"
                   f"Saída original (segredos e caminhos pessoais ocultados):\n"
                   f"{failure.get('message') or result.get('message', 'Sem saída disponível.')}",
                   title="Detalhes da inicialização")
        elif selected == "retry":
            bridge = Bridge(path)
            if shell_retry:
                if not confirm("Claude já retornou ao shell. Encerrar esse terminal e repetir "
                               "com o mesmo ID e perfil?\nO terminal será encerrado após revalidar "
                               "que o primeiro plano é um shell."):
                    continue
                try:
                    close_failed_startup_local(bridge, address, terminal_name)
                except BridgeError as exc:
                    notice(str(exc), title="Retry cancelado")
                    return
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    try:
                        current = next((row for row in bridge._ls()
                                        if row.get("address") == address), None)
                    except BridgeError:
                        current = None
                    if current is None or current.get("state") == "finished":
                        break
                    time.sleep(0.1)
                else:
                    notice("O terminal ainda não confirmou o encerramento. A conversa não foi repetida.",
                           title="Retry adiado")
                    return
            retried = open_agent(bridge, project, agent, retry_failed=True)
            if retried.get("action") == "unavailable" and retried.get("failure"):
                result = retried
                failure = retried["failure"]
                address = failure.get("terminal") or retried.get("session")
                terminal_name = failure.get("terminal_name") or retried.get("name")
                continue
            notice(f"{ 'Conversa iniciada' if retried.get('action') == 'created' else 'Retry indisponível'}\n"
                   f"Estado: {retried.get('recovery_state', 'unknown')}\n"
                   f"Terminal: {retried.get('session') or 'não identificado'}\n"
                   f"{retried.get('message', '')}")
            if retried.get("action") == "created" and retried.get("session"):
                session_panel(path, retried["session"])
            return
        elif selected in ("remove", "close"):
            if not confirm("Confirmar tratamento do terminal associado à falha?\n"
                           "A operação revalida o identificador e o estado antes de agir."):
                continue
            bridge = Bridge(path)
            if selected == "remove":
                remove_finished_local(bridge, address, terminal_name)
            else:
                close_local(bridge, address, terminal_name)
            notice("Tratamento solicitado. A conversa registrada permanece preservada.")
            return


def authorize_existing(path, cfg, project=None):
    project = project or pick_project(cfg)
    if not project:
        return
    bridge = Bridge(path)
    root = bridge.projects[project]["path"]
    # Local administrator can inspect candidates; they remain invisible to MCP until saved.
    candidates = [r for r in bridge._ls() if isinstance(r.get("address"), str)
                  and re.fullmatch(r"t[0-9]+", r["address"]) and _path_is_allowed(r.get("cwd"), root)
                  and r.get("state") == "live"]
    address = choose("Terminais locais no projeto", [
        (r["address"], f"{r['address']} | {r.get('name') or '-'} | {r.get('agent') or 'unknown'}")
        for r in candidates
    ])
    if not address:
        return
    agent = pick_agent(cfg["projects"][project])
    if not agent:
        return
    alias = ask("Alias", "Identificador da sessão:", f"{agent}-{address}"[:32])
    if not alias:
        return
    attached = cfg.setdefault("attached_sessions", {})
    if alias in attached:
        raise BridgeError("Alias já utilizado.")
    if confirm(f"Autorizar a sessão {address} para {project} ({agent})?\n"
               "Envio continua bloqueado se a identidade não for confirmada pelo Herdr."):
        attached[alias] = {"terminal": address, "project": project, "agent": agent}
        save_config(path, cfg)
        notice("Sessão cadastrada.")


def session_panel(path, address):
    while True:
        bridge = Bridge(path)
        info = bridge.get_session(address)
        options = [("status", "Ver diagnóstico da sessão")]
        if info["state"] == "live":
            options[0:0] = [
                ("attach", "Abrir terminal interativo (Ctrl+\\ para voltar)"),
                ("observe", "Acompanhar terminal sem digitar"),
            ]
            options.append(("close", "Encerrar agente"))
        elif info["state"] == "finished":
            options.append(("read", "Ler histórico"))
            options.append(("remove", "Remover registro finalizado"))
        if info["can_send"]:
            options.append(("send", "Enviar instrução"))
        if bridge.allow_interrupt and info["can_send"]:
            options.append(("interrupt", "Solicitar interrupção"))
        options.append(("back", "Voltar"))
        action = choose(info["alias"], options,
                        f"{info['project']} | {info['status']} | "
                        f"envio MCP: {'permitido' if info['can_send'] else 'bloqueado'}")
        if not action or action == "back":
            return
        if action in ("attach", "observe"):
            if info["state"] != "live":
                notice("Sessão não está ativa.")
                continue
            if action == "attach" and not confirm("Abrir terminal para interação humana direta?\n"
                                                   "Aprovações ficam sob sua responsabilidade."):
                continue
            # This is local human interaction, never a remote MCP tool.
            attach_local(bridge, address, observe=action == "observe")
        elif action == "status":
            notice(json.dumps(info, ensure_ascii=False, indent=2))
        elif action == "read":
            notice(bridge.read_session(address)["screen"])
        elif action == "close":
            if confirm(f"Encerrar {info['alias']} ({info['status']})?\n"
                       "O processo será terminado. Trabalho não salvo pode ser perdido."):
                close_local(bridge, address, info.get("name"))
                notice("Encerramento solicitado. O painel será atualizado.")
                return
        elif action == "remove":
            if confirm(f"Remover o registro e o histórico de {info['alias']}?"):
                remove_finished_local(bridge, address, info.get("name"))
                return
        elif action == "send":
            message = ask("Instrução", "Mensagem para o agente:")
            if message and confirm("Enviar esta instrução à sessão selecionada?"):
                bridge.send_message(address, message)
                notice("Mensagem aceita pelo Herdr; não comprova conclusão.")
        elif action == "interrupt" and confirm("Solicitar interrupção desta sessão?"):
            bridge.interrupt_session(address)


def doctor(path):
    bridge = Bridge(path)
    version = run_hc(bridge.hc, ["--version"], 10).strip()
    projects = bridge.list_projects()
    rows = bridge.list_sessions()
    local = [r for r in bridge._ls() if isinstance(r.get("address"), str) and re.fullmatch(r"t[0-9]+", r["address"])]
    notice(f"Herdr: {version}\nConfig: {path}\n"
           f"Projetos disponíveis: {sum(p['available'] for p in projects)}/{len(projects)}\n"
           f"Terminais locais no Herdr: {len(local)} (inclui finalizados)\n"
           f"Sessões autorizadas: {len(rows)}\n"
           "Este teste não valida o túnel nem o ChatGPT.")


def show_lifecycle_diagnostics(path):
    """Display the safe local lifecycle log and live Herdr metadata."""
    audit = LifecycleAudit(path)
    try:
        data = lifecycle_diagnostics(Bridge(path))
    except (BridgeError, OSError) as exc:
        data = {"log_path": str(audit.path), "herdr_error_type": type(exc).__name__,
                "events": audit.read(), "current_authorized_terminals": []}
    notice(json.dumps(data, ensure_ascii=False, indent=2), title="Diagnóstico do ciclo de vida")


def dedicated_panel(path):
    """Use the existing project configuration; do not create Git resources."""
    from .dedicated_profiles import discover_profiles as discover_account_profiles
    from .dedicated_projects import (
        read_config, registry_view, preferred_profile, adopt_project,
        registered_project,
    )
    from .dedicated_pilot import perform, CANARY, safe_code, run_directory
    from .dedicated_trace import read_trace
    from .dedicated_session import SessionStore
    from .dedicated_handoff import handoff, return_to_sdk

    def show_result(agent, result):
        folder = run_directory(agent, result["run_id"])
        notice(json.dumps(result, ensure_ascii=False, indent=2)
               + "\n\nLogs: " + str(folder))
        if confirm("Visualizar log de diagnóstico desta execução?"):
            notice(read_trace(folder), title="Diagnóstico SDK")

    def show_logs(agent):
        from .dedicated_registry import canonical_directory
        from .dedicated_adapter import native_id
        root = agent.artifacts / "runs"
        if not root.exists():
            notice("Nenhuma execução registrada.")
            return
        root = canonical_directory(str(root))
        options = []
        for folder in root.iterdir():
            try:
                native_id(folder.name)
                canonical_directory(str(folder))
                options.append((folder.name, folder.stat().st_mtime))
            except (ValueError, OSError):
                continue
        selected = choose("Logs de execução", [(name, name) for name, _ in
                          sorted(options, key=lambda item: item[1], reverse=True)[:30]])
        if selected:
            notice(read_trace(run_directory(agent, selected)), title="Diagnóstico SDK")

    def save_if_unchanged(previous, updated):
        if read_config(path) != previous:
            raise BridgeError("Cadastro mudou. Reabra o painel; nenhuma configuração substituída.")
        registry_view(updated)
        save_config(path, updated)

    while True:
        try:
            data = read_config(path)
            registry = registry_view(data)
            candidates = [(key, f"{key} | {spec['path']}")
                          for key, spec in data["projects"].items()
                          if key not in registry.agents
                          and "codex" in spec.get("agents", ["claude", "codex"])]
            options = [("adopt", "Configurar SDK em projeto existente")] if candidates else []
            options.extend(("agent:" + key,
                            f"{key} | {agent.branch} | "
                            f"{'SDK habilitado' if agent.enabled else 'aguardando validação'}")
                           for key, agent in registry.agents.items())
            options.append(("back", "Voltar"))
            selected = choose("Agentes dedicados — piloto Codex", options,
                              "Reutiliza cadastro e worktree existentes. "
                              "Somente o próprio repositório, sem dados sensíveis.")
            if not selected or selected == "back":
                return
            if selected == "adopt":
                project = choose("Projetos autorizados", candidates)
                if not project:
                    continue
                spec = data["projects"][project]
                preferred = preferred_profile(spec, data.get("agent_commands", {}))
                profiles = [p for p in discover_account_profiles() if p.runtime == "codex"]
                profiles.sort(key=lambda p: p.path != preferred)
                profile = choose("Conta Codex", [
                    (p.path, f"{p.name} | {p.path}" + (" (já cadastrado)" if p.path == preferred else ""))
                    for p in profiles
                ], "Confirme o perfil de conta. Nenhuma credencial será copiada.")
                if profile is None:
                    continue
                if not confirm(f"Configurar SDK desabilitado em {project}?\n"
                               f"Worktree existente: {spec['path']}\nPerfil: {profile}\n"
                               "Nenhuma branch ou worktree será criada. Somente artefatos e cadastro."):
                    continue
                updated = adopt_project(data, project, profile)
                save_if_unchanged(data, updated)
                notice("SDK cadastrado no projeto. Valide e habilite quando não houver outro agente ativo.")
                continue
            key = selected.removeprefix("agent:")
            agent = registry.agents[key]
            if not agent.enabled:
                action = choose(key, [("check", "Validar e habilitar SDK"),
                                      ("logs", "Ver logs de execução"), ("back", "Voltar")])
                if action == "logs":
                    show_logs(agent)
                    continue
                if action == "check" and confirm("Validar conta e políticas sem inferência e habilitar SDK se aprovado?\n"
                           "Feche sessões Herdr deste worktree antes. "
                           "Não use o gateway antigo simultaneamente neste projeto."):
                    result = perform(registered_project(key, "check", path=path), "check")
                    if result["status"] != "PASS" or result["session_blocked"]:
                        show_result(agent, result)
                        continue
                    import copy
                    updated = copy.deepcopy(data)
                    updated["projects"][key]["sdk"]["enabled"] = True
                    save_if_unchanged(data, updated)
                    notice("SDK habilitado neste projeto; o preflight não consumiu inferência.")
                continue
            state = SessionStore(agent).status()
            remote = data["projects"][key]["sdk"].get("remote", False)
            options = []
            if remote:
                options.append(("remote_off", "Revogar acesso MCP dedicado"))
            elif state["phase"] == "idle":
                options.append(("remote_on", "Autorizar MCP dedicado — piloto experimental"))
            if state["phase"] == "idle":
                options.extend([
                    ("check", "Validar ambiente sem inferência"),
                    ("run", "Executar canário do piloto"),
                ])
                if state["has_thread"]:
                    options.append(("handoff", "Abrir conversa SDK no Herdr App"))
            elif state["phase"] in {"human_reserved", "human_closed"}:
                options.append(("return", "Devolver controle ao SDK"))
            options.extend([("logs", "Ver logs de execução"), ("back", "Voltar")])
            action = choose(key, options,
                            f"Estado: {state['phase']} | Thread registrada: {state['has_thread']}"
                            + f" | MCP remoto: {'autorizado' if remote else 'desabilitado'}"
                            + ("\nEncerre o Codex no Herdr App normalmente; "
                               "não mate o terminal. Reabra o painel para atualizar."
                               if state["phase"] == "human_running" else ""))
            if action in {"remote_on", "remote_off"}:
                enable = action == "remote_on"
                question = ("Autorizar tarefas remotas e leitura das respostas deste agente? "
                            "Piloto somente leitura, sem dados sensíveis. O isolamento de arquivos/rede "
                            "não foi comprovado. Consome a conta Codex selecionada."
                            if enable else "Revogar acesso remoto? Tarefas já iniciadas não serão canceladas.")
                if confirm(question):
                    import copy
                    updated = copy.deepcopy(data)
                    updated["projects"][key]["sdk"]["remote"] = enable
                    save_if_unchanged(data, updated)
                    notice("Autorização MCP atualizada. Nenhum servidor ou túnel foi reiniciado.")
            elif action == "handoff" and confirm(
                    "Abrir a conversa persistente no Herdr App?\n"
                    "O SDK ficará reservado ao operador até a devolução. "
                    "Não inicie outro Codex neste worktree."):
                result = handoff(registered_project(key, "run", path=path), path=path)
                notice("Terminal solicitado: " + result["terminal_name"]
                       + "\nThread: " + result["thread_id"]
                       + "\nConfirme a conversa no Herdr App. "
                       "Para devolver, saia do Codex normalmente.")
            elif action == "return" and confirm(
                    "Confirmar que a conversa foi encerrada e devolver controle ao SDK?"):
                return_to_sdk(registered_project(key, "run", path=path), path=path)
                notice("Controle devolvido ao SDK. Execute a validação ou o canário "
                       "para confirmar a retomada da thread.")
            elif action == "check":
                result = perform(registered_project(key, "check", path=path), "check")
                show_result(agent, result)
            elif action == "logs":
                show_logs(agent)
            elif action == "run" and confirm("Executar um turno real na conta selecionada?\n"
                                             "Confirme consumo e autorização de uso."):
                result = perform(registered_project(key, "run", path=path), "run", CANARY,
                                 allow_inference=True)
                show_result(agent, result)
        except Exception as exc:
            notice(safe_code(exc), title="Piloto — operação não concluída")


def main():
    while True:
        try:
            cfg = load_config(CONFIG)
            options = []
            subtitle = f"Config: {CONFIG}\n"
            if cfg["projects"]:
                bridge = Bridge(CONFIG)
                try:
                    rows = bridge.list_sessions()
                    for project in cfg["projects"]:
                        count = sum(r["project"] == project and r["state"] == "live" for r in rows)
                        options.append(("project:" + project, f"{project} | {count} ativo(s)"))
                    subtitle += f"Herdr acessível · {len(cfg['projects'])} projeto(s)"
                except (BridgeError, OSError) as exc:
                    options.extend(("project:" + p, f"{p} | estado indisponível")
                                   for p in cfg["projects"])
                    subtitle += f"Herdr indisponível: {exc}"
            else:
                subtitle += "Cadastre seu primeiro projeto."
            options.append(("add", "Cadastrar projeto / worktree"))
            options.append(("dedicated", "Agentes dedicados — piloto Codex"))
            if cfg["projects"]:
                options.append(("doctor", "Diagnóstico local"))
            options.extend([("diagnostics", "Ver log e diagnóstico de persistência"),
                            ("refresh", "Atualizar painel"),
                            ("quit", "Sair (agentes continuam executando)")])
            action = choose(TITLE, options, subtitle)
            if not action or action == "quit":
                return
            if action.startswith("project:"):
                project_panel(CONFIG, action.removeprefix("project:"))
            elif action == "add":
                add_project(CONFIG, cfg)
            elif action == "dedicated":
                dedicated_panel(CONFIG)
            elif action == "doctor":
                doctor(CONFIG)
            elif action == "diagnostics":
                show_lifecycle_diagnostics(CONFIG)
        except (BridgeError, OSError, ValueError, subprocess.SubprocessError) as exc:
            notice(str(exc), title="Operação não concluída")
            if not CONFIG.exists() and isinstance(exc, OSError):
                return
        except KeyboardInterrupt:
            return


if __name__ == "__main__":
    main()
