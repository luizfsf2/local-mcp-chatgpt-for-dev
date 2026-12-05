"""Local directory picker helpers; browsing never authorizes a project."""
from __future__ import annotations

import os
from pathlib import Path


def drive_roots() -> list[Path]:
    if os.name != "nt":
        return [Path("/")]
    if hasattr(os, "listdrives"):
        return [Path(drive) for drive in os.listdrives()]
    # Python 3.11 on Windows lacks os.listdrives().
    import ctypes
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    return [Path(f"{chr(65 + i)}:/") for i in range(26) if mask & (1 << i)]


def directory_entries(path: Path) -> list[Path]:
    """List immediate directories only, including hidden ones, not file contents."""
    rows = []
    for child in path.iterdir():
        try:
            if child.is_dir():
                rows.append(child)
        except OSError:
            continue
    return sorted(rows, key=lambda p: (p.name.casefold(), p.name))


def browse_directory(choose, ask, notice, start: Path | None = None) -> Path | None:
    current = Path.home() if start is None else Path(start)
    try:
        if not current.is_dir():
            current = Path.home()
        current = current.resolve()
    except OSError:
        current = Path.home()
    while True:
        options = [("select", "[Selecionar esta pasta]"),
                   ("up", "[.. Subir um nível]"),
                   ("drives", "[Unidades / raízes]"),
                   ("home", "[Pasta do usuário]"),
                   ("manual", "[Digitar caminho...] ")]
        try:
            children = directory_entries(current)
        except OSError as exc:
            notice(f"Não foi possível listar {current}: {exc}")
            children = []
        options.extend(("open:" + str(p), p.name + "/") for p in children)
        options.append(("cancel", "[Cancelar]"))
        action = choose("Explorador de diretórios", options,
                        f"Pasta atual: {current}\nSelecione uma pasta para entrar ou confirme a pasta atual.")
        if action is None or action == "cancel":
            return None
        if action == "select":
            try:
                if current.is_dir():
                    return current.resolve()
            except OSError:
                pass
            notice("Pasta indisponível. Escolha outra.")
            continue
        if action == "up":
            candidate = current.parent
        elif action == "home":
            candidate = Path.home()
        elif action == "drives":
            roots = drive_roots()
            if not roots:
                notice("Nenhuma unidade encontrada.")
                continue
            selected = choose("Unidades / raízes", [(str(p), str(p)) for p in roots])
            if not selected:
                continue
            candidate = Path(selected)
        elif action == "manual":
            raw = ask("Ir para pasta", "Caminho absoluto:", str(current))
            if not raw or not raw.strip():
                continue
            candidate = Path(os.path.expandvars(os.path.expanduser(raw.strip().strip('"'))))
            if not candidate.is_absolute():
                notice("Informe um caminho absoluto.")
                continue
        elif action.startswith("open:"):
            candidate = Path(action.removeprefix("open:"))
        else:
            continue
        try:
            if not candidate.is_dir():
                raise OSError("Diretório inexistente ou indisponível.")
            # Verify access before navigating, and keep the previous folder on error.
            with os.scandir(candidate) as entries:
                next(entries, None)
            current = candidate.resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            notice(f"Não foi possível abrir {candidate}: {exc}")
