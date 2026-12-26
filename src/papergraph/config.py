from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from papergraph.commands import MODES


@dataclass(frozen=True)
class PaperConfig:
    key: str
    overleaf_id: str
    branch: str
    main: str
    si: str | None
    source_clone: Path
    abstract_macro: str | None
    default_mode: str
    word_targets: dict[str, int]
    section_modes: dict[str, str]
    work_clone: Path | None = None              # clone whose origin is a local bare repository; `build` commits here
    build_cmd: tuple[str, ...] | None = None    # builds the paper in a copy of the tree; None skips the LaTeX gate
    build_timeout: int = 300                    # seconds
    index_cmd: tuple[str, ...] | None = None    # refreshes the search index of the vault after a sync; {vault} is its folder
    style_corpus: Path | None = None            # style corpus (`papergraph corpus build`): the targets of the phrase report
    style: str | None = None                    # name of the style; None takes the only one of the corpus


def vault_git_dir(state_dir: Path, key: str) -> Path:
    """Git dir that versions a paper's vault; kept under state_dir, outside the vault."""
    return state_dir / "vault-git" / f"{key}.git"


@dataclass(frozen=True)
class Config:
    root: Path
    state_dir: Path
    vaults_root: Path
    papers: dict[str, PaperConfig]
    zotero_dir: Path | None = None        # holds zotero.sqlite and better-bibtex.sqlite; read-only
    zotpilot_chroma: Path | None = None   # ZotPilot chroma store; read-only
    zotero_attachments: Path | None = None  # Zotero's linked-attachment base directory; read-only

    def db_path(self, key: str) -> Path:
        return self.state_dir / f"{key}.sqlite"

    def mirror_path(self, key: str) -> Path:
        return self.state_dir / "clones" / f"{self.papers[key].overleaf_id}.git"

    def vault_path(self, key: str) -> Path:
        return self.vaults_root / f"PaperGraph-{key}"

    def vault_git_path(self, key: str) -> Path:
        return vault_git_dir(self.state_dir, key)

    def lock_path(self, key: str) -> Path:
        return self.state_dir / f"{key}.lock"


def _check_mode(mode: str, where: str) -> str:
    if mode not in MODES:
        raise ValueError(f"{where}: unknown mode {mode!r}, expected one of {'|'.join(MODES)}")
    return mode


def _command(value: object, key: str, name: str, example: str) -> tuple[str, ...] | None:
    if value is None:
        return None
    if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
        raise ValueError(f"paper {key}: {name} must be a list of strings, e.g. {example}")
    return tuple(value)


def load_config(path: Path) -> Config:
    path = Path(path)
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    root = path.parent
    papers: dict[str, PaperConfig] = {}
    for p in data.get("paper", []):
        key = p["key"]
        section_modes = {str(k): _check_mode(v, f"paper {key} section {k}")
                         for k, v in (p.get("section_modes") or {}).items()}
        papers[key] = PaperConfig(
            key=key,
            overleaf_id=p["overleaf_id"],
            branch=p.get("branch", "main"),
            main=p.get("main", "main.tex"),
            si=p.get("si"),
            source_clone=Path(p["source_clone"]),
            abstract_macro=p.get("abstract_macro"),
            default_mode=_check_mode(p.get("default_mode", "observe"), f"paper {key} default_mode"),
            word_targets={str(k): int(v) for k, v in (p.get("word_targets") or {}).items()},
            section_modes=section_modes,
            work_clone=Path(p["work_clone"]) if p.get("work_clone") else None,
            build_cmd=_command(p.get("build_cmd"), key, "build_cmd", '["latexmk", "-pdf", "main.tex"]'),
            build_timeout=int(p.get("build_timeout", 300)),
            index_cmd=_command(p.get("index_cmd"), key, "index_cmd", '["sh", "/path/to/index.sh", "{vault}"]'),
            style_corpus=Path(p["style_corpus"]) if p.get("style_corpus") else None,
            style=p.get("style"),
        )
    return Config(
        root=root,
        state_dir=root / data.get("state_dir", "state"),
        vaults_root=Path(data["vaults_root"]),
        papers=papers,
        zotero_dir=Path(data["zotero_dir"]) if data.get("zotero_dir") else None,
        zotpilot_chroma=Path(data["zotpilot_chroma"]) if data.get("zotpilot_chroma") else None,
        zotero_attachments=Path(data["zotero_attachments"]) if data.get("zotero_attachments") else None,
    )
