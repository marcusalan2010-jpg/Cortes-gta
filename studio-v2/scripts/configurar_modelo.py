"""Baixa um modelo público para a transcrição local do GTA Cut Studio."""

import argparse
import os
from pathlib import Path
import sys


MODEL_REPOSITORY = "Systran/faster-whisper-base"
VOCABULARY_FILES = ("vocabulary.txt", "vocabulary.json")
REQUIRED_FILES = ("config.json", "model.bin", "tokenizer.json")
DOWNLOAD_FILES = (*REQUIRED_FILES, *VOCABULARY_FILES, "preprocessor_config.json")


def default_model_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if os.name == "nt":
        base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
        data = base / "GTA Cut Studio 2.0"
    else:
        xdg_data_home = os.environ.get("XDG_DATA_HOME")
        base = Path(xdg_data_home) if xdg_data_home else Path.home() / ".local" / "share"
        data = base / "gta-cut-studio-2"
    return data / "models" / "whisper-base"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model-dir",
        type=Path,
        default=default_model_dir(),
        help="pasta de destino do modelo CTranslate2",
    )
    model_dir = parser.parse_args().model_dir.expanduser().resolve()

    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1")
    try:
        from huggingface_hub import snapshot_download
    except ImportError:
        print("Instale as dependências de scripts/requirements-legendas.txt.", file=sys.stderr)
        return 1

    print(f"Baixando o modelo Whisper Base para {model_dir}", flush=True)
    try:
        snapshot_download(
            repo_id=MODEL_REPOSITORY,
            local_dir=model_dir,
            allow_patterns=DOWNLOAD_FILES,
            max_workers=2,
            token=False,
        )
        for filename in REQUIRED_FILES:
            if not (model_dir / filename).is_file():
                raise FileNotFoundError(f"arquivo ausente no modelo: {filename}")
        if not any((model_dir / name).is_file() for name in VOCABULARY_FILES):
            raise FileNotFoundError("vocabulário ausente no modelo")
    except Exception as error:
        print(f"Falha no download do modelo: {error}", file=sys.stderr)
        return 1
    print("Modelo disponível para uso local.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
