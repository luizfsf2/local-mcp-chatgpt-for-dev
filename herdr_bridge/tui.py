"""Local interactive administration. No new remote MCP permissions."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from prompt_toolkit.shortcuts import (
    input_dialog, message_dialog, radiolist_dialog, yes_no_dialog,
)

from .core import Bridge, BridgeError, _path_is_allowed, run_hc
from .audit import LifecycleAudit
from .profiles import discover_profiles, profile_command
from .browser import browse_directory
from .lifecycle import (
    open_agent, project_sessions, close_local, remove_finished_local,
    attach_local, lifecycle_diagnostics,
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
            label = (f"Abrir {agent} ({count} ativo(s))" if count
                     else f"Trabalhar com {agent} (abrir ou iniciar)")
            options.append(("agent:" + agent, label))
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
        if action.startswith("agent:"):
            agent = action.removeprefix("agent:")
            result = open_agent(bridge, project, agent)
            if result["action"] == "needs_attention":
                notice(result["note"])
                authorize_existing(path, cfg, project=project)
                continue
            if result["action"] == "started":
                notice(f"Inicialização solicitada: {result['name']}\n"
                       "O painel será atualizado. Se a sessão não aparecer, "
                       "use Associar terminal existente antes de tentar criar outra.")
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
        elif action == "authorize":
            authorize_existing(path, cfg, project=project)
        elif action == "profile":
            configure_profile(path, cfg, project=project)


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
            args = [bridge.hc, "attach"]
            if action == "observe":
                args.append("--observe")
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
